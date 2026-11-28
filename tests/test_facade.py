"""Unit tests for shared facade page-state isolation, response deduplication, and helpers."""

from __future__ import annotations

import pytest

from darkwing_duck._facade import (
    PageState,
    PageStateRegistry,
    call_route_abort,
    extract_response_info,
    is_navigation_request,
    is_wrapped_type,
    raise_for_verdict,
    unwrap_call_args,
)
from darkwing_duck.classify import Verdict
from darkwing_duck.exceptions import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    RateLimited,
    RobotsDenied,
    ServerFailure,
)
from darkwing_duck.policy import Policy


class Page:
    pass


class Frame:
    def __init__(self, page: Page) -> None:
        self.page = page


class _FakeResponse:
    def __init__(self, url: str, status: int, headers: dict[str, str]) -> None:
        self.url = url
        self.status = status
        self.headers = headers


class _FakeProxy:
    def __init__(self, raw: object) -> None:
        self._raw = raw


def test_wrapped_type_and_request_helpers() -> None:
    assert is_wrapped_type(Page())
    assert not is_wrapped_type(_FakeResponse("https://example.com", 200, {}))

    class _CallableNavReq:
        def is_navigation_request(self) -> bool:
            return True

    class _BoolNavReq:
        is_navigation_request = False

    assert is_navigation_request(_CallableNavReq()) is True
    assert is_navigation_request(_BoolNavReq()) is False
    assert is_navigation_request(object()) is False


def test_extract_response_info_and_unwrap_args() -> None:
    resp = _FakeResponse("https://example.com/path?a=1", 429, {"Retry-After": "10"})
    url, status, headers = extract_response_info(resp)
    assert url == "https://example.com/path?a=1"
    assert status == 429
    assert headers == {"Retry-After": "10"}

    raw_obj = object()
    args, kwargs = unwrap_call_args((_FakeProxy(raw_obj), "x"), {"target": _FakeProxy(raw_obj)})
    assert args == (raw_obj, "x")
    assert kwargs == {"target": raw_obj}


def test_page_state_registry_isolates_pages_and_binds_frames() -> None:
    policy = Policy(respect_robots=False)
    registry = PageStateRegistry(policy)
    page_a = Page()
    page_b = Page()
    frame_a = Frame(page_a)

    state_a = registry.resolve_for_object(page_a, None)
    state_b = registry.resolve_for_object(page_b, None)
    state_frame_a = registry.resolve_for_object(frame_a, None)

    assert isinstance(state_a, PageState)
    assert isinstance(state_b, PageState)
    assert state_a is not state_b
    assert state_frame_a is state_a

    state_a.record_blocked(HostNotAllowed("blocked A"))
    state_b.record_blocked(RobotsDenied("blocked B"))
    assert isinstance(state_a.pop_blocked(), HostNotAllowed)
    assert state_a.pop_blocked() is None
    assert isinstance(state_b.pop_blocked(), RobotsDenied)

    class BrowserContext:
        pass

    ctx = BrowserContext()
    assert registry.mark_context_hooked(ctx) is True
    assert registry.mark_context_hooked(ctx) is False


def test_page_state_deduplicates_identical_response_objects() -> None:
    policy = Policy(respect_robots=False)
    state = PageState(policy)
    resp = _FakeResponse("https://example.com/page?secret=1", 200, {})

    v1 = state.observe_response(resp)
    v2 = state.observe_response(resp)
    assert v1 == Verdict(kind="ok", status=200)
    assert v2 == v1
    # Only a single audit entry is written when the listener and goto both observe resp
    assert policy.audit.summary()["total_events"] == 1
    assert policy.audit.events()[0]["origin"] == "https://example.com"


def test_inspect_challenge_markup_and_raise_for_verdict() -> None:
    policy = Policy(respect_robots=False)
    state = PageState(policy)

    with pytest.raises(ChallengeEncountered) as exc_info:
        state.inspect_challenge_markup(
            "<html>Checking your browser</html>",
            url="https://example.com/login?token=abc",
            status=403,
        )
    assert exc_info.value.status == 403
    assert exc_info.value.marker == "checking your browser"
    assert policy.audit.events()[0]["event"] == "challenge_detected"

    with pytest.raises(RateLimited) as rate_exc:
        raise_for_verdict(Verdict(kind="rate_limited", status=429, retry_after=15.0))
    assert rate_exc.value.retry_after == 15.0

    with pytest.raises(AccessDenied):
        raise_for_verdict(Verdict(kind="access_denied", status=403))

    with pytest.raises(ServerFailure):
        raise_for_verdict(Verdict(kind="server_error", status=502))

    raise_for_verdict(Verdict(kind="ok", status=200))


def test_call_route_abort_prefers_aborted_code_with_zero_arg_fallback() -> None:
    class _CodeRoute:
        def __init__(self) -> None:
            self.code: str | None = None

        def abort(self, error_code: str = "failed") -> str:
            self.code = error_code
            return error_code

    class _ZeroArgRoute:
        def __init__(self) -> None:
            self.called = False

        def abort(self) -> str:
            self.called = True
            return "ok"

    r1 = _CodeRoute()
    assert call_route_abort(r1) == "aborted"
    assert r1.code == "aborted"

    r2 = _ZeroArgRoute()
    assert call_route_abort(r2) == "ok"
    assert r2.called is True
