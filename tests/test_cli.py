"""Unit and subprocess tests for the darkwing-duck diagnostic CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from darkwing_duck.audit import AuditLog
from darkwing_duck.cli import main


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
