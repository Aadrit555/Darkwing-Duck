"""Unit tests for CDP DOM selectors, AsyncElementHandle, and AsyncLocator."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection, CDPSession
from darkwing_duck.dom import AsyncLocator, validate_css_selector
from darkwing_duck.exceptions import (
    ActionNotAllowed,
    ConnectionClosedError,
    DarkwingTimeoutError,
    ElementNotFoundError,
    SelectorError,
    SensitiveDataBlockedError,
)
from darkwing_duck.input import AsyncKeyboard, AsyncMouse
from darkwing_duck.policy import Policy


class _FakeQueryContext:
    def __init__(self, session: CDPSession) -> None:
        self._session = session

    @property
    def session(self) -> CDPSession:
        return self._session

    @property
    def execution_context_id(self) -> int | None:
        return None


class _FakeDOMTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self.elements: dict[str, list[dict[str, Any]]] = {
            "#user": [
                {
                    "objectId": "obj-user",
                    "text": "",
                    "innerText": "",
                    "innerHTML": "",
                    "attrs": {"type": "text", "placeholder": "Name"},
                    "visible": True,
                    "enabled": True,
                    "checked": False,
                    "box": [10, 20, 110, 20, 110, 50, 10, 50],
                    "value": "",
                }
            ],
            "#pw": [
                {
                    "objectId": "obj-pw",
                    "text": "",
                    "innerText": "",
                    "innerHTML": "",
                    "attrs": {
                        "type": "password",
                        "name": "password",
                        "autocomplete": "current-password",
                    },
                    "visible": True,
                    "enabled": True,
                    "checked": False,
                    "box": [10, 60, 110, 60, 110, 90, 10, 90],
                    "value": "secret-123",
                }
            ],
            "li.item": [
                {
                    "objectId": "obj-li-1",
                    "text": "First",
                    "innerText": "First",
                    "innerHTML": "<b>First</b>",
                    "attrs": {},
                    "visible": True,
                    "enabled": True,
                    "checked": False,
                    "box": [0, 0, 50, 0, 50, 20, 0, 20],
                    "value": "",
                },
                {
                    "objectId": "obj-li-2",
                    "text": "Second",
                    "innerText": "Second",
                    "innerHTML": "<b>Second</b>",
                    "attrs": {},
                    "visible": True,
                    "enabled": True,
                    "checked": False,
                    "box": [0, 20, 50, 20, 50, 40, 0, 40],
                    "value": "",
                },
            ],
        }
        self._by_obj_id: dict[str, dict[str, Any]] = {
            item["objectId"]: item
            for group in self.elements.values()
            for item in group
        }

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def send(self, payload: str) -> None:
        req = json.loads(payload)
        self.sent.append(req)
        cmd_id = req["id"]
        sid = req.get("sessionId")
        method = req["method"]
        params = req.get("params", {})

        result: dict[str, Any] = {}
        if method == "Runtime.evaluate":
            expr = params["expression"]
            if '"["' in expr:
                result = {
                    "exceptionDetails": {
                        "text": "Uncaught",
                        "exception": {"description": "SyntaxError: '[' is not a valid selector"},
                    }
                }
            elif expr.endswith(".length"):
                sel = json.loads(expr[len("document.querySelectorAll(") : -len(").length")])
                result = {"result": {"type": "number", "value": len(self.elements.get(sel, []))}}
            elif expr.startswith("Array.from(document.querySelectorAll("):
                sel = json.loads(expr[len("Array.from(document.querySelectorAll(") : -2])
                result = {"result": {"type": "object", "objectId": f"arr:{sel}"}}
        elif method == "Runtime.getProperties":
            sel = params["objectId"].split(":", 1)[1]
            matches = self.elements.get(sel, [])
            result = {
                "result": [
                    {"name": str(idx), "value": {"type": "object", "objectId": item["objectId"]}}
                    for idx, item in enumerate(matches)
                ]
            }
        elif method == "Runtime.callFunctionOn":
            el = self._by_obj_id[params["objectId"]]
            fn = params["functionDeclaration"]
            args = [a["value"] for a in params.get("arguments", [])]
            val: Any = None
            if "this.textContent" in fn and "this.isContentEditable" not in fn:
                val = el["text"]
            elif "this.innerText" in fn:
                val = el["innerText"]
            elif "this.innerHTML" in fn:
                val = el["innerHTML"]
            elif "return this.getAttribute(n)" in fn:
                val = el["attrs"].get(args[0])
            elif "typeof this.value" in fn:
                val = el["value"]
            elif "getAttr" in fn:
                attrs = el["attrs"]
                val = {
                    "tag": "input",
                    "type": attrs.get("type", ""),
                    "name": attrs.get("name", ""),
                    "id": "",
                    "autocomplete": attrs.get("autocomplete", ""),
                    "aria-label": attrs.get("aria-label", ""),
                }
            elif "isConnected" in fn and "getComputedStyle" in fn:
                val = el["visible"]
            elif "disabled" in fn:
                val = el["enabled"]
            elif "this.checked" in fn:
                val = el["checked"]
            elif "isContentEditable" in fn:
                el["value"] = args[0]
            result = {"result": {"value": val}}
        elif method == "DOM.getBoxModel":
            el = self._by_obj_id[params["objectId"]]
            result = {"model": {"border": el["box"]}}

        self._queue.put_nowait(json.dumps({"id": cmd_id, "sessionId": sid, "result": result}))

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


def _make_locator_factory() -> tuple[CDPConnection, _FakeDOMTransport, Any]:
    transport = _FakeDOMTransport()
    conn = CDPConnection(transport)
    conn.start()
    session = conn.create_session("S-DOM")
    ctx = _FakeQueryContext(session)
    mouse = AsyncMouse(session)
    kb = AsyncKeyboard(session)

    def make(sel: str) -> AsyncLocator:
        return AsyncLocator(ctx, sel, mouse=mouse, keyboard=kb, default_timeout=0.15)

    return conn, transport, make


async def test_locator_dom_operations_and_physical_click() -> None:
    conn, transport, make = _make_locator_factory()

    user = make("#user")
    assert await user.count() == 1
    assert await user.get_attribute("placeholder") == "Name"
    assert await user.is_visible() is True
    assert await user.is_enabled() is True
    assert await user.bounding_box() == {"x": 10.0, "y": 20.0, "width": 100.0, "height": 30.0}

    await user.fill("developer")
    assert await user.input_value() == "developer"
    await user.clear()
    assert await user.input_value() == ""

    await user.click()
    mouse_clicks = [
        c["params"] for c in transport.sent if c["method"] == "Input.dispatchMouseEvent"
    ]
    # Center of (10..110, 20..50) = (60.0, 35.0)
    assert any(
        e["type"] == "mousePressed" and (e["x"], e["y"]) == (60.0, 35.0) for e in mouse_clicks
    )

    items = make("li.item")
    assert await items.count() == 2
    assert await items.first.text_content() == "First"
    assert await items.last.inner_html() == "<b>Second</b>"
    assert await items.nth(1).inner_text() == "Second"

    with pytest.raises(SelectorError):
        await items.text_content()

    await conn.close()


async def test_locator_errors_waiting_and_validation() -> None:
    conn, transport, make = _make_locator_factory()

    with pytest.raises(SelectorError):
        validate_css_selector("   ")

    with pytest.raises(SelectorError):
        await make("[").count()

    with pytest.raises(ElementNotFoundError):
        await make("#missing").click(timeout=0.05)

    with pytest.raises(DarkwingTimeoutError):
        await make("#missing").wait_for(state="visible", timeout=0.05)

    await make("#user").wait_for(state="visible", timeout=0.1)
    await make("#missing").wait_for(state="detached", timeout=0.1)

    await conn.close()


async def test_locator_blocks_sensitive_readbacks_and_enforces_fill_policy() -> None:
    transport = _FakeDOMTransport()
    conn = CDPConnection(transport)
    conn.start()
    session = conn.create_session("S-DOM")
    ctx = _FakeQueryContext(session)
    mouse = AsyncMouse(session)
    kb = AsyncKeyboard(session)

    restricted = Policy(profile="restricted", allowed_hosts=["example.com"], respect_robots=False)
    pw_loc = AsyncLocator(
        ctx,
        "#pw",
        mouse=mouse,
        keyboard=kb,
        default_timeout=0.15,
        policy=restricted,
        origin_fn=lambda: "https://example.com",
    )
    with pytest.raises(SensitiveDataBlockedError):
        await pw_loc.input_value()

    user_loc = AsyncLocator(
        ctx,
        "#user",
        mouse=mouse,
        keyboard=kb,
        default_timeout=0.15,
        policy=restricted,
        origin_fn=lambda: "https://example.com",
    )
    with pytest.raises(ActionNotAllowed):
        await user_loc.fill("alice")

    dev = Policy(
        profile="standard",
        respect_robots=False,
        action_permissions={"fill_sensitive": "allow"},
    )
    pw_allowed = AsyncLocator(
        ctx,
        "#pw",
        mouse=mouse,
        keyboard=kb,
        default_timeout=0.15,
        policy=dev,
        origin_fn=lambda: "https://example.com",
    )
    await pw_allowed.fill("MyUltraSecret99!")
    redacted, changed = dev.redactor.redact_text("Leak check: MyUltraSecret99!")
    assert changed is True
    assert "MyUltraSecret99!" not in redacted

    await conn.close()
