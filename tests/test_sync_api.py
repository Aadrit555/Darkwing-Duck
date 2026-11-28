"""Unit tests for the synchronous Playwright facade."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from darkwing_duck.exceptions import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    RateLimited,
    ServerFailure,
)
from darkwing_duck.policy import Policy
from darkwing_duck.sync_api import sync_playwright


class _FakeRequest:
    def __init__(self, url: str, nav: bool = True) -> None:
        self.url = url
        self._nav = nav

    def is_navigation_request(self) -> bool:
        return self._nav


class _FakeRoute:
    def __init__(self, request: _FakeRequest) -> None:
        self.request = request
        self.continued = False
        self.aborted = False
        self.abort_code: str | None = None

    def continue_(self) -> None:
        self.continued = True

    def abort(self, error_code: str = "failed") -> None:
        self.aborted = True
        self.abort_code = error_code


class _FakeResponse:
    def __init__(
        self,
        url: str,
        status: int,
        headers: dict[str, str] | None = None,
        *,
        nav: bool = True,
    ) -> None:
        self.url = url
        self.status = status
        self.headers = headers or {}
        self.request = _FakeRequest(url, nav=nav)


class Locator:
    def __init__(self, page: Page, selector: str) -> None:
        self.page = page
        self._selector = selector

    def click(self) -> None:
        self.page.goto("https://example.com/clicked")


class Page:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router
        self._route_handler: Callable[[Any], None] | None = None
        self._response_listeners: list[Callable[[Any], None]] = []
        self.url = "about:blank"
        self._html = ""
        self.paused = False

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        if event == "response":
            self._response_listeners.append(handler)

    def route(self, pattern: str, handler: Callable[[Any], None]) -> None:
        assert pattern == "**/*"
        self._route_handler = handler

    def goto(self, url: str) -> _FakeResponse:
        # Simulate non-navigation subresource first (must pass through without policy block)
        if self._route_handler is not None:
            sub_route = _FakeRoute(_FakeRequest("https://cdn.other.com/app.js", nav=False))
            self._route_handler(sub_route)
            assert sub_route.continued

            nav_route = _FakeRoute(_FakeRequest(url, nav=True))
            self._route_handler(nav_route)
            if nav_route.aborted:
                assert nav_route.abort_code == "aborted"
                raise RuntimeError("Page.goto: net::ERR_ABORTED")
            assert nav_route.continued

        status, headers, html = self._router(url)
        self.url = url
        self._html = html
        resp = _FakeResponse(url, status, headers, nav=True)
        for listener in self._response_listeners:
            listener(resp)
        return resp

    def content(self) -> str:
        return self._html

    def title(self) -> str:
        return f"Title:{self.url}"

    def pause(self) -> None:
        self.paused = True

    def locator(self, selector: str) -> Locator:
        return Locator(self, selector)

    def get_by_role(self, role: str, *, name: str = "") -> Locator:
        return Locator(self, f"{role}:{name}")


class BrowserContext:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router
        self.pages: list[Page] = []
        self._page_listeners: list[Callable[[Page], None]] = []

    def on(self, event: str, handler: Callable[[Page], None]) -> None:
        if event == "page":
            self._page_listeners.append(handler)

    def new_page(self) -> Page:
        p = Page(self._router)
        self.pages.append(p)
        return p

    def emit_popup(self) -> Page:
        p = Page(self._router)
        self.pages.append(p)
        for listener in self._page_listeners:
            listener(p)
        return p


class Browser:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router
        self.closed = False

    def new_page(self) -> Page:
        return Page(self._router)

    def new_context(self) -> BrowserContext:
        return BrowserContext(self._router)

    def close(self) -> None:
        self.closed = True


class BrowserType:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router

    def launch(self, **kwargs: Any) -> Browser:
        return Browser(self._router)


class Playwright:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self.chromium = BrowserType(router)
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _FakeSyncManager:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self.pw = Playwright(router)

    def __enter__(self) -> Playwright:
        return self.pw

    def __exit__(self, *args: object) -> None:
        self.pw.stop()

    def start(self) -> Playwright:
        return self.pw

    def stop(self) -> None:
        self.pw.stop()


def test_sync_navigation_allows_and_deduplicates_response_audit() -> None:
    def router(url: str) -> tuple[int, dict[str, str], str]:
        return 200, {}, "<html><body>Hello</body></html>"

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    with sync_playwright(policy=policy, _manager_factory=lambda: _FakeSyncManager(router)) as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        resp = page.goto("https://example.com/start?secret=123")
        assert resp.status == 200
        assert page.title() == "Title:https://example.com/start?secret=123"
        browser.close()

    summary = policy.audit.summary()
    assert summary["events_by_type"] == {
        "navigation_allowed": 1,
        "navigation_response": 1,
    }
    assert summary["verdicts"] == {"allowed": 1, "ok": 1}


def test_sync_blocks_disallowed_host_without_leaking_to_other_pages() -> None:
    def router(url: str) -> tuple[int, dict[str, str], str]:
        return 200, {}, "<html>OK</html>"

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    with sync_playwright(policy=policy, _manager_factory=lambda: _FakeSyncManager(router)) as p:
        browser = p.chromium.launch()
        page_bad = browser.new_page()
        page_ok = browser.new_page()

        with pytest.raises(HostNotAllowed):
            page_bad.goto("https://blocked.org/path")

        # page_ok must succeed cleanly and not inherit page_bad's blocked error
        resp = page_ok.goto("https://example.com/safe")
        assert resp.status == 200


def test_sync_response_verdicts_and_markup_challenge_detection() -> None:
    routes: dict[str, tuple[int, dict[str, str], str]] = {
        "https://example.com/cf-header": (403, {"CF-Mitigated": "challenge"}, "<html></html>"),
        "https://example.com/cf-body": (
            403,
            {},
            "<html><div class='cf-chl-widget'></div></html>",
        ),
        "https://example.com/429": (429, {"Retry-After": "12"}, "Too many"),
        "https://example.com/401": (401, {}, "Unauthorized"),
        "https://example.com/503": (503, {}, "Unavailable"),
        "https://example.com/clicked": (429, {"Retry-After": "5"}, "Slow down"),
    }

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    mgr = sync_playwright(
        policy=policy,
        _manager_factory=lambda: _FakeSyncManager(routes.__getitem__),
    )
    p = mgr.start()
    try:
        browser = p.chromium.launch()
        page = browser.new_page()

        with pytest.raises(ChallengeEncountered):
            page.goto("https://example.com/cf-header")

        with pytest.raises(ChallengeEncountered) as body_exc:
            page.goto("https://example.com/cf-body")
        assert body_exc.value.marker == "cf-chl-"

        with pytest.raises(RateLimited) as rate_exc:
            page.goto("https://example.com/429")
        assert rate_exc.value.retry_after == 12.0

        with pytest.raises(AccessDenied) as denied_exc:
            page.goto("https://example.com/401")
        assert denied_exc.value.status == 401

        with pytest.raises(ServerFailure) as server_exc:
            page.goto("https://example.com/503")
        assert server_exc.value.status == 503

        # Action-triggered navigation propagates verdict as typed exception
        with pytest.raises(RateLimited) as click_rate:
            page.get_by_role("link", name="More").click()
        assert click_rate.value.retry_after == 5.0
    finally:
        p.stop()


def test_sync_context_popup_page_gets_policy_guards() -> None:
    def router(url: str) -> tuple[int, dict[str, str], str]:
        return 200, {}, "<html>Popup</html>"

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    with sync_playwright(policy=policy, _manager_factory=lambda: _FakeSyncManager(router)) as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        raw_popup = ctx._raw.emit_popup()
        assert raw_popup._route_handler is not None
        # Also verify accessing context.pages wraps and enforces
        wrapped_popup = ctx.pages[0]
        with pytest.raises(HostNotAllowed):
            wrapped_popup.goto("https://evil.example.net/")
