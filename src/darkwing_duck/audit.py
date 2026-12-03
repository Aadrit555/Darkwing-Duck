"""Structured, privacy-preserving schema v1.0 in-memory and JSON Lines audit logging."""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .exceptions import AuditWriteError
from .security.redaction import Redactor, sanitize_url_summary

AUDIT_SCHEMA_VERSION = "1.0"
_DEFAULT_MAX_IN_MEMORY_EVENTS = 10_000

_RECOMMENDATIONS: tuple[tuple[str, str], ...] = (
    (
        "host_not_allowed",
        "Review Policy(allowed_hosts=...) if the destination host is authorized.",
    ),
    (
        "private_network_blocked",
        "Private, loopback, or metadata IP access was blocked; verify allow_private_networks.",
    ),
    (
        "robots_denied",
        "Navigation disallowed by robots.txt; adjust scope or obtain explicit site permission.",
    ),
    (
        "robots_unavailable",
        "robots.txt could not be fetched under fail-closed mode; verify connectivity or policy.",
    ),
    (
        "rate_limited",
        "Server returned HTTP 429; honor Retry-After and lower Policy(requests_per_second=...).",
    ),
    (
        "access_denied",
        "Server returned HTTP 401/403; verify authorization or request an approved access path.",
    ),
    (
        "challenge",
        "Challenge signal detected; stop automation and arrange manual review or API access.",
    ),
    (
        "server_error",
        "Target returned HTTP 5xx; back off and verify destination service health.",
    ),
    (
        "approval_required",
        "Consequential action requires explicit operator approval handler or grant.",
    ),
    (
        "sensitive_data_blocked",
        "Sensitive field access was blocked by policy; inspect sensitive-data rules.",
    ),
)


