"""Synchronous Playwright facade with policy enforcement and response diagnostics."""

from __future__ import annotations

import contextlib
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


def _default_sync_manager_factory() -> Any:
    try:
        from playwright.sync_api import sync_playwright as pw_sync_playwright
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise DarkwingDuckError(
            "Playwright is required for darkwing_duck.sync_api. "
            "Install it with: pip install 'darkwing-duck[playwright]'"
        ) from exc
    return pw_sync_playwright()


def _safe_content_sync(owner: Any, state: PageState) -> str | None:
    for target in (owner, state.raw_page):
        if target is None:
            continue
        content_fn = getattr(target, "content", None)
        if callable(content_fn):
            try:
                html = content_fn()
            except Exception:
                return None
            return html if isinstance(html, str) else None
    return None


def _install_page_guards(raw_page: Any, state: PageState) -> None:
    if state.guards_installed:
        return
    state.guards_installed = True

    def handle_route(route: Any) -> None:
        request = getattr(route, "request", None)
        if request is None or not is_navigation_request(request):
            with contextlib.suppress(Exception):
                route.continue_()
            return

        url = str(getattr(request, "url", ""))
        try:
            state.policy.before_navigation(url)
        except PolicyViolation as exc:
            state.record_blocked(exc)
            with contextlib.suppress(Exception):
                call_route_abort(route)
            return

        with contextlib.suppress(Exception):
            route.continue_()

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
        route_fn("**/*", handle_route)


def _install_context_guards(raw_context: Any, registry: PageStateRegistry) -> None:
    if not registry.mark_context_hooked(raw_context):
        return

    pages = getattr(raw_context, "pages", None)
    if isinstance(pages, (list, tuple)):
        for page in pages:
            if type(page).__name__ == "Page":
                _install_page_guards(page, registry.get_or_create(page))

    on_fn = getattr(raw_context, "on", None)
    if callable(on_fn):
        def handle_new_page(page: Any) -> None:
            if type(page).__name__ == "Page":
                _install_page_guards(page, registry.get_or_create(page))

        on_fn("page", handle_new_page)


def _wrap_sync(
    value: Any,
    registry: PageStateRegistry,
    *,
    parent_state: PageState | None = None,
) -> Any:
    if isinstance(value, _SyncProxy):
        return value
    if isinstance(value, list):
        return [_wrap_sync(item, registry, parent_state=parent_state) for item in value]
    if isinstance(value, tuple):
        return tuple(_wrap_sync(item, registry, parent_state=parent_state) for item in value)
    if not is_wrapped_type(value):
        return value

    state = registry.resolve_for_object(value, parent_state)
    type_name = type(value).__name__
    if type_name == "Page" and state is not None:
        _install_page_guards(value, state)
    elif type_name == "BrowserContext":
        _install_context_guards(value, registry)
    return _SyncProxy(value, registry, page_state=state)


class _SyncProxy:
    """Transparent proxy forwarding calls to synchronous Playwright objects."""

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
        return f"<DarkwingSyncProxy wrapping {self._raw!r}>"

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._raw, name)
        if not callable(attr):
            return _wrap_sync(attr, self._registry, parent_state=self._page_state)

        state = self._page_state
        if state is not None and name in NAVIGATION_DIRECT_METHODS:
            return self._wrap_direct_navigation(attr, state)
        if state is not None and name in NAVIGATION_ACTION_METHODS:
            return self._wrap_action_navigation(attr, state)

        def forwarded(*args: Any, **kwargs: Any) -> Any:
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            result = attr(*clean_args, **clean_kwargs)
            return _wrap_sync(result, self._registry, parent_state=self._page_state)

        return forwarded

    def _wrap_direct_navigation(
        self, attr: Callable[..., Any], state: PageState
    ) -> Callable[..., Any]:
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            state.clear_turn_state()
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            try:
                result = attr(*clean_args, **clean_kwargs)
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
                html = _safe_content_sync(self._raw, state)
                state.inspect_challenge_markup(html, url=str(url), status=status)

            if verdict is not None:
                raise_for_verdict(verdict)
            return _wrap_sync(result, self._registry, parent_state=state)

        return wrapped

    def _wrap_action_navigation(
        self, attr: Callable[..., Any], state: PageState
    ) -> Callable[..., Any]:
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            state.clear_turn_state()
            clean_args, clean_kwargs = unwrap_call_args(args, kwargs)
            try:
                result = attr(*clean_args, **clean_kwargs)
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
                    html = _safe_content_sync(owner, state)
                    state.inspect_challenge_markup(html, url=str(url), status=verdict.status)
                raise_for_verdict(verdict)

            return _wrap_sync(result, self._registry, parent_state=state)

        return wrapped


class _SyncManager:
    """Context manager and .start() entry point wrapping Playwright sync_playwright."""

    def __init__(
        self,
        policy: Policy,
        *,
        manager_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.policy = policy
        self._registry = PageStateRegistry(policy)
        self._manager = (
            manager_factory() if manager_factory is not None else _default_sync_manager_factory()
        )

    def __enter__(self) -> _SyncProxy:
        raw_pw = self._manager.__enter__()
        return _wrap_sync(raw_pw, self._registry)  # type: ignore[no-any-return]

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return self._manager.__exit__(exc_type, exc_val, exc_tb)

    def start(self) -> _SyncProxy:
        raw_pw = self._manager.start()
        return _wrap_sync(raw_pw, self._registry)  # type: ignore[no-any-return]

    def stop(self) -> Any:
        return self._manager.stop()


def sync_playwright(
    policy: Policy | None = None,
    *,
    _manager_factory: Callable[[], Any] | None = None,
) -> _SyncManager:
    """Return a policy-enforcing synchronous Playwright context manager."""
    resolved_policy = policy if policy is not None else Policy()
    return _SyncManager(resolved_policy, manager_factory=_manager_factory)
