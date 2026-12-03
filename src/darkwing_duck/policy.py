"""Navigation policy enforcement: URL validation, host allowlists, robots.txt, and pacing."""

from __future__ import annotations

import math
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import certifi

from .audit import AuditLog, origin_from_url
from .exceptions import (
    HostNotAllowed,
    PolicyViolation,
    RobotsDenied,
    RobotsUnavailable,
    UnsupportedScheme,
)

_SUPPORTED_SCHEMES = frozenset({"http", "https"})
_ROBOTS_ERROR_MODES = frozenset({"deny", "allow"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_URLOPEN = urllib.request.urlopen


def _open_robots_url(request: urllib.request.Request, timeout: float) -> Any:
    host = (urlsplit(request.full_url).hostname or "").strip("[]").lower()
    ctx = (
        ssl.create_default_context(cafile=certifi.where())
        if request.full_url.startswith("https://")
        else None
    )
    if host in _LOOPBACK_HOSTS and urllib.request.urlopen is _DEFAULT_URLOPEN:
        handlers: list[Any] = [urllib.request.ProxyHandler({})]
        if ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        return urllib.request.build_opener(*handlers).open(request, timeout=timeout)
    if ctx is not None:
        try:
            return urllib.request.urlopen(request, timeout=timeout, context=ctx)
        except TypeError:
            return urllib.request.urlopen(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


def _validate_positive_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return numeric


def _validate_non_negative_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return numeric


@dataclass
class Policy:
    """Declarative policy governing browser navigation, pacing, and audit logging."""

    allowed_hosts: Sequence[str] | None = None
    respect_robots: bool = True
    requests_per_second: float = 0.5
    user_agent: str = "DarkwingDuck/0.1"
    robots_timeout_seconds: float = 5.0
    robots_cache_seconds: float = 900.0
    robots_error_mode: str = "deny"
    audit_path: str | Path | None = None

    audit: AuditLog = field(init=False, repr=False)
    _allowed_patterns: tuple[str, ...] | None = field(init=False, repr=False)
    _pace_lock: threading.Lock = field(init=False, repr=False)
    _next_slot: dict[str, float] = field(init=False, repr=False)
    _robots_lock: threading.Lock = field(init=False, repr=False)
    _robots_origin_locks: dict[str, threading.Lock] = field(init=False, repr=False)
    _robots_cache: dict[str, tuple[float, RobotFileParser | None]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.requests_per_second = _validate_positive_float(
            self.requests_per_second, "requests_per_second"
        )
        self.robots_timeout_seconds = _validate_positive_float(
            self.robots_timeout_seconds, "robots_timeout_seconds"
        )
        self.robots_cache_seconds = _validate_non_negative_float(
            self.robots_cache_seconds, "robots_cache_seconds"
        )

        if self.robots_error_mode not in _ROBOTS_ERROR_MODES:
            raise ValueError("robots_error_mode must be 'deny' or 'allow'")

        if not isinstance(self.user_agent, str) or not self.user_agent.strip():
            raise ValueError("user_agent must be a non-empty string")
        self.user_agent = self.user_agent.strip()

        if self.allowed_hosts is None:
            self._allowed_patterns = None
        else:
            if isinstance(self.allowed_hosts, (str, bytes)):
                raise ValueError(
                    "allowed_hosts must be a sequence of host patterns, not a single string"
                )
            patterns: list[str] = []
            for raw_host in self.allowed_hosts:
                if not isinstance(raw_host, str):
                    raise ValueError("allowed_hosts entries must be strings")
                normalized = raw_host.strip().lower()
                if not normalized:
                    raise ValueError("allowed_hosts entries must be non-empty")
                patterns.append(normalized)
            self._allowed_patterns = tuple(patterns)
            self.allowed_hosts = self._allowed_patterns

        self.audit = AuditLog(self.audit_path)
        self._pace_lock = threading.Lock()
        self._next_slot = {}
        self._robots_lock = threading.Lock()
        self._robots_origin_locks = {}
        self._robots_cache = {}

    def is_host_allowed(self, hostname: str) -> bool:
        """Return True if the normalized hostname satisfies configured allowed_hosts rules."""
        if self._allowed_patterns is None:
            return True
        host = hostname.lower()
        for pattern in self._allowed_patterns:
            if pattern.startswith("*."):
                base = pattern[2:]
                if base and (host == base or host.endswith(f".{base}")):
                    return True
            elif host == pattern:
                return True
        return False

    def before_navigation(self, url: str) -> None:
        """Validate scheme, host allowlist, robots.txt rules, and enforce per-host pacing."""
        try:
            parsed = urlsplit(url)
            scheme = parsed.scheme.lower()
            hostname = parsed.hostname
            _ = parsed.port
        except ValueError:
            self._deny(
                UnsupportedScheme,
                "Malformed navigation URL",
                origin="",
                verdict="unsupported_scheme",
            )

        origin = origin_from_url(url)
        if scheme not in _SUPPORTED_SCHEMES or not hostname:
            self._deny(
                UnsupportedScheme,
                f"Unsupported navigation scheme: {scheme or '<missing>'}",
                origin=origin,
                verdict="unsupported_scheme",
            )

        host = hostname.lower()
        if not self.is_host_allowed(host):
            self._deny(
                HostNotAllowed,
                f"Host {host!r} is not in allowed_hosts",
                origin=origin,
                verdict="host_not_allowed",
            )

        if self.respect_robots:
            parser = self._get_robots_parser(origin)
            if parser is not None and not parser.can_fetch(self.user_agent, url):
                self._deny(
                    RobotsDenied,
                    f"Navigation disallowed by robots.txt for {origin}",
                    origin=origin,
                    verdict="robots_denied",
                )

        self._pace_host(host)
        self.audit.record(
            "navigation_allowed",
            origin=origin,
            verdict="allowed",
        )

    def _deny(
        self,
        exc_cls: type[PolicyViolation],
        message: str,
        *,
        origin: str,
        verdict: str,
    ) -> NoReturn:
        self.audit.record(
            "navigation_blocked",
            origin=origin,
            verdict=verdict,
            detail=message,
        )
        raise exc_cls(message, origin=origin)

    def _get_robots_parser(self, origin: str) -> RobotFileParser | None:
        now = time.monotonic()
        with self._robots_lock:
            cached = self._robots_cache.get(origin)
            if cached is not None and cached[0] > now:
                return cached[1]
            origin_lock = self._robots_origin_locks.setdefault(origin, threading.Lock())

        with origin_lock:
            now = time.monotonic()
            with self._robots_lock:
                cached = self._robots_cache.get(origin)
                if cached is not None and cached[0] > now:
                    return cached[1]

            parser, cacheable = self._fetch_robots(origin)
            if cacheable and self.robots_cache_seconds > 0:
                with self._robots_lock:
                    self._robots_cache[origin] = (
                        time.monotonic() + self.robots_cache_seconds,
                        parser,
                    )
            return parser

    def _fetch_robots(self, origin: str) -> tuple[RobotFileParser | None, bool]:
        robots_url = f"{origin}/robots.txt"
        request = urllib.request.Request(
            robots_url,
            headers={"User-Agent": self.user_agent},
        )
        try:
            with _open_robots_url(request, self.robots_timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                if status == 404:
                    return None, True
                raw_bytes: bytes = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None, True
            if self.robots_error_mode == "allow":
                return None, False
            self._deny(
                RobotsUnavailable,
                f"Failed to fetch robots.txt from {origin} (HTTP {exc.code})",
                origin=origin,
                verdict="robots_unavailable",
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if self.robots_error_mode == "allow":
                return None, False
            self._deny(
                RobotsUnavailable,
                f"Failed to fetch robots.txt from {origin}: {type(exc).__name__}",
                origin=origin,
                verdict="robots_unavailable",
            )

        text = raw_bytes.decode("utf-8", errors="replace")
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(text.splitlines())
        return parser, True

    def _pace_host(self, host: str) -> None:
        interval = 1.0 / self.requests_per_second
        with self._pace_lock:
            now = time.monotonic()
            slot = self._next_slot.get(host, now)
            scheduled = now if slot <= now else slot
            self._next_slot[host] = scheduled + interval
            delay = scheduled - now
        if delay > 0:
            time.sleep(delay)
