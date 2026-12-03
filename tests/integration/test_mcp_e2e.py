"""End-to-end live stdio MCP subprocess test driving real headless Chromium."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class _McpDualServers:
    def __init__(self) -> None:
        self.blocked_hits: list[str] = []
        parent = self

        class BlockedHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                parent.blocked_hits.append(self.path)
                body = b"<h1>Should Not Reach</h1>"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.blocked_srv = ThreadingHTTPServer(("127.0.0.1", 0), BlockedHandler)
        self.blocked_port = int(self.blocked_srv.server_address[1])
        blocked_base = f"http://127.0.0.1:{self.blocked_port}"

        class AllowedHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/redirect-evil":
                    self.send_response(302)
                    self.send_header("Location", f"{blocked_base}/leak")
                    self.end_headers()
                    return
                body = (
                    b"<!doctype html><html><head><title>MCP Lab</title></head><body>"
                    b"<label for='name'>Full Name</label>"
                    b"<input id='name' type='text' />"
                    b"<label for='secret'>Account Password</label>"
                    b"<input id='secret' type='password' value='hidden-pw' />"
                    b"<button id='submit' type='button' "
                    b"onclick=\"setTimeout(()=>{const d=document.createElement('div');"
                    b"d.id='status';d.textContent='Saved';document.body.appendChild(d);},40)\">"
                    b"Submit</button>"
                    b"</body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.allowed_srv = ThreadingHTTPServer(("127.0.0.1", 0), AllowedHandler)
        self.allowed_port = int(self.allowed_srv.server_address[1])
        self._threads = [
            threading.Thread(target=self.blocked_srv.serve_forever, daemon=True),
            threading.Thread(target=self.allowed_srv.serve_forever, daemon=True),
        ]

    def __enter__(self) -> _McpDualServers:
        for t in self._threads:
            t.start()
        return self

    def __exit__(self, *args: object) -> None:
        for srv in (self.allowed_srv, self.blocked_srv):
            srv.shutdown()
            srv.server_close()
        for t in self._threads:
            t.join(timeout=2.0)


def _rpc(
    proc: subprocess.Popen[bytes],
    msg_id: int,
    method: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    req = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
    proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, "MCP server terminated unexpectedly"
    return dict(json.loads(line.decode("utf-8")))


def test_stdio_mcp_live_chromium_end_to_end(
    chromium_executable: Path,
    tmp_path: Path,
) -> None:
    audit_path = tmp_path / "mcp-e2e.jsonl"
    shot_dir = tmp_path / "shots"
    shot_dir.mkdir()

    with _McpDualServers() as servers:
        cmd = [
            sys.executable,
            "-m",
            "darkwing_duck",
            "mcp",
            "--profile",
            "restricted",
            "--allowed-host",
            f"127.0.0.1:{servers.allowed_port}",
            "--allow-private-network",
            "--no-robots",
            "--rps",
            "50",
            "--allow-fill",
            "--audit-path",
            str(audit_path),
            "--screenshot-dir",
            str(shot_dir),
            "--executable-path",
            str(chromium_executable),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            assert init["result"]["serverInfo"]["name"] == "darkwing-duck"
            assert proc.stdin is not None
            notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            proc.stdin.write((json.dumps(notif) + "\n").encode("utf-8"))
            proc.stdin.flush()

            listed = _rpc(proc, 2, "tools/list")
            names = {t["name"] for t in listed["result"]["tools"]}
            expected_tools = {
                "policy_evaluate",
                "page_accessibility",
                "page_screenshot",
                "page_wait",
            }
            assert expected_tools <= names

            # Dry-run policy evaluation before launch
            dry_bad = _rpc(
                proc,
                3,
                "tools/call",
                {
                    "name": "policy_evaluate",
                    "arguments": {
                        "action": "navigate",
                        "destination": f"http://127.0.0.1:{servers.blocked_port}/leak",
                    },
                },
            )
            dry_bad_json = json.loads(dry_bad["result"]["content"][0]["text"])
            assert dry_bad_json["verdict"] == "denied"
            assert dry_bad_json["reason_codes"] == ["HOST_NOT_ALLOWED"]

            launched = _rpc(proc, 4, "tools/call", {"name": "browser_launch", "arguments": {}})
            assert launched["result"]["isError"] is False

            nav = _rpc(
                proc,
                5,
                "tools/call",
                {
                    "name": "page_navigate",
                    "arguments": {"url": f"http://127.0.0.1:{servers.allowed_port}/form"},
                },
            )
            assert nav["result"]["isError"] is False

            # Accessibility snapshot masks sensitive password field value
            ax = _rpc(proc, 6, "tools/call", {"name": "page_accessibility", "arguments": {}})
            assert ax["result"]["isError"] is False
            ax_text = ax["result"]["content"][0]["text"]
            assert "Submit" in ax_text
            assert "hidden-pw" not in ax_text

            # Non-echoing ordinary fill + sensitive fill denial
            fill_ok = _rpc(
                proc,
                7,
                "tools/call",
                {
                    "name": "dom_fill",
                    "arguments": {"selector": "#name", "value": "Ada Lovelace"},
                },
            )
            assert fill_ok["result"]["isError"] is False
            assert "Ada Lovelace" not in fill_ok["result"]["content"][0]["text"]

            fill_pw = _rpc(
                proc,
                8,
                "tools/call",
                {
                    "name": "dom_fill",
                    "arguments": {"selector": "#secret", "value": "pw-attempt"},
                },
            )
            assert fill_pw["result"]["isError"] is True
            assert json.loads(fill_pw["result"]["content"][0]["text"])["error_code"] == (
                "SENSITIVE_DATA_BLOCKED"
            )

            # Click Submit + page_wait for dynamically created #status
            clicked = _rpc(
                proc,
                9,
                "tools/call",
                {"name": "dom_click", "arguments": {"selector": "#submit"}},
            )
            assert clicked["result"]["isError"] is False

            waited = _rpc(
                proc,
                10,
                "tools/call",
                {
                    "name": "page_wait",
                    "arguments": {"selector": "#status", "state": "visible", "timeout_ms": 3000},
                },
            )
            assert waited["result"]["isError"] is False

            # Screenshot returns valid PNG image block + saves scoped file
            shot = _rpc(
                proc,
                11,
                "tools/call",
                {"name": "page_screenshot", "arguments": {"path": "live.png", "full_page": True}},
            )
            assert shot["result"]["isError"] is False
            blocks = shot["result"]["content"]
            assert len(blocks) == 2
            assert blocks[1]["type"] == "image"
            png_bytes = base64.b64decode(blocks[1]["data"])
            assert png_bytes.startswith(b"\x89PNG")
            assert (shot_dir / "live.png").read_bytes() == png_bytes

            # Blocked redirect never hits blocked server
            redir = _rpc(
                proc,
                12,
                "tools/call",
                {
                    "name": "page_navigate",
                    "arguments": {"url": f"http://127.0.0.1:{servers.allowed_port}/redirect-evil"},
                },
            )
            assert redir["result"]["isError"] is True
            assert (
                json.loads(redir["result"]["content"][0]["text"])["error_code"]
                == "HOST_NOT_ALLOWED"
            )
            assert servers.blocked_hits == []

            summary = _rpc(proc, 13, "tools/call", {"name": "audit_summary", "arguments": {}})
            assert summary["result"]["isError"] is False
            closed = _rpc(proc, 14, "tools/call", {"name": "browser_close", "arguments": {}})
            assert closed["result"]["isError"] is False
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.wait(timeout=10)
        assert proc.returncode == 0
        assert audit_path.is_file()
