"""Isolated Chromium BrowserContext lifecycle and tab management."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from ..cdp.events import EventDispatcher, EventHandler
from ..config import LaunchConfig
from ..exceptions import CDPError, ConnectionClosedError, ResourceLimitError
from ..page.page import AsyncPage
from ..policy import Policy
from ..security.network_rules import HostRule
from .target import TargetInfo, TargetManager


class AsyncBrowserContext:
    """Isolated Chromium BrowserContext managing its own pages, storage, and cookies."""

    def __init__(
        self,
        *,
        context_id: str | None,
        targets: TargetManager,
        policy: Policy,
        config: LaunchConfig,
        on_disposed: Any = None,
        narrowed_hosts: tuple[HostRule, ...] | None = None,
        page_count_fn: Any = None,
    ) -> None:
        self._context_id = context_id
        self._targets = targets
        self._policy = policy
        self._config = config
        self._on_disposed = on_disposed
        self._narrowed_hosts = narrowed_hosts
        self._page_count_fn = page_count_fn
        self._pages: dict[str, AsyncPage] = {}
        self._attaching: dict[str, asyncio.Lock] = {}
        self._events = EventDispatcher()
        self._closed = False

    def set_narrowed_hosts(self, narrowed_hosts: tuple[HostRule, ...] | None) -> None:
        """Update narrowed allowlist rules on future and existing context pages."""
        self._narrowed_hosts = narrowed_hosts
        for page in self._pages.values():
            page._monitor.set_narrowed_hosts(narrowed_hosts)

    @property
    def context_id(self) -> str | None:
        return self._context_id

    @property
    def pages(self) -> list[AsyncPage]:
        return [p for p in self._pages.values() if not p.is_closed()]

    @property
    def is_closed(self) -> bool:
        return self._closed

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

    def off(self, event: str, handler: EventHandler) -> None:
        self._events.off(event, handler)

    async def new_page(self, url: str = "about:blank") -> AsyncPage:
        """Create a new tab in this BrowserContext, attach CDP session, and arm policy."""
        if self._closed:
            raise ConnectionClosedError("BrowserContext is closed")
        total_pages = self._page_count_fn() if callable(self._page_count_fn) else len(self.pages)
        if total_pages >= self._config.max_pages:
            raise ResourceLimitError(
                f"Page limit exceeded (max_pages={self._config.max_pages})"
            )

        target_id = await self._targets.create_target(
            "about:blank",
            browser_context_id=self._context_id,
        )
        session = await self._targets.attach_to_target(target_id)
        page = AsyncPage(
            target_id,
            session,
            self._policy,
            config=self._config,
            close_target_fn=self._close_page_target,
            activate_target_fn=self._targets.activate_target,
            narrowed_hosts=self._narrowed_hosts,
        )
        await page.initialize()
        self._pages[target_id] = page
        self._events.emit("page", page)
        await self._targets.resume_if_waiting(target_id)

        if url != "about:blank":
            await page.goto(url)
        return page

    async def _attach_existing_target(self, target_id: str) -> AsyncPage:
        existing = self._pages.get(target_id)
        if existing is not None and not existing.is_closed():
            await self._targets.resume_if_waiting(target_id)
            return existing
        lock = self._attaching.setdefault(target_id, asyncio.Lock())
        async with lock:
            existing = self._pages.get(target_id)
            if existing is not None and not existing.is_closed():
                await self._targets.resume_if_waiting(target_id)
                return existing
            session = await self._targets.attach_to_target(target_id)
            page = AsyncPage(
                target_id,
                session,
                self._policy,
                config=self._config,
                close_target_fn=self._close_page_target,
                activate_target_fn=self._targets.activate_target,
                narrowed_hosts=self._narrowed_hosts,
            )
            await page.initialize()
            self._pages[target_id] = page
            self._events.emit("page", page)
            await self._targets.resume_if_waiting(target_id)
            return page

    async def _close_page_target(self, target_id: str) -> None:
        self._pages.pop(target_id, None)
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._targets.close_target(target_id)

    async def _handle_target_destroyed(self, target_id: str) -> None:
        self._attaching.pop(target_id, None)
        page = self._pages.pop(target_id, None)
        if page is not None:
            await page._mark_closed()

    def owns_target(self, info: TargetInfo) -> bool:
        if self._context_id is None:
            return info.browser_context_id is None
        return info.browser_context_id == self._context_id

    async def close(self) -> None:
        """Close all pages in this context and dispose isolated BrowserContext if applicable."""
        if self._closed:
            return
        self._closed = True

        for page in list(self._pages.values()):
            await page._mark_closed()
        self._pages.clear()

        if self._context_id is not None:
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._targets.dispose_browser_context(self._context_id)
            if callable(self._on_disposed):
                self._on_disposed(self)

        self._events.emit("close", self)
        await self._events.close()
