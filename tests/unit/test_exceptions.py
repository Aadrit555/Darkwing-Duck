"""Unit tests for the Darkwing-Duck exception hierarchy."""

from __future__ import annotations

from darkwing_duck.exceptions import (
    AccessDenied,
    ActionNotAllowed,
    ApprovalRequiredError,
    AuditWriteError,
    BrowserLaunchError,
    CDPError,
    ChallengeEncountered,
    ConnectionClosedError,
    DarkwingDuckError,
    DarkwingTimeoutError,
    ElementNotFoundError,
    HostNotAllowed,
    NavigationError,
    PolicyConfigurationError,
    PolicyViolation,
    PrivateNetworkBlocked,
    RateLimited,
    ResourceLimitError,
    RobotsDenied,
    RobotsUnavailable,
    SelectorError,
    SensitiveDataBlockedError,
    ServerFailure,
    UnsupportedScheme,
)


def test_exception_inheritance() -> None:
    for exc_cls in (
        UnsupportedScheme,
        HostNotAllowed,
        PrivateNetworkBlocked,
        RobotsDenied,
        RobotsUnavailable,
        ActionNotAllowed,
        ApprovalRequiredError,
        SensitiveDataBlockedError,
        PolicyConfigurationError,
    ):
        err = exc_cls("blocked", origin="https://example.com")
        assert isinstance(err, PolicyViolation)
        assert isinstance(err, DarkwingDuckError)
        assert err.origin == "https://example.com"
        assert err.error_code

    custom = PolicyViolation(
        "custom denial",
        origin="https://example.com",
        reason_code="CUSTOM_DENY",
    )
    assert custom.error_code == "CUSTOM_DENY"

    for exc_cls in (AccessDenied, RateLimited, ChallengeEncountered, ServerFailure):
        err = exc_cls("failed")
        assert isinstance(err, DarkwingDuckError)
        assert not isinstance(err, PolicyViolation)
        assert err.error_code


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

    cdp_err = CDPError("No node", code=-32000, method="DOM.querySelector", data="missing")
    assert isinstance(cdp_err, DarkwingDuckError)
    assert cdp_err.code == -32000
    assert cdp_err.method == "DOM.querySelector"
    assert cdp_err.data == "missing"

    nav_err = NavigationError("Aborted", url="https://example.com", error_text="net::ERR_ABORTED")
    assert isinstance(nav_err, DarkwingDuckError)
    assert nav_err.url == "https://example.com"
    assert nav_err.error_text == "net::ERR_ABORTED"

    timeout_err = DarkwingTimeoutError("Timed out")
    assert isinstance(timeout_err, DarkwingDuckError)
    assert isinstance(timeout_err, TimeoutError)

    for cls in (
        BrowserLaunchError,
        ConnectionClosedError,
        SelectorError,
        ElementNotFoundError,
        ResourceLimitError,
        AuditWriteError,
    ):
        err = cls("boom")
        assert isinstance(err, DarkwingDuckError)
        assert err.error_code
