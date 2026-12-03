"""Unit tests for the Darkwing-Duck MCP stdio JSON-RPC server."""

from __future__ import annotations

import asyncio
import json
import queue
import time
from pathlib import Path
from typing import Any

import pytest

from darkwing_duck.exceptions import HostNotAllowed
from darkwing_duck.mcp_server import DarkwingMCPServer, run_stdio_server


async def test_mcp_initialize_list_tools_and_doctor(tmp_path: Path) -> None:
    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("bin", encoding="utf-8")

    server = DarkwingMCPServer(default_executable_path=fake_chrome)

    init_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    assert init_resp is not None
    assert init_resp["result"]["protocolVersion"] == "2025-03-26"
    assert init_resp["result"]["serverInfo"]["name"] == "darkwing-duck"

    # Notification produces no response
    assert (
        await server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
        is None
    )

    ping_resp = await server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    list_resp = await server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "darkwing_doctor",
        "browser_launch",
        "page_navigate",
        "dom_click",
        "dom_fill",
        "audit_summary",
    } <= tool_names

    doc_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "darkwing_doctor", "arguments": {}},
        }
    )
    assert doc_resp is not None and doc_resp["result"]["isError"] is False
    doc_data = json.loads(doc_resp["result"]["content"][0]["text"])
    assert doc_data["status"] == "ok"
    assert doc_data["chromium_executable"] == str(fake_chrome)

    unknown = await server.handle_message(
        {"jsonrpc": "2.0", "id": 5, "method": "nonexistent/method"}
    )
    assert unknown is not None and unknown["error"]["code"] == -32601


async def test_mcp_error_handling_and_locked_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    server = DarkwingMCPServer(locked_allowed_hosts=["example.com"])

    # Calling page_navigate before launch surfaces typed DarkwingDuckError cleanly with isError=True
    unlaunched = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "page_navigate", "arguments": {"url": "https://example.com"}},
        }
    )
    assert unlaunched is not None and unlaunched["result"]["isError"] is True
    err_data = json.loads(unlaunched["result"]["content"][0]["text"])
    assert err_data["error_type"] == "DarkwingDuckError"

    # Simulate policy violation bubbling through tool handler
    async def _raise_blocked(_args: dict[str, Any]) -> dict[str, Any]:
        raise HostNotAllowed("Blocked host", origin="https://evil.org")

    server._handlers["page_navigate"] = _raise_blocked
    blocked = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "page_navigate", "arguments": {"url": "https://evil.org"}},
        }
    )
    assert blocked is not None and blocked["result"]["isError"] is True
    blocked_data = json.loads(blocked["result"]["content"][0]["text"])
    assert blocked_data["error_type"] == "HostNotAllowed"

    audit_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "audit_summary", "arguments": {"limit": 5}},
        }
    )
    assert audit_resp is not None and audit_resp["result"]["isError"] is False


