"""Lazy CSS-selector AsyncLocator supporting waiting, DOM queries, and physical actions."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from ..exceptions import (
    DarkwingTimeoutError,
    ElementNotFoundError,
    SelectorError,
    SensitiveDataBlockedError,
)
from ..input.keyboard import AsyncKeyboard
from ..input.mouse import AsyncMouse
from ..security.redaction import is_sensitive_field
from .element import AsyncElementHandle
from .selectors import (
    DOMQueryContext,
    query_selector_count,
    query_selector_object_ids,
    validate_css_selector,
)

if TYPE_CHECKING:
    from ..policy import Policy

ActionRunner = Callable[[Callable[[], Awaitable[Any]]], Awaitable[Any]]


class AsyncLocator:
    """Lazy element locator resolving against a Page or Frame on demand."""

    def __init__(
        self,
        query_context: DOMQueryContext,
        selector: str,
        *,
        mouse: AsyncMouse,
        keyboard: AsyncKeyboard,
        default_timeout: float = 30.0,
        index: int | None = None,
        use_last: bool = False,
        action_runner: ActionRunner | None = None,
        policy: Policy | None = None,
        origin_fn: Callable[[], str] | None = None,
        resolve_ids_fn: Callable[[], Awaitable[list[str]]] | None = None,
    ) -> None:
        self._ctx = query_context
        self._selector = validate_css_selector(selector)
        self._mouse = mouse
        self._keyboard = keyboard
        self._default_timeout = default_timeout
        self._index = index
        self._use_last = use_last
        self._action_runner = action_runner
        self._policy = policy
        self._origin_fn = origin_fn
        self._resolve_ids_fn = resolve_ids_fn

    def _current_origin(self) -> str:
        return self._origin_fn() if self._origin_fn is not None else ""

    @property
    def selector(self) -> str:
        return self._selector

    @property
    def first(self) -> AsyncLocator:
        return self.nth(0)

    @property
    def last(self) -> AsyncLocator:
        return AsyncLocator(
            self._ctx,
            self._selector,
            mouse=self._mouse,
            keyboard=self._keyboard,
            default_timeout=self._default_timeout,
            index=None,
            use_last=True,
            action_runner=self._action_runner,
            policy=self._policy,
            origin_fn=self._origin_fn,
            resolve_ids_fn=self._resolve_ids_fn,
        )

    def nth(self, index: int) -> AsyncLocator:
        if index < 0:
            raise ValueError("Locator index must be non-negative")
        return AsyncLocator(
            self._ctx,
            self._selector,
            mouse=self._mouse,
            keyboard=self._keyboard,
            default_timeout=self._default_timeout,
            index=index,
            use_last=False,
            action_runner=self._action_runner,
            policy=self._policy,
            origin_fn=self._origin_fn,
            resolve_ids_fn=self._resolve_ids_fn,
        )

    async def count(self) -> int:
        if self._resolve_ids_fn is not None:
            obj_ids = await self._resolve_ids_fn()
            for obj_id in obj_ids:
                with contextlib.suppress(Exception):
                    await self._ctx.session.send("Runtime.releaseObject", {"objectId": obj_id})
            return len(obj_ids)
        return await query_selector_count(
            self._ctx.session,
            self._selector,
            context_id=self._ctx.execution_context_id,
        )

    async def element_handles(self) -> list[AsyncElementHandle]:
        if self._resolve_ids_fn is not None:
            obj_ids = await self._resolve_ids_fn()
        else:
            obj_ids = await query_selector_object_ids(
                self._ctx.session,
                self._selector,
                context_id=self._ctx.execution_context_id,
            )
        return [
            AsyncElementHandle(
                self._ctx.session,
                obj_id,
                mouse=self._mouse,
                keyboard=self._keyboard,
            )
            for obj_id in obj_ids
        ]

    async def _resolve_once(self) -> AsyncElementHandle | None:
        handles = await self.element_handles()
        if not handles:
            return None

        chosen_idx: int | None = None
        if self._use_last:
            chosen_idx = len(handles) - 1
        elif self._index is not None:
            if self._index < len(handles):
                chosen_idx = self._index
            else:
                for h in handles:
                    await h.dispose()
                return None
        elif len(handles) > 1:
            for h in handles:
                await h.dispose()
            raise SelectorError(
                f"Locator {self._selector!r} matched {len(handles)} elements; "
                "narrow with .first, .last, or .nth(index)"
            )
        else:
            chosen_idx = 0

        chosen = handles[chosen_idx]
        for idx, handle in enumerate(handles):
            if idx != chosen_idx:
                await handle.dispose()
        return chosen

    async def wait_for(
        self,
        *,
        state: str = "visible",
        timeout: float | None = None,
    ) -> None:
        """Wait until locator reaches state ('attached', 'detached', 'visible', 'hidden')."""
        if state not in ("attached", "detached", "visible", "hidden"):
            raise ValueError(f"Unsupported wait_for state: {state!r}")

        effective_timeout = self._default_timeout if timeout is None else timeout
        deadline = time.monotonic() + effective_timeout

        while True:
            handle = await self._resolve_once()
            try:
                if state == "attached" and handle is not None:
                    return
                if state == "detached" and handle is None:
                    return
                if state == "visible" and handle is not None and await handle.is_visible():
                    return
                if state == "hidden" and (handle is None or not await handle.is_visible()):
                    return
            finally:
                if handle is not None:
                    await handle.dispose()

            if time.monotonic() >= deadline:
                raise DarkwingTimeoutError(
                    f"Timed out after {effective_timeout}s waiting for {self._selector!r} "
                    f"to be {state}"
                )
            await asyncio.sleep(0.05)

    async def _with_handle(
        self,
        fn: Callable[[AsyncElementHandle], Awaitable[Any]],
        *,
        require_visible: bool = False,
        timeout: float | None = None,
    ) -> Any:
        effective_timeout = self._default_timeout if timeout is None else timeout
        deadline = time.monotonic() + effective_timeout

        while True:
            handle = await self._resolve_once()
            if handle is not None:
                try:
                    if not require_visible or await handle.is_visible():
                        return await fn(handle)
                finally:
                    await handle.dispose()

            if time.monotonic() >= deadline:
                if handle is None:
                    raise ElementNotFoundError(
                        f"Element not found for selector {self._selector!r} "
                        f"within {effective_timeout}s"
                    )
                raise DarkwingTimeoutError(
                    f"Element {self._selector!r} was not visible within {effective_timeout}s"
                )
            await asyncio.sleep(0.05)

    async def _run_action(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        if self._action_runner is not None:
            return await self._action_runner(fn)
        return await fn()

    # ---- DOM-backed operations ----

    async def text_content(self, *, timeout: float | None = None) -> str | None:
        return await self._with_handle(lambda h: h.text_content(), timeout=timeout)  # type: ignore[no-any-return]

    async def inner_text(self, *, timeout: float | None = None) -> str:
        return await self._with_handle(lambda h: h.inner_text(), timeout=timeout)  # type: ignore[no-any-return]

    async def inner_html(self, *, timeout: float | None = None) -> str:
        return await self._with_handle(lambda h: h.inner_html(), timeout=timeout)  # type: ignore[no-any-return]

    async def get_attribute(self, name: str, *, timeout: float | None = None) -> str | None:
        return await self._with_handle(lambda h: h.get_attribute(name), timeout=timeout)  # type: ignore[no-any-return]

    async def input_value(
        self,
        *,
        allow_sensitive: bool = False,
        timeout: float | None = None,
    ) -> str:
        custom = self._policy.sensitive_selectors if self._policy is not None else ()
        if not allow_sensitive and is_sensitive_field(
            selector=self._selector, custom_patterns=custom
        ):
            raise SensitiveDataBlockedError(
                "Refusing to read value from sensitive input field",
                origin=self._current_origin(),
                reason_code="SENSITIVE_DATA_BLOCKED",
            )
        return await self._with_handle(  # type: ignore[no-any-return]
            lambda h: h.input_value(allow_sensitive=allow_sensitive, custom_patterns=custom),
            timeout=timeout,
        )

    async def is_visible(self) -> bool:
        handle = await self._resolve_once()
        if handle is None:
            return False
        try:
            return await handle.is_visible()
        finally:
            await handle.dispose()

    async def is_enabled(self, *, timeout: float | None = None) -> bool:
        return await self._with_handle(lambda h: h.is_enabled(), timeout=timeout)  # type: ignore[no-any-return]

    async def is_disabled(self, *, timeout: float | None = None) -> bool:
        return not await self.is_enabled(timeout=timeout)

    async def is_checked(self, *, timeout: float | None = None) -> bool:
        return await self._with_handle(lambda h: h.is_checked(), timeout=timeout)  # type: ignore[no-any-return]

    async def bounding_box(self, *, timeout: float | None = None) -> dict[str, float] | None:
        return await self._with_handle(lambda h: h.bounding_box(), timeout=timeout)  # type: ignore[no-any-return]

    async def scroll_into_view(self, *, timeout: float | None = None) -> None:
        await self._with_handle(lambda h: h.scroll_into_view(), timeout=timeout)

    async def fill(self, value: str, *, timeout: float | None = None) -> None:
        await self._with_handle(
            lambda h: h.fill(
                value,
                policy=self._policy,
                selector=self._selector,
                origin=self._current_origin(),
            ),
            require_visible=True,
            timeout=timeout,
        )

    async def clear(self, *, timeout: float | None = None) -> None:
        if self._policy is not None:
            self._policy.enforce_action(
                "interact",
                origin=self._current_origin(),
                selector=self._selector,
            )
        await self._with_handle(
            lambda h: h.clear(),
            require_visible=True,
            timeout=timeout,
        )

    async def select_option(
        self, value: str | Sequence[str], *, timeout: float | None = None
    ) -> list[str]:
        if self._policy is not None:
            self._policy.enforce_action(
                "interact",
                origin=self._current_origin(),
                selector=self._selector,
            )
        return await self._run_action(  # type: ignore[no-any-return]
            lambda: self._with_handle(
                lambda h: h.select_option(value),
                require_visible=True,
                timeout=timeout,
            )
        )

    # ---- Physical CDP Input operations ----

    async def click(
        self,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        if self._policy is not None:
            self._policy.enforce_action(
                "interact",
                origin=self._current_origin(),
                selector=self._selector,
            )
        await self._run_action(
            lambda: self._with_handle(
                lambda h: h.click(button=button, delay_ms=delay_ms),
                require_visible=True,
                timeout=timeout,
            )
        )

    async def dblclick(
        self,
        *,
        button: str = "left",
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        if self._policy is not None:
            self._policy.enforce_action(
                "interact",
                origin=self._current_origin(),
                selector=self._selector,
            )
        await self._run_action(
            lambda: self._with_handle(
                lambda h: h.dblclick(button=button, delay_ms=delay_ms),
                require_visible=True,
                timeout=timeout,
            )
        )

    async def hover(self, *, timeout: float | None = None) -> None:
        await self._with_handle(
            lambda h: h.hover(),
            require_visible=True,
            timeout=timeout,
        )

    async def type_text(
        self,
        text: str,
        *,
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        await self._with_handle(
            lambda h: h.type_text(
                text,
                delay_ms=delay_ms,
                policy=self._policy,
                selector=self._selector,
                origin=self._current_origin(),
            ),
            require_visible=True,
            timeout=timeout,
        )

    async def press(
        self,
        key: str,
        *,
        delay_ms: float = 0.0,
        timeout: float | None = None,
    ) -> None:
        if self._policy is not None:
            self._policy.enforce_action(
                "interact",
                origin=self._current_origin(),
                selector=self._selector,
            )
        await self._run_action(
            lambda: self._with_handle(
                lambda h: h.press(key, delay_ms=delay_ms),
                require_visible=True,
                timeout=timeout,
            )
        )

    async def check(self, *, timeout: float | None = None) -> None:
        if not await self.is_checked(timeout=timeout):
            await self.click(timeout=timeout)

    async def uncheck(self, *, timeout: float | None = None) -> None:
        if await self.is_checked(timeout=timeout):
            await self.click(timeout=timeout)
