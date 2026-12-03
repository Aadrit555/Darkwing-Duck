"""Typed exception hierarchy for Darkwing-Duck policy and response failures."""

from __future__ import annotations


class DarkwingDuckError(Exception):
    """Base exception for all errors raised by Darkwing-Duck."""

    error_code: str = "DARKWING_ERROR"


class PolicyViolation(DarkwingDuckError):
    """Base exception for navigations or actions rejected by local policy."""

    error_code: str = "POLICY_VIOLATION"

    def __init__(
        self,
        message: str,
        *,
        origin: str | None = None,
        reason_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.origin = origin
        if reason_code is not None:
            self.error_code = reason_code


class UnsupportedScheme(PolicyViolation):
    """Raised when a navigation URL is not an absolute HTTP or HTTPS URL."""

    error_code: str = "UNSUPPORTED_SCHEME"


class HostNotAllowed(PolicyViolation):
    """Raised when a target hostname is not permitted by configured allowed_hosts."""

    error_code: str = "HOST_NOT_ALLOWED"


class PrivateNetworkBlocked(PolicyViolation):
    """Raised when a target IP or resolved DNS address is private, loopback, or metadata."""

    error_code: str = "PRIVATE_NETWORK_BLOCKED"


class RobotsDenied(PolicyViolation):
    """Raised when a site's robots.txt disallows navigation for the configured agent."""

    error_code: str = "ROBOTS_DENIED"


class RobotsUnavailable(PolicyViolation):
    """Raised when robots.txt cannot be fetched and fail-closed mode is active."""

    error_code: str = "ROBOTS_UNAVAILABLE"


class ActionNotAllowed(PolicyViolation):
    """Raised when an action category is disallowed under the active PolicyProfile."""

    error_code: str = "ACTION_NOT_ALLOWED"


class ApprovalRequiredError(PolicyViolation):
    """Raised when a consequential action requires explicit operator approval."""

    error_code: str = "APPROVAL_REQUIRED"


class SensitiveDataBlockedError(PolicyViolation):
    """Raised when reading, returning, or automating a sensitive field is blocked."""

    error_code: str = "SENSITIVE_DATA_BLOCKED"


class PolicyConfigurationError(PolicyViolation):
    """Raised when policy configuration is missing required fields (e.g. Restricted allowlist)."""

    error_code: str = "POLICY_CONFIGURATION_ERROR"


class AccessDenied(DarkwingDuckError):
    """Raised when a navigation receives HTTP 401 or 403 without a challenge signal."""

    error_code: str = "ACCESS_DENIED"

    def __init__(self, message: str = "Access denied", *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimited(DarkwingDuckError):
    """Raised when a navigation receives HTTP 429 Too Many Requests."""

    error_code: str = "RATE_LIMITED"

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

    error_code: str = "CHALLENGE_ENCOUNTERED"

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

    error_code: str = "SERVER_FAILURE"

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

    error_code: str = "BROWSER_LAUNCH_ERROR"


class ConnectionClosedError(DarkwingDuckError):
    """Raised when a CDP WebSocket connection or target session closes unexpectedly."""

    error_code: str = "CONNECTION_CLOSED"


class CDPError(DarkwingDuckError):
    """Raised when Chromium returns a protocol-level JSON-RPC error response."""

    error_code: str = "CDP_ERROR"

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

    error_code: str = "NAVIGATION_ERROR"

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

    error_code: str = "TIMEOUT"


class SelectorError(DarkwingDuckError):
    """Raised when a CSS or semantic selector is empty, invalid, or ambiguous."""

    error_code: str = "SELECTOR_ERROR"


class ElementNotFoundError(DarkwingDuckError):
    """Raised when an expected DOM element is missing or detached."""

    error_code: str = "ELEMENT_NOT_FOUND"


class ResourceLimitError(DarkwingDuckError):
    """Raised when configured context, page, output, or queue bounds are exceeded."""

    error_code: str = "RESOURCE_LIMIT_EXCEEDED"


class AuditWriteError(DarkwingDuckError):
    """Raised when mandatory audit log persistence fails in fail-closed mode."""

    error_code: str = "AUDIT_WRITE_FAILED"