def origin_from_url(url: str) -> str:
    """Return a sanitized origin (scheme://host[:port]) without path, query, or credentials."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if not parsed.scheme:
        return ""
    return sanitize_url_summary(url)


def _build_recommendations(verdicts: Mapping[str, int], total_events: int) -> list[str]:
    if total_events == 0:
        return ["No audit events recorded."]

    recs = [
        message
        for verdict_key, message in _RECOMMENDATIONS
        if verdicts.get(verdict_key, 0) > 0
    ]
    if not recs:
        return ["No policy blocks or server refusal signals recorded."]
    return recs


def _aggregate_events(
    events: Iterable[Mapping[str, Any]],
) -> tuple[int, dict[str, int], dict[str, int]]:
    event_counts: Counter[str] = Counter()
    verdict_counts: Counter[str] = Counter()
    total = 0

    for item in events:
        total += 1
        event_name = item.get("event")
        if isinstance(event_name, str) and event_name:
            event_counts[event_name] += 1
        verdict = item.get("verdict") or item.get("policy_verdict")
        if isinstance(verdict, str) and verdict:
            verdict_counts[verdict] += 1

    return total, dict(sorted(event_counts.items())), dict(sorted(verdict_counts.items()))


def _parse_iso_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class AuditLog:
    """Collects redacted schema-v1.0 audit events in bounded memory and optional JSONL."""

    def __init__(
        self,
        audit_path: str | Path | None = None,
        *,
        run_id: str | None = None,
        redactor: Redactor | None = None,
        max_events: int = _DEFAULT_MAX_IN_MEMORY_EVENTS,
        fail_on_write_error: bool = True,
    ) -> None:
        if max_events <= 0:
            raise ValueError("max_events must be a positive integer")
        self.audit_path: Path | None = Path(audit_path) if audit_path is not None else None
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        self.redactor = redactor if redactor is not None else Redactor()
        self.max_events = max_events
        self.fail_on_write_error = fail_on_write_error

        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._write_errors = 0

    @property
    def write_errors(self) -> int:
        with self._lock:
            return self._write_errors

    def record(
        self,
        event: str,
        *,
        origin: str = "",
        verdict: str | None = None,
        status: int | None = None,
        detail: str = "",
        retry_after_seconds: float | None = None,
        session_id: str | None = None,
        target_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
        action: str | None = None,
        policy_verdict: str | None = None,
        reason_codes: Sequence[str] = (),
        outcome: str | None = None,
        duration_ms: float | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Redact, record in memory, and persist a structured schema-v1.0 audit event."""
        red_origin, orig_redacted = self.redactor.redact_text(origin_from_url(origin) or origin)
        red_detail, detail_redacted = self.redactor.redact_text(detail)
        effective_policy_verdict = policy_verdict if policy_verdict is not None else verdict
        effective_status = status
        effective_outcome = outcome

        entry: dict[str, Any] = {
            "schema_version": AUDIT_SCHEMA_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "session_id": session_id,
            "target_id": target_id,
            "source": source,
            "tool": tool,
            "action": action,
            "event": event,
            "origin": red_origin,
            "verdict": verdict,
            "policy_verdict": effective_policy_verdict,
            "reason_codes": list(reason_codes),
            "status": effective_status,
            "outcome": effective_outcome,
            "duration_ms": round(duration_ms, 3) if duration_ms is not None else None,
            "error_code": error_code,
            "detail": red_detail,
            "retry_after_seconds": retry_after_seconds,
            "redacted": bool(orig_redacted or detail_redacted),
        }
        line = json.dumps(entry) + "\n"

        with self._lock:
            if self.audit_path is not None:
                try:
                    existed = self.audit_path.exists()
                    self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.audit_path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                    if not existed:
                        os.chmod(self.audit_path, 0o600)
                except OSError as exc:
                    self._write_errors += 1
                    if self.fail_on_write_error:
                        raise AuditWriteError(
                            f"Failed to write audit log {self.audit_path}: {exc}"
                        ) from exc
            self._events.append(entry)
        return dict(entry)

    def events(
        self,
        *,
        run_id: str | None = None,
        session_id: str | None = None,
        action: str | None = None,
        verdict: str | None = None,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return filtered snapshot copies of in-memory audit events."""
        since_dt = _parse_iso_dt(since)
        until_dt = _parse_iso_dt(until)
        with self._lock:
            snapshot = list(self._events)

        results: list[dict[str, Any]] = []
        for item in snapshot:
            if run_id is not None and item.get("run_id") != run_id:
                continue
            if session_id is not None and item.get("session_id") != session_id:
                continue
            if action is not None and item.get("action") != action:
                continue
            if verdict is not None and item.get("verdict") != verdict:
                continue
            if since_dt is not None or until_dt is not None:
                ts_raw = item.get("timestamp")
                ts_dt = _parse_iso_dt(ts_raw) if isinstance(ts_raw, str) else None
                if ts_dt is None:
                    continue
                if since_dt is not None and ts_dt < since_dt:
                    continue
                if until_dt is not None and ts_dt > until_dt:
                    continue
            results.append(dict(item))
        return results

    def export_jsonl(self, destination: str | Path, **filters: Any) -> int:
        """Export filtered audit events to a JSONL file and return record count."""
        rows = self.events(**filters)
        out_path = Path(destination)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")
        return len(rows)

    def summary(self) -> dict[str, Any]:
        """Return schema version, run metadata, counts by event/verdict, and audit path."""
        with self._lock:
            snapshot = list(self._events)
            errors = self._write_errors
        total, events_by_type, verdicts = _aggregate_events(snapshot)
        return {
            "schema_version": AUDIT_SCHEMA_VERSION,
            "run_id": self.run_id,
            "audit_path": str(self.audit_path) if self.audit_path is not None else None,
            "total_events": total,
            "write_errors": errors,
            "events_by_type": events_by_type,
            "verdicts": verdicts,
        }


def summarize_audit_file(path: str | Path) -> dict[str, Any]:
    """Read a JSON Lines audit file, skipping malformed lines, and return summary & advice."""
    audit_file = Path(path)
    parsed_events: list[Mapping[str, Any]] = []
    malformed_lines = 0
    origins: set[str] = set()
    actions: Counter[str] = Counter()
    error_codes: Counter[str] = Counter()
    max_retry_after: float | None = None

    with audit_file.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                malformed_lines += 1
                continue
            if not isinstance(payload, dict):
                malformed_lines += 1
                continue
            parsed_events.append(payload)
            origin = payload.get("origin")
            if isinstance(origin, str) and origin:
                origins.add(origin)
            act = payload.get("action")
            if isinstance(act, str) and act:
                actions[act] += 1
            err_code = payload.get("error_code")
            if isinstance(err_code, str) and err_code:
                error_codes[err_code] += 1
            retry_after = payload.get("retry_after_seconds")
            if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                val = float(retry_after)
                max_retry_after = val if max_retry_after is None else max(max_retry_after, val)

    total, events_by_type, verdicts = _aggregate_events(parsed_events)
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "audit_path": str(audit_file),
        "total_events": total,
        "malformed_lines": malformed_lines,
        "events_by_type": events_by_type,
        "verdicts": verdicts,
        "actions": dict(sorted(actions.items())),
        "error_codes": dict(sorted(error_codes.items())),
        "origins": sorted(origins),
        "max_retry_after_seconds": max_retry_after,
        "recommendations": _build_recommendations(verdicts, total),
    }
