"""Unit tests for CDP TargetManager lifecycle, sessions, and browser contexts."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from darkwing_duck.browser.target import TargetInfo, TargetManager
from darkwing_duck.cdp.connection import CDPConnection
from darkwing_duck.exceptions import ConnectionClosedError


class _FakeTransport:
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
        method = req["method"]
        cmd_id = req["id"]
        if method == "Target.setDiscoverTargets":
            self._push({"id": cmd_id, "result": {}})
            self._push(
                {
                    "method": "Target.targetCreated",
                    "params": {
                        "targetInfo": {
                            "targetId": "T-INITIAL",
                            "type": "page",
                            "url": "about:blank",
                            "title": "",
                        }
                    },
                }
            )
        elif method == "Target.setAutoAttach":
            self._push({"id": cmd_id, "result": {}})
        elif method == "Runtime.runIfWaitingForDebugger":
            self._push({"id": cmd_id, "sessionId": req.get("sessionId"), "result": {}})
        elif method == "Target.createBrowserContext":
            self._push({"id": cmd_id, "result": {"browserContextId": "CTX-1"}})
        elif method == "Target.createTarget":
            ctx = req["params"].get("browserContextId")
            self._push({"id": cmd_id, "result": {"targetId": "T-2"}})
            self._push(
                {
                    "method": "Target.targetCreated",
                    "params": {
                        "targetInfo": {
                            "targetId": "T-2",
                            "type": "page",
                            "url": req["params"]["url"],
                            "browserContextId": ctx,
                        }
                    },
                }
            )
        elif method == "Target.attachToTarget":
            self._push({"id": cmd_id, "result": {"sessionId": "S-2"}})
        elif method == "Target.activateTarget":
            self._push({"id": cmd_id, "result": {}})
        elif method == "Target.closeTarget":
            self._push({"id": cmd_id, "result": {"success": True}})
            self._push({"method": "Target.targetDestroyed", "params": {"targetId": "T-2"}})
        elif method == "Target.disposeBrowserContext":
            self._push({"id": cmd_id, "result": {}})

    def _push(self, msg: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(msg))

    async def recv(self) -> str:
        item = await self._queue.get()
        if item == "__EOF__":
            self._closed = True
            raise ConnectionClosedError("EOF")
        return item

    async def close(self) -> None:
        self._closed = True
        self._queue.put_nowait("__EOF__")


async def test_target_manager_discovery_context_attach_and_destroy() -> None:
    transport = _FakeTransport()
    conn = CDPConnection(transport)
    conn.start()
    manager = TargetManager(conn)

    created_events: list[TargetInfo] = []
    destroyed_events: list[Any] = []
    manager.on("target_created", created_events.append)
    manager.on("target_destroyed", destroyed_events.append)

    await manager.enable()
    await asyncio.sleep(0.01)
    assert len(manager.list_targets(target_type="page")) == 1

    ctx_id = await manager.create_browser_context()
    assert ctx_id == "CTX-1"

    tid = await manager.create_target("https://example.com", browser_context_id=ctx_id)
    assert tid == "T-2"
    await asyncio.sleep(0.01)

    ctx_pages = manager.list_targets(target_type="page", browser_context_id="CTX-1")
    assert len(ctx_pages) == 1
    assert ctx_pages[0].target_id == "T-2"

    session = await manager.attach_to_target("T-2")
    assert session.session_id == "S-2"
    target = manager.get_target("T-2")
    assert target is not None and target.attached is True

    await manager.activate_target("T-2")
    assert await manager.close_target("T-2") is True
    await asyncio.sleep(0.01)
    assert manager.get_target("T-2") is None
    assert len(destroyed_events) == 1

    await manager.dispose_browser_context(ctx_id)
    await manager.close()
    await conn.close()


async def test_target_manager_auto_attach_reuses_session_and_resumes() -> None:
    transport = _FakeTransport()
    conn = CDPConnection(transport)
    conn.start()
    manager = TargetManager(conn)
    await manager.enable()
    assert manager.auto_attach_enabled is True

    auto_events: list[tuple[Any, TargetInfo, bool]] = []
    manager.on("auto_attached", auto_events.append)

    transport._push(
        {
            "method": "Target.attachedToTarget",
            "params": {
                "sessionId": "S-AUTO-1",
                "waitingForDebugger": True,
                "targetInfo": {
                    "targetId": "T-AUTO-1",
                    "type": "page",
                    "url": "https://example.com/popup",
                    "openerId": "T-INITIAL",
                },
            },
        }
    )
    await asyncio.sleep(0.02)

    assert len(auto_events) == 1
    assert auto_events[0][2] is True
    assert manager.get_session("T-AUTO-1") is not None

    reused = await manager.attach_to_target("T-AUTO-1")
    assert reused.session_id == "S-AUTO-1"
    assert not any(c["method"] == "Target.attachToTarget" for c in transport.sent)

    await manager.resume_if_waiting("T-AUTO-1")
    assert any(
        c["method"] == "Runtime.runIfWaitingForDebugger" and c.get("sessionId") == "S-AUTO-1"
        for c in transport.sent
    )

    await manager.close()
    await conn.close()
