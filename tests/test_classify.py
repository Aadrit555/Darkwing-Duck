"""Unit tests for response classification, Retry-After parsing, and challenge detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from darkwing_duck.classify import classify_response, detect_challenge_markup, parse_retry_after


def test_classify_cloudflare_challenge_header_takes_priority() -> None:
    verdict = classify_response(403, {"CF-Mitigated": "Challenge"})
    assert verdict.kind == "challenge"
    assert verdict.status == 403
    assert "cf-mitigated" in verdict.detail


def test_classify_rate_limited_with_numeric_retry_after() -> None:
    verdict = classify_response(429, {"Retry-After": "17"})
    assert verdict.kind == "rate_limited"
    assert verdict.status == 429
    assert verdict.retry_after == 17.0


def test_classify_rate_limited_without_headers() -> None:
    verdict = classify_response(429)
    assert verdict.kind == "rate_limited"
    assert verdict.status == 429
    assert verdict.retry_after is None


def test_classify_access_denied_401_and_403() -> None:
    for code in (401, 403):
        verdict = classify_response(code, {})
        assert verdict.kind == "access_denied"
        assert verdict.status == code


def test_classify_server_error_5xx() -> None:
    for code in (500, 502, 503, 599):
        verdict = classify_response(code, None)
        assert verdict.kind == "server_error"
        assert verdict.status == code


def test_classify_ok_responses() -> None:
    for code in (200, 302, 404, None):
        verdict = classify_response(code)
        assert verdict.kind == "ok"
        assert verdict.status == code


def test_parse_retry_after_http_date_future_and_past() -> None:
    now = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
    future_hdr = format_datetime(now + timedelta(seconds=45), usegmt=True)
    past_hdr = format_datetime(now - timedelta(seconds=30), usegmt=True)

    assert parse_retry_after(future_hdr, now=now) == 45.0
    assert parse_retry_after(past_hdr, now=now) == 0.0


def test_parse_retry_after_invalid_values() -> None:
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("   ") is None
    assert parse_retry_after("-5") is None
    assert parse_retry_after("nan") is None
    assert parse_retry_after("inf") is None
    assert parse_retry_after("not-a-date") is None


def test_detect_challenge_markup() -> None:
    assert (
        detect_challenge_markup('<div class="cf-chl-widget">Verify you are human</div>')
        == "cf-chl-"
    )
    assert (
        detect_challenge_markup('<script src="https://challenges.cloudflare.com/turnstile.js">')
        == "challenges.cloudflare.com"
    )
    assert detect_challenge_markup('<div class="g-recaptcha"></div>') == "g-recaptcha"
    assert detect_challenge_markup("<html><body><h1>Welcome</h1></body></html>") is None
    assert detect_challenge_markup("") is None
    assert detect_challenge_markup(None) is None
