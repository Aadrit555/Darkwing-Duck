"""Shared per-page state, response observation, and proxy helpers for sync/async facades."""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections import deque
from collections.abc import Mapping
from typing import Any

from .audit import origin_from_url
from .classify import Verdict, classify_response, detect_challenge_markup
from .exceptions import (
    AccessDenied,
    ChallengeEncountered,
    PolicyViolation,
    RateLimited,
    ServerFailure,
)
from .policy import Policy

WRAPPED_TYPES: frozenset[str] = frozenset(
    {
        "Playwright",
        "BrowserType",
        "Browser",
        "BrowserContext",
        "Page",
        "Frame",
        "Locator",
        "FrameLocator",
    }
)

NAVIGATION_DIRECT_METHODS: frozenset[str] = frozenset(
    {"goto", "reload", "go_back", "go_forward"}
)

NAVIGATION_ACTION_METHODS: frozenset[str] = frozenset(
    {"click", "dblclick", "press", "check", "uncheck", "select_option", "tap"}
)

_MAX_AUDITED_RESPONSES = 64


def is_wrapped_type(obj: Any) -> bool:
    """Return True if obj's class name is one of the wrapped Playwright types."""
    return type(obj).__name__ in WRAPPED_TYPES


def call_route_abort(route: Any) -> Any:
    """Abort a Playwright route with 'aborted' error code, falling back for zero-arg mocks."""
    try:
        return route.abort("aborted")
    except TypeError:
        return route.abort()


def is_navigation_request(request: Any) -> bool:
    """Safely check whether a Playwright Request is a navigation request."""
    checker = getattr(request, "is_navigation_request", None)
    if callable(checker):
        return bool(checker())
    if isinstance(checker, bool):
        return checker
    return False


def extract_response_info(response: Any) -> tuple[str, int | None, Mapping[str, str]]:
    """Extract (url, status, headers) from a Playwright Response or compatible test double."""
    raw_url = getattr(response, "url", "")
    url = raw_url() if callable(raw_url) else raw_url
    url_str = str(url) if url is not None else ""

    raw_status = getattr(response, "status", None)
    status_val = raw_status() if callable(raw_status) else raw_status
    status = (
        int(status_val)
        if isinstance(status_val, int) and not isinstance(status_val, bool)
        else None
    )

    raw_headers = getattr(response, "headers", None)
    headers_val = raw_headers() if callable(raw_headers) else raw_headers
    headers: Mapping[str, str] = headers_val if isinstance(headers_val, Mapping) else {}
    return url_str, status, headers


def raise_for_verdict(verdict: Verdict) -> None:
    """Translate a non-ok Verdict into the corresponding typed Darkwing-Duck exception."""
    if verdict.kind == "challenge":
        raise ChallengeEncountered(
            verdict.detail or "Challenge encountered",
            status=verdict.status,
        )
    if verdict.kind == "rate_limited":
        raise RateLimited(
            verdict.detail or "Rate limited",
            retry_after=verdict.retry_after,
            status=verdict.status,
        )
    if verdict.kind == "access_denied":
        raise AccessDenied(
            verdict.detail or "Access denied",
            status=verdict.status,
        )
    if verdict.kind == "server_error":
        raise ServerFailure(
            verdict.detail or "Server failure",
            status=verdict.status,
        )


def unwrap_value(value: Any) -> Any:
    """Return the underlying raw Playwright object if value is a facade proxy."""
    return getattr(value, "_raw", value)


