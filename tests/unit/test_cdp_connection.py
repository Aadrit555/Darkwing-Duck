"""Unit tests for CDPConnection, CDPSession routing, timeouts, and WebSocket transport."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from darkwing_duck.cdp import CDPConnection, WebsocketsAsyncTransport
from darkwing_duck.exceptions import (
    CDPError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    ResourceLimitError,
)


class _InMemoryTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def send(self, payload: str) -> None:
        if self._closed:
            raise ConnectionClosedError("closed")
        self.sent.append(json.loads(payload))

    async def recv(self) -> str:
        item = await self._incoming.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    def push(self, msg: dict[str, Any]) -> None:
        self._incoming.put_nowait(json.dumps(msg))

    def push_eof(self) -> None:
        self._incoming.put_nowait("__EOF__")

    async def close(self) -> None:
        self._closed = True
        self.push_eof()


async def test_connection_correlates_concurrent_commands_and_errors() -> None:
    transport = _InMemoryTransport()
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()

    task_a = asyncio.create_task(conn.send("Browser.getVersion"))
    task_b = asyncio.create_task(conn.send("Page.navigate", {"url": "https://example.com"}))
    task_err = asyncio.create_task(conn.send("DOM.querySelector", {"selector": "["}))
    await asyncio.sleep(0)

    assert len(transport.sent) == 3
    ids = {item["method"]: item["id"] for item in transport.sent}

    # Respond out of order to prove request ID matching works cleanly
    transport.push({"id": ids["Page.navigate"], "result": {"frameId": "F1"}})
    transport.push(
        {
            "id": ids["DOM.querySelector"],
            "error": {"code": -32000, "message": "SyntaxError", "data": "bad"},
        }
    )
    transport.push({"id": ids["Browser.getVersion"], "result": {"product": "Chrome/130"}})

    assert await task_b == {"frameId": "F1"}
    assert await task_a == {"product": "Chrome/130"}
    with pytest.raises(CDPError) as exc_info:
        await task_err
    assert exc_info.value.code == -32000
    assert exc_info.value.method == "DOM.querySelector"
    assert exc_info.value.data == "bad"

    await conn.close()


async def test_session_routing_and_detach_handling() -> None:
    transport = _InMemoryTransport()
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()

    session_a = conn.create_session("S-A")
    session_b = conn.create_session("S-B")

    events_a: list[dict[str, Any]] = []
    events_b: list[dict[str, Any]] = []
    session_a.on("Page.loadEventFired", events_a.append)
    session_b.on("Page.loadEventFired", events_b.append)

    cmd_a = asyncio.create_task(session_a.send("Page.enable"))
    cmd_b = asyncio.create_task(session_b.send("Runtime.enable"))
    await asyncio.sleep(0)

    sent_map = {item["sessionId"]: item["id"] for item in transport.sent}
    transport.push({"id": sent_map["S-A"], "sessionId": "S-A", "result": {}})
    transport.push({"id": sent_map["S-B"], "sessionId": "S-B", "result": {}})
    assert await cmd_a == {}
    assert await cmd_b == {}

    transport.push(
        {"method": "Page.loadEventFired", "params": {"timestamp": 1.0}, "sessionId": "S-A"}
    )
    await asyncio.sleep(0.01)
    assert events_a == [{"timestamp": 1.0}]
    assert events_b == []

    # Detach session_a while a command is pending -> fails cleanly without affecting session_b
    pending_a = asyncio.create_task(session_a.send("Page.getFrameTree"))
    await asyncio.sleep(0)
    transport.push({"method": "Target.detachedFromTarget", "params": {"sessionId": "S-A"}})

    with pytest.raises(ConnectionClosedError):
        await pending_a
    assert session_a.is_closed
    assert not session_b.is_closed

    await conn.close()


async def test_command_timeout_and_unexpected_disconnect() -> None:
    transport = _InMemoryTransport()
    conn = CDPConnection(transport, default_timeout=0.05)
    conn.start()

    with pytest.raises(DarkwingTimeoutError):
        await conn.send("Page.reload")

    pending = asyncio.create_task(conn.send("Runtime.evaluate", {"expression": "1+1"}, timeout=5.0))
    await asyncio.sleep(0)
    transport.push_eof()

    with pytest.raises(ConnectionClosedError):
        await pending
    assert conn.is_closed


async def test_websockets_async_transport_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)

    async def echo_cdp(ws: ServerConnection) -> None:
        async for raw in ws:
            req = json.loads(raw)
            await ws.send(json.dumps({"id": req["id"], "result": {"echo": req["method"]}}))
            await ws.send(json.dumps({"method": "Browser.ready", "params": {"ok": True}}))

    async with serve(echo_cdp, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{port}"
        transport = await WebsocketsAsyncTransport.connect(ws_url, open_timeout=2.0)
        conn = await CDPConnection.connect(ws_url, transport=transport, default_timeout=2.0)
        try:
            waiter = asyncio.create_task(conn.wait_for("Browser.ready", timeout=2.0))
            res = await conn.send("Browser.getVersion")
            assert res == {"echo": "Browser.getVersion"}
            assert await waiter == {"ok": True}
        finally:
            await conn.close()


async def test_connection_enforces_pending_listener_limits_and_survives_malformed_frames() -> None:
    transport = _InMemoryTransport()
    conn = CDPConnection(
        transport,
        default_timeout=1.0,
        max_pending_commands=2,
        max_event_listeners=2,
    )
    conn.start()

    # Listener limit enforced on root connection and child sessions
    conn.on("a", lambda _: None)
    conn.on("b", lambda _: None)
    with pytest.raises(ResourceLimitError, match="Event listener limit"):
        conn.on("c", lambda _: None)

    sess = conn.create_session("S-LIM")
    sess.on("x", lambda _: None)
    sess.on("y", lambda _: None)
    with pytest.raises(ResourceLimitError, match="Event listener limit"):
        sess.on("z", lambda _: None)

    # Pending command limit enforced
    t1 = asyncio.create_task(conn.send("Page.navigate"))
    t2 = asyncio.create_task(conn.send("Page.reload"))
    await asyncio.sleep(0)
    assert conn.pending_command_count == 2
    with pytest.raises(ResourceLimitError, match="Pending CDP command limit"):
        await conn.send("DOM.getDocument")

    # Malformed / missing-id frames do not disrupt valid pending responses
    transport._incoming.put_nowait("{not-json")
    transport._incoming.put_nowait(json.dumps({"id": None, "result": {}}))
    transport._incoming.put_nowait(json.dumps({"unknown": True}))
    await asyncio.sleep(0.02)
    assert conn.malformed_frame_count == 3

    for item in transport.sent:
        transport.push({"id": item["id"], "result": {"ok": True}})

    assert await t1 == {"ok": True}
    assert await t2 == {"ok": True}
    assert conn.pending_command_count == 0
    await conn.close()
