"""Top-level AsyncBrowser managing Chromium process, CDP connection, and contexts."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..audit import origin_from_url
from ..cdp.connection import CDPConnection, CDPSession
from ..cdp.events import EventDispatcher, EventHandler
from ..cdp.transport import WebSocketTransport
from ..config import LaunchConfig
from ..exceptions import (
    CDPError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    HostNotAllowed,
    PolicyViolation,
    PrivateNetworkBlocked,
    ResourceLimitError,
    UnsupportedScheme,
)
from ..page.page import AsyncPage
from ..policy import Policy
from ..security.network_rules import check_destination_network
from .context import AsyncBrowserContext
from .launcher import discover_ws_endpoint, launch_chromium
from .manager import BrowserProcessManager
from .target import TargetInfo, TargetManager


class AsyncBrowser:
    """High-level asynchronous Chromium browser instance driven via native CDP."""

    def __init__(
        self,
        *,
        connection: CDPConnection,
        targets: TargetManager,
        policy: Policy,
        config: LaunchConfig,
        process_manager: BrowserProcessManager | None = None,
    ) -> None:
        self._conn = connection
        self._targets = targets
        self._policy = policy
        self._config = config
        self._process_manager = process_manager
        self._events = EventDispatcher()
        self._closed = False
        self._closing_targets: set[str] = set()

        self._default_context = AsyncBrowserContext(
            context_id=None,
            targets=targets,
            policy=policy,
            config=config,
            page_count_fn=lambda: len(self.pages),
        )
        self._contexts: dict[str, AsyncBrowserContext] = {}

        self._targets.on("target_created", self._on_target_created)
        self._targets.on("auto_attached", self._on_auto_attached)
        self._targets.on("target_destroyed", self._on_target_destroyed)
        self._conn.on("disconnect", self._on_connection_disconnect)
        if self._process_manager is not None:
            self._process_manager.start_monitor(self._on_process_exit)

    @classmethod
    async def launch(
        cls,
        *,
        policy: Policy | None = None,
        headless: bool = True,
        executable_path: str | Path | None = None,
        user_data_dir: str | Path | None = None,
        args: Sequence[str] = (),
        slow_mo_ms: float = 0.0,
        config: LaunchConfig | None = None,
    ) -> AsyncBrowser:
        """Launch a managed Chromium browser and connect via its DevToolsActivePort."""
        resolved_policy = policy if policy is not None else Policy()
        resolved_config = (
            config
            if config is not None
            else LaunchConfig(
                headless=headless,
                executable_path=executable_path,
                user_data_dir=user_data_dir,
                args=args,
                slow_mo_ms=slow_mo_ms,
            )
        )
        launched = await launch_chromium(resolved_config)
        proc_mgr = BrowserProcessManager(launched)
        conn: CDPConnection | None = None
        try:
            conn = await CDPConnection.connect(
                proc_mgr.ws_url,
                open_timeout=resolved_config.startup_timeout_seconds,
                default_timeout=resolved_config.command_timeout_seconds,
                max_pending_commands=resolved_config.max_pending_commands,
                max_event_listeners=resolved_config.max_event_listeners,
            )
            targets = TargetManager(conn)
            await targets.enable()
            browser = cls(
                connection=conn,
                targets=targets,
                policy=resolved_policy,
                config=resolved_config,
                process_manager=proc_mgr,
            )
            await browser._enable_browser_fetch_gate()
            return browser
        except Exception:
            if conn is not None:
                await conn.close()
            await proc_mgr.stop()
            raise

    @classmethod
    async def connect(
        cls,
        endpoint_url: str,
        *,
        policy: Policy | None = None,
        config: LaunchConfig | None = None,
        transport: WebSocketTransport | None = None,
    ) -> AsyncBrowser:
        """Connect to an existing Chromium CDP WebSocket or HTTP /json/version endpoint."""
        resolved_policy = policy if policy is not None else Policy()
        resolved_config = config if config is not None else LaunchConfig()
        ws_url = endpoint_url if transport is not None else discover_ws_endpoint(endpoint_url)
        conn = await CDPConnection.connect(
            ws_url,
            open_timeout=resolved_config.startup_timeout_seconds,
            default_timeout=resolved_config.command_timeout_seconds,
            transport=transport,
            max_pending_commands=resolved_config.max_pending_commands,
            max_event_listeners=resolved_config.max_event_listeners,
        )
        try:
            targets = TargetManager(conn)
            await targets.enable()
            browser = cls(
                connection=conn,
                targets=targets,
                policy=resolved_policy,
                config=resolved_config,
                process_manager=None,
            )
            await browser._enable_browser_fetch_gate()
            return browser
        except Exception:
            await conn.close()
            raise

    @property
    def policy(self) -> Policy:
        return self._policy

    @property
    def config(self) -> LaunchConfig:
        return self._config

    @property
    def contexts(self) -> list[AsyncBrowserContext]:
        return [self._default_context, *self._contexts.values()]

    @property
    def pages(self) -> list[AsyncPage]:
        all_pages: list[AsyncPage] = []
        for ctx in self.contexts:
            all_pages.extend(ctx.pages)
        return all_pages

    def is_connected(self) -> bool:
        return not self._closed and not self._conn.is_closed

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

    def off(self, event: str, handler: EventHandler) -> None:
        self._events.off(event, handler)

    async def version(self) -> dict[str, Any]:
        """Return Chromium Browser.getVersion metadata."""
        return await self._conn.send("Browser.getVersion")

    async def new_context(self) -> AsyncBrowserContext:
        """Create a new isolated BrowserContext."""
        if self._closed:
            raise ConnectionClosedError("Browser is closed")
        if len(self.contexts) >= self._config.max_contexts:
            raise ResourceLimitError(
                f"Context limit exceeded (max_contexts={self._config.max_contexts})"
            )
        ctx_id = await self._targets.create_browser_context()
        ctx = AsyncBrowserContext(
            context_id=ctx_id,
            targets=self._targets,
            policy=self._policy,
            config=self._config,
            on_disposed=self._remove_context,
            page_count_fn=lambda: len(self.pages),
        )
        self._contexts[ctx_id] = ctx
        return ctx

    async def new_page(self, url: str = "about:blank") -> AsyncPage:
        """Create and return a new tab in the default BrowserContext."""
        return await self._default_context.new_page(url=url)

    async def _enable_browser_fetch_gate(self) -> None:
        """Install browser-wide Fetch interception as zero-race backstop for popups/frames."""
        if not self._policy.enforce_subresources:
            return
        self._conn.on("Fetch.requestPaused", self._on_browser_fetch_paused)
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._conn.send(
                "Fetch.enable",
                {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
            )

    async def _on_browser_fetch_paused(self, params: dict[str, Any]) -> None:
        fetch_id = str(params["requestId"])
        req_data = params.get("request", {})
        url = str(req_data.get("url", ""))
        resource_type = str(params.get("resourceType", ""))
        raw_frame_id = params.get("frameId")
        frame_id = raw_frame_id if isinstance(raw_frame_id, str) else None

        lowered = url.lower()
        if lowered.startswith(
            ("about:", "data:", "blob:", "chrome:", "chrome-extension:", "devtools:", "edge:")
        ):
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._conn.send("Fetch.continueRequest", {"requestId": fetch_id})
            return

        owning_page: AsyncPage | None = None
        rules = self._policy._host_rules
        if frame_id is not None:
            for page in self.pages:
                if frame_id == page.target_id or frame_id in page._lifecycle.frames:
                    owning_page = page
                    if page._monitor._narrowed_hosts is not None:
                        rules = page._monitor._narrowed_hosts
                    break

        allowed_schemes: tuple[str, ...] = (
            ("ws", "wss", "http", "https")
            if resource_type == "WebSocket"
            else ("http", "https")
        )
        decision = await asyncio.to_thread(
            check_destination_network,
            url,
            allowed_rules=rules,
            allowed_schemes=allowed_schemes,
            allow_private_networks=self._policy.allow_private_networks_effective,
            check_dns=self._policy.check_dns,
            fail_on_dns_error=self._policy.fail_on_dns_error,
        )
        if decision.allowed:
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._conn.send("Fetch.continueRequest", {"requestId": fetch_id})
            return

        origin = origin_from_url(url)
        self._policy.audit.record(
            "browser_request_blocked",
            origin=origin,
            verdict=decision.reason_code.lower(),
            detail=decision.reason,
            action="navigate",
            target_id=owning_page.target_id if owning_page is not None else frame_id,
            source="browser",
            reason_codes=[decision.reason_code],
            outcome="denied",
            error_code=decision.reason_code,
        )
        if (
            owning_page is not None
            and resource_type == "Document"
            and not owning_page._is_subframe(frame_id)
        ):
            if decision.reason_code == "UNSUPPORTED_SCHEME":
                err: PolicyViolation = UnsupportedScheme(decision.reason, origin=origin)
            elif decision.reason_code == "PRIVATE_NETWORK_BLOCKED":
                err = PrivateNetworkBlocked(decision.reason, origin=origin)
            else:
                err = HostNotAllowed(decision.reason, origin=origin)
            owning_page._monitor._blocked_errors.append(err)

        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._conn.send(
                "Fetch.failRequest",
                {"requestId": fetch_id, "errorReason": "Aborted"},
            )

    def _remove_context(self, ctx: AsyncBrowserContext) -> None:
        if ctx.context_id is not None:
            self._contexts.pop(ctx.context_id, None)

    async def _allow_popup_target(self, info: TargetInfo) -> bool:
        if info.target_id in self._closing_targets:
            return False
        if info.url and info.url != "about:blank":
            try:
                await asyncio.to_thread(
                    self._policy.before_navigation,
                    info.url,
                    pace=False,
                    check_robots=False,
                    target_id=info.target_id,
                    source="browser",
                )
            except PolicyViolation:
                self._closing_targets.add(info.target_id)
                with contextlib.suppress(ConnectionClosedError, CDPError):
                    await self._targets.close_target(info.target_id)
                return False

        if (
            all(p.target_id != info.target_id for p in self.pages)
            and len(self.pages) >= self._config.max_pages
        ):
            self._closing_targets.add(info.target_id)
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._targets.close_target(info.target_id)
            return False
        return True

    async def _arm_child_fetch_gate(self, session: CDPSession, info: TargetInfo) -> None:
        async def _on_paused(params: dict[str, Any]) -> None:
            fetch_id = str(params["requestId"])
            req_data = params.get("request", {})
            url = str(req_data.get("url", ""))
            lowered = url.lower()
            if lowered.startswith(("about:", "data:", "blob:", "chrome:", "devtools:")):
                with contextlib.suppress(ConnectionClosedError, CDPError):
                    await session.send("Fetch.continueRequest", {"requestId": fetch_id})
                return
            rules = self._policy._host_rules
            for ctx in self.contexts:
                if ctx.owns_target(info) and ctx._narrowed_hosts is not None:
                    rules = ctx._narrowed_hosts
                    break
            decision = check_destination_network(
                url,
                allowed_rules=rules,
                allow_private_networks=self._policy.allow_private_networks_effective,
                check_dns=False,
            )
            self._policy.audit.record(
                "subresource_blocked" if not decision.allowed else "subresource_allowed",
                origin=origin_from_url(url),
                verdict=decision.reason_code.lower() if not decision.allowed else "allowed",
                detail=decision.reason if not decision.allowed else "",
                action="navigate",
                session_id=session.session_id,
                target_id=info.target_id,
                source="browser",
                reason_codes=[decision.reason_code],
                outcome="denied" if not decision.allowed else "observed",
                error_code=None if decision.allowed else decision.reason_code,
            )
            method = "Fetch.continueRequest" if decision.allowed else "Fetch.failRequest"
            req_params: dict[str, Any] = {"requestId": fetch_id}
            if not decision.allowed:
                req_params["errorReason"] = "Aborted"
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await session.send(method, req_params)

        session.on("Fetch.requestPaused", _on_paused)
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await session.send(
                "Fetch.enable",
                {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
            )

    async def _on_target_created(self, info: TargetInfo) -> None:
        if self._closed or info.type != "page" or info.opener_id is None:
            return
        if not await self._allow_popup_target(info):
            return
        if not self._targets.auto_attach_enabled:
            for ctx in self.contexts:
                if ctx.owns_target(info):
                    with contextlib.suppress(ConnectionClosedError, CDPError):
                        await ctx._attach_existing_target(info.target_id)
                    return

    async def _on_auto_attached(self, payload: tuple[CDPSession, TargetInfo, bool]) -> None:
        session, info, waiting = payload
        if self._closed:
            if waiting:
                await self._targets.resume_if_waiting(info.target_id)
            return

        if info.type == "page":
            if info.opener_id is not None:
                if not await self._allow_popup_target(info):
                    return
                for ctx in self.contexts:
                    if ctx.owns_target(info):
                        with contextlib.suppress(ConnectionClosedError, CDPError):
                            await ctx._attach_existing_target(info.target_id)
                        return
                if waiting:
                    await self._targets.resume_if_waiting(info.target_id)
                return

            if waiting and not self._targets.has_pending_creates:
                if info.url and info.url != "about:blank":
                    try:
                        await asyncio.to_thread(
                            self._policy.before_navigation,
                            info.url,
                            pace=False,
                            check_robots=False,
                            target_id=info.target_id,
                            source="browser",
                        )
                    except PolicyViolation:
                        self._closing_targets.add(info.target_id)
                        with contextlib.suppress(ConnectionClosedError, CDPError):
                            await self._targets.close_target(info.target_id)
                        return
                await self._targets.resume_if_waiting(info.target_id)
            return

        if info.url and not info.url.lower().startswith(
            ("about:", "data:", "blob:", "chrome:", "devtools:")
        ):
            try:
                await asyncio.to_thread(
                    self._policy.before_navigation,
                    info.url,
                    pace=False,
                    check_robots=False,
                    target_id=info.target_id,
                    source="browser",
                )
            except PolicyViolation:
                self._closing_targets.add(info.target_id)
                with contextlib.suppress(ConnectionClosedError, CDPError):
                    await self._targets.close_target(info.target_id)
                return

        if waiting:
            if info.type == "iframe" and self._policy.enforce_subresources:
                await self._arm_child_fetch_gate(session, info)
            await self._targets.resume_if_waiting(info.target_id)

    async def _on_target_destroyed(self, target_or_id: TargetInfo | str) -> None:
        tid = target_or_id.target_id if isinstance(target_or_id, TargetInfo) else target_or_id
        self._closing_targets.discard(tid)
        for ctx in self.contexts:
            await ctx._handle_target_destroyed(tid)

    def _on_connection_disconnect(self, _exc: Any) -> None:
        if not self._closed:
            self._events.emit("disconnected", self)

    def _on_process_exit(self, _code: int) -> None:
        if not self._closed:
            self._events.emit("disconnected", self)

    async def close(self) -> None:
        """Close contexts, close Chromium gracefully, close WebSocket, and clean profiles."""
        if self._closed:
            return
        self._closed = True

        self._targets.off("target_created", self._on_target_created)
        self._targets.off("auto_attached", self._on_auto_attached)
        self._targets.off("target_destroyed", self._on_target_destroyed)
        self._conn.off("Fetch.requestPaused", self._on_browser_fetch_paused)
        self._conn.off("disconnect", self._on_connection_disconnect)

        for ctx in list(self._contexts.values()):
            await ctx.close()
        self._contexts.clear()
        await self._default_context.close()

        await self._targets.close()
        if not self._conn.is_closed:
            with contextlib.suppress(
                ConnectionClosedError,
                CDPError,
                DarkwingTimeoutError,
                asyncio.CancelledError,
            ):
                await self._conn.send("Browser.close", timeout=2.0)
        await self._conn.close()

        if self._process_manager is not None:
            await self._process_manager.stop()

        self._events.emit("disconnected", self)
        await self._events.close()

    async def __aenter__(self) -> AsyncBrowser:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()
