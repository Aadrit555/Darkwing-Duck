"""High-level CDP AsyncPage tying together navigation, DOM, input, network, and policy."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ..audit import origin_from_url
from ..cdp.connection import CDPSession
from ..cdp.events import EventDispatcher, EventHandler
from ..config import LaunchConfig
from ..dom.element import AsyncElementHandle
from ..dom.locator import AsyncLocator
from ..exceptions import CDPError, ConnectionClosedError
from ..input.keyboard import AsyncKeyboard
from ..input.mouse import AsyncMouse
from ..network.monitor import NetworkMonitor, matches_url_pattern
from ..network.response import Response
from ..policy import Policy
from ..security.network_rules import HostRule
from .accessibility import capture_accessibility_snapshot
from .frame import AsyncFrame
from .lifecycle import PageLifecycle
from .navigation import NavigationController
from .screenshot import ImageFormat, capture_screenshot


class AsyncPage:
    """Represents a single browser tab/page driven natively over CDP."""

    def __init__(
        self,
        target_id: str,
        session: CDPSession,
        policy: Policy,
        *,
        config: LaunchConfig | None = None,
        close_target_fn: Callable[[str], Awaitable[Any]] | None = None,
        activate_target_fn: Callable[[str], Awaitable[Any]] | None = None,
        narrowed_hosts: tuple[HostRule, ...] | None = None,
    ) -> None:
        self.target_id = target_id
        self._session = session
        self._policy = policy
        self._config = config or LaunchConfig()
        self._close_target_fn = close_target_fn
        self._activate_target_fn = activate_target_fn

        self._events = EventDispatcher()
        self._lifecycle = PageLifecycle(session, self._events)
        self._monitor = NetworkMonitor(
            session,
            policy,
            dispatcher=self._events,
            target_id=target_id,
            narrowed_hosts=narrowed_hosts,
            is_subframe_fn=self._is_subframe,
        )
        self._mouse = AsyncMouse(session, slow_mo_ms=self._config.slow_mo_ms)
        self._keyboard = AsyncKeyboard(session, slow_mo_ms=self._config.slow_mo_ms)
        self._navigation = NavigationController(
            session,
            self._lifecycle,
            self._monitor,
            policy,
            default_timeout=self._config.navigation_timeout_seconds,
        )
        self._main_frame: AsyncFrame | None = None
        self._initialized = False
        self._closed = False

        # Forward raw CDP session events onto the page EventDispatcher
        self._session.on("*", self._forward_cdp_event)

    def _is_subframe(self, frame_id: str | None) -> bool:
        main_id = self._lifecycle.main_frame_id
        return frame_id is not None and main_id is not None and frame_id != main_id

    def _forward_cdp_event(self, payload: tuple[str, Any]) -> None:
        event_name, data = payload
        self._events.emit(event_name, data)

    async def initialize(self) -> None:
        """Enable required CDP domains, Fetch policy gate, and inspect initial frame tree."""
        if self._initialized:
            return
        await self._session.send("Page.enable")
        await self._session.send("DOM.enable")
        await self._session.send("Runtime.enable")
        await self._monitor.enable()

        await self.set_viewport_size(self._config.viewport_width, self._config.viewport_height)

        tree_res = await self._session.send("Page.getFrameTree")
        frame_tree = tree_res.get("frameTree", {})
        if isinstance(frame_tree, dict):
            self._lifecycle.sync_frame_tree(frame_tree)

        main_id = self._lifecycle.main_frame_id or self.target_id
        self._main_frame = self._build_frame(main_id)
        self._initialized = True

    def _build_frame(self, frame_id: str) -> AsyncFrame:
        return AsyncFrame(
            frame_id,
            session=self._session,
            lifecycle=self._lifecycle,
            mouse=self._mouse,
            keyboard=self._keyboard,
            default_timeout=self._config.command_timeout_seconds,
            action_runner=self._run_locator_action,
            goto_fn=self._goto_frame,
            policy=self._policy,
        )

    async def _run_locator_action(self, action: Callable[[], Awaitable[Any]]) -> Any:
        return await self._navigation.run_action_and_check_navigation(
            action,
            read_content=self.content,
            current_url=lambda: self.url,
            timeout=self._config.navigation_timeout_seconds,
        )

    async def _goto_frame(
        self,
        url: str,
        *,
        frame_id: str | None = None,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return await self._navigation.goto(
            url,
            frame_id=frame_id,
            wait_until=wait_until,
            timeout=timeout,
            read_content=self.content,
            current_url=lambda: self.url,
        )

    @property
    def session(self) -> CDPSession:
        return self._session

    @property
    def main_frame(self) -> AsyncFrame:
        if self._main_frame is None:
            self._main_frame = self._build_frame(self._lifecycle.main_frame_id or self.target_id)
        return self._main_frame

    @property
    def frames(self) -> list[AsyncFrame]:
        return [self._build_frame(fid) for fid in self._lifecycle.frames]

    @property
    def url(self) -> str:
        return self.main_frame.url

    @property
    def mouse(self) -> AsyncMouse:
        return self._mouse

    @property
    def keyboard(self) -> AsyncKeyboard:
        return self._keyboard

    @property
    def policy(self) -> Policy:
        return self._policy

    def is_closed(self) -> bool:
        return self._closed or self._session.is_closed

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.on(event, handler)

    def once(self, event: str, handler: EventHandler) -> EventHandler:
        return self._events.once(event, handler)

    def off(self, event: str, handler: EventHandler) -> None:
        self._events.off(event, handler)

    async def wait_for_event(
        self,
        event: str,
        *,
        predicate: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
    ) -> Any:
        eff = self._config.command_timeout_seconds if timeout is None else timeout
        return await self._events.wait_for(event, predicate=predicate, timeout=eff)

    async def goto(
        self,
        url: str,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return await self._navigation.goto(
            url,
            wait_until=wait_until,
            timeout=timeout,
            read_content=self.content,
            current_url=lambda: self.url,
        )

    async def reload(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return await self._navigation.reload(
            wait_until=wait_until,
            timeout=timeout,
            read_content=self.content,
            current_url=lambda: self.url,
        )

    async def go_back(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return await self._navigation.go_history(
            -1,
            wait_until=wait_until,
            timeout=timeout,
            read_content=self.content,
            current_url=lambda: self.url,
        )

    async def go_forward(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return await self._navigation.go_history(
            1,
            wait_until=wait_until,
            timeout=timeout,
            read_content=self.content,
            current_url=lambda: self.url,
        )

    async def title(self) -> str:
        return await self.main_frame.title()

    async def content(self) -> str:
        return await self.main_frame.content()

    async def evaluate(self, expression: str) -> Any:
        return await self.main_frame.evaluate(expression)

    def locator(self, selector: str) -> AsyncLocator:
        return self.main_frame.locator(selector)

    def get_by_role(
        self,
        role: str,
        *,
        name: str | re.Pattern[str] | None = None,
        exact: bool = False,
    ) -> AsyncLocator:
        return self.main_frame.get_by_role(role, name=name, exact=exact)

    def get_by_label(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> AsyncLocator:
        return self.main_frame.get_by_label(text, exact=exact)

    def get_by_text(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> AsyncLocator:
        return self.main_frame.get_by_text(text, exact=exact)

    async def query_selector(self, selector: str) -> AsyncElementHandle | None:
        return await self.main_frame.query_selector(selector)

    async def query_selector_all(self, selector: str) -> list[AsyncElementHandle]:
        return await self.main_frame.query_selector_all(selector)

    async def accessibility_snapshot(
        self,
        *,
        interesting_only: bool = True,
        max_depth: int | None = None,
        max_nodes: int = 500,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """Return a redacted, size-bounded CDP Accessibility tree snapshot."""
        url = self.url
        self._policy.enforce_action(
            "inspect",
            origin=origin_from_url(url),
            session_id=self._session.session_id,
            target_id=self.target_id,
        )
        eff_max_chars = self._config.max_output_chars if max_chars is None else max_chars
        return await capture_accessibility_snapshot(
            self._session,
            policy=self._policy,
            url=url,
            interesting_only=interesting_only,
            max_depth=max_depth,
            max_nodes=max_nodes,
            max_chars=eff_max_chars,
        )

    async def screenshot(
        self,
        *,
        path: str | Path | None = None,
        full_page: bool = False,
        format: ImageFormat = "png",
        quality: int | None = None,
        overwrite: bool = False,
        mask_sensitive: bool = True,
        max_bytes: int | None = None,
    ) -> bytes:
        """Capture a bounded viewport or full-page screenshot (optionally writing to path)."""
        url = self.url
        self._policy.enforce_action(
            "inspect",
            origin=origin_from_url(url),
            session_id=self._session.session_id,
            target_id=self.target_id,
        )
        return await capture_screenshot(
            self._session,
            image_format=format,
            quality=quality,
            full_page=full_page,
            path=path,
            screenshot_dir=self._config.screenshot_dir,
            overwrite=overwrite,
            max_bytes=self._config.max_screenshot_bytes if max_bytes is None else max_bytes,
            mask_sensitive=mask_sensitive,
            sensitive_selectors=self._policy.sensitive_selectors,
        )

    async def wait_for_selector(
        self,
        selector: str,
        *,
        state: str = "visible",
        timeout: float | None = None,
    ) -> None:
        await self.locator(selector).wait_for(state=state, timeout=timeout)

    async def wait_for_load_state(
        self,
        state: str = "load",
        *,
        timeout: float | None = None,
    ) -> None:
        eff = self._config.navigation_timeout_seconds if timeout is None else timeout
        await self._lifecycle.wait_for_state(state, timeout=eff)

    async def wait_for_timeout(self, timeout_ms: float) -> None:
        await asyncio.sleep(max(0.0, timeout_ms) / 1000.0)

    async def wait_for_url(
        self,
        pattern: str | re.Pattern[str] | Callable[[str], bool],
        *,
        timeout: float | None = None,
    ) -> str:
        """Wait until the page main-frame URL matches pattern (string, regex, or callable)."""
        current = self.url
        if matches_url_pattern(pattern, current):
            return current
        eff = self._config.navigation_timeout_seconds if timeout is None else timeout
        matched = await self._events.wait_for(
            "url",
            predicate=lambda url: isinstance(url, str) and matches_url_pattern(pattern, url),
            timeout=eff,
        )
        return str(matched)

    async def wait_for_response(
        self,
        predicate_or_url: str | re.Pattern[str] | Callable[[Response], bool],
        *,
        timeout: float | None = None,
    ) -> Response:
        """Wait until a correlated network Response matching predicate_or_url is received."""
        eff = self._config.navigation_timeout_seconds if timeout is None else timeout
        return await self._monitor.wait_for_response(predicate_or_url, timeout=eff)

    async def set_viewport_size(self, width: int, height: int) -> None:
        await self._session.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        )

    async def bring_to_front(self) -> None:
        if self._activate_target_fn is not None:
            await self._activate_target_fn(self.target_id)
        with contextlib.suppress(ConnectionClosedError, CDPError):
            await self._session.send("Page.bringToFront")

    async def _mark_closed(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._session.off("*", self._forward_cdp_event)
        self._navigation.close()
        self._lifecycle.close()
        await self._monitor.close()
        self._events.emit("close", self)
        await self._events.close()
        await self._session.close(ConnectionClosedError(f"Page {self.target_id!r} closed"))

    async def close(self) -> None:
        """Close this tab/page and release its CDP session and monitors."""
        if self._closed:
            return
        if self._close_target_fn is not None:
            with contextlib.suppress(ConnectionClosedError, CDPError):
                await self._close_target_fn(self.target_id)
        await self._mark_closed()
