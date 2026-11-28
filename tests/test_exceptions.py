"""Unit tests for the Darkwing-Duck exception hierarchy."""

from __future__ import annotations

from darkwing_duck.exceptions import (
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


def test_exception_inheritance() -> None:
    for exc_cls in (
        UnsupportedScheme,
        HostNotAllowed,
        RobotsDenied,
        RobotsUnavailable,
    ):
        err = exc_cls("blocked", origin="https://example.com")
        assert isinstance(err, PolicyViolation)
        assert isinstance(err, DarkwingDuckError)
        assert err.origin == "https://example.com"

    for exc_cls in (AccessDenied, RateLimited, ChallengeEncountered, ServerFailure):
        err = exc_cls("failed")
        assert isinstance(err, DarkwingDuckError)
        assert not isinstance(err, PolicyViolation)


def test_response_exception_metadata() -> None:
    rate_limited = RateLimited("Slow down", retry_after=12.5, status=429)
    assert rate_limited.retry_after == 12.5
    assert rate_limited.status == 429
    assert str(rate_limited) == "Slow down"

    challenge = ChallengeEncountered("Blocked", status=403, marker="cf-chl-")
    assert challenge.status == 403
    assert challenge.marker == "cf-chl-"

    denied = AccessDenied("Forbidden", status=403)
    assert denied.status == 403

    server_err = ServerFailure("Bad gateway", status=502)
    assert server_err.status == 502
