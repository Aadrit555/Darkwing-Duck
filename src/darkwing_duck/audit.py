"""Privacy-preserving in-memory and JSON Lines audit logging."""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_RECOMMENDATIONS: tuple[tuple[str, str], ...] = (
    (
        "host_not_allowed",
        "Review Policy(allowed_hosts=...) if the destination host is authorized.",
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
)


def origin_from_url(url: str) -> str:
    """Return a sanitized origin (scheme://host[:port]) without path, query, or credentials."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""

    scheme = parsed.scheme.lower()
    if not scheme:
        return ""

    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return f"{scheme}://"

    if not hostname:
        return f"{scheme}://"

    host = hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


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
        verdict = item.get("verdict")
        if isinstance(verdict, str) and verdict:
            verdict_counts[verdict] += 1

    return total, dict(sorted(event_counts.items())), dict(sorted(verdict_counts.items()))


class AuditLog:
    """Collects sanitized navigation and response events in memory and optional JSONL."""

    def __init__(self, audit_path: str | Path | None = None) -> None:
        self.audit_path: Path | None = Path(audit_path) if audit_path is not None else None
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []

    def record(
        self,
        event: str,
        *,
        origin: str = "",
        verdict: str | None = None,
        status: int | None = None,
        detail: str = "",
        retry_after_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Record a single sanitized audit event and persist it if audit_path is configured."""
        entry: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "origin": origin,
            "verdict": verdict,
            "status": status,
            "detail": detail,
            "retry_after_seconds": retry_after_seconds,
        }
        line = json.dumps(entry) + "\n"
        with self._lock:
            self._events.append(entry)
            if self.audit_path is not None:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self.audit_path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
        return dict(entry)

    def events(self) -> list[dict[str, Any]]:
        """Return a snapshot copy of all in-memory audit events."""
        with self._lock:
            return [dict(item) for item in self._events]

    def summary(self) -> dict[str, Any]:
        """Return counts by event and verdict along with the configured audit file path."""
        with self._lock:
            snapshot = list(self._events)
        total, events_by_type, verdicts = _aggregate_events(snapshot)
        return {
            "audit_path": str(self.audit_path) if self.audit_path is not None else None,
            "total_events": total,
            "events_by_type": events_by_type,
            "verdicts": verdicts,
        }


def summarize_audit_file(path: str | Path) -> dict[str, Any]:
    """Read a JSON Lines audit file, skipping malformed lines, and return summary & advice."""
    audit_file = Path(path)
    parsed_events: list[Mapping[str, Any]] = []
    malformed_lines = 0
    origins: set[str] = set()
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
            retry_after = payload.get("retry_after_seconds")
            if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                val = float(retry_after)
                max_retry_after = val if max_retry_after is None else max(max_retry_after, val)

    total, events_by_type, verdicts = _aggregate_events(parsed_events)
    return {
        "audit_path": str(audit_file),
        "total_events": total,
        "malformed_lines": malformed_lines,
        "events_by_type": events_by_type,
        "verdicts": verdicts,
        "origins": sorted(origins),
        "max_retry_after_seconds": max_retry_after,
        "recommendations": _build_recommendations(verdicts, total),
    }
