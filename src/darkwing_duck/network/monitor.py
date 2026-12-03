"""Native CDP Network + Fetch monitor enforcing Policy on navigation requests."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections import deque
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

from ..audit import origin_from_url
from ..cdp.connection import CDPSession
from ..cdp.events import EventDispatcher
from ..classify import Verdict, classify_response, detect_challenge_markup
from ..exceptions import (
    CDPError,
    ChallengeEncountered,
    ConnectionClosedError,
    HostNotAllowed,
    PolicyViolation,
    PrivateNetworkBlocked,
    UnsupportedScheme,
)
from ..policy import Policy
from ..security.network_rules import HostRule, check_destination_network
from .response import RedirectHop, Request, Response, normalize_headers

_MAX_TRACKED_REQUESTS = 512
_WEBSOCKET_SCHEMES: tuple[str, ...] = ("ws", "wss", "http", "https")


def matches_url_pattern(
    pattern: str | re.Pattern[str] | Callable[[str], bool],
    url: str,
) -> bool:
    """Match a URL against an exact/glob/substring string, regex, or predicate."""
    if callable(pattern):
        return bool(pattern(url))
    if isinstance(pattern, re.Pattern):
        return pattern.search(url) is not None
    if any(ch in pattern for ch in ("*", "?", "[")):
        return fnmatchcase(url, pattern)
    return url == pattern or pattern in url


class NetworkMonitor:
    """Bridges CDP Fetch/Network domains with Darkwing-Duck Policy and AuditLog."""

    def __init__(
        self,
        session: CDPSession,
        policy: Policy,
        dispatcher: EventDispatcher | None = None,
        *,
        target_id: str | None = None,
        source: str = "python",
        narrowed_hosts: tuple[HostRule, ...] | None = None,
        is_subframe_fn: Callable[[str | None], bool] | None = None,
    ) -> None:
        self._session = session
        self._policy = policy
        self._events = dispatcher if dispatcher is not None else EventDispatcher()
        self._owns_dispatcher = dispatcher is None
        self._target_id = target_id
        self._source = source
        self._narrowed_hosts = narrowed_hosts
        self._is_subframe_fn = is_subframe_fn
        self._enabled = False

        self._requests: dict[str, Request] = {}
        self._request_order: deque[str] = deque()
        self._audited_nav_ids: set[str] = set()
        self._responses_by_loader: dict[str, Response] = {}
        self._loader_order: deque[str] = deque()

        self._blocked_errors: deque[PolicyViolation] = deque()
        self._blocked_subresources: list[str] = []
        self.last_navigation_verdict: Verdict | None = None
        self.last_navigation_response: Response | None = None
        self.last_navigation_failure: str | None = None

        self._session.on("Fetch.requestPaused", self._on_request_paused)
        self._session.on("Network.requestWillBeSent", self._on_request_will_be_sent)
        self._session.on("Network.responseReceived", self._on_response_received)
        self._session.on("Network.loadingFailed", self._on_loading_failed)
        self._session.on("Network.webSocketCreated", self._on_websocket_created)

    def set_narrowed_hosts(self, narrowed_hosts: tuple[HostRule, ...] | None) -> None:
        """Update effective narrowed allowlist rules for subsequent network checks."""
        self._narrowed_hosts = narrowed_hosts

    @property
    def blocked_subresources(self) -> list[str]:
        return list(self._blocked_subresources)

    async def enable(self) -> None:
        """Enable Network observation and CDP Fetch interception."""
        if self._enabled:
            return
        await self._session.send("Network.enable")
        if self._policy.enforce_subresources:
            patterns: list[dict[str, str]] = [
                {"urlPattern": "*", "requestStage": "Request"}
            ]
        else:
            patterns = [
                {
                    "urlPattern": "*",
                    "resourceType": "Document",
                    "requestStage": "Request",
                }
            ]
        await self._session.send("Fetch.enable", {"patterns": patterns})
        self._enabled = True

    def clear_turn_state(self) -> None:
        """Reset per-operation blocked queue and last navigation verdict."""
        self._blocked_errors.clear()
        self.last_navigation_verdict = None
        self.last_navigation_response = None
        self.last_navigation_failure = None

    def pop_blocked_error(self) -> PolicyViolation | None:
        if self._blocked_errors:
            return self._blocked_errors.popleft()
        return None

    async def wait_for_response(
        self,
        predicate_or_url: str | re.Pattern[str] | Callable[[Response], bool],
        *,
        frame_id: str | None = None,
        timeout: float | None = None,
    ) -> Response:
        """Wait for the next correlated Network Response matching predicate or URL pattern."""

        def _matches(resp: Response) -> bool:
            if frame_id is not None and resp.frame_id != frame_id:
                return False
            if callable(predicate_or_url):
                return bool(predicate_or_url(resp))
            return matches_url_pattern(predicate_or_url, resp.url)

        result = await self._events.wait_for("response", predicate=_matches, timeout=timeout)
        assert isinstance(result, Response)
        return result

    def get_response_for_loader(self, loader_id: str | None) -> Response | None:
        if loader_id is not None and loader_id in self._responses_by_loader:
            return self._responses_by_loader[loader_id]
        return self.last_navigation_response

    def inspect_challenge_markup(
        self,
        html: str | None,
        *,
        url: str = "",
        status: int | None = None,
    ) -> None:
        """Scan HTML body for challenge markers and raise ChallengeEncountered if matched."""
        marker = detect_challenge_markup(html)
        if marker is None:
            return
        origin = origin_from_url(url)
        detail = f"markup:{marker}"
        self._policy.audit.record(
            "challenge_detected",
            origin=origin,
            verdict="challenge",
            status=status,
            detail=detail,
        )
        self.last_navigation_verdict = Verdict(kind="challenge", status=status, detail=detail)
        raise ChallengeEncountered(
            f"Challenge markup detected ({marker})",
            status=status,
            marker=marker,
        )

    async def _on_request_paused(self, params: dict[str, Any]) -> None:
        fetch_id = str(params["requestId"])
        req_data = params.get("request", {})
        url = str(req_data.get("url", ""))
        resource_type = str(params.get("resourceType", ""))

        if resource_type == "Document":
            raw_frame_id = params.get("frameId")
            frame_id = raw_frame_id if isinstance(raw_frame_id, str) else None
            is_subframe = bool(self._is_subframe_fn and self._is_subframe_fn(frame_id))
            try:
                await asyncio.to_thread(
                    self._policy.before_navigation,
                    url,
                    narrowed_hosts=self._narrowed_hosts,
                    pace=not is_subframe,
                    check_robots=not is_subframe,
                    session_id=self._session.session_id,
                    target_id=self._target_id,
                    source=self._source,
                )
            except PolicyViolation as exc:
                if is_subframe:
                    origin = origin_from_url(url)
                    self._blocked_subresources.append(origin or url.split(":", 1)[0])
                else:
                    self._blocked_errors.append(exc)
                await self._safe_fail_fetch(fetch_id)
                return
            await self._safe_continue_fetch(fetch_id)
            return

        if not self._policy.enforce_subresources:
            await self._safe_continue_fetch(fetch_id)
            return

        allowed_schemes: tuple[str, ...] = (
            _WEBSOCKET_SCHEMES if resource_type == "WebSocket" else ("http", "https")
        )
        rules = (
            self._narrowed_hosts
            if self._narrowed_hosts is not None
            else self._policy._host_rules
        )
        net = await asyncio.to_thread(
            check_destination_network,
            url,
            allowed_rules=rules,
            allowed_schemes=allowed_schemes,
            allow_private_networks=self._policy.allow_private_networks_effective,
            check_dns=self._policy.check_dns,
            fail_on_dns_error=self._policy.fail_on_dns_error,
        )
        if not net.allowed:
            origin = origin_from_url(url)
            self._blocked_subresources.append(origin or url.split(":", 1)[0])
            self._policy.audit.record(
                "subresource_blocked",
                origin=origin,
                verdict=net.reason_code.lower(),
                detail=f"{resource_type}: {net.reason}",
                action="navigate",
                session_id=self._session.session_id,
                target_id=self._target_id,
                source=self._source,
                reason_codes=[net.reason_code],
                outcome="denied",
                error_code=net.reason_code,
            )
            await self._safe_fail_fetch(fetch_id)
            return

        await self._safe_continue_fetch(fetch_id)

    def _on_websocket_created(self, params: dict[str, Any]) -> None:
        url = str(params.get("url", ""))
        if not url:
            return
        rules = (
            self._narrowed_hosts
            if self._narrowed_hosts is not None
            else self._policy._host_rules
        )
        net = check_destination_network(
            url,
            allowed_rules=rules,
            allowed_schemes=_WEBSOCKET_SCHEMES,
            allow_private_networks=self._policy.allow_private_networks_effective,
            check_dns=False,
        )
        origin = origin_from_url(url)
        self._policy.audit.record(
            "websocket_created",
            origin=origin,
            verdict="allowed" if net.allowed else net.reason_code.lower(),
            detail=net.reason if not net.allowed else "",
            action="navigate",
            session_id=self._session.session_id,
            target_id=self._target_id,
            source=self._source,
            reason_codes=[net.reason_code],
            outcome="observed" if net.allowed else "denied",
            error_code=None if net.allowed else net.reason_code,
        )
        if not net.allowed and self._policy.enforce_subresources:
            if net.reason_code == "UNSUPPORTED_SCHEME":
                self._blocked_errors.append(UnsupportedScheme(net.reason, origin=origin))
            elif net.reason_code == "PRIVATE_NETWORK_BLOCKED":
                self._blocked_errors.append(PrivateNetworkBlocked(net.reason, origin=origin))
            else:
                self._blocked_errors.append(HostNotAllowed(net.reason, origin=origin))

    async def _safe_continue_fetch(self, fetch_id: str) -> None:
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._session.send("Fetch.continueRequest", {"requestId": fetch_id})

    async def _safe_fail_fetch(self, fetch_id: str) -> None:
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._session.send(
                "Fetch.failRequest",
                {"requestId": fetch_id, "errorReason": "Aborted"},
            )

    def _on_request_will_be_sent(self, params: dict[str, Any]) -> None:
        req_id = str(params["requestId"])
        req_data = params.get("request", {})
        url = str(req_data.get("url", ""))
        method = str(req_data.get("method", "GET"))
        headers = normalize_headers(req_data.get("headers"))
        resource_type = str(params.get("type", "Other"))
        frame_id = params.get("frameId")
        loader_id = params.get("loaderId")
        ts = params.get("wallTime") or params.get("timestamp")

        redirect_chain: tuple[RedirectHop, ...] = ()
        prev = self._requests.get(req_id)
        raw_redirect = params.get("redirectResponse")
        if prev is not None and isinstance(raw_redirect, dict):
            hop = RedirectHop(
                url=prev.url,
                status=int(raw_redirect.get("status", 0)),
                headers=normalize_headers(raw_redirect.get("headers")),
            )
            redirect_chain = (*prev.redirect_chain, hop)

        request = Request(
            request_id=req_id,
            url=url,
            method=method,
            headers=headers,
            resource_type=resource_type,
            frame_id=str(frame_id) if isinstance(frame_id, str) else None,
            loader_id=str(loader_id) if isinstance(loader_id, str) else None,
            timestamp=float(ts) if isinstance(ts, (int, float)) else None,
            redirect_chain=redirect_chain,
        )
        self._store_request(req_id, request)
        self._events.emit("request", request)

    def _on_response_received(self, params: dict[str, Any]) -> None:
        req_id = str(params["requestId"])
        raw_resp = params.get("response", {})
        url = str(raw_resp.get("url", ""))
        status = int(raw_resp.get("status", 0))
        status_text = str(raw_resp.get("statusText", ""))
        headers = normalize_headers(raw_resp.get("headers"))
        mime_type = str(raw_resp.get("mimeType", ""))
        timing = raw_resp.get("timing")
        frame_id = params.get("frameId")
        loader_id = params.get("loaderId")
        req = self._requests.get(req_id)
        resource_type = str(params.get("type", req.resource_type if req else "Other"))

        verdict: Verdict | None = None
        if resource_type == "Document":
            verdict = classify_response(status, headers)
            dedup_key = f"{req_id}:{loader_id}:{status}"
            if dedup_key not in self._audited_nav_ids:
                self._audited_nav_ids.add(dedup_key)
                if len(self._audited_nav_ids) > _MAX_TRACKED_REQUESTS:
                    self._audited_nav_ids.clear()
                self._policy.audit.record(
                    "navigation_response",
                    origin=origin_from_url(url),
                    verdict=verdict.kind,
                    status=verdict.status,
                    detail=verdict.detail,
                    retry_after_seconds=verdict.retry_after,
                )

        response = Response(
            url=url,
            status=status,
            status_text=status_text,
            headers=headers,
            mime_type=mime_type,
            request=req,
            frame_id=str(frame_id) if isinstance(frame_id, str) else None,
            loader_id=str(loader_id) if isinstance(loader_id, str) else None,
            timing=dict(timing) if isinstance(timing, dict) else None,
            verdict=verdict,
        )

        is_subframe = bool(
            isinstance(frame_id, str)
            and self._is_subframe_fn is not None
            and self._is_subframe_fn(frame_id)
        )
        if resource_type == "Document" and not is_subframe:
            self.last_navigation_verdict = verdict
            self.last_navigation_response = response
            if response.loader_id is not None:
                self._store_loader_response(response.loader_id, response)

        self._events.emit("response", response)

    def is_subframe_request(self, request_id: Any) -> bool:
        """Return True if request_id belongs to a known non-main child frame."""
        if not isinstance(request_id, str) or self._is_subframe_fn is None:
            return False
        req = self._requests.get(request_id)
        return req is not None and self._is_subframe_fn(req.frame_id)

    def _on_loading_failed(self, params: dict[str, Any]) -> None:
        req_id = str(params["requestId"])
        error_text = str(params.get("errorText", "Loading failed"))
        resource_type = str(params.get("type", "Other"))
        req = self._requests.get(req_id)
        if req is not None:
            req.failure_text = error_text
        is_subframe = bool(
            req is not None
            and self._is_subframe_fn is not None
            and self._is_subframe_fn(req.frame_id)
        )
        if resource_type == "Document" and not is_subframe:
            self.last_navigation_failure = error_text
            self._events.emit("navigation_failed", (req, error_text))
        self._events.emit("requestfailed", (req, error_text))

    def _store_request(self, req_id: str, request: Request) -> None:
        if req_id not in self._requests:
            if len(self._request_order) >= _MAX_TRACKED_REQUESTS:
                oldest = self._request_order.popleft()
                self._requests.pop(oldest, None)
            self._request_order.append(req_id)
        self._requests[req_id] = request

    def _store_loader_response(self, loader_id: str, response: Response) -> None:
        if loader_id not in self._responses_by_loader:
            if len(self._loader_order) >= 64:
                oldest = self._loader_order.popleft()
                self._responses_by_loader.pop(oldest, None)
            self._loader_order.append(loader_id)
        self._responses_by_loader[loader_id] = response

    async def close(self) -> None:
        self._session.off("Fetch.requestPaused", self._on_request_paused)
        self._session.off("Network.requestWillBeSent", self._on_request_will_be_sent)
        self._session.off("Network.responseReceived", self._on_response_received)
        self._session.off("Network.loadingFailed", self._on_loading_failed)
        self._session.off("Network.webSocketCreated", self._on_websocket_created)
        if self._owns_dispatcher:
            await self._events.close()
