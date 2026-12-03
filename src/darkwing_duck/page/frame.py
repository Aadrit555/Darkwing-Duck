"""CDP Frame abstraction supporting frame-scoped JS evaluation and DOM locators."""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from ..cdp.connection import CDPSession
from ..dom.element import AsyncElementHandle
from ..dom.locator import ActionRunner, AsyncLocator
from ..dom.selectors import (
    evaluate_js,
    query_selector_object_ids,
    validate_css_selector,
)
from ..input.keyboard import AsyncKeyboard
from ..input.mouse import AsyncMouse
from ..network.response import Response
from .lifecycle import PageLifecycle

if TYPE_CHECKING:
    from ..policy import Policy


class AsyncFrame:
    """Represents a main frame or child iframe bound to a PageLifecycle."""

    def __init__(
        self,
        frame_id: str,
        *,
        session: CDPSession,
        lifecycle: PageLifecycle,
        mouse: AsyncMouse,
        keyboard: AsyncKeyboard,
        default_timeout: float = 30.0,
        action_runner: ActionRunner | None = None,
        goto_fn: Callable[..., Awaitable[Response | None]] | None = None,
        policy: Policy | None = None,
    ) -> None:
        self._frame_id = frame_id
        self._session = session
        self._lifecycle = lifecycle
        self._mouse = mouse
        self._keyboard = keyboard
        self._default_timeout = default_timeout
        self._action_runner = action_runner
        self._goto_fn = goto_fn
        self._policy = policy

    @property
    def frame_id(self) -> str:
        return self._frame_id

    @property
    def session(self) -> CDPSession:
        return self._session

    @property
    def execution_context_id(self) -> int | None:
        info = self._lifecycle.frames.get(self._frame_id)
        return info.execution_context_id if info is not None else None

    @property
    def url(self) -> str:
        info = self._lifecycle.frames.get(self._frame_id)
        return info.url if info is not None else "about:blank"

    @property
    def name(self) -> str:
        info = self._lifecycle.frames.get(self._frame_id)
        return info.name if info is not None else ""

    @property
    def is_detached(self) -> bool:
        info = self._lifecycle.frames.get(self._frame_id)
        return True if info is None else info.detached

    async def evaluate(self, expression: str) -> Any:
        """Evaluate a JavaScript expression inside this frame's execution context."""
        return await evaluate_js(
            self._session,
            expression,
            context_id=self.execution_context_id,
            return_by_value=True,
        )

    async def title(self) -> str:
        """Return document.title for this frame."""
        val = await self.evaluate("document.title")
        return str(val or "")

    async def content(self) -> str:
        """Return serialized HTML markup (outerHTML) of this frame."""
        val = await self.evaluate(
            "document.documentElement ? document.documentElement.outerHTML : ''"
        )
        return str(val or "")

    def locator(self, selector: str) -> AsyncLocator:
        """Return a lazy AsyncLocator scoped to this frame."""
        return AsyncLocator(
            self,
            selector,
            mouse=self._mouse,
            keyboard=self._keyboard,
            default_timeout=self._default_timeout,
            action_runner=self._action_runner,
            policy=self._policy,
            origin_fn=lambda: self.url,
        )

    async def query_selector(self, selector: str) -> AsyncElementHandle | None:
        """Resolve the first matching AsyncElementHandle or None."""
        clean = validate_css_selector(selector)
        obj_ids = await query_selector_object_ids(
            self._session,
            clean,
            context_id=self.execution_context_id,
        )
        if not obj_ids:
            return None
        chosen = obj_ids[0]
        for extra in obj_ids[1:]:
            with contextlib.suppress(Exception):
                await self._session.send("Runtime.releaseObject", {"objectId": extra})
        return AsyncElementHandle(
            self._session,
            chosen,
            mouse=self._mouse,
            keyboard=self._keyboard,
        )

    async def query_selector_all(self, selector: str) -> list[AsyncElementHandle]:
        """Resolve all matching AsyncElementHandle instances."""
        clean = validate_css_selector(selector)
        obj_ids = await query_selector_object_ids(
            self._session,
            clean,
            context_id=self.execution_context_id,
        )
        return [
            AsyncElementHandle(
                self._session,
                obj_id,
                mouse=self._mouse,
                keyboard=self._keyboard,
            )
            for obj_id in obj_ids
        ]

    async def goto(
        self,
        url: str,
        *,
        wait_until: str = "load",
        timeout: float | None = None,
    ) -> Response | None:
        if self._goto_fn is None:
            raise RuntimeError("Frame navigation callback is not bound")
        return await self._goto_fn(
            url,
            frame_id=self._frame_id,
            wait_until=wait_until,
            timeout=timeout,
        )
