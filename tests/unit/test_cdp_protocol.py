"""Unit tests for CDP protocol serialization and EventDispatcher."""

from __future__ import annotations

import asyncio
import json

import pytest

from darkwing_duck.cdp.events import EventDispatcher
from darkwing_duck.cdp.protocol import (
    CDPEventMessage,
    CDPResponseMessage,
    RequestIdGenerator,
    decode_message,
    encode_command,
)
from darkwing_duck.exceptions import (
    CDPError,
    ConnectionClosedError,
    DarkwingTimeoutError,
    ResourceLimitError,
)


def test_request_id_generator_and_command_encoding() -> None:
    gen = RequestIdGenerator()
    assert [gen.next_id(), gen.next_id(), gen.next_id()] == [1, 2, 3]

    raw = encode_command(7, "Page.navigate", {"url": "https://example.com"}, session_id="sess-1")
    parsed = json.loads(raw)
    assert parsed == {
        "id": 7,
        "method": "Page.navigate",
        "params": {"url": "https://example.com"},
        "sessionId": "sess-1",
    }

    minimal = json.loads(encode_command(1, "Browser.getVersion"))
    assert minimal == {"id": 1, "method": "Browser.getVersion"}

    with pytest.raises(ValueError):
        encode_command(1, "")


def test_decode_response_error_and_event_messages() -> None:
    resp = decode_message(
        json.dumps({"id": 5, "sessionId": "s1", "result": {"frameId": "F1"}})
    )
    assert isinstance(resp, CDPResponseMessage)
    assert resp.id == 5
    assert resp.session_id == "s1"
    assert resp.result == {"frameId": "F1"}
    assert resp.error is None

    err_resp = decode_message(
        json.dumps(
            {
                "id": 6,
                "error": {"code": -32000, "message": "No node found", "data": "detail"},
            }
        )
    )
    assert isinstance(err_resp, CDPResponseMessage)
    assert err_resp.error is not None
    assert err_resp.error.code == -32000
    assert err_resp.error.message == "No node found"
    assert err_resp.error.data == "detail"

    ev = decode_message(
        json.dumps(
            {
                "method": "Page.loadEventFired",
                "params": {"timestamp": 123.4},
                "sessionId": "s1",
            }
        )
    )
    assert isinstance(ev, CDPEventMessage)
    assert ev.method == "Page.loadEventFired"
    assert ev.params == {"timestamp": 123.4}
    assert ev.session_id == "s1"

    for bad in (
        "not-json",
        "[]",
        '{"id": true}',
        '{"id": null}',
        '{"unknown": 1}',
        '{"id": 1, "sessionId": 123}',
    ):
        with pytest.raises(CDPError):
            decode_message(bad)


async def test_event_dispatcher_sync_async_once_and_wait_for() -> None:
    dispatcher = EventDispatcher()
    seen: list[str] = []

    def sync_cb(payload: dict[str, int]) -> None:
        seen.append(f"sync:{payload['n']}")

    async def async_cb(payload: dict[str, int]) -> None:
        await asyncio.sleep(0.01)
        seen.append(f"async:{payload['n']}")

    def once_cb(payload: dict[str, int]) -> None:
        seen.append(f"once:{payload['n']}")

    dispatcher.on("tick", sync_cb)
    dispatcher.on("tick", async_cb)
    dispatcher.once("tick", once_cb)

    waiter = asyncio.create_task(
        dispatcher.wait_for("tick", predicate=lambda p: p["n"] == 2, timeout=1.0)
    )
    await asyncio.sleep(0)

    dispatcher.emit("tick", {"n": 1})
    dispatcher.emit("tick", {"n": 2})
    result = await waiter
    assert result == {"n": 2}
    await asyncio.sleep(0.03)

    assert "sync:1" in seen
    assert "sync:2" in seen
    assert "once:1" in seen
    assert "once:2" not in seen
    assert "async:1" in seen
    assert "async:2" in seen

    dispatcher.off("tick", sync_cb)
    dispatcher.emit("tick", {"n": 3})
    assert "sync:3" not in seen

    with pytest.raises(DarkwingTimeoutError):
        await dispatcher.wait_for("never", timeout=0.02)

    pending = asyncio.create_task(dispatcher.wait_for("later"))
    await asyncio.sleep(0)
    await dispatcher.close()
    with pytest.raises(ConnectionClosedError):
        await pending


async def test_event_dispatcher_enforces_max_listeners() -> None:
    dispatcher = EventDispatcher(max_listeners=2)
    dispatcher.on("a", lambda _: None)
    dispatcher.once("b", lambda _: None)
    with pytest.raises(ResourceLimitError, match="Event listener limit"):
        dispatcher.on("c", lambda _: None)
    with pytest.raises(ResourceLimitError, match="Event listener limit"):
        dispatcher.once("c", lambda _: None)

    waiter_dispatcher = EventDispatcher(max_listeners=1)
    w1 = asyncio.create_task(waiter_dispatcher.wait_for("ev", timeout=1.0))
    await asyncio.sleep(0)
    with pytest.raises(ResourceLimitError, match="Event waiter limit"):
        await waiter_dispatcher.wait_for("ev2", timeout=1.0)
    await waiter_dispatcher.close()
    await dispatcher.close()
    with pytest.raises(ConnectionClosedError):
        await w1
