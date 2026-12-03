"""Unit and subprocess tests for the darkwing-duck diagnostic CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import darkwing_duck.cli as cli_mod
from darkwing_duck import __version__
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
    assert __version__ in ver.stdout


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


def test_cli_doctor_policy_audit_cdp_probe_and_redacted_bundle(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio
    import threading
    import zipfile

    from websockets.asyncio.server import ServerConnection, serve

    fake_exe = tmp_path / "chrome-bin"
    fake_exe.write_text("bin", encoding="utf-8")
    audit_path = tmp_path / "audit.jsonl"

    ready_container: dict[str, int] = {}
    stop_box: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}
    started = threading.Event()

    def _run_ws() -> None:
        async def _handler(ws: ServerConnection) -> None:
            async for raw in ws:
                req = json.loads(raw)
                await ws.send(
                    json.dumps({"id": req["id"], "result": {"product": "Chrome/158.0"}})
                )

        async def _main() -> None:
            stop_ev = asyncio.Event()
            stop_box["ev"] = (asyncio.get_running_loop(), stop_ev)
            async with serve(_handler, "127.0.0.1", 0) as srv:
                ready_container["port"] = srv.sockets[0].getsockname()[1]
                started.set()
                await stop_ev.wait()

        asyncio.run(_main())

    t = threading.Thread(target=_run_ws, daemon=True)
    t.start()
    assert started.wait(timeout=3.0)

    try:
        rc = main(
            [
                "doctor",
                "--executable-path",
                str(fake_exe),
                "--profile",
                "restricted",
                "--allowed-host",
                "example.com",
                "--audit-path",
                str(audit_path),
                "--cdp-url",
                f"ws://127.0.0.1:{ready_container['port']}/devtools/browser/1?token=supersecret",
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "supersecret" not in out
        doc = json.loads(out)
        assert doc["policy"]["ready"] is True
        assert doc["audit"]["writable"] is True
        assert doc["cdp_probe"]["reachable"] is True
        assert doc["cdp_probe"]["product"] == "Chrome/158.0"

        bad_rc = main(["doctor", "--executable-path", str(fake_exe), "--profile", "restricted"])
        assert bad_rc == 1
        bad_doc = json.loads(capsys.readouterr().out)
        assert bad_doc["policy"]["ready"] is False
    finally:
        loop, stop_ev = stop_box["ev"]
        loop.call_soon_threadsafe(stop_ev.set)
        t.join(timeout=2.0)

    # Create audit file with a sensitive detail and generate redacted bundle
    audit_path.write_text(
        json.dumps(
            {
                "event": "navigation_allowed",
                "origin": "https://example.com",
                "detail": "Bearer sk_live_secret_token_99999",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    bundle_zip = tmp_path / "diag.zip"
    b_rc = main(["bundle", str(audit_path), "-o", str(bundle_zip)])
    assert b_rc == 0
    b_out = json.loads(capsys.readouterr().out)
    assert b_out["redacted"] is True
    assert b_out["events_included"] == 1

    with zipfile.ZipFile(bundle_zip) as zf:
        names = set(zf.namelist())
        assert {"diagnostics.json", "summary.json", "audit_redacted.jsonl"} == names
        redacted_audit = zf.read("audit_redacted.jsonl").decode("utf-8")
        assert "sk_live_secret_token_99999" not in redacted_audit
