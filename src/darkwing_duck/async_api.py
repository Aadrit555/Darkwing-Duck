"""Asynchronous Playwright facade with policy enforcement and response diagnostics."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable
from typing import Any

from ._facade import (
    NAVIGATION_ACTION_METHODS,
    NAVIGATION_DIRECT_METHODS,
    PageState,
    PageStateRegistry,
    call_route_abort,
    is_navigation_request,
    is_wrapped_type,
    raise_for_verdict,
    unwrap_call_args,
)
from .exceptions import DarkwingDuckError, PolicyViolation
from .policy import Policy


def _default_async_manager_factory() -> Any:
    try:
        from playwright.async_api import async_playwright as pw_async_playwright
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise DarkwingDuckError(
            "Playwright is required for darkwing_duck.async_api. "
            "Install it with: pip install 'darkwing-duck[playwright]'"
        ) from exc
    return pw_async_playwright()


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


async def _safe_content_async(owner: Any, state: PageState) -> str | None:
    for target in (owner, state.raw_page):
        if target is None:
            continue
        content_fn = getattr(target, "content", None)
        if callable(content_fn):
            try:
                html = await _maybe_await(content_fn())
            except Exception:
                return None
            return html if isinstance(html, str) else None
    return None


async def _ensure_page_guards_async(state: PageState) -> None:
    raw_page = state.raw_page
    if raw_page is None:
        return

    async with state.get_async_install_lock():
        if state.guards_installed:
            return

        async def handle_route(route: Any) -> None:
            request = getattr(route, "request", None)
            if request is None or not is_navigation_request(request):
                with contextlib.suppress(Exception):
                    await _maybe_await(route.continue_())
                return

            url = str(getattr(request, "url", ""))
            try:
                await asyncio.to_thread(state.policy.before_navigation, url)
            except PolicyViolation as exc:
                state.record_blocked(exc)
                with contextlib.suppress(Exception):
                    await _maybe_await(call_route_abort(route))
                return

            with contextlib.suppress(Exception):
                await _maybe_await(route.continue_())

        def handle_response(response: Any) -> None:
            req = getattr(response, "request", None)
            if req is not None and not is_navigation_request(req):
                return
            state.observe_response(response)

        on_fn = getattr(raw_page, "on", None)
        if callable(on_fn):
            on_fn("response", handle_response)

        route_fn = getattr(raw_page, "route", None)
        if callable(route_fn):
            await _maybe_await(route_fn("**/*", handle_route))

        state.guards_installed = True


def _install_context_guards_async(raw_context: Any, registry: PageStateRegistry) -> None:
    if not registry.mark_context_hooked(raw_context):
        return

    on_fn = getattr(raw_context, "on", None)
    if callable(on_fn):
        def handle_new_page(page: Any) -> None:
            if type(page).__name__ != "Page":
                return
            page_state = registry.get_or_create(page)
            with contextlib.suppress(RuntimeError):
                task = asyncio.get_running_loop().create_task(
                    _ensure_page_guards_async(page_state)
                )
                task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

        on_fn("page", handle_new_page)


def _wrap_async(
    value: Any,
    registry: PageStateRegistry,
    *,
    parent_state: PageState | None = None,
) -> Any:
    if isinstance(value, _AsyncProxy):
        return value
    if isinstance(value, list):
        return [_wrap_async(item, registry, parent_state=parent_state) for item in value]
    if isinstance(value, tuple):
        return tuple(_wrap_async(item, registry, parent_state=parent_state) for item in value)
    if not is_wrapped_type(value):
        return value

    state = registry.resolve_for_object(value, parent_state)
    if type(value).__name__ == "BrowserContext":
        _install_context_guards_async(value, registry)
    return _AsyncProxy(value, registry, page_state=state)


class _AsyncProxy:
    """Transparent proxy forwarding sync attributes and coroutine calls to async Playwright."""

    def __init__(
        self,
        raw: Any,
        registry: PageStateRegistry,
        *,
        page_state: PageState | None = None,
    ) -> None:
        self._raw = raw
        self._registry = registry
        self._page_state = page_state

    def __repr__(self) -> str:
        return f"<DarkwingAsyncProxy wrapping {self._raw!r}>"

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._raw, name)
        if not callable(attr):
            return _wrap_async(attr, self._registry, parent_state=self._page_state)

        state = self._page_state
        if not inspect.iscoroutinefunction(attr):
            def forwarded_sync(*args: Any, **kwargs: Any) -> Any:
                clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
                result = attr(*clean_args, **clean_kwargs)
                return _wrap_async(result, self._registry, parent_state=state)

            return forwarded_sync

        if state is not None and name in NAVIGATION_DIRECT_METHODS:
            return self._wrap_direct_navigation(attr, state)
        if state is not None and name in NAVIGATION_ACTION_METHODS:
            return self._wrap_action_navigation(attr, state)

        async def forwarded_async(*args: Any, **kwargs: Any) -> Any:
            if state is not None:
                await _ensure_page_guards_async(state)
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            result = await attr(*clean_args, **clean_kwargs)
            return _wrap_async(result, self._registry, parent_state=state)

        return forwarded_async

    def _wrap_direct_navigation(
        self, attr: Callable[..., Any], state: PageState
    ) -> Callable[..., Any]:
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            await _ensure_page_guards_async(state)
            state.clear_turn_state()
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            try:
                result = await attr(*clean_args, **clean_kwargs)
            except Exception as exc:
                blocked = state.pop_blocked()
                if blocked is not None:
                    raise blocked from exc
                raise

            blocked = state.pop_blocked()
            if blocked is not None:
                raise blocked

            verdict = state.observe_response(result)
            if verdict is None:
                verdict = state.get_last_verdict()

            url = getattr(result, "url", None) or getattr(self._raw, "url", "")
            status = verdict.status if verdict is not None else None
            if verdict is None or verdict.kind != "challenge":
                html = await _safe_content_async(self._raw, state)
                state.inspect_challenge_markup(html, url=str(url), status=status)

            if verdict is not None:
                raise_for_verdict(verdict)
            return _wrap_async(result, self._registry, parent_state=state)

        return wrapped

    def _wrap_action_navigation(
        self, attr: Callable[..., Any], state: PageState
    ) -> Callable[..., Any]:
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            await _ensure_page_guards_async(state)
            state.clear_turn_state()
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            try:
                result = await attr(*clean_args, **clean_kwargs)
            except Exception as exc:
                blocked = state.pop_blocked()
                if blocked is not None:
                    raise blocked from exc
                raise

            blocked = state.pop_blocked()
            if blocked is not None:
                raise blocked

            verdict = state.get_last_verdict()
            if verdict is not None:
                if verdict.kind != "challenge":
                    owner = state.raw_page or self._raw
                    url = getattr(owner, "url", "")
                    html = await _safe_content_async(owner, state)
                    state.inspect_challenge_markup(html, url=str(url), status=verdict.status)
                raise_for_verdict(verdict)

            return _wrap_async(result, self._registry, parent_state=state)

        return wrapped


class _AsyncManager:
    """Async context manager and awaitable .start() wrapper for Playwright async_playwright."""

    def __init__(
        self,
        policy: Policy,
        *,
        manager_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.policy = policy
        self._registry = PageStateRegistry(policy)
        self._manager = (
            manager_factory() if manager_factory is not None else _default_async_manager_factory()
        )

    async def __aenter__(self) -> _AsyncProxy:
        raw_pw = await self._manager.__aenter__()
        return _wrap_async(raw_pw, self._registry)  # type: ignore[no-any-return]

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return await self._manager.__aexit__(exc_type, exc_val, exc_tb)

    async def start(self) -> _AsyncProxy:
        raw_pw = await self._manager.start()
        return _wrap_async(raw_pw, self._registry)  # type: ignore[no-any-return]

    async def stop(self) -> Any:
        return await self._manager.stop()


def async_playwright(
    policy: Policy | None = None,
    *,
    _manager_factory: Callable[[], Any] | None = None,
) -> _AsyncManager:
    """Return a policy-enforcing asynchronous Playwright context manager."""
    resolved_policy = policy if policy is not None else Policy()
    return _AsyncManager(resolved_policy, manager_factory=_manager_factory)
