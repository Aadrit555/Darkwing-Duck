"""Fault-injection and concurrency stress tests for CDP transport, lifecycle, and MCP."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.browser import AsyncBrowser
from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.exceptions import ConnectionClosedError
from darkwing_duck.mcp_server import DarkwingMCPServer
from darkwing_duck.policy import Policy


class _FaultyTransport:
    """In-memory WebSocketTransport supporting out-of-order frames, errors, and drops."""

    def __init__(self, *, fail_after_sends: int | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self._fail_after_sends = fail_after_sends

    @property
    def is_closed(self) -> bool:
        return self._closed

    def push(self, msg: dict[str, Any]) -> None:
        self._incoming.put_nowait(json.dumps(msg))

    def push_raw(self, raw: str) -> None:
        self._incoming.put_nowait(raw)

    def push_eof(self) -> None:
        self._incoming.put_nowait("__EOF__")

    async def send(self, payload: str) -> None:
        if self._fail_after_sends is not None and len(self.sent) >= self._fail_after_sends:
            raise OSError("Simulated broken pipe")
        req = json.loads(payload)
        self.sent.append(req)
        method = req.get("method", "")
        if method == "Target.createBrowserContext":
            self.push({"id": req["id"], "result": {"browserContextId": "CTX-REUSE"}})
        elif method in (
            "Target.setDiscoverTargets",
            "Target.setAutoAttach",
            "Fetch.enable",
            "Browser.close",
            "Target.disposeBrowserContext",
        ):
            self.push({"id": req["id"], "result": {}})

    async def recv(self) -> str:
        item = await self._incoming.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("Simulated WebSocket drop")
        return item

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._incoming.put_nowait("__EOF__")


async def test_out_of_order_command_correlation_and_malformed_interleave() -> None:
    transport = _FaultyTransport()
    conn = CDPConnection(transport, default_timeout=2.0, max_pending_commands=64)
    conn.start()

    tasks = [
        asyncio.create_task(conn.send("Runtime.evaluate", {"expression": str(idx)}))
        for idx in range(25)
    ]
    await asyncio.sleep(0.02)
    assert len(transport.sent) == 25

    # Interleave corrupt JSON and invalid envelopes before resolving in reverse order
    transport.push_raw("{broken-json")
    transport.push_raw("[]")
    transport.push_raw(json.dumps({"id": None, "result": {}}))
    for req in reversed(transport.sent):
        transport.push({"id": req["id"], "result": {"val": req["params"]["expression"]}})

    results = await asyncio.gather(*tasks)
    assert [r["val"] for r in results] == [str(i) for i in range(25)]
    assert conn.malformed_frame_count == 3
    await conn.close()


async def test_mid_command_websocket_drop_and_send_failure() -> None:
    transport = _FaultyTransport()
    conn = CDPConnection(transport, default_timeout=5.0)
    conn.start()

    disconnect_events: list[BaseException] = []
    conn.on("disconnect", disconnect_events.append)

    pending = [asyncio.create_task(conn.send("Page.reload")) for _ in range(5)]
    await asyncio.sleep(0.01)
    transport.push_eof()

    outcomes = await asyncio.gather(*pending, return_exceptions=True)
    assert all(isinstance(exc, ConnectionClosedError) for exc in outcomes)
    assert len(disconnect_events) == 1
    assert conn.is_closed is True

    transport2 = _FaultyTransport(fail_after_sends=1)
    conn2 = CDPConnection(transport2, default_timeout=2.0)
    conn2.start()
    t_ok = asyncio.create_task(conn2.send("Browser.getVersion"))
    await asyncio.sleep(0.01)
    transport2.push({"id": transport2.sent[0]["id"], "result": {"product": "Chrome"}})
    assert await t_ok == {"product": "Chrome"}
    with pytest.raises(ConnectionClosedError, match="Simulated broken pipe"):
        await conn2.send("Browser.getVersion")
    await conn2.close()


async def test_concurrent_mcp_tool_calls_serialize_safely() -> None:
    server = DarkwingMCPServer(
        profile="restricted",
        locked_allowed_hosts=["example.com"],
    )
    active = 0
    max_concurrent = 0

    async def slow_state(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"url": f"https://example.com/{args.get('n', 0)}", "ok": True}

    server._handlers["page_state"] = slow_state

    calls = [
        server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": idx,
                "method": "tools/call",
                "params": {"name": "page_state", "arguments": {}},
            }
        )
        for idx in range(15)
    ]
    responses = await asyncio.gather(*calls)
    assert len(responses) == 15
    assert all(resp is not None and resp["result"]["isError"] is False for resp in responses)
    assert max_concurrent == 1


async def test_repeated_browser_connect_and_close_cycles() -> None:
    policy = Policy(profile="restricted", allowed_hosts=["example.com"], respect_robots=False)
    for idx in range(10):
        transport = _FaultyTransport()
        browser = await AsyncBrowser.connect(
            f"ws://127.0.0.1:9222/devtools/browser/{idx}",
            policy=policy,
            transport=transport,
        )
        ctx = await browser.new_context()
        assert ctx.context_id is not None
        assert browser.is_connected() is True
        await browser.close()
        assert browser.is_connected() is False
        assert transport.is_closed is True