def unwrap_call_args(
    args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """Unwrap any facade proxies passed as positional or keyword arguments."""
    clean_args = tuple(unwrap_value(a) for a in args)
    clean_kwargs = {k: unwrap_value(v) for k, v in kwargs.items()}
    return clean_args, clean_kwargs


class PageState:
    """Isolated per-page policy, route-guard, and response-verdict state."""

    def __init__(self, policy: Policy, raw_page: Any = None) -> None:
        self.policy = policy
        self._page_ref: weakref.ref[Any] | None
        try:
            self._page_ref = weakref.ref(raw_page) if raw_page is not None else None
        except TypeError:
            self._page_ref = None
        self._page_strong = raw_page if self._page_ref is None and raw_page is not None else None
        self._lock = threading.Lock()
        self.blocked_errors: deque[PolicyViolation] = deque()
        self.last_verdict: Verdict | None = None
        self._audited_entries: deque[tuple[int, Any, Verdict]] = deque()
        self._audited_by_id: dict[int, Verdict] = {}
        self.guards_installed = False
        self._async_install_lock: asyncio.Lock | None = None

    @property
    def raw_page(self) -> Any:
        if self._page_ref is not None:
            return self._page_ref()
        return self._page_strong

    def get_async_install_lock(self) -> asyncio.Lock:
        """Return an asyncio.Lock bound to the current running event loop."""
        if self._async_install_lock is None:
            self._async_install_lock = asyncio.Lock()
        return self._async_install_lock

    def clear_turn_state(self) -> None:
        """Reset per-operation blocked-error queue and verdict before a new action."""
        with self._lock:
            self.blocked_errors.clear()
            self.last_verdict = None

    def record_blocked(self, exc: PolicyViolation) -> None:
        """Enqueue a policy block raised in this page's route handler."""
        with self._lock:
            self.blocked_errors.append(exc)

    def pop_blocked(self) -> PolicyViolation | None:
        """Pop the earliest queued PolicyViolation for this page, if any."""
        with self._lock:
            if self.blocked_errors:
                return self.blocked_errors.popleft()
            return None

    def get_last_verdict(self) -> Verdict | None:
        """Return the latest navigation verdict recorded for this page."""
        with self._lock:
            return self.last_verdict

    def observe_response(self, response: Any) -> Verdict | None:
        """Classify and audit a navigation response at most once per Response instance."""
        if response is None:
            return None

        resp_id = id(response)
        with self._lock:
            cached = self._audited_by_id.get(resp_id)
            if cached is not None:
                self.last_verdict = cached
                return cached

        url, status, headers = extract_response_info(response)
        verdict = classify_response(status, headers)
        origin = origin_from_url(url)

        self.policy.audit.record(
            "navigation_response",
            origin=origin,
            verdict=verdict.kind,
            status=verdict.status,
            detail=verdict.detail,
            retry_after_seconds=verdict.retry_after,
        )

        with self._lock:
            existing = self._audited_by_id.get(resp_id)
            if existing is not None:
                self.last_verdict = existing
                return existing
            if len(self._audited_entries) >= _MAX_AUDITED_RESPONSES:
                old_id, _, _ = self._audited_entries.popleft()
                self._audited_by_id.pop(old_id, None)
            self._audited_entries.append((resp_id, response, verdict))
            self._audited_by_id[resp_id] = verdict
            self.last_verdict = verdict
        return verdict

    def inspect_challenge_markup(
        self,
        html: str | None,
        *,
        url: str = "",
        status: int | None = None,
    ) -> None:
        """Scan page HTML for challenge markers and raise ChallengeEncountered if matched."""
        marker = detect_challenge_markup(html)
        if marker is None:
            return
        origin = origin_from_url(url)
        detail = f"markup:{marker}"
        self.policy.audit.record(
            "challenge_detected",
            origin=origin,
            verdict="challenge",
            status=status,
            detail=detail,
        )
        verdict = Verdict(kind="challenge", status=status, detail=detail)
        with self._lock:
            self.last_verdict = verdict
        raise ChallengeEncountered(
            f"Challenge markup detected ({marker})",
            status=status,
            marker=marker,
        )


class PageStateRegistry:
    """Maintains an isolated PageState instance per wrapped Playwright Page."""

    def __init__(self, policy: Policy) -> None:
        self.policy = policy
        self._lock = threading.Lock()
        self._weak_states: weakref.WeakKeyDictionary[Any, PageState] = (
            weakref.WeakKeyDictionary()
        )
        self._fallback_states: dict[int, tuple[Any, PageState]] = {}
        self._hooked_contexts_weak: weakref.WeakSet[Any] = weakref.WeakSet()
        self._hooked_contexts_fallback: dict[int, Any] = {}

    def mark_context_hooked(self, raw_context: Any) -> bool:
        """Mark raw_context as hooked; return True if this is the first call for it."""
        with self._lock:
            try:
                if raw_context in self._hooked_contexts_weak:
                    return False
                self._hooked_contexts_weak.add(raw_context)
                return True
            except TypeError:
                ctx_id = id(raw_context)
                if ctx_id in self._hooked_contexts_fallback:
                    return False
                self._hooked_contexts_fallback[ctx_id] = raw_context
                return True

    def get_or_create(self, raw_page: Any) -> PageState:
        """Return the PageState associated with raw_page, creating one if needed."""
        with self._lock:
            try:
                state = self._weak_states.get(raw_page)
                if state is None:
                    state = PageState(self.policy, raw_page=raw_page)
                    self._weak_states[raw_page] = state
                return state
            except TypeError:
                page_id = id(raw_page)
                existing = self._fallback_states.get(page_id)
                if existing is not None:
                    return existing[1]
                state = PageState(self.policy, raw_page=raw_page)
                self._fallback_states[page_id] = (raw_page, state)
                return state

    def resolve_for_object(
        self, raw_obj: Any, parent_state: PageState | None
    ) -> PageState | None:
        """Resolve the PageState owning raw_obj, preferring explicit Page identity."""
        type_name = type(raw_obj).__name__
        if type_name == "Page":
            return self.get_or_create(raw_obj)
        if parent_state is not None:
            return parent_state
        owner_page = getattr(raw_obj, "page", None)
        if owner_page is not None and type(owner_page).__name__ == "Page":
            return self.get_or_create(owner_page)
        return None
