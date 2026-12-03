"""Unit tests for CDP Accessibility tree snapshots, redaction, and size bounds."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.config import LaunchConfig
from darkwing_duck.exceptions import ActionNotAllowed
from darkwing_duck.page import AsyncPage
from darkwing_duck.policy import Policy
from darkwing_duck.security.redaction import REDACTED


class _FakeAXTransport:
    def __init__(self, ax_nodes: list[dict[str, Any]]) -> None:
        self.ax_nodes = ax_nodes
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._closed = False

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

        if method == "Page.getFrameTree":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {
                        "frameTree": {
                            "frame": {"id": "F-1", "url": "https://example.com/login?token=abc"}
                        }
                    },
                }
            )
            return
        if method == "Accessibility.getFullAXTree":
            self._push(
                {
                    "id": cid,
                    "sessionId": sid,
                    "result": {"nodes": self.ax_nodes},
                }
            )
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


def _sample_nodes() -> list[dict[str, Any]]:
    return [
        {
            "nodeId": "1",
            "role": {"value": "RootWebArea"},
            "name": {"value": "Login"},
            "childIds": ["2", "3", "4", "5"],
        },
        {
            "nodeId": "2",
            "ignored": True,
            "role": {"value": "generic"},
            "childIds": ["2a"],
        },
        {
            "nodeId": "2a",
            "role": {"value": "button"},
            "name": {"value": "Submit"},
            "backendDOMNodeId": 101,
            "properties": [{"name": "focused", "value": {"value": True}}],
            "childIds": [],
        },
        {
            "nodeId": "3",
            "role": {"value": "textbox"},
            "name": {"value": "Password"},
            "value": {"value": "hunter2-secret"},
            "backendDOMNodeId": 102,
            "properties": [{"name": "inputType", "value": {"value": "password"}}],
            "childIds": [],
        },
        {
            "nodeId": "4",
            "role": {"value": "StaticText"},
            "name": {"value": "Header Bearer tok_secret_value_123456"},
            "childIds": [],
        },
        {
            "nodeId": "5",
            "role": {"value": "textbox"},
            "name": {"value": "Email"},
            "value": {"value": "user@example.com"},
            "backendDOMNodeId": 103,
            "childIds": [],
        },
    ]


async def test_accessibility_snapshot_redacts_secrets_and_hoists_ignored_nodes() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    policy.redactor.register_secret("tok_secret_value_123456")

    transport = _FakeAXTransport(_sample_nodes())
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    page = AsyncPage(
        "T-AX",
        conn.create_session("S-AX"),
        policy,
        config=LaunchConfig(),
    )
    await page.initialize()

    snap = await page.accessibility_snapshot()
    assert "token=abc" not in snap["url"]
    assert snap["redacted"] is True
    assert snap["truncated"] is False

    children = snap["root"]["children"]
    roles_names = [(c["role"], c.get("name")) for c in children]
    # Ignored wrapper node '2' was hoisted cleanly to surface Submit button directly
    assert ("button", "Submit") in roles_names

    pwd_node = next(c for c in children if c.get("name") == "Password")
    assert pwd_node["value"] == REDACTED
    assert "hunter2-secret" not in json.dumps(snap)

    text_node = next(c for c in children if c["role"] == "StaticText")
    assert "tok_secret_value_123456" not in text_node["name"]
    assert REDACTED in text_node["name"]

    email_node = next(c for c in children if c.get("name") == "Email")
    assert email_node["value"] == "user@example.com"

    await page.close()
    await conn.close()


async def test_accessibility_snapshot_bounds_nodes_depth_chars_and_action_policy() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
        action_permissions={"inspect": "deny"},
    )
    transport = _FakeAXTransport(_sample_nodes())
    conn = CDPConnection(transport, default_timeout=2.0)
    conn.start()
    page = AsyncPage(
        "T-AX-2",
        conn.create_session("S-AX-2"),
        policy,
        config=LaunchConfig(),
    )
    await page.initialize()

    with pytest.raises(ActionNotAllowed):
        await page.accessibility_snapshot()

    allow_policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        respect_robots=False,
    )
    page._policy = allow_policy
    capped_nodes = await page.accessibility_snapshot(max_nodes=2, max_depth=1)
    assert capped_nodes["node_count"] == 2
    assert capped_nodes["truncated"] is True

    capped_mid = await page.accessibility_snapshot(max_chars=520)
    assert capped_mid["truncated"] is True
    assert len(json.dumps(capped_mid)) <= 520

    capped_chars = await page.accessibility_snapshot(max_chars=120)
    assert capped_chars["truncated"] is True
    assert len(capped_chars["excerpt"]) <= 120

    await page.close()
    await conn.close()
