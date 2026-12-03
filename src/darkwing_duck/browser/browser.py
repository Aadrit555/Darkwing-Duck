"""Top-level AsyncBrowser managing Chromium process, CDP connection, and contexts."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..cdp.connection import CDPConnection
from ..cdp.events import EventDispatcher, EventHandler
from ..cdp.transport import WebSocketTransport
from ..config import LaunchConfig
from ..exceptions import (
    CDPError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    PolicyViolation,
    ResourceLimitError,
)
from ..page.page import AsyncPage
from ..policy import Policy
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

        self._default_context = AsyncBrowserContext(
            context_id=None,
            targets=targets,
            policy=policy,
            config=config,
            page_count_fn=lambda: len(self.pages),
        )
        self._contexts: dict[str, AsyncBrowserContext] = {}

        self._targets.on("target_created", self._on_target_created)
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
            )
            targets = TargetManager(conn)
            await targets.enable()
            return cls(
                connection=conn,
                targets=targets,
                policy=resolved_policy,
                config=resolved_config,
                process_manager=proc_mgr,
            )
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
        )
        try:
            targets = TargetManager(conn)
            await targets.enable()
            return cls(
                connection=conn,
                targets=targets,
                policy=resolved_policy,
                config=resolved_config,
                process_manager=None,
            )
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

    def _remove_context(self, ctx: AsyncBrowserContext) -> None:
        if ctx.context_id is not None:
            self._contexts.pop(ctx.context_id, None)

    async def _on_target_created(self, info: TargetInfo) -> None:
        if self._closed or info.type != "page" or info.opener_id is None:
            return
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
                with contextlib.suppress(ConnectionClosedError, CDPError):
                    await self._targets.close_target(info.target_id)
                return

        if len(self.pages) >= self._config.max_pages:
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._targets.close_target(info.target_id)
            return

        for ctx in self.contexts:
            if ctx.owns_target(info):
                with contextlib.suppress(ConnectionClosedError, CDPError):
                    await ctx._attach_existing_target(info.target_id)
                return

    async def _on_target_destroyed(self, target_or_id: TargetInfo | str) -> None:
        tid = target_or_id.target_id if isinstance(target_or_id, TargetInfo) else target_or_id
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
        self._targets.off("target_destroyed", self._on_target_destroyed)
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