async def test_mcp_discovery_versions_concurrency_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = DarkwingMCPServer()

    for version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"):
        resp = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": version,
                "method": "initialize",
                "params": {"protocolVersion": version},
            }
        )
        assert resp is not None and resp["result"]["protocolVersion"] == version

    fallback = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        }
    )
    assert fallback is not None and fallback["result"]["protocolVersion"] == "2024-11-05"

    res_list = await server.handle_message(
        {"jsonrpc": "2.0", "id": 100, "method": "resources/list"}
    )
    assert res_list == {
        "jsonrpc": "2.0",
        "id": 100,
        "result": {"resources": []},
    }
    assert await server.handle_message(
        {"jsonrpc": "2.0", "id": 101, "method": "resources/templates/list"}
    ) == {"jsonrpc": "2.0", "id": 101, "result": {"resourceTemplates": []}}
    assert await server.handle_message({"jsonrpc": "2.0", "id": 102, "method": "prompts/list"}) == {
        "jsonrpc": "2.0",
        "id": 102,
        "result": {"prompts": []},
    }
    assert await server.handle_message(
        {"jsonrpc": "2.0", "id": 103, "method": "logging/setLevel", "params": {"level": "info"}}
    ) == {"jsonrpc": "2.0", "id": 103, "result": {}}

    # Verify ping and cancellation work without blocking behind slow browser tools
    started = asyncio.Event()

    async def slow_navigate(_args: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(30)
        return {"status": "done"}

    server._handlers["page_navigate"] = slow_navigate

    class _FakeBuffer:
        def __init__(self) -> None:
            self._queue: queue.SimpleQueue[bytes] = queue.SimpleQueue()
            self.written: list[bytes] = []

        def push(self, obj: Any, *, prefix: str = "") -> None:
            self._queue.put((prefix + json.dumps(obj) + "\n").encode("utf-8"))

        def close(self) -> None:
            self._queue.put(b"")

        def readline(self) -> bytes:
            while True:
                try:
                    return self._queue.get(timeout=0.05)
                except queue.Empty:
                    time.sleep(0.005)

        def write(self, data: bytes) -> int:
            self.written.append(data)
            return len(data)

        def flush(self) -> None:
            pass

    class _FakeStream:
        def __init__(self, buf: _FakeBuffer) -> None:
            self.buffer = buf

        def write(self, text: str) -> int:
            return len(text)

        def flush(self) -> None:
            pass

    in_buf = _FakeBuffer()
    out_buf = _FakeBuffer()
    monkeypatch.setattr("sys.stdin", _FakeStream(in_buf))
    monkeypatch.setattr("sys.stdout", _FakeStream(out_buf))

    task = asyncio.create_task(run_stdio_server(server))
    in_buf.push(
        {
            "jsonrpc": "2.0",
            "id": "nav1",
            "method": "tools/call",
            "params": {
                "name": "page_navigate",
                "arguments": {"url": "https://example.com"},
            },
        },
        prefix="\ufeff",
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Send ping + batch while nav1 is suspended; ping should answer before cancellation
    in_buf.push({"jsonrpc": "2.0", "id": "p1", "method": "ping"})
    in_buf.push([{"jsonrpc": "2.0", "id": "b1", "method": "prompts/list"}])
    await asyncio.sleep(0.05)
    in_buf.push(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": "nav1"},
        }
    )
    in_buf.close()
    await asyncio.wait_for(task, timeout=2.0)

    decoded = [json.loads(raw.decode("utf-8")) for raw in out_buf.written]
    assert {"jsonrpc": "2.0", "id": "p1", "result": {}} in decoded
    assert [{"jsonrpc": "2.0", "id": "b1", "result": {"prompts": []}}] in decoded
    assert not any(isinstance(item, dict) and item.get("id") == "nav1" for item in decoded)


async def test_mcp_restricted_blocks_missing_allowlist_and_escalation(tmp_path: Path) -> None:
    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("bin", encoding="utf-8")

    # Missing allowlist under restricted profile stays unavailable for browser_launch
    unconfigured = DarkwingMCPServer(profile="restricted", default_executable_path=fake_chrome)
    doc = await unconfigured.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "darkwing_doctor", "arguments": {}},
        }
    )
    assert doc is not None
    doc_payload = json.loads(doc["result"]["content"][0]["text"])
    assert doc_payload["browser_launch_ready"] is False
    assert doc_payload["policy_profile"] == "restricted"

    launch_denied = await unconfigured.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "browser_launch", "arguments": {}},
        }
    )
    assert launch_denied is not None and launch_denied["result"]["isError"] is True
    err = json.loads(launch_denied["result"]["content"][0]["text"])
    assert err["error_code"] == "POLICY_CONFIGURATION_ERROR"

    # Server with locked allowlist blocks unknown args, host expansion, and higher RPS
    locked = DarkwingMCPServer(
        profile="restricted",
        locked_allowed_hosts=["example.com", "*.example.org"],
        default_requests_per_second=1.0,
        default_executable_path=fake_chrome,
    )
    unknown_arg = await locked.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "browser_launch",
                "arguments": {"respect_robots": False},
            },
        }
    )
    assert unknown_arg is not None and unknown_arg["result"]["isError"] is True
    assert json.loads(unknown_arg["result"]["content"][0]["text"])["error_code"] == (
        "UNSUPPORTED_TOOL_ARGUMENT"
    )

    expand = await locked.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "browser_launch",
                "arguments": {"allowed_hosts": ["example.com", "attacker.test"]},
            },
        }
    )
    assert expand is not None and expand["result"]["isError"] is True
    assert json.loads(expand["result"]["content"][0]["text"])["error_code"] == "HOST_NOT_ALLOWED"

    fast_rps = await locked.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "browser_launch",
                "arguments": {"requests_per_second": 5.0},
            },
        }
    )
    assert fast_rps is not None and fast_rps["result"]["isError"] is True
    assert (
        json.loads(fast_rps["result"]["content"][0]["text"])["error_code"]
        == "POLICY_CONFIGURATION_ERROR"
    )


