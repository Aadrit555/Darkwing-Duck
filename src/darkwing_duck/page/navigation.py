"""Navigation controller coordinating URL validation, CDP navigation, and policy verdicts."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from ..cdp.connection import CDPSession
from ..classify import Verdict
from ..exceptions import (
    AccessDenied,
    ChallengeEncountered,
    NavigationError,
    RateLimited,
    ServerFailure,
)
from ..network.monitor import NetworkMonitor
from ..network.response import Response
from ..policy import Policy
from .lifecycle import PageLifecycle

_HTTP_SCHEMES = frozenset({"http", "https"})


def raise_for_verdict(verdict: Verdict) -> None:
    """Translate a non-ok classification Verdict into a typed Darkwing-Duck exception."""
    if verdict.kind == "challenge":
        raise ChallengeEncountered(
            verdict.detail or "Challenge encountered",
            status=verdict.status,
        )
    if verdict.kind == "rate_limited":
        raise RateLimited(
            verdict.detail or "Rate limited",
            retry_after=verdict.retry_after,
            status=verdict.status,
        )
    if verdict.kind == "access_denied":
        raise AccessDenied(
            verdict.detail or "Access denied",
            status=verdict.status,
        )
    if verdict.kind == "server_error":
        raise ServerFailure(
            verdict.detail or "Server failure",
            status=verdict.status,
        )


class NavigationController:
    """Orchestrates deterministic navigation, history moves, and response/policy handling."""

    def __init__(
        self,
        session: CDPSession,
        lifecycle: PageLifecycle,
        monitor: NetworkMonitor,
        policy: Policy,
        *,
        default_timeout: float = 30.0,
    ) -> None:
        self._session = session
        self._lifecycle = lifecycle
        self._monitor = monitor
        self._policy = policy
        self._default_timeout = default_timeout

        self._session.on("Network.loadingFailed", self._on_loading_failed)

    def _on_loading_failed(self, params: dict[str, Any]) -> None:
        if str(params.get("type", "")) == "Document":
            if self._monitor.is_subframe_request(params.get("requestId")):
                return
            error_text = str(params.get("errorText", "Loading failed"))
            self._lifecycle.notify_navigation_failed(error_text)

    def _prevalidate_non_http_url(self, url: str) -> None:
        """Let Policy reject malformed or non-HTTP(S) schemes before CDP Page.navigate."""
        try:
            parsed = urlsplit(url)
            scheme = parsed.scheme.lower()
            host = parsed.hostname
            _ = parsed.port
        except ValueError:
            self._policy.before_navigation(url)
            return
        if scheme not in _HTTP_SCHEMES or not host:
            self._policy.before_navigation(url)

    async def goto(
        self,
        url: str,
        *,
        frame_id: str | None = None,
        wait_until: str = "load",
        timeout: float | None = None,
        read_content: Callable[[], Awaitable[str]],
        current_url: Callable[[], str],
    ) -> Response | None:
        """Navigate to url, enforce policy via Fetch, await lifecycle, and classify response."""
        if wait_until not in ("load", "domcontentloaded", "commit"):
            raise ValueError(f"Unsupported wait_until value: {wait_until!r}")

        self._prevalidate_non_http_url(url)
        effective_timeout = self._default_timeout if timeout is None else timeout
        self._monitor.clear_turn_state()
        epochs = self._lifecycle.current_epochs()

        params: dict[str, Any] = {"url": url}
        if frame_id is not None:
            params["frameId"] = frame_id

        res = await self._session.send("Page.navigate", params, timeout=effective_timeout)
        error_text = res.get("errorText")
        if isinstance(error_text, str) and error_text:
            await asyncio.sleep(0)
            blocked = self._monitor.pop_blocked_error()
            if blocked is not None:
                raise blocked
            raise NavigationError(
                f"Navigation to {url} failed: {error_text}",
                url=url,
                error_text=error_text,
            )

        loader_id = res.get("loaderId") if isinstance(res.get("loaderId"), str) else None
        if loader_id is not None and wait_until in ("load", "domcontentloaded"):
            try:
                await self._lifecycle.wait_for_state(
                    wait_until,
                    since_epochs=epochs,
                    timeout=effective_timeout,
                )
            except NavigationError:
                blocked = self._monitor.pop_blocked_error()
                if blocked is not None:
                    raise blocked from None
                raise

        return await self._finalize_navigation(
            loader_id=loader_id,
            read_content=read_content,
            current_url=current_url,
            target_url=url,
        )

    async def reload(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
        read_content: Callable[[], Awaitable[str]],
        current_url: Callable[[], str],
    ) -> Response | None:
        if wait_until not in ("load", "domcontentloaded", "commit"):
            raise ValueError(f"Unsupported wait_until value: {wait_until!r}")

        effective_timeout = self._default_timeout if timeout is None else timeout
        self._monitor.clear_turn_state()
        epochs = self._lifecycle.current_epochs()
        await self._session.send("Page.reload", {}, timeout=effective_timeout)

        if wait_until in ("load", "domcontentloaded"):
            try:
                await self._lifecycle.wait_for_state(
                    wait_until,
                    since_epochs=epochs,
                    timeout=effective_timeout,
                )
            except NavigationError:
                blocked = self._monitor.pop_blocked_error()
                if blocked is not None:
                    raise blocked from None
                raise

        return await self._finalize_navigation(
            loader_id=None,
            read_content=read_content,
            current_url=current_url,
            target_url=current_url(),
        )

    async def go_history(
        self,
        delta: int,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
        read_content: Callable[[], Awaitable[str]],
        current_url: Callable[[], str],
    ) -> Response | None:
        if wait_until not in ("load", "domcontentloaded", "commit"):
            raise ValueError(f"Unsupported wait_until value: {wait_until!r}")

        effective_timeout = self._default_timeout if timeout is None else timeout
        hist = await self._session.send("Page.getNavigationHistory", {}, timeout=effective_timeout)
        current_idx = int(hist.get("currentIndex", 0))
        entries = hist.get("entries", [])
        target_idx = current_idx + delta
        if target_idx < 0 or target_idx >= len(entries):
            return None

        entry = entries[target_idx]
        entry_id = int(entry["id"])
        entry_url = str(entry.get("url", current_url()))
        self._monitor.clear_turn_state()
        epochs = self._lifecycle.current_epochs()
        await self._session.send(
            "Page.navigateToHistoryEntry",
            {"entryId": entry_id},
            timeout=effective_timeout,
        )

        if wait_until in ("load", "domcontentloaded"):
            try:
                await self._lifecycle.wait_for_state(
                    wait_until,
                    since_epochs=epochs,
                    timeout=effective_timeout,
                )
            except NavigationError:
                blocked = self._monitor.pop_blocked_error()
                if blocked is not None:
                    raise blocked from None
                raise

        return await self._finalize_navigation(
            loader_id=None,
            read_content=read_content,
            current_url=current_url,
            target_url=entry_url,
        )

    async def run_action_and_check_navigation(
        self,
        action: Callable[[], Awaitable[Any]],
        *,
        read_content: Callable[[], Awaitable[str]],
        current_url: Callable[[], str],
        timeout: float | None = None,
    ) -> Any:
        """Execute an interactive action (e.g., click/press) and handle triggered navigations."""
        effective_timeout = self._default_timeout if timeout is None else timeout
        self._monitor.clear_turn_state()
        nav_before = self._lifecycle.navigation_count
        epochs = self._lifecycle.current_epochs()

        result = await action()
        # Allow CDP events already in flight to deliver immediately
        await asyncio.sleep(0.02)

        blocked = self._monitor.pop_blocked_error()
        if blocked is not None:
            raise blocked

        nav_triggered = (
            self._lifecycle.navigation_count > nav_before
            or self._lifecycle.is_loading
            or self._monitor.last_navigation_response is not None
        )
        if (
            nav_triggered
            and self._lifecycle.current_epochs()[1] <= epochs[1]
            and self._monitor.last_navigation_failure is None
            and self._lifecycle.is_loading
        ):
            try:
                await self._lifecycle.wait_for_state(
                    "load",
                    since_epochs=epochs,
                    timeout=effective_timeout,
                )
            except NavigationError:
                blocked = self._monitor.pop_blocked_error()
                if blocked is not None:
                    raise blocked from None
                raise

        await self._finalize_navigation(
            loader_id=None,
            read_content=read_content,
            current_url=current_url,
            target_url=current_url(),
            check_markup_only_if_verdict=not nav_triggered,
        )
        return result

    async def _finalize_navigation(
        self,
        *,
        loader_id: str | None,
        read_content: Callable[[], Awaitable[str]],
        current_url: Callable[[], str],
        target_url: str,
        check_markup_only_if_verdict: bool = False,
    ) -> Response | None:
        blocked = self._monitor.pop_blocked_error()
        if blocked is not None:
            raise blocked

        response = self._monitor.get_response_for_loader(loader_id)
        verdict = (
            response.verdict if response is not None else self._monitor.last_navigation_verdict
        )
        if (not check_markup_only_if_verdict or verdict is not None) and (
            verdict is None or verdict.kind != "challenge"
        ):
            try:
                html = await read_content()
            except Exception:
                html = ""
            url_for_audit = response.url if response is not None else (current_url() or target_url)
            status = verdict.status if verdict is not None else None
            self._monitor.inspect_challenge_markup(html, url=url_for_audit, status=status)

        if verdict is not None:
            raise_for_verdict(verdict)
        return response

    def close(self) -> None:
        self._session.off("Network.loadingFailed", self._on_loading_failed)
