"""Unit tests for AsyncBrowser and AsyncBrowserContext lifecycle via fake CDP transport."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.browser import AsyncBrowser
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import ConnectionClosedError, ResourceLimitError
from darkwing_duck.policy import Policy


class _FakeBrowserTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self._ctx_seq = 0
        self._target_seq = 0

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

        result: dict[str, Any] = {}
        if method == "Browser.getVersion":
            result = {"product": "Chrome/158.0"}
        elif method == "Target.createBrowserContext":
            self._ctx_seq += 1
            result = {"browserContextId": f"CTX-{self._ctx_seq}"}
        elif method == "Target.createTarget":
            self._target_seq += 1
            tid = f"T-{self._target_seq}"
            result = {"targetId": tid}
            self._push(
                {
                    "method": "Target.targetCreated",
                    "params": {
                        "targetInfo": {
                            "targetId": tid,
                            "type": "page",
                            "url": params.get("url", "about:blank"),
                            "browserContextId": params.get("browserContextId"),
                        }
                    },
                }
            )
        elif method == "Target.attachToTarget":
            result = {"sessionId": f"S-{params['targetId']}"}
        elif method == "Page.getFrameTree":
            result = {"frameTree": {"frame": {"id": "F-1", "url": "about:blank"}}}
        elif method == "Target.closeTarget":
            result = {"success": True}
            self._push(
                {"method": "Target.targetDestroyed", "params": {"targetId": params["targetId"]}}
            )

        self._push({"id": cmd_id, "sessionId": sid, "result": result})

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


async def test_async_browser_contexts_tabs_and_close() -> None:
    transport = _FakeBrowserTransport()
    policy = Policy(respect_robots=False)
    browser = await AsyncBrowser.connect(
        "ws://127.0.0.1:9222/devtools/browser/test",
        policy=policy,
        transport=transport,
    )

    assert browser.is_connected() is True
    assert (await browser.version())["product"] == "Chrome/158.0"

    p1 = await browser.new_page()
    ctx = await browser.new_context()
    p2 = await ctx.new_page()
    assert len(browser.contexts) == 2
    assert len(browser.pages) == 2

    await p2.bring_to_front()
    await p1.close()
    assert p1.is_closed() is True
    assert len(browser.pages) == 1

    await ctx.close()
    assert ctx.is_closed is True
    assert p2.is_closed() is True

    await browser.close()
    assert browser.is_connected() is False
    assert any(c["method"] == "Browser.close" for c in transport.sent)


async def test_browser_closes_disallowed_popup_and_enforces_resource_limits() -> None:
    transport = _FakeBrowserTransport()
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    cfg = LaunchConfig(max_contexts=2, max_pages=1)
    browser = await AsyncBrowser.connect(
        "ws://127.0.0.1:9222/devtools/browser/test",
        policy=policy,
        config=cfg,
        transport=transport,
    )

    await browser.new_page()
    with pytest.raises(ResourceLimitError, match="Page limit"):
        await browser.new_page()

    await browser.new_context()
    with pytest.raises(ResourceLimitError, match="Context limit"):
        await browser.new_context()

    # Disallowed popup opened by T-1 is closed automatically without attaching
    transport._push(
        {
            "method": "Target.targetCreated",
            "params": {
                "targetInfo": {
                    "targetId": "POPUP-1",
                    "type": "page",
                    "url": "https://evil.org/popup",
                    "openerId": "T-1",
                }
            },
        }
    )
    await asyncio.sleep(0.05)
    closed_ids = [
        c["params"]["targetId"] for c in transport.sent if c["method"] == "Target.closeTarget"
    ]
    assert "POPUP-1" in closed_ids

    # Auto-attached popup paused at startup is closed without calling runIfWaitingForDebugger
    transport._push(
        {
            "method": "Target.attachedToTarget",
            "params": {
                "sessionId": "S-POP-WAIT",
                "waitingForDebugger": True,
                "targetInfo": {
                    "targetId": "POPUP-WAIT",
                    "type": "page",
                    "url": "https://evil.org/paused",
                    "openerId": "T-1",
                },
            },
        }
    )
    await asyncio.sleep(0.05)
    assert any(
        c["method"] == "Target.closeTarget" and c["params"]["targetId"] == "POPUP-WAIT"
        for c in transport.sent
    )
    assert not any(
        c["method"] == "Runtime.runIfWaitingForDebugger"
        and c.get("sessionId") == "S-POP-WAIT"
        for c in transport.sent
    )

    await browser.close()
