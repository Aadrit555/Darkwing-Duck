"""Darkwing-Duck: a policy-first native CDP Chromium automation library."""

from __future__ import annotations

from .async_api import (
    AsyncBrowser,
    AsyncBrowserContext,
    AsyncElementHandle,
    AsyncFrame,
    AsyncKeyboard,
    AsyncLocator,
    AsyncMouse,
    AsyncPage,
)
from .audit import AuditLog, origin_from_url, summarize_audit_file
from .classify import Verdict, classify_response, detect_challenge_markup, parse_retry_after
from .config import LaunchConfig
from .exceptions import (
    AccessDenied,
    BrowserLaunchError,
    CDPError,
    ChallengeEncountered,
    ConnectionClosedError,
    DarkwingDuckError,
    DarkwingTimeoutError,
    ElementNotFoundError,
    HostNotAllowed,
    NavigationError,
    PolicyViolation,
    RateLimited,
    RobotsDenied,
    RobotsUnavailable,
    SelectorError,
    ServerFailure,
    UnsupportedScheme,
)
from .network import RedirectHop, Request, Response
from .policy import Policy
from .sync_api import (
    Browser,
    BrowserContext,
    ElementHandle,
    Frame,
    Keyboard,
    Locator,
    Mouse,
    Page,
)

__version__ = "0.1.0"

__all__ = [
    "AccessDenied",
    "AsyncBrowser",
    "AsyncBrowserContext",
    "AsyncElementHandle",
    "AsyncFrame",
    "AsyncKeyboard",
    "AsyncLocator",
    "AsyncMouse",
    "AsyncPage",
    "AuditLog",
    "Browser",
    "BrowserContext",
    "BrowserLaunchError",
    "CDPError",
    "ChallengeEncountered",
    "ConnectionClosedError",
    "DarkwingDuckError",
    "DarkwingTimeoutError",
    "ElementHandle",
    "ElementNotFoundError",
    "Frame",
    "HostNotAllowed",
    "Keyboard",
    "LaunchConfig",
    "Locator",
    "Mouse",
    "NavigationError",
    "Page",
    "Policy",
    "PolicyViolation",
    "RateLimited",
    "RedirectHop",
    "Request",
    "Response",
    "RobotsDenied",
    "RobotsUnavailable",
    "SelectorError",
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
