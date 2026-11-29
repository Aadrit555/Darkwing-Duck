"""Unit tests for CDP AsyncMouse and AsyncKeyboard input dispatchers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection, CDPSession
from darkwing_duck.exceptions import ConnectionClosedError
from darkwing_duck.input import AsyncKeyboard, AsyncMouse


class _FakeInputTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        self._queue.put_nowait(
            json.dumps({"id": req["id"], "sessionId": req.get("sessionId"), "result": {}})
        )

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


def _make_session() -> tuple[CDPConnection, CDPSession, _FakeInputTransport]:
    transport = _FakeInputTransport()
    conn = CDPConnection(transport)
    conn.start()
    session = conn.create_session("S-INPUT")
    return conn, session, transport


async def test_mouse_move_click_dblclick_and_wheel() -> None:
    conn, session, transport = _make_session()
    mouse = AsyncMouse(session)

    await mouse.move(100, 200, steps=2)
    await mouse.click(120, 240, button="left")
    await mouse.dblclick(50, 60)
    await mouse.wheel(delta_x=10, delta_y=-120)

    events = [c["params"] for c in transport.sent]
    assert events[0]["type"] == "mouseMoved" and (events[0]["x"], events[0]["y"]) == (50.0, 100.0)
    assert events[1]["type"] == "mouseMoved" and (events[1]["x"], events[1]["y"]) == (100.0, 200.0)
    assert [e["type"] for e in events[2:5]] == ["mouseMoved", "mousePressed", "mouseReleased"]
    assert events[3]["buttons"] == 1
    assert events[4]["buttons"] == 0
    assert events[-1]["type"] == "mouseWheel" and events[-1]["deltaY"] == -120

    with pytest.raises(ValueError):
        await mouse.move(0, 0, steps=0)
    with pytest.raises(ValueError):
        await mouse.down(button="invalid")

    await conn.close()


async def test_keyboard_press_chords_and_type_text() -> None:
    conn, session, transport = _make_session()
    kb = AsyncKeyboard(session)

    await kb.press("Enter")
    await kb.press("Control+a")
    await kb.type_text("Hi!")

    events = [c["params"] for c in transport.sent]
    # Enter -> keyDown("\r"), keyUp
    assert events[0]["type"] == "keyDown" and events[0]["text"] == "\r"
    assert events[1]["type"] == "keyUp" and events[1]["key"] == "Enter"

    # Control+a -> Control rawKeyDown (mod=2), 'a' keyDown (mod=2), 'a' keyUp, Control keyUp
    assert events[2]["type"] == "rawKeyDown" and events[2]["modifiers"] == 2
    assert events[3]["key"] == "a" and events[3]["modifiers"] == 2 and "text" not in events[3]
    assert events[4]["type"] == "keyUp" and events[4]["key"] == "a"
    assert (
        events[5]["type"] == "keyUp"
        and events[5]["key"] == "Control"
        and events[5]["modifiers"] == 0
    )

    # "Hi!" -> 3 pairs = 6 events
    typed = events[6:]
    assert len(typed) == 6
    assert [e["text"] for e in typed if e["type"] == "keyDown"] == ["H", "i", "!"]

    with pytest.raises(ValueError):
        await kb.press("")
    with pytest.raises(ValueError):
        await kb.press("NonExistentKeyName")

    await conn.close()
