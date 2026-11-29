"""Unit tests for the Darkwing-Duck MCP stdio JSON-RPC server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from darkwing_duck.exceptions import HostNotAllowed
from darkwing_duck.mcp_server import DarkwingMCPServer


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
