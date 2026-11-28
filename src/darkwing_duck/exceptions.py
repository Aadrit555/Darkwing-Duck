"""Typed exception hierarchy for Darkwing-Duck policy and response failures."""

from __future__ import annotations


class DarkwingDuckError(Exception):
    """Base exception for all errors raised by Darkwing-Duck."""


class PolicyViolation(DarkwingDuckError):
    """Base exception for navigations rejected by local policy."""

    def __init__(self, message: str, *, origin: str | None = None) -> None:
        super().__init__(message)
        self.origin = origin


class UnsupportedScheme(PolicyViolation):
    """Raised when a navigation URL is not an absolute HTTP or HTTPS URL."""


class HostNotAllowed(PolicyViolation):
    """Raised when a target hostname is not permitted by configured allowed_hosts."""


class RobotsDenied(PolicyViolation):
    """Raised when a site's robots.txt disallows navigation for the configured agent."""


class RobotsUnavailable(PolicyViolation):
    """Raised when robots.txt cannot be fetched and fail-closed mode is active."""


class AccessDenied(DarkwingDuckError):
    """Raised when a navigation receives HTTP 401 or 403 without a challenge signal."""

    def __init__(self, message: str = "Access denied", *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimited(DarkwingDuckError):
    """Raised when a navigation receives HTTP 429 Too Many Requests."""

    def __init__(
        self,
        message: str = "Rate limited",
        *,
        retry_after: float | None = None,
        status: int | None = 429,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.status = status


class ChallengeEncountered(DarkwingDuckError):
    """Raised when an explicit challenge header or challenge markup is detected."""

    def __init__(
        self,
        message: str = "Challenge encountered",
        *,
        status: int | None = None,
        marker: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.marker = marker


class ServerFailure(DarkwingDuckError):
    """Raised when a navigation receives an HTTP 5xx server error."""

    def __init__(
        self,
        message: str = "Server failure",
        *,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status


class BrowserLaunchError(DarkwingDuckError):
    """Raised when Chromium cannot be located, launched, or discovered over CDP."""


class ConnectionClosedError(DarkwingDuckError):
    """Raised when a CDP WebSocket connection or target session closes unexpectedly."""


class CDPError(DarkwingDuckError):
    """Raised when Chromium returns a protocol-level JSON-RPC error response."""

    def __init__(
        self,
        message: str,
        *,
        code: int = -1,
        method: str = "",
        data: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.method = method
        self.data = data


class NavigationError(DarkwingDuckError):
    """Raised when a page navigation fails at the browser or network transport layer."""

    def __init__(
        self,
        message: str,
        *,
        url: str | None = None,
        error_text: str | None = None,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.error_text = error_text


class DarkwingTimeoutError(DarkwingDuckError, TimeoutError):
    """Raised when a CDP command, navigation, or element wait exceeds its timeout."""


class SelectorError(DarkwingDuckError):
    """Raised when a CSS selector is empty, invalid, or cannot be evaluated."""


class ElementNotFoundError(DarkwingDuckError):
    """Raised when an expected DOM element is missing or detached."""
