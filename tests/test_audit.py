"""Unit tests for audit logging and JSONL report summarization."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from darkwing_duck.audit import AuditLog, origin_from_url, summarize_audit_file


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
