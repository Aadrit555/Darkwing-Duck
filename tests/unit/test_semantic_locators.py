"""Unit tests for semantic locators (get_by_role, get_by_label, get_by_text)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import SelectorError
from darkwing_duck.page import AsyncPage
from darkwing_duck.policy import Policy


class _FakeSemanticTransport:
    def __init__(self, *, ax_supported: bool = True) -> None:
        self.ax_supported = ax_supported
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False
        self.ax_nodes: list[dict[str, Any]] = [
            {
                "nodeId": "1",
                "role": {"value": "RootWebArea"},
                "name": {"value": "Form"},
                "childIds": ["2", "3", "4", "5"],
            },
            {
                "nodeId": "2",
                "role": {"value": "button"},
                "name": {"value": "Submit"},
                "backendDOMNodeId": 201,
                "childIds": [],
            },
            {
                "nodeId": "3",
                "role": {"value": "button"},
                "name": {"value": "Submit Draft"},
                "backendDOMNodeId": 202,
                "childIds": [],
            },
            {
                "nodeId": "4",
                "role": {"value": "textbox"},
                "name": {"value": "Email address"},
                "backendDOMNodeId": 203,
                "childIds": [],
            },
            {
                "nodeId": "5",
                "role": {"value": "button"},
                "name": {"value": "Continue"},
                "backendDOMNodeId": 204,
                "childIds": [],
            },
        ]
        self.texts: dict[str, str] = {
            "OBJ-201": "Submit",
            "OBJ-202": "Submit Draft",
            "OBJ-203": "",
            "OBJ-204": "Continue",
            "OBJ-TEXT-1": "Continue",
            "OBJ-FALLBACK-BTN": "Save",
        }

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

        if method == "Page.getFrameTree":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {
                        "frameTree": {"frame": {"id": "F-1", "url": "https://example.com"}}
                    },
                }
            )
            return

        if method == "Accessibility.getFullAXTree":
            if not self.ax_supported:
                self._push(
                    {
                        "id": cid,
                        "sessionId": sid,
                        "error": {"code": -32000, "message": "AX disabled"},
                    }
                )
            else:
                self._push({"id": cid, "sessionId": sid, "result": {"nodes": self.ax_nodes}})
            return

        if method == "DOM.resolveNode":
            bid = params["backendNodeId"]
            self._push(
                {"id": cid, "sessionId": sid, "result": {"object": {"objectId": f"OBJ-{bid}"}}}
            )
            return

        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if not params.get("returnByValue", True):
                arr_id = "ARR-TEXT" if "innerText" in expr else "ARR-FALLBACK"
                self._push(
                    {"id": cid, "sessionId": sid, "result": {"result": {"objectId": arr_id}}}
                )
                return
            self._push({"id": cid, "sessionId": sid, "result": {"result": {"value": None}}})
            return

        if method == "Runtime.getProperties":
            arr_id = params.get("objectId", "")
            oid = "OBJ-TEXT-1" if arr_id == "ARR-TEXT" else "OBJ-FALLBACK-BTN"
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {"result": [{"name": "0", "value": {"objectId": oid}}]},
                }
            )
            return

        if method == "Runtime.callFunctionOn":
            oid = params.get("objectId", "")
            fn = params.get("functionDeclaration", "")
            if "textContent" in fn:
                self._push(
                    {
                        "id": cid,
                        "sessionId": sid,
                        "result": {"result": {"value": self.texts.get(oid, "")}},
                    }
                )
                return
            self._push({"id": cid, "sessionId": sid, "result": {"result": {"value": None}}})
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


async def test_semantic_locators_ax_strictness_and_dom_fallback() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    transport = _FakeSemanticTransport(ax_supported=True)
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    page = AsyncPage("T-SEM", conn.create_session("S-SEM"), policy, config=LaunchConfig())
    await page.initialize()

    # Exact match resolves unambiguous 'Submit' button via AX tree
    assert await page.get_by_role("button", name="Submit", exact=True).text_content() == "Submit"

    # Non-exact 'Submit' matches 2 buttons -> strict ambiguity raises SelectorError
    ambig = page.get_by_role("button", name="Submit")
    assert await ambig.count() == 2
    with pytest.raises(SelectorError, match="matched 2 elements"):
        await ambig.text_content()
    assert await ambig.nth(1).text_content() == "Submit Draft"

    # Label and regex resolution via AX tree
    email_loc = page.get_by_label("Email address")
    assert await email_loc.count() == 1

    cont_loc = page.get_by_text(re.compile(r"^Continue$"))
    assert await cont_loc.text_content() == "Continue"

    with pytest.raises(SelectorError):
        page.get_by_role("  ")
    with pytest.raises(SelectorError):
        page.get_by_label("")
    with pytest.raises(SelectorError):
        page.get_by_text("")

    # Child frame or disabled AX gracefully falls back to DOM resolution
    transport.ax_supported = False
    fallback_btn = page.get_by_role("button", name="Save")
    assert await fallback_btn.text_content() == "Save"

    await page.close()
    await conn.close()
