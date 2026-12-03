"""Unit and subprocess tests for the darkwing-duck diagnostic CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import darkwing_duck.cli as cli_mod
from darkwing_duck.audit import AuditLog
from darkwing_duck.cli import main
from darkwing_duck.mcp_server import DarkwingMCPServer


def test_cli_report_prints_json_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_path = tmp_path / "run.jsonl"
    audit = AuditLog(log_path)
    audit.record("navigation_allowed", origin="https://example.com", verdict="allowed")
    audit.record(
        "navigation_response",
        origin="https://example.com",
        verdict="challenge",
        status=403,
        detail="cf-mitigated: challenge",
    )

    exit_code = main(["report", str(log_path)])
    assert exit_code == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["total_events"] == 2
    assert payload["verdicts"] == {"allowed": 1, "challenge": 1}
    assert any("Challenge" in rec for rec in payload["recommendations"])


def test_cli_report_missing_file_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does-not-exist.jsonl"
    exit_code = main(["report", str(missing)])
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "audit file not found" in captured.err


def test_cli_module_entrypoint_and_script(tmp_path: Path) -> None:
    log_path = tmp_path / "cli.jsonl"
    log_path.write_text(
        json.dumps({"event": "navigation_allowed", "origin": "https://a.com", "verdict": "allowed"})
        + "\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, "-m", "darkwing_duck", "report", str(log_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["total_events"] == 1

    ver = subprocess.run(
        [sys.executable, "-m", "darkwing_duck", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ver.returncode == 0
    assert "0.1.0" in ver.stdout


def test_cli_doctor_reports_found_and_missing_executable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_exe = tmp_path / "chromium"
    fake_exe.write_text("bin", encoding="utf-8")

    ok_code = main(["doctor", "--executable-path", str(fake_exe)])
    assert ok_code == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["status"] == "ok"
    assert ok_payload["chromium_executable"] == str(fake_exe)

    bad_code = main(["doctor", "--executable-path", str(tmp_path / "nope")])
    assert bad_code == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["status"] == "missing_chromium"
    assert bad_payload["error"] is not None


def test_cli_mcp_parses_flags_and_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[DarkwingMCPServer] = []

    async def fake_run(server: DarkwingMCPServer) -> None:
        captured.append(server)

    monkeypatch.setattr(cli_mod, "run_stdio_server", fake_run)
    monkeypatch.setenv("DARKWING_ALLOWED_HOSTS", "example.com, iana.org ")
    monkeypatch.setenv("DARKWING_AUDIT_PATH", str(tmp_path / "env.jsonl"))

    rc = main(
        [
            "mcp",
            "--no-robots",
            "--rps",
            "2.5",
            "--profile",
            "standard",
            "--allow-private-network",
            "--allow-fill",
        ]
    )
    assert rc == 0
    assert len(captured) == 1
    server = captured[0]
    assert server._profile == "standard"
    assert server._locked_allowed_hosts == ("example.com", "iana.org")
    assert server._default_respect_robots is False
    assert server._default_requests_per_second == 2.5
    assert server._default_audit_path == str(tmp_path / "env.jsonl")
    assert server._policy.allow_private_networks_effective is True
    assert server._policy._effective_permissions["fill_ordinary"] == "allow"


def test_cli_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    fake_exe = tmp_path / "fake-chrome"
    fake_exe.write_text("bin", encoding="utf-8")

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "darkwing_doctor", "arguments": {}},
        },
    ]
    payload = "\n".join(json.dumps(item) for item in requests) + "\n"

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "darkwing_duck",
            "mcp",
            "--allowed-host",
            "example.com",
            "--executable-path",
            str(fake_exe),
        ],
        input=payload,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert [msg["id"] for msg in lines] == [1, 2, 3]
    assert lines[0]["result"]["serverInfo"]["name"] == "darkwing-duck"
    tool_names = [tool["name"] for tool in lines[1]["result"]["tools"]]
    assert "page_navigate" in tool_names
    doctor_data = json.loads(lines[2]["result"]["content"][0]["text"])
    assert doctor_data["status"] == "ok"
    assert doctor_data["chromium_executable"] == str(fake_exe)
