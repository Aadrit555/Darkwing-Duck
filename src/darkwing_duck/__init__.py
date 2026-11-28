"""Darkwing-Duck: a policy-first Playwright automation facade."""

from __future__ import annotations

from .audit import AuditLog, origin_from_url, summarize_audit_file
from .classify import Verdict, classify_response, detect_challenge_markup, parse_retry_after
from .exceptions import (
    AccessDenied,
    ChallengeEncountered,
    DarkwingDuckError,
    HostNotAllowed,
    PolicyViolation,
    RateLimited,
    RobotsDenied,
    RobotsUnavailable,
    ServerFailure,
    UnsupportedScheme,
)
from .policy import Policy

__version__ = "0.1.0"

__all__ = [
    "AccessDenied",
    "AuditLog",
    "ChallengeEncountered",
    "DarkwingDuckError",
    "HostNotAllowed",
    "Policy",
    "PolicyViolation",
    "RateLimited",
    "RobotsDenied",
    "RobotsUnavailable",
    "ServerFailure",
    "UnsupportedScheme",
    "Verdict",
    "__version__",
    "classify_response",
    "detect_challenge_markup",
    "origin_from_url",
    "parse_retry_after",
    "summarize_audit_file",
]
