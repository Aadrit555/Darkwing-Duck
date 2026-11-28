"""HTTP response classification, Retry-After parsing, and challenge markup detection."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

_CHALLENGE_MARKERS: tuple[str, ...] = (
    "cf-chl-",
    "cf_chl_",
    "challenges.cloudflare.com",
    "checking your browser",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "arkoselabs",
    "px-captcha",
    "datadome",
)


@dataclass(frozen=True)
class Verdict:
    """Classification outcome for an inspected navigation response."""

    kind: str
    status: int | None = None
    retry_after: float | None = None
    detail: str = ""


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse an HTTP Retry-After header (delta-seconds or HTTP-date) into seconds."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None

    try:
        seconds = float(stripped)
    except ValueError:
        seconds = math.nan

    if math.isfinite(seconds):
        return None if seconds < 0 else seconds

    # Non-numeric finite float rejected above (e.g., "nan" / "inf") should not hit date parsing
    if stripped.lower() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
        return None

    try:
        dt = parsedate_to_datetime(stripped)
    except (TypeError, ValueError, IndexError):
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    ref = now if now is not None else datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    return max(0.0, (dt - ref).total_seconds())


def classify_response(
    status: int | None,
    headers: Mapping[str, str] | None = None,
) -> Verdict:
    """Classify an HTTP response status and headers into a Verdict."""
    normalized = {str(k).lower(): str(v) for k, v in headers.items()} if headers else {}

    cf_mitigated = normalized.get("cf-mitigated", "").strip().lower()
    if cf_mitigated == "challenge":
        return Verdict(
            kind="challenge",
            status=status,
            detail="cf-mitigated: challenge",
        )

    if status == 429:
        retry_after = parse_retry_after(normalized.get("retry-after"))
        return Verdict(
            kind="rate_limited",
            status=429,
            retry_after=retry_after,
            detail="HTTP 429 rate limited",
        )

    if status in (401, 403):
        return Verdict(
            kind="access_denied",
            status=status,
            detail=f"HTTP {status} access denied",
        )

    if status is not None and 500 <= status <= 599:
        return Verdict(
            kind="server_error",
            status=status,
            detail=f"HTTP {status} server error",
        )

    return Verdict(kind="ok", status=status)


def detect_challenge_markup(html: str | None) -> str | None:
    """Scan HTML markup for known challenge provider markers and return the first match."""
    if not html:
        return None
    lowered = html.lower()
    for marker in _CHALLENGE_MARKERS:
        if marker in lowered:
            return marker
    return None
