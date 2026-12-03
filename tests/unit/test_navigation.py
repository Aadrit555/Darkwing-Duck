"""Unit tests for PageLifecycle, NavigationController, AsyncFrame, and AsyncPage."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import (
    AccessDenied,
    ChallengeEncountered,
    DarkwingTimeoutError,
    HostNotAllowed,
    NavigationError,
    RateLimited,
    ServerFailure,
    UnsupportedScheme,
)
from darkwing_duck.page import AsyncPage
from darkwing_duck.policy import Policy


class _FakePageTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self.routes: dict[str, tuple[int, dict[str, str], str, str]] = {
            "https://example.com/ok": (200, {}, "OK Title", "<html><body>OK</body></html>"),
            "https://example.com/429": (
                429,
                {"Retry-After": "6"},
                "Slow",
                "<html><body>429</body></html>",
            ),
            "https://example.com/403": (403, {}, "Denied", "<html><body>403</body></html>"),
            "https://example.com/502": (502, {}, "Bad", "<html><body>502</body></html>"),
            "https://example.com/cf": (
                403,
                {"CF-Mitigated": "challenge"},
                "CF",
                "<html></html>",
            ),
            "https://example.com/markup": (
                200,
                {},
                "Human",
                "<html><div class='cf-chl-widget'></div></html>",
            ),
        }
        self._current_url = "about:blank"
        self._current_title = ""
        self._current_html = ""
        self._pending_fetch: dict[str, dict[str, Any]] = {}
        self._loader_seq = 0
        self.hang_navigation = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _push(self, msg: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(msg))

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        cmd_id = req["id"]
        sid = req.get("sessionId")
        method = req["method"]
        params = req.get("params", {})

        if method == "Page.getFrameTree":
            self._push(
                {
                    "id": cmd_id,
                    "sessionId": sid,
                    "result": {"frameTree": {"frame": {"id": "F-MAIN", "url": "about:blank"}}},
                }
            )
            return

        if method == "Page.navigate":
            url = params["url"]
            if url == "https://example.com/net-err":
                self._push(
                    {
                        "id": cmd_id,
                        "sessionId": sid,
                        "result": {"frameId": "F-MAIN", "errorText": "net::ERR_NAME_NOT_RESOLVED"},
                    }
                )
                return
            self._loader_seq += 1
            lid = f"L-{self._loader_seq}"
            fid = f"fetch-{self._loader_seq}"
            self._pending_fetch[fid] = {"url": url, "loaderId": lid, "cmd_id": cmd_id, "sid": sid}
            self._push(
                {
                    "method": "Fetch.requestPaused",
                    "sessionId": sid,
                    "params": {
                        "requestId": fid,
                        "request": {"url": url},
                        "resourceType": "Document",
                    },
                }
            )
            return

        if method == "Fetch.failRequest":
            self._push({"id": cmd_id, "sessionId": sid, "result": {}})
            info = self._pending_fetch.pop(params["requestId"])
            self._push(
                {
                    "id": info["cmd_id"],
                    "sessionId": info["sid"],
                    "result": {"frameId": "F-MAIN", "errorText": "net::ERR_ABORTED"},
                }
            )
            return

        if method == "Fetch.continueRequest":
            self._push({"id": cmd_id, "sessionId": sid, "result": {}})
            info = self._pending_fetch.pop(params["requestId"])
            url = info["url"]
            lid = info["loaderId"]
            self._push(
                {
                    "id": info["cmd_id"],
                    "sessionId": info["sid"],
                    "result": {"frameId": "F-MAIN", "loaderId": lid},
                }
            )
            if self.hang_navigation:
                return
            status, headers, title, html = self.routes[url]
            self._current_url = url
            self._current_title = title
            self._current_html = html
            self._push(
                {
                    "method": "Network.responseReceived",
                    "sessionId": sid,
                    "params": {
                        "requestId": f"req-{lid}",
                        "loaderId": lid,
                        "frameId": "F-MAIN",
                        "type": "Document",
                        "response": {"url": url, "status": status, "headers": headers},
                    },
                }
            )
            self._push(
                {
                    "method": "Page.frameNavigated",
                    "sessionId": sid,
                    "params": {"frame": {"id": "F-MAIN", "url": url}},
                }
            )
            self._push(
                {"method": "Page.domContentEventFired", "sessionId": sid, "params": {}}
            )
            self._push({"method": "Page.loadEventFired", "sessionId": sid, "params": {}})
            return

        if method == "Runtime.evaluate":
            expr = params["expression"]
            if expr == "document.title":
                val: Any = self._current_title
            elif "outerHTML" in expr:
                val = self._current_html
            else:
                val = 42
            self._push(
                {"id": cmd_id, "sessionId": sid, "result": {"result": {"value": val}}}
            )
            return

        self._push({"id": cmd_id, "sessionId": sid, "result": {}})

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise RuntimeError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


async def _make_page(policy: Policy) -> tuple[CDPConnection, _FakePageTransport, AsyncPage]:
    transport = _FakePageTransport()
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    session = conn.create_session("S-PAGE")
    page = AsyncPage(
        "T-PAGE",
        session,
        policy,
        config=LaunchConfig(navigation_timeout_seconds=0.2),
    )
    await page.initialize()
    return conn, transport, page


async def test_page_navigation_events_and_verdict_exceptions() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    conn, transport, page = await _make_page(policy)

    cdp_loads: list[Any] = []
    page.on("Page.loadEventFired", cdp_loads.append)

    resp = await page.goto("https://example.com/ok")
    assert resp is not None and resp.status == 200
    assert await page.title() == "OK Title"
    assert page.url == "https://example.com/ok"
    assert len(cdp_loads) == 1

    with pytest.raises(UnsupportedScheme):
        await page.goto("javascript:alert(1)")

    with pytest.raises(HostNotAllowed):
        await page.goto("https://disallowed.org/")

    with pytest.raises(NavigationError):
        await page.goto("https://example.com/net-err")

    with pytest.raises(RateLimited) as rate_exc:
        await page.goto("https://example.com/429")
    assert rate_exc.value.retry_after == 6.0

    with pytest.raises(AccessDenied):
        await page.goto("https://example.com/403")

    with pytest.raises(ServerFailure):
        await page.goto("https://example.com/502")

    with pytest.raises(ChallengeEncountered):
        await page.goto("https://example.com/cf")

    with pytest.raises(ChallengeEncountered) as markup_exc:
        await page.goto("https://example.com/markup")
    assert markup_exc.value.marker == "cf-chl-"

    transport.hang_navigation = True
    with pytest.raises(DarkwingTimeoutError):
        await page.goto("https://example.com/ok", timeout=0.05)

    await page.close()
    assert page.is_closed() is True
    await conn.close()


async def test_wait_for_url_and_correlated_wait_for_response() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    conn, transport, page = await _make_page(policy)

    # SPA / within-document URL transition wakes wait_for_url
    url_waiter = asyncio.create_task(page.wait_for_url(re.compile(r"/step-2$"), timeout=1.0))
    await asyncio.sleep(0)
    transport._push(
        {
            "method": "Page.navigatedWithinDocument",
            "sessionId": "S-PAGE",
            "params": {"frameId": "F-MAIN", "url": "https://example.com/step-2"},
        }
    )
    assert await url_waiter == "https://example.com/step-2"
    # Already matching current URL resolves immediately with glob pattern
    assert await page.wait_for_url("*/step-2") == "https://example.com/step-2"

    with pytest.raises(DarkwingTimeoutError):
        await page.wait_for_url("https://example.com/never", timeout=0.04)

    # Correlated Network.requestWillBeSent + Network.responseReceived wakes wait_for_response
    resp_waiter = asyncio.create_task(
        page.wait_for_response(
            lambda r: r.status == 201 and r.request is not None and r.request.method == "POST",
            timeout=1.0,
        )
    )
    await asyncio.sleep(0)
    transport._push(
        {
            "method": "Network.requestWillBeSent",
            "sessionId": "S-PAGE",
            "params": {
                "requestId": "req-api-1",
                "frameId": "F-MAIN",
                "type": "XHR",
                "request": {"url": "https://example.com/api/items", "method": "POST"},
            },
        }
    )
    transport._push(
        {
            "method": "Network.responseReceived",
            "sessionId": "S-PAGE",
            "params": {
                "requestId": "req-api-1",
                "frameId": "F-MAIN",
                "type": "XHR",
                "response": {
                    "url": "https://example.com/api/items",
                    "status": 201,
                    "statusText": "Created",
                    "headers": {"X-Req": "1"},
                    "mimeType": "application/json",
                },
            },
        }
    )
    matched = await resp_waiter
    assert matched.url == "https://example.com/api/items"
    assert matched.status == 201
    assert matched.request is not None and matched.request.method == "POST"
    assert matched.frame_id == "F-MAIN"

    with pytest.raises(DarkwingTimeoutError):
        await page.wait_for_response("https://example.com/missing", timeout=0.04)

    await page.close()
    await conn.close()
