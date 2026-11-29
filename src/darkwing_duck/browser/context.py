"""Isolated Chromium BrowserContext lifecycle and tab management."""

from __future__ import annotations

import contextlib
from typing import Any

from ..cdp.events import EventDispatcher, EventHandler
from ..config import LaunchConfig
from ..exceptions import CDPError, ConnectionClosedError
from ..page.page import AsyncPage
from ..policy import Policy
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
    ) -> None:
        self._context_id = context_id
        self._targets = targets
        self._policy = policy
        self._config = config
        self._on_disposed = on_disposed
        self._pages: dict[str, AsyncPage] = {}
        self._events = EventDispatcher()
        self._closed = False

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

        target_id = await self._targets.create_target(
            "about:blank",
            browser_context_id=self._context_id,
            width=self._config.viewport_width,
            height=self._config.viewport_height,
        )
        session = await self._targets.attach_to_target(target_id)
        page = AsyncPage(
            target_id,
            session,
            self._policy,
            config=self._config,
            close_target_fn=self._close_page_target,
            activate_target_fn=self._targets.activate_target,
        )
        await page.initialize()
        self._pages[target_id] = page
        self._events.emit("page", page)

        if url != "about:blank":
            await page.goto(url)
        return page

    async def _attach_existing_target(self, target_id: str) -> AsyncPage:
        existing = self._pages.get(target_id)
        if existing is not None and not existing.is_closed():
            return existing
        session = await self._targets.attach_to_target(target_id)
        page = AsyncPage(
            target_id,
            session,
            self._policy,
            config=self._config,
            close_target_fn=self._close_page_target,
            activate_target_fn=self._targets.activate_target,
        )
        await page.initialize()
        self._pages[target_id] = page
        self._events.emit("page", page)
        return page

    async def _close_page_target(self, target_id: str) -> None:
        self._pages.pop(target_id, None)
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._targets.close_target(target_id)

    async def _handle_target_destroyed(self, target_id: str) -> None:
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
