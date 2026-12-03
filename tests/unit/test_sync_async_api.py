"""Unit tests for synchronous and asynchronous public Browser APIs without Playwright."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck import (
    AsyncBrowser,
    Browser,
    DarkwingDuckError,
    HostNotAllowed,
    Policy,
    RateLimited,
)


class _FakeSyncAsyncTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self._seq = 0
        self._pending: dict[str, dict[str, Any]] = {}

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _push(self, msg: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(msg))

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        cid = req["id"]
        sid = req.get("sessionId")
        method = req["method"]
        params = req.get("params", {})

        if method == "Target.createTarget":
            self._seq += 1
            self._push({"id": cid, "result": {"targetId": f"T-{self._seq}"}})
            return
        if method == "Target.attachToTarget":
            self._push({"id": cid, "result": {"sessionId": f"S-{params['targetId']}"}})
            return
        if method == "Page.getFrameTree":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {"frameTree": {"frame": {"id": "F-1", "url": "about:blank"}}},
                }
            )
            return
        if method == "Page.navigate":
            url = params["url"]
            self._seq += 1
            fid = f"fetch-{self._seq}"
            lid = f"load-{self._seq}"
            self._pending[fid] = {"url": url, "cid": cid, "sid": sid, "lid": lid}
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
            self._push({"id": cid, "sessionId": sid, "result": {}})
            info = self._pending.pop(params["requestId"])
            self._push(
                {
                    "id": info["cid"],
                    "sessionId": info["sid"],
                    "result": {"frameId": "F-1", "errorText": "net::ERR_ABORTED"},
                }
            )
            return
        if method == "Fetch.continueRequest":
            self._push({"id": cid, "sessionId": sid, "result": {}})
            info = self._pending.pop(params["requestId"])
            url = info["url"]
            lid = info["lid"]
            self._push(
                {
                    "id": info["cid"],
                    "sessionId": info["sid"],
                    "result": {"frameId": "F-1", "loaderId": lid},
                }
            )
            status = 429 if url.endswith("/429") else 200
            hdrs = {"Retry-After": "4"} if status == 429 else {}
            self._push(
                {
                    "method": "Network.responseReceived",
                    "sessionId": sid,
                    "params": {
                        "requestId": f"req-{lid}",
                        "loaderId": lid,
                        "type": "Document",
                        "response": {"url": url, "status": status, "headers": hdrs},
                    },
                }
            )
            self._push(
                {
                    "method": "Page.frameNavigated",
                    "sessionId": sid,
                    "params": {"frame": {"id": "F-1", "url": url}},
                }
            )
            self._push({"method": "Page.loadEventFired", "sessionId": sid, "params": {}})
            return
        if method == "Runtime.evaluate":
            expr = params["expression"]
            val = "Example Domain" if expr == "document.title" else "<html></html>"
            self._push({"id": cid, "sessionId": sid, "result": {"result": {"value": val}}})
            return

        self._push({"id": cid, "sessionId": sid, "result": {}})

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise RuntimeError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


def test_sync_browser_without_asyncio_boilerplate() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    with Browser.connect(
        "ws://127.0.0.1:9222/devtools/browser/1",
        policy=policy,
        transport=_FakeSyncAsyncTransport(),
    ) as browser:
        page = browser.new_page()
        seen_events: list[Any] = []
        page.on("Page.loadEventFired", seen_events.append)

        resp = page.goto("https://example.com/")
        assert resp is not None and resp.status == 200
        assert page.title() == "Example Domain"
        assert len(seen_events) == 1

        with pytest.raises(HostNotAllowed):
            page.goto("https://blocked.org/")

        with pytest.raises(RateLimited) as rate_exc:
            page.goto("https://example.com/429")
        assert rate_exc.value.retry_after == 4.0

        # Blocking portal run from inside the portal loop thread is rejected cleanly
        async def _call_from_loop_thread() -> None:
            browser._portal.run(browser._async.version())

        bad_fut = asyncio.run_coroutine_threadsafe(_call_from_loop_thread(), browser._portal._loop)
        with pytest.raises(DarkwingDuckError, match="event loop thread"):
            bad_fut.result(timeout=2.0)


async def test_async_browser_matches_sync_behavior() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    async with await AsyncBrowser.connect(
        "ws://127.0.0.1:9222/devtools/browser/1",
        policy=policy,
        transport=_FakeSyncAsyncTransport(),
    ) as browser:
        page = await browser.new_page()
        resp = await page.goto("https://example.com/")
        assert resp is not None and resp.status == 200
        assert await page.title() == "Example Domain"

        with pytest.raises(HostNotAllowed):
            await page.goto("https://blocked.org/")


def test_sync_page_isolation_idempotent_close_and_portal_cancellation() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    browser = Browser.connect(
        "ws://127.0.0.1:9222/devtools/browser/2",
        policy=policy,
        transport=_FakeSyncAsyncTransport(),
    )
    page_a = browser.new_page()
    page_b = browser.new_page()

    assert len(browser.pages) == 2
    page_a.close()
    page_a.close()  # idempotent
    assert page_a.is_closed() is True

    # Page B remains completely functional after closing Page A
    resp_b = page_b.goto("https://example.com/")
    assert resp_b is not None and resp_b.status == 200
    assert page_b.title() == "Example Domain"

    # Using closed page A raises ConnectionClosedError
    from darkwing_duck.exceptions import ConnectionClosedError

    with pytest.raises(ConnectionClosedError):
        page_a.title()

    # Pending call on portal when portal closes raises ConnectionClosedError cleanly
    async def _hang() -> None:
        await asyncio.sleep(5.0)

    import threading

    err_box: list[BaseException] = []

    def _run_hanging() -> None:
        try:
            browser._portal.run(_hang())
        except BaseException as exc:
            err_box.append(exc)

    worker = threading.Thread(target=_run_hanging, daemon=True)
    worker.start()
    browser.close()
    browser.close()  # idempotent
    worker.join(timeout=2.0)

    assert len(err_box) == 1
    assert isinstance(err_box[0], ConnectionClosedError)


def test_sync_and_async_browser_policy_evaluate_parity() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
        requests_per_second=100.0,
    )
    transport = _FakeSyncAsyncTransport()
    with Browser.connect(
        "ws://127.0.0.1:9222/devtools/browser/3",
        policy=policy,
        transport=transport,
    ) as browser:
        sent_before = len(transport.sent)
        audit_before = len(browser.policy.audit.events())

        ok = browser.policy.evaluate("navigate", "https://example.com/ok")
        bad = browser.policy.evaluate("navigate", "https://blocked.org/")
        approval = browser.policy.evaluate("submit_consequential", "https://example.com/")

        assert ok.verdict == "allowed"
        assert bad.verdict == "denied"
        assert bad.reason_codes == ("HOST_NOT_ALLOWED",)
        assert approval.verdict == "approval_required"

        # Strictly side-effect free: no new pages, CDP commands, or audit events
        assert browser.pages == []
        assert len(transport.sent) == sent_before
        assert len(browser.policy.audit.events()) == audit_before

        page = browser.new_page()
        with pytest.raises(HostNotAllowed) as exc_info:
            page.goto("https://blocked.org/")
        assert exc_info.value.error_code == bad.reason_codes[0]