async def test_mcp_non_echoing_fill_consequential_approval_and_redacted_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approvals: list[str] = []
    server = DarkwingMCPServer(
        profile="restricted",
        locked_allowed_hosts=["example.com"],
        action_permissions={"fill_ordinary": "allow"},
        approval_handler=lambda req: approvals.append(req.action) is None and req.origin == "https://example.com/form",
    )

    class _FakeLoc:
        async def fill(self, _value: str) -> None:
            return None

        async def click(self) -> None:
            return None

        async def input_value(self) -> str:
            raise AssertionError("dom_fill must never read or echo input_value")

    class _FakePage:
        target_id = "T-1"
        url = "https://example.com/form?token=secret123"

        async def title(self) -> str:
            return "Form with Bearer supersecret_token_999"

        async def evaluate(self, _expr: str) -> str:
            return "Body with https://example.com/auth?code=otp99"

        def locator(self, _sel: str) -> _FakeLoc:
            return _FakeLoc()

    fake_page = _FakePage()

    async def _fake_resolve(_target_id: Any = None) -> Any:
        return fake_page

    monkeypatch.setattr(server, "_resolve_page", _fake_resolve)

    # 1. dom_fill never echoes filled text
    fill_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "dom_fill",
                "arguments": {"selector": "#email", "value": "secret-email@example.com"},
            },
        }
    )
    assert fill_resp is not None and fill_resp["result"]["isError"] is False
    fill_data = json.loads(fill_resp["result"]["content"][0]["text"])
    assert fill_data == {"status": "filled", "selector": "#email"}
    assert "secret-email@example.com" not in json.dumps(fill_data)

    # 2. page_state redacts tokens and URL query params before serialization
    state_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "page_state", "arguments": {}},
        }
    )
    assert state_resp is not None and state_resp["result"]["isError"] is False
    state_text = state_resp["result"]["content"][0]["text"]
    assert "supersecret_token_999" not in state_text
    assert "otp99" not in state_text
    assert "secret123" not in state_text

    # 3. Consequential click denies when approval_handler returns False
    click_denied = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "dom_click",
                "arguments": {"selector": "#buy", "consequential": True},
            },
        }
    )
    assert click_denied is not None and click_denied["result"]["isError"] is True
    assert (
        json.loads(click_denied["result"]["content"][0]["text"])["error_code"]
        == "APPROVAL_DENIED"
    )
    assert approvals == ["submit_consequential"]

    mcp_events = [e for e in server._policy.audit.events() if e["source"] == "mcp"]
    assert any(e["tool"] == "dom_fill" and e["outcome"] == "success" for e in mcp_events)
    assert any(
        e["tool"] == "dom_click" and e["error_code"] == "APPROVAL_DENIED" for e in mcp_events
    )
