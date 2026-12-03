"""Public synchronous Chromium automation API powered by a background asyncio portal."""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
from collections.abc import Callable, Coroutine, Sequence
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

from .browser import AsyncBrowser, AsyncBrowserContext
from .cdp.events import EventHandler
from .cdp.transport import WebSocketTransport
from .config import LaunchConfig
from .dom import AsyncElementHandle, AsyncLocator
from .exceptions import ConnectionClosedError, DarkwingDuckError
from .input import AsyncKeyboard, AsyncMouse
from .network import Response
from .page import AsyncFrame, AsyncPage
from .page.screenshot import ImageFormat
from .policy import Policy

_T = TypeVar("_T")


class _LoopPortal:
    """Dedicated background event loop thread bridging synchronous calls to async CDP."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        self._callback_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="darkwing-duck-cb",
        )
        self._thread = threading.Thread(
            target=self._run_loop,
            name="darkwing-duck-cdp-loop",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                with contextlib.suppress(Exception):
                    self._loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            self._loop.close()

    def run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        if threading.get_ident() == self._thread.ident:
            coro.close()
            raise DarkwingDuckError(
                "Cannot execute blocking synchronous Darkwing-Duck calls from inside "
                "the background CDP event loop thread"
            )
        with self._lock:
            if self._closed or not self._loop.is_running():
                coro.close()
                raise ConnectionClosedError("Browser event loop is closed")
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result()
        except FutureCancelledError as exc:
            raise ConnectionClosedError("Browser event loop was closed") from exc

    def dispatch_callback(self, handler: Callable[[Any], Any], payload: Any) -> None:
        with self._lock:
            if self._closed:
                return
            with contextlib.suppress(RuntimeError):
                self._callback_executor.submit(self._invoke_safe, handler, payload)

    @staticmethod
    def _invoke_safe(handler: Callable[[Any], Any], payload: Any) -> None:
        with contextlib.suppress(Exception):
            handler(payload)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if threading.get_ident() != self._thread.ident:
            self._thread.join(timeout=3.0)
        self._callback_executor.shutdown(wait=False, cancel_futures=True)


class _SyncWrapper:
    def __init__(self, portal: _LoopPortal) -> None:
        self._portal = portal
        self._handler_map: dict[tuple[str, EventHandler], EventHandler] = {}

    def _wrap_handler(
        self,
        event: str,
        handler: EventHandler,
        transform: Callable[[Any], Any] | None = None,
    ) -> EventHandler:
        def wrapped(payload: Any) -> None:
            converted = transform(payload) if transform is not None else payload
            self._portal.dispatch_callback(handler, converted)

        self._handler_map[(event, handler)] = wrapped
        return wrapped

    def _pop_handler(self, event: str, handler: EventHandler) -> EventHandler:
        return self._handler_map.pop((event, handler), handler)


class Mouse(_SyncWrapper):
    """Synchronous CDP mouse input wrapper."""

    def __init__(self, async_mouse: AsyncMouse, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_mouse

    @property
    def position(self) -> tuple[float, float]:
        return self._async.position

    def move(self, x: float, y: float, *, steps: int = 1) -> None:
        self._portal.run(self._async.move(x, y, steps=steps))

    def down(self, *, button: str = "left", click_count: int = 1) -> None:
        self._portal.run(self._async.down(button=button, click_count=click_count))

    def up(self, *, button: str = "left", click_count: int = 1) -> None:
        self._portal.run(self._async.up(button=button, click_count=click_count))

    def click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: float = 0.0,
    ) -> None:
        self._portal.run(
            self._async.click(
                x, y, button=button, click_count=click_count, delay_ms=delay_ms
            )
        )

    def dblclick(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
    ) -> None:
        self._portal.run(self._async.dblclick(x, y, button=button, delay_ms=delay_ms))

    def wheel(self, delta_x: float = 0.0, delta_y: float = 0.0) -> None:
        self._portal.run(self._async.wheel(delta_x=delta_x, delta_y=delta_y))


class Keyboard(_SyncWrapper):
    """Synchronous CDP keyboard input wrapper."""

    def __init__(self, async_keyboard: AsyncKeyboard, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_keyboard

    def down(self, key: str) -> None:
        self._portal.run(self._async.down(key))

    def up(self, key: str) -> None:
        self._portal.run(self._async.up(key))

    def press(self, key: str, *, delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.press(key, delay_ms=delay_ms))

    def type_text(self, text: str, *, delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.type_text(text, delay_ms=delay_ms))


class ElementHandle(_SyncWrapper):
    """Synchronous wrapper around AsyncElementHandle."""

    def __init__(self, async_handle: AsyncElementHandle, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_handle

    def text_content(self) -> str | None:
        return self._portal.run(self._async.text_content())

    def inner_text(self) -> str:
        return self._portal.run(self._async.inner_text())

    def inner_html(self) -> str:
        return self._portal.run(self._async.inner_html())

    def get_attribute(self, name: str) -> str | None:
        return self._portal.run(self._async.get_attribute(name))

    def input_value(self) -> str:
        return self._portal.run(self._async.input_value())

    def is_visible(self) -> bool:
        return self._portal.run(self._async.is_visible())

    def is_enabled(self) -> bool:
        return self._portal.run(self._async.is_enabled())

    def is_checked(self) -> bool:
        return self._portal.run(self._async.is_checked())

    def bounding_box(self) -> dict[str, float] | None:
        return self._portal.run(self._async.bounding_box())

    def scroll_into_view(self) -> None:
        self._portal.run(self._async.scroll_into_view())

    def focus(self) -> None:
        self._portal.run(self._async.focus())

    def clear(self) -> None:
        self._portal.run(self._async.clear())

    def fill(self, value: str) -> None:
        self._portal.run(self._async.fill(value))

    def select_option(self, value: str | Sequence[str]) -> list[str]:
        return self._portal.run(self._async.select_option(value))

    def click(self, *, button: str = "left", delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.click(button=button, delay_ms=delay_ms))

    def dblclick(self, *, button: str = "left", delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.dblclick(button=button, delay_ms=delay_ms))

    def hover(self) -> None:
        self._portal.run(self._async.hover())

    def type_text(self, text: str, *, delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.type_text(text, delay_ms=delay_ms))

    def press(self, key: str, *, delay_ms: float = 0.0) -> None:
        self._portal.run(self._async.press(key, delay_ms=delay_ms))

    def dispose(self) -> None:
        self._portal.run(self._async.dispose())


class Locator(_SyncWrapper):
    """Synchronous lazy CSS locator wrapper."""

    def __init__(self, async_locator: AsyncLocator, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_locator

    @property
    def selector(self) -> str:
        return self._async.selector

    @property
    def first(self) -> Locator:
        return Locator(self._async.first, self._portal)

    @property
    def last(self) -> Locator:
        return Locator(self._async.last, self._portal)

    def nth(self, index: int) -> Locator:
        return Locator(self._async.nth(index), self._portal)

    def count(self) -> int:
        return self._portal.run(self._async.count())

    def element_handles(self) -> list[ElementHandle]:
        handles = self._portal.run(self._async.element_handles())
        return [ElementHandle(h, self._portal) for h in handles]

    def wait_for(self, *, state: str = "visible", timeout: float | None = None) -> None:
        self._portal.run(self._async.wait_for(state=state, timeout=timeout))

    def text_content(self, *, timeout: float | None = None) -> str | None:
        return self._portal.run(self._async.text_content(timeout=timeout))

    def inner_text(self, *, timeout: float | None = None) -> str:
        return self._portal.run(self._async.inner_text(timeout=timeout))

    def inner_html(self, *, timeout: float | None = None) -> str:
        return self._portal.run(self._async.inner_html(timeout=timeout))

    def get_attribute(self, name: str, *, timeout: float | None = None) -> str | None:
        return self._portal.run(self._async.get_attribute(name, timeout=timeout))

    def input_value(self, *, timeout: float | None = None) -> str:
        return self._portal.run(self._async.input_value(timeout=timeout))

    def is_visible(self) -> bool:
        return self._portal.run(self._async.is_visible())

    def is_enabled(self, *, timeout: float | None = None) -> bool:
        return self._portal.run(self._async.is_enabled(timeout=timeout))

    def is_disabled(self, *, timeout: float | None = None) -> bool:
        return self._portal.run(self._async.is_disabled(timeout=timeout))

    def is_checked(self, *, timeout: float | None = None) -> bool:
        return self._portal.run(self._async.is_checked(timeout=timeout))

    def bounding_box(self, *, timeout: float | None = None) -> dict[str, float] | None:
        return self._portal.run(self._async.bounding_box(timeout=timeout))

    def scroll_into_view(self, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.scroll_into_view(timeout=timeout))

    def fill(self, value: str, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.fill(value, timeout=timeout))

    def clear(self, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.clear(timeout=timeout))

    def select_option(
        self, value: str | Sequence[str], *, timeout: float | None = None
    ) -> list[str]:
        return self._portal.run(self._async.select_option(value, timeout=timeout))

    def click(
        self,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        self._portal.run(
            self._async.click(button=button, delay_ms=delay_ms, timeout=timeout)
        )

    def dblclick(
        self,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        self._portal.run(
            self._async.dblclick(button=button, delay_ms=delay_ms, timeout=timeout)
        )

    def hover(self, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.hover(timeout=timeout))

    def type_text(
        self,
        text: str,
        *,
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        self._portal.run(
            self._async.type_text(text, delay_ms=delay_ms, timeout=timeout)
        )

    def press(
        self,
        key: str,
        *,
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        self._portal.run(self._async.press(key, delay_ms=delay_ms, timeout=timeout))

    def check(self, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.check(timeout=timeout))

    def uncheck(self, *, timeout: float | None = None) -> None:
        self._portal.run(self._async.uncheck(timeout=timeout))


class Frame(_SyncWrapper):
    """Synchronous wrapper around AsyncFrame."""

    def __init__(self, async_frame: AsyncFrame, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_frame

    @property
    def frame_id(self) -> str:
        return self._async.frame_id

    @property
    def url(self) -> str:
        return self._async.url

    @property
    def name(self) -> str:
        return self._async.name

    @property
    def is_detached(self) -> bool:
        return self._async.is_detached

    def evaluate(self, expression: str) -> Any:
        return self._portal.run(self._async.evaluate(expression))

    def title(self) -> str:
        return self._portal.run(self._async.title())

    def content(self) -> str:
        return self._portal.run(self._async.content())

    def locator(self, selector: str) -> Locator:
        return Locator(self._async.locator(selector), self._portal)

    def get_by_role(
        self,
        role: str,
        *,
        name: str | re.Pattern[str] | None = None,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_role(role, name=name, exact=exact), self._portal)

    def get_by_label(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_label(text, exact=exact), self._portal)

    def get_by_text(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_text(text, exact=exact), self._portal)

    def query_selector(self, selector: str) -> ElementHandle | None:
        handle = self._portal.run(self._async.query_selector(selector))
        return ElementHandle(handle, self._portal) if handle is not None else None

    def query_selector_all(self, selector: str) -> list[ElementHandle]:
        handles = self._portal.run(self._async.query_selector_all(selector))
        return [ElementHandle(h, self._portal) for h in handles]

    def goto(
        self,
        url: str,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return self._portal.run(
            self._async.goto(url, wait_until=wait_until, timeout=timeout)
        )


class Page(_SyncWrapper):
    """Synchronous browser page/tab API backed by native CDP."""

    def __init__(self, async_page: AsyncPage, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_page
        self.mouse = Mouse(async_page.mouse, portal)
        self.keyboard = Keyboard(async_page.keyboard, portal)

    @property
    def target_id(self) -> str:
        return self._async.target_id

    @property
    def url(self) -> str:
        return self._async.url

    @property
    def policy(self) -> Policy:
        return self._async.policy

    @property
    def main_frame(self) -> Frame:
        return Frame(self._async.main_frame, self._portal)

    @property
    def frames(self) -> list[Frame]:
        return [Frame(f, self._portal) for f in self._async.frames]

    def is_closed(self) -> bool:
        return self._async.is_closed()

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        self._async.on(event, self._wrap_handler(event, handler))
        return handler

    def once(self, event: str, handler: EventHandler) -> EventHandler:
        self._async.once(event, self._wrap_handler(event, handler))
        return handler

    def off(self, event: str, handler: EventHandler) -> None:
        self._async.off(event, self._pop_handler(event, handler))

    def wait_for_event(
        self,
        event: str,
        *,
        predicate: Callable[[Any], bool] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return self._portal.run(
            self._async.wait_for_event(event, predicate=predicate, timeout=timeout)
        )

    def goto(
        self,
        url: str,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return self._portal.run(
            self._async.goto(url, wait_until=wait_until, timeout=timeout)
        )

    def reload(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return self._portal.run(self._async.reload(wait_until=wait_until, timeout=timeout))

    def go_back(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return self._portal.run(
            self._async.go_back(wait_until=wait_until, timeout=timeout)
        )

    def go_forward(
        self,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        return self._portal.run(
            self._async.go_forward(wait_until=wait_until, timeout=timeout)
        )

    def title(self) -> str:
        return self._portal.run(self._async.title())

    def content(self) -> str:
        return self._portal.run(self._async.content())

    def evaluate(self, expression: str) -> Any:
        return self._portal.run(self._async.evaluate(expression))

    def locator(self, selector: str) -> Locator:
        return Locator(self._async.locator(selector), self._portal)

    def get_by_role(
        self,
        role: str,
        *,
        name: str | re.Pattern[str] | None = None,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_role(role, name=name, exact=exact), self._portal)

    def get_by_label(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_label(text, exact=exact), self._portal)

    def get_by_text(
        self,
        text: str | re.Pattern[str],
        *,
        exact: bool = False,
    ) -> Locator:
        return Locator(self._async.get_by_text(text, exact=exact), self._portal)

    def query_selector(self, selector: str) -> ElementHandle | None:
        handle = self._portal.run(self._async.query_selector(selector))
        return ElementHandle(handle, self._portal) if handle is not None else None

    def query_selector_all(self, selector: str) -> list[ElementHandle]:
        handles = self._portal.run(self._async.query_selector_all(selector))
        return [ElementHandle(h, self._portal) for h in handles]

    def accessibility_snapshot(
        self,
        *,
        interesting_only: bool = True,
        max_depth: int | None = None,
        max_nodes: int = 500,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        return self._portal.run(
            self._async.accessibility_snapshot(
                interesting_only=interesting_only,
                max_depth=max_depth,
                max_nodes=max_nodes,
                max_chars=max_chars,
            )
        )

    def screenshot(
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
        return self._portal.run(
            self._async.screenshot(
                path=path,
                full_page=full_page,
                format=format,
                quality=quality,
                overwrite=overwrite,
                mask_sensitive=mask_sensitive,
                max_bytes=max_bytes,
            )
        )

    def wait_for_selector(
        self,
        selector: str,
        *,
        state: str = "visible",
        timeout: float | None = None,
    ) -> None:
        self._portal.run(
            self._async.wait_for_selector(selector, state=state, timeout=timeout)
        )

    def wait_for_load_state(
        self,
        state: str = "load",
        *,
        timeout: float | None = None,
    ) -> None:
        self._portal.run(self._async.wait_for_load_state(state=state, timeout=timeout))

    def wait_for_timeout(self, timeout_ms: float) -> None:
        self._portal.run(self._async.wait_for_timeout(timeout_ms))

    def wait_for_url(
        self,
        pattern: str | re.Pattern[str] | Callable[[str], bool],
        *,
        timeout: float | None = None,
    ) -> str:
        return self._portal.run(self._async.wait_for_url(pattern, timeout=timeout))

    def wait_for_response(
        self,
        predicate_or_url: str | re.Pattern[str] | Callable[[Response], bool],
        *,
        timeout: float | None = None,
    ) -> Response:
        return self._portal.run(
            self._async.wait_for_response(predicate_or_url, timeout=timeout)
        )

    def set_viewport_size(self, width: int, height: int) -> None:
        self._portal.run(self._async.set_viewport_size(width, height))

    def bring_to_front(self) -> None:
        self._portal.run(self._async.bring_to_front())

    def close(self) -> None:
        self._portal.run(self._async.close())


class BrowserContext(_SyncWrapper):
    """Synchronous isolated BrowserContext wrapper."""

    def __init__(self, async_context: AsyncBrowserContext, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_context

    @property
    def context_id(self) -> str | None:
        return self._async.context_id

    @property
    def pages(self) -> list[Page]:
        return [Page(p, self._portal) for p in self._async.pages]

    @property
    def is_closed(self) -> bool:
        return self._async.is_closed

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        transform = (
            (lambda p: Page(p, self._portal) if isinstance(p, AsyncPage) else p)
            if event == "page"
            else None
        )
        self._async.on(event, self._wrap_handler(event, handler, transform=transform))
        return handler

    def off(self, event: str, handler: EventHandler) -> None:
        self._async.off(event, self._pop_handler(event, handler))

    def new_page(self, url: str = "about:blank") -> Page:
        async_page = self._portal.run(self._async.new_page(url=url))
        return Page(async_page, self._portal)

    def close(self) -> None:
        self._portal.run(self._async.close())

    def __enter__(self) -> BrowserContext:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class Browser(_SyncWrapper):
    """Synchronous top-level Chromium browser API without asyncio boilerplate."""

    def __init__(self, async_browser: AsyncBrowser, portal: _LoopPortal) -> None:
        super().__init__(portal)
        self._async = async_browser
        self._closed = False

    @classmethod
    def launch(
        cls,
        *,
        policy: Policy | None = None,
        headless: bool = True,
        executable_path: str | Path | None = None,
        user_data_dir: str | Path | None = None,
        args: Sequence[str] = (),
        slow_mo_ms: float = 0.0,
        config: LaunchConfig | None = None,
    ) -> Browser:
        """Launch a managed Chromium browser and connect over native CDP."""
        portal = _LoopPortal()
        try:
            async_browser = portal.run(
                AsyncBrowser.launch(
                    policy=policy,
                    headless=headless,
                    executable_path=executable_path,
                    user_data_dir=user_data_dir,
                    args=args,
                    slow_mo_ms=slow_mo_ms,
                    config=config,
                )
            )
            return cls(async_browser, portal)
        except Exception:
            portal.close()
            raise

    @classmethod
    def connect(
        cls,
        endpoint_url: str,
        *,
        policy: Policy | None = None,
        config: LaunchConfig | None = None,
        transport: WebSocketTransport | None = None,
    ) -> Browser:
        """Connect to an existing Chromium CDP WebSocket or HTTP discovery endpoint."""
        portal = _LoopPortal()
        try:
            async_browser = portal.run(
                AsyncBrowser.connect(
                    endpoint_url,
                    policy=policy,
                    config=config,
                    transport=transport,
                )
            )
            return cls(async_browser, portal)
        except Exception:
            portal.close()
            raise

    @property
    def policy(self) -> Policy:
        return self._async.policy

    @property
    def config(self) -> LaunchConfig:
        return self._async.config

    @property
    def contexts(self) -> list[BrowserContext]:
        return [BrowserContext(c, self._portal) for c in self._async.contexts]

    @property
    def pages(self) -> list[Page]:
        return [Page(p, self._portal) for p in self._async.pages]

    def is_connected(self) -> bool:
        return self._async.is_connected()

    def version(self) -> dict[str, Any]:
        return self._portal.run(self._async.version())

    def new_context(self) -> BrowserContext:
        ctx = self._portal.run(self._async.new_context())
        return BrowserContext(ctx, self._portal)

    def new_page(self, url: str = "about:blank") -> Page:
        page = self._portal.run(self._async.new_page(url=url))
        return Page(page, self._portal)

    def on(self, event: str, handler: EventHandler) -> EventHandler:
        self._async.on(event, self._wrap_handler(event, handler))
        return handler

    def off(self, event: str, handler: EventHandler) -> None:
        self._async.off(event, self._pop_handler(event, handler))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if not self._portal._closed:
                self._portal.run(self._async.close())
        except (ConnectionClosedError, FutureCancelledError):
            pass
        finally:
            self._portal.close()

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
