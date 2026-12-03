"""Unit tests for audit logging and JSONL report summarization."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from darkwing_duck.audit import (
    AUDIT_SCHEMA_VERSION,
    AuditLog,
    origin_from_url,
    summarize_audit_file,
)
from darkwing_duck.exceptions import AuditWriteError
from darkwing_duck.security import REDACTED, Redactor


def test_origin_from_url_strips_sensitive_components() -> None:
    assert (
        origin_from_url("https://user:secret@Example.COM:8443/private/path?token=xyz#sec")
        == "https://example.com:8443"
    )
    assert origin_from_url("http://example.com/search?q=secret") == "http://example.com"
    assert origin_from_url("data:text/html,<script>secret</script>") == "data://"
    assert origin_from_url("not a valid url") == ""


def test_audit_log_in_memory_and_jsonl(tmp_path: Path) -> None:
    log_path = tmp_path / "nested" / "audit.jsonl"
    audit = AuditLog(audit_path=log_path)

    audit.record("navigation_allowed", origin="https://example.com", verdict="allowed")
    audit.record(
        "navigation_response",
        origin="https://example.com",
        verdict="rate_limited",
        status=429,
        detail="HTTP 429 rate limited",
        retry_after_seconds=30.0,
    )

    events = audit.events()
    assert len(events) == 2
    # Mutating returned snapshot must not affect internal log
    events[0]["event"] = "mutated"
    assert audit.events()[0]["event"] == "navigation_allowed"

    summary = audit.summary()
    assert summary["total_events"] == 2
    assert summary["events_by_type"] == {"navigation_allowed": 1, "navigation_response": 1}
    assert summary["verdicts"] == {"allowed": 1, "rate_limited": 1}
    assert summary["audit_path"] == str(log_path)

    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    second = json.loads(lines[1])
    assert second["status"] == 429
    assert second["retry_after_seconds"] == 30.0


def test_audit_log_thread_safety(tmp_path: Path) -> None:
    log_path = tmp_path / "concurrent.jsonl"
    audit = AuditLog(audit_path=log_path)

    def worker(idx: int) -> None:
        for step in range(10):
            audit.record(
                "navigation_allowed",
                origin=f"https://host{idx}.example.com",
                verdict="allowed",
                detail=f"step={step}",
            )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert audit.summary()["total_events"] == 40
    report = summarize_audit_file(log_path)
    assert report["total_events"] == 40
    assert report["malformed_lines"] == 0


def test_summarize_audit_file_skips_malformed_and_builds_recommendations(tmp_path: Path) -> None:
    log_path = tmp_path / "mixed.jsonl"
    log_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "event": "navigation_blocked",
                        "origin": "https://blocked.example.com",
                        "verdict": "host_not_allowed",
                    }
                ),
                "{bad-json",
                json.dumps(["not", "a", "dict"]),
                "",
                json.dumps(
                    {
                        "event": "navigation_response",
                        "origin": "https://api.example.com",
                        "verdict": "challenge",
                        "status": 403,
                    }
                ),
                json.dumps(
                    {
                        "event": "navigation_response",
                        "origin": "https://api.example.com",
                        "verdict": "rate_limited",
                        "status": 429,
                        "retry_after_seconds": 15.0,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    report = summarize_audit_file(log_path)
    assert report["total_events"] == 3
    assert report["malformed_lines"] == 2
    assert report["events_by_type"] == {
        "navigation_blocked": 1,
        "navigation_response": 2,
    }
    assert report["verdicts"] == {
        "challenge": 1,
        "host_not_allowed": 1,
        "rate_limited": 1,
    }
    assert report["origins"] == ["https://api.example.com", "https://blocked.example.com"]
    assert report["max_retry_after_seconds"] == 15.0
    recs_text = " ".join(report["recommendations"])
    assert "allowed_hosts" in recs_text
    assert "Retry-After" in recs_text
    assert "Challenge" in recs_text


def test_audit_schema_v1_filtering_redaction_and_fail_closed_write(tmp_path: Path) -> None:
    redactor = Redactor()
    redactor.register_secret("top-secret-pw")
    log_path = tmp_path / "v1.jsonl"
    audit = AuditLog(log_path, run_id="run_test_1", redactor=redactor, max_events=5)

    entry = audit.record(
        "tool_call",
        origin="https://user:pass@example.com/path?token=abc",
        verdict="allowed",
        source="mcp",
        tool="dom_fill",
        action="fill_ordinary",
        session_id="S1",
        target_id="T1",
        reason_codes=["ACTION_PERMITTED"],
        outcome="success",
        duration_ms=12.3456,
        detail="filled value top-secret-pw",
    )
    assert entry["schema_version"] == AUDIT_SCHEMA_VERSION
    assert entry["run_id"] == "run_test_1"
    assert entry["origin"] == "https://example.com"
    assert "top-secret-pw" not in entry["detail"]
    assert REDACTED in entry["detail"]
    assert entry["redacted"] is True
    assert entry["duration_ms"] == 12.346

    audit.record(
        "tool_call",
        origin="https://other.example.com",
        verdict="host_not_allowed",
        action="navigate",
        session_id="S2",
        error_code="HOST_NOT_ALLOWED",
    )
    assert len(audit.events(session_id="S1", action="fill_ordinary")) == 1
    assert len(audit.events(verdict="host_not_allowed")) == 1

    exported = tmp_path / "export.jsonl"
    assert audit.export_jsonl(exported, verdict="allowed") == 1
    assert len(exported.read_text(encoding="utf-8").strip().splitlines()) == 1

    # Fail closed on unwritable path (directory cannot be opened as a file)
    bad_dir = tmp_path / "not_a_file"
    bad_dir.mkdir()
    strict_audit = AuditLog(bad_dir, fail_on_write_error=True)
    with pytest.raises(AuditWriteError):
        strict_audit.record("navigation_allowed", origin="https://example.com", verdict="allowed")

    degraded = AuditLog(bad_dir, fail_on_write_error=False)
    degraded.record("navigation_allowed", origin="https://example.com", verdict="allowed")
    assert degraded.write_errors == 1
    assert degraded.summary()["write_errors"] == 1
