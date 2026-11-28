"""Unit tests for the asynchronous Playwright facade."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from darkwing_duck.async_api import async_playwright
from darkwing_duck.exceptions import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    RateLimited,
    ServerFailure,
)
from darkwing_duck.policy import Policy


class _FakeAsyncRequest:
    def __init__(self, url: str, nav: bool = True) -> None:
        self.url = url
        self._nav = nav

    def is_navigation_request(self) -> bool:
        return self._nav


class _FakeAsyncRoute:
    def __init__(self, request: _FakeAsyncRequest) -> None:
        self.request = request
        self.continued = False
        self.aborted = False
        self.abort_code: str | None = None

    async def continue_(self) -> None:
        self.continued = True

    async def abort(self, error_code: str = "failed") -> None:
        self.aborted = True
        self.abort_code = error_code


class _FakeAsyncResponse:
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
        self.request = _FakeAsyncRequest(url, nav=nav)


class Locator:
    def __init__(self, page: Page, selector: str) -> None:
        self.page = page
        self._selector = selector

    async def click(self) -> None:
        await self.page.goto("https://example.com/clicked")


class Page:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router
        self._route_handler: Callable[[Any], Awaitable[None]] | None = None
        self.route_install_count = 0
        self._response_listeners: list[Callable[[Any], None]] = []
        self.url = "about:blank"
        self._html = ""

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        if event == "response":
            self._response_listeners.append(handler)

    async def route(self, pattern: str, handler: Callable[[Any], Awaitable[None]]) -> None:
        assert pattern == "**/*"
        await asyncio.sleep(0.01)
        self.route_install_count += 1
        self._route_handler = handler

    async def goto(self, url: str) -> _FakeAsyncResponse:
        if self._route_handler is not None:
            nav_route = _FakeAsyncRoute(_FakeAsyncRequest(url, nav=True))
            await self._route_handler(nav_route)
            if nav_route.aborted:
                assert nav_route.abort_code == "aborted"
                raise RuntimeError("Page.goto: net::ERR_ABORTED")
            assert nav_route.continued

        status, headers, html = self._router(url)
        self.url = url
        self._html = html
        resp = _FakeAsyncResponse(url, status, headers, nav=True)
        for listener in self._response_listeners:
            listener(resp)
        return resp

    async def content(self) -> str:
        return self._html

    async def title(self) -> str:
        return f"AsyncTitle:{self.url}"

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

    async def new_page(self) -> Page:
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

    async def new_page(self) -> Page:
        return Page(self._router)

    async def new_context(self) -> BrowserContext:
        return BrowserContext(self._router)

    async def close(self) -> None:
        self.closed = True


class BrowserType:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self._router = router

    async def launch(self, **kwargs: Any) -> Browser:
        return Browser(self._router)


class Playwright:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self.chromium = BrowserType(router)
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeAsyncManager:
    def __init__(self, router: Callable[[str], tuple[int, dict[str, str], str]]) -> None:
        self.pw = Playwright(router)

    async def __aenter__(self) -> Playwright:
        return self.pw

    async def __aexit__(self, *args: object) -> None:
        await self.pw.stop()

    async def start(self) -> Playwright:
        return self.pw

    async def stop(self) -> None:
        await self.pw.stop()


async def test_async_navigation_allows_and_installs_guard_once_under_concurrency() -> None:
    def router(url: str) -> tuple[int, dict[str, str], str]:
        return 200, {}, "<html><body>Async OK</body></html>"

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    async with async_playwright(
        policy=policy,
        _manager_factory=lambda: _FakeAsyncManager(router),
    ) as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        # Concurrent calls on a fresh page must install route guards exactly once
        res1, res2 = await asyncio.gather(
            page.goto("https://example.com/a?secret=1"),
            page.title(),
        )
        assert res1.status == 200
        assert res2.startswith("AsyncTitle:")
        assert page._raw.route_install_count == 1
        await browser.close()

    summary = policy.audit.summary()
    assert summary["events_by_type"] == {
        "navigation_allowed": 1,
        "navigation_response": 1,
    }


async def test_async_blocks_and_isolates_pages_and_response_verdicts() -> None:
    routes: dict[str, tuple[int, dict[str, str], str]] = {
        "https://example.com/ok": (200, {}, "<html>OK</html>"),
        "https://example.com/cf": (403, {"CF-Mitigated": "challenge"}, "<html></html>"),
        "https://example.com/markup": (200, {}, "<div>Verify you are human</div>"),
        "https://example.com/429": (429, {"Retry-After": "9"}, "Rate limited"),
        "https://example.com/403": (403, {}, "Forbidden"),
        "https://example.com/500": (500, {}, "Server error"),
        "https://example.com/clicked": (502, {}, "Bad gateway"),
    }

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    mgr = async_playwright(
        policy=policy,
        _manager_factory=lambda: _FakeAsyncManager(routes.__getitem__),
    )
    p = await mgr.start()
    try:
        browser = await p.chromium.launch()
        page_bad = await browser.new_page()
        page_ok = await browser.new_page()

        with pytest.raises(HostNotAllowed):
            await page_bad.goto("https://blocked.example.net/")

        resp = await page_ok.goto("https://example.com/ok")
        assert resp.status == 200

        with pytest.raises(ChallengeEncountered):
            await page_ok.goto("https://example.com/cf")

        with pytest.raises(ChallengeEncountered) as markup_exc:
            await page_ok.goto("https://example.com/markup")
        assert markup_exc.value.marker == "verify you are human"

        with pytest.raises(RateLimited) as rate_exc:
            await page_ok.goto("https://example.com/429")
        assert rate_exc.value.retry_after == 9.0

        with pytest.raises(AccessDenied) as denied_exc:
            await page_ok.goto("https://example.com/403")
        assert denied_exc.value.status == 403

        with pytest.raises(ServerFailure) as server_exc:
            await page_ok.goto("https://example.com/500")
        assert server_exc.value.status == 500

        # Synchronous .get_by_role() returns wrapped Locator; await .click() enforces verdict
        with pytest.raises(ServerFailure) as click_exc:
            await page_ok.get_by_role("button", name="Submit").click()
        assert click_exc.value.status == 502
    finally:
        await p.stop()


async def test_async_popup_page_gets_guards() -> None:
    def router(url: str) -> tuple[int, dict[str, str], str]:
        return 200, {}, "<html>Popup</html>"

    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    async with async_playwright(
        policy=policy,
        _manager_factory=lambda: _FakeAsyncManager(router),
    ) as p:
        browser = await p.chromium.launch()
        ctx = await browser.new_context()
        raw_popup = ctx._raw.emit_popup()
        await asyncio.sleep(0.03)
        assert raw_popup.route_install_count == 1
        with pytest.raises(HostNotAllowed):
            await ctx.pages[0].goto("https://disallowed.org/")
