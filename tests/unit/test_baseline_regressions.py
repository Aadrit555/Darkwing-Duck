"""Milestone 0 baseline regression tests locking core public contracts before refactor."""

from __future__ import annotations

from pathlib import Path

import darkwing_duck
from darkwing_duck import (
    AccessDenied,
    AsyncBrowser,
    AuditLog,
    Browser,
    ChallengeEncountered,
    HostNotAllowed,
    LaunchConfig,
    Policy,
    RateLimited,
    RobotsDenied,
    RobotsUnavailable,
    UnsupportedScheme,
)
from darkwing_duck.audit import origin_from_url
from darkwing_duck.classify import classify_response


def test_public_exports_and_audit_origin_sanitization(tmp_path: Path) -> None:
    for sym in (
        Browser,
        AsyncBrowser,
        Policy,
        LaunchConfig,
        AuditLog,
        HostNotAllowed,
        RobotsDenied,
        RobotsUnavailable,
        UnsupportedScheme,
        ChallengeEncountered,
        RateLimited,
        AccessDenied,
    ):
        assert hasattr(darkwing_duck, sym.__name__)

    sanitized = origin_from_url("https://user:secret@sub.example.com:8443/path?token=xyz#frag")
    assert sanitized == "https://sub.example.com:8443"
    assert "secret" not in sanitized
    assert "token" not in sanitized

    audit = AuditLog(tmp_path / "baseline.jsonl")
    audit.record("navigation_allowed", origin=sanitized, verdict="allowed")
    assert audit.summary()["total_events"] == 1
    assert classify_response(429, {"Retry-After": "15"}).retry_after == 15.0
