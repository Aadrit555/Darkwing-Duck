"""Central policy profiles, destination/action evaluation, robots.txt, pacing, and audit."""

from __future__ import annotations

import ssl
import threading
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NoReturn
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import certifi

from .audit import AuditLog, origin_from_url
from .exceptions import (
    ActionNotAllowed,
    ApprovalRequiredError,
    HostNotAllowed,
    PolicyConfigurationError,
    PolicyViolation,
    PrivateNetworkBlocked,
    RobotsDenied,
    RobotsUnavailable,
    SensitiveDataBlockedError,
    UnsupportedScheme,
)
from .security.network_rules import (
    HostRule,
    check_destination_network,
    is_loopback_host,
    parse_host_rule,
)
from .security.permissions import (
    ALL_POLICY_PROFILES,
    ActionCategory,
    ApprovalHandler,
    PermissionLevel,
    PolicyProfile,
    build_permission_map,
    evaluate_action_permission,
)
from .security.redaction import Redactor, is_sensitive_field, sanitize_url_summary

_SUPPORTED_SCHEMES: tuple[str, ...] = ("http", "https")
_ROBOTS_ERROR_MODES = frozenset({"deny", "allow"})
_DEFAULT_URLOPEN = urllib.request.urlopen


def _open_robots_url(request: urllib.request.Request, timeout: float) -> Any:
    host = (urlsplit(request.full_url).hostname or "").strip("[]").lower()
    ctx = (
        ssl.create_default_context(cafile=certifi.where())
        if request.full_url.startswith("https://")
        else None
    )
    if is_loopback_host(host) and urllib.request.urlopen is _DEFAULT_URLOPEN:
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
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return numeric


def _validate_non_negative_float(value: float, name: str) -> float:
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return numeric


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Typed decision returned by side-effect-free or enforced policy evaluation."""

    verdict: Literal["allowed", "denied", "approval_required"]
    reason_codes: tuple[str, ...]
    reasons: tuple[str, ...]
    policy_profile: PolicyProfile
    evaluated_action: ActionCategory
    evaluated_destination: str = ""


@dataclass
class Policy:
    """Declarative policy governing destinations, actions, redaction, pacing, and auditing."""

    allowed_hosts: Sequence[str] | None = None
    respect_robots: bool = True
    requests_per_second: float = 0.5
    user_agent: str = "DarkwingDuck/0.1"
    robots_timeout_seconds: float = 5.0
    robots_cache_seconds: float = 900.0
    robots_error_mode: str = "deny"
    audit_path: str | Path | None = None
    profile: PolicyProfile = "standard"
    allow_private_networks: bool | None = None
    check_dns: bool = False
    fail_on_dns_error: bool = True
    action_permissions: Mapping[ActionCategory, PermissionLevel] | None = None
    approval_handler: ApprovalHandler | None = None
    sensitive_selectors: Sequence[str] = ()
    fail_on_audit_error: bool | None = None
    enforce_subresources: bool | None = None
    run_id: str | None = None

    audit: AuditLog = field(init=False, repr=False)
    redactor: Redactor = field(init=False, repr=False)
    _allowed_patterns: tuple[str, ...] | None = field(init=False, repr=False)
    _host_rules: tuple[HostRule, ...] | None = field(init=False, repr=False)
    _effective_allow_private: bool = field(init=False, repr=False)
    _effective_permissions: dict[ActionCategory, PermissionLevel] = field(init=False, repr=False)
    _pace_lock: threading.Lock = field(init=False, repr=False)
    _next_slot: dict[str, float] = field(init=False, repr=False)
    _robots_lock: threading.Lock = field(init=False, repr=False)
    _robots_origin_locks: dict[str, threading.Lock] = field(init=False, repr=False)
    _robots_cache: dict[str, tuple[float, RobotFileParser | None]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.profile not in ALL_POLICY_PROFILES:
            raise ValueError(f"Unsupported policy profile: {self.profile!r}")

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

        if isinstance(self.sensitive_selectors, (str, bytes)):
            raise ValueError("sensitive_selectors must be a sequence of selector patterns")
        self.sensitive_selectors = tuple(
            s.strip() for s in self.sensitive_selectors if isinstance(s, str) and s.strip()
        )

        if self.allowed_hosts is None:
            self._allowed_patterns = None
            self._host_rules = None
        else:
            if isinstance(self.allowed_hosts, (str, bytes)):
                raise ValueError(
                    "allowed_hosts must be a sequence of host patterns, not a single string"
                )
            rules: list[HostRule] = []
            for raw_host in self.allowed_hosts:
                if not isinstance(raw_host, str):
                    raise ValueError("allowed_hosts entries must be strings")
                rules.append(parse_host_rule(raw_host))
            self._host_rules = tuple(rules)
            self._allowed_patterns = tuple(r.raw for r in rules)
            self.allowed_hosts = self._allowed_patterns

        if self.profile == "restricted" and not self._host_rules:
            raise PolicyConfigurationError(
                "Restricted policy profile requires a non-empty allowed_hosts allowlist",
                reason_code="POLICY_CONFIGURATION_ERROR",
            )

        if self.profile == "development":
            warnings.warn(
                "Development policy profile active: not suitable for untrusted AI agents.",
                UserWarning,
                stacklevel=2,
            )

        if self.allow_private_networks is not None:
            self._effective_allow_private = bool(self.allow_private_networks)
        else:
            self._effective_allow_private = self.profile != "restricted"

        if self.enforce_subresources is None:
            self.enforce_subresources = self.profile == "restricted"

        if self.fail_on_audit_error is None:
            self.fail_on_audit_error = self.profile == "restricted"

        self._effective_permissions = build_permission_map(
            self.profile,
            self.action_permissions,
        )

        self.redactor = Redactor(custom_sensitive_patterns=self.sensitive_selectors)
        self.audit = AuditLog(
            self.audit_path,
            run_id=self.run_id,
            redactor=self.redactor,
            fail_on_write_error=bool(self.fail_on_audit_error),
        )
        self._pace_lock = threading.Lock()
        self._next_slot = {}
        self._robots_lock = threading.Lock()
        self._robots_origin_locks = {}
        self._robots_cache = {}

    @property
    def allow_private_networks_effective(self) -> bool:
        return self._effective_allow_private

    def is_host_allowed(self, hostname: str, *, port: int | None = None) -> bool:
        """Return True if the normalized hostname satisfies configured allowed_hosts rules."""
        if self._host_rules is None:
            return True
        try:
            from .security.network_rules import normalize_host

            norm = normalize_host(hostname)
        except ValueError:
            return False
        if port is not None:
            return any(rule.matches(norm, port) for rule in self._host_rules)
        return any(
            (rule.port is None and rule.matches(norm, None))
            or (rule.port is not None and rule.matches(norm, rule.port))
            for rule in self._host_rules
        )

    def narrow_hosts(self, requested_hosts: Sequence[str] | None) -> tuple[HostRule, ...] | None:
        """Compute intersection of server rules and per-call narrowing rules (never expand)."""
        if requested_hosts is None:
            return self._host_rules
        if isinstance(requested_hosts, (str, bytes)):
            raise ValueError("requested_hosts must be a sequence of host patterns")
        req_rules = tuple(parse_host_rule(h) for h in requested_hosts)
        if self._host_rules is None:
            if self.profile == "restricted":
                raise PolicyConfigurationError(
                    "Cannot evaluate host intersection without server allowlist",
                    reason_code="POLICY_CONFIGURATION_ERROR",
                )
            return req_rules

        narrowed: list[HostRule] = []
        for req in req_rules:
            for server_rule in self._host_rules:
                if server_rule.matches(req.host_pattern, req.port) and (
                    not req.is_wildcard or server_rule.is_wildcard
                ):
                    if server_rule.port is not None and req.port is None:
                        narrowed.append(
                            HostRule(
                                raw=f"{req.raw}:{server_rule.port}",
                                host_pattern=req.host_pattern,
                                is_wildcard=req.is_wildcard,
                                port=server_rule.port,
                            )
                        )
                    else:
                        narrowed.append(req)
                    break
        return tuple(narrowed)

    def evaluate(
        self,
        action: ActionCategory,
        destination: str | None = None,
        *,
        target_id: str | None = None,
        summary: str = "",
        selector: str = "",
        field_metadata: Mapping[str, str] | None = None,
        narrowed_hosts: Sequence[HostRule] | None = None,
    ) -> PolicyDecision:
        """Side-effect-free evaluation returning a typed PolicyDecision."""
        safe_dest = sanitize_url_summary(destination) if destination else ""
        effective_action: ActionCategory = action

        if action in ("fill_ordinary", "fill_sensitive"):
            meta = field_metadata or {}
            sensitive = is_sensitive_field(
                selector=selector,
                input_type=meta.get("type", ""),
                name=meta.get("name", ""),
                field_id=meta.get("id", ""),
                autocomplete=meta.get("autocomplete", ""),
                aria_label=meta.get("aria-label", ""),
                custom_patterns=self.sensitive_selectors,
            )
            if sensitive:
                effective_action = "fill_sensitive"

        action_decision = evaluate_action_permission(
            effective_action,
            self._effective_permissions,
            origin=safe_dest,
            target_id=target_id,
            summary=summary,
            approval_handler=self.approval_handler,
            dry_run=True,
        )
        if action_decision.verdict != "allowed":
            return PolicyDecision(
                verdict=action_decision.verdict,
                reason_codes=(action_decision.reason_code,),
                reasons=(action_decision.reason,),
                policy_profile=self.profile,
                evaluated_action=effective_action,
                evaluated_destination=safe_dest,
            )

        if destination is not None:
            rules = narrowed_hosts if narrowed_hosts is not None else self._host_rules
            net = check_destination_network(
                destination,
                allowed_rules=rules,
                allowed_schemes=_SUPPORTED_SCHEMES,
                allow_private_networks=self._effective_allow_private,
                check_dns=self.check_dns,
                fail_on_dns_error=self.fail_on_dns_error,
            )
            if not net.allowed:
                return PolicyDecision(
                    verdict="denied",
                    reason_codes=(net.reason_code,),
                    reasons=(net.reason,),
                    policy_profile=self.profile,
                    evaluated_action=effective_action,
                    evaluated_destination=safe_dest,
                )

            if self.respect_robots and action == "navigate":
                cached = self._peek_robots_cache(safe_dest)
                if cached is not None and not cached.can_fetch(self.user_agent, destination):
                    return PolicyDecision(
                        verdict="denied",
                        reason_codes=("ROBOTS_DENIED",),
                        reasons=(f"Navigation disallowed by cached robots.txt for {safe_dest}",),
                        policy_profile=self.profile,
                        evaluated_action=effective_action,
                        evaluated_destination=safe_dest,
                    )

        return PolicyDecision(
            verdict="allowed",
            reason_codes=("ACTION_PERMITTED", "ORIGIN_ALLOWED")
            if destination is not None
            else ("ACTION_PERMITTED",),
            reasons=("Operation permitted by policy",),
            policy_profile=self.profile,
            evaluated_action=effective_action,
            evaluated_destination=safe_dest,
        )

    def enforce_action(
        self,
        action: ActionCategory,
        *,
        origin: str = "",
        target_id: str | None = None,
        session_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
        summary: str = "",
        selector: str = "",
        field_metadata: Mapping[str, str] | None = None,
    ) -> ActionCategory:
        """Enforce action permissions (including live approval) or raise PolicyViolation."""
        effective_action: ActionCategory = action
        if action in ("fill_ordinary", "fill_sensitive"):
            meta = field_metadata or {}
            if is_sensitive_field(
                selector=selector,
                input_type=meta.get("type", ""),
                name=meta.get("name", ""),
                field_id=meta.get("id", ""),
                autocomplete=meta.get("autocomplete", ""),
                aria_label=meta.get("aria-label", ""),
                custom_patterns=self.sensitive_selectors,
            ):
                effective_action = "fill_sensitive"

        decision = evaluate_action_permission(
            effective_action,
            self._effective_permissions,
            origin=origin,
            target_id=target_id,
            summary=summary,
            approval_handler=self.approval_handler,
            dry_run=False,
        )
        if decision.verdict == "allowed":
            return effective_action

        if decision.verdict == "approval_required":
            self._deny(
                ApprovalRequiredError,
                decision.reason,
                origin=origin,
                verdict="approval_required",
                action=effective_action,
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
                reason_code=decision.reason_code,
            )

        exc_cls: type[PolicyViolation] = (
            SensitiveDataBlockedError
            if decision.reason_code == "SENSITIVE_DATA_BLOCKED"
            else ActionNotAllowed
        )
        audit_verdict = (
            "sensitive_data_blocked"
            if decision.reason_code == "SENSITIVE_DATA_BLOCKED"
            else "action_not_allowed"
        )
        self._deny(
            exc_cls,
            decision.reason,
            origin=origin,
            verdict=audit_verdict,
            action=effective_action,
            session_id=session_id,
            target_id=target_id,
            source=source,
            tool=tool,
            reason_code=decision.reason_code,
        )

    def before_navigation(
        self,
        url: str,
        *,
        narrowed_hosts: Sequence[HostRule] | None = None,
        pace: bool = True,
        check_robots: bool = True,
        action: ActionCategory = "navigate",
        session_id: str | None = None,
        target_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
    ) -> None:
        """Validate scheme, allowlist, SSRF/DNS, robots.txt, and enforce per-host pacing."""
        rules = narrowed_hosts if narrowed_hosts is not None else self._host_rules
        net = check_destination_network(
            url,
            allowed_rules=rules,
            allowed_schemes=_SUPPORTED_SCHEMES,
            allow_private_networks=self._effective_allow_private,
            check_dns=self.check_dns,
            fail_on_dns_error=self.fail_on_dns_error,
        )
        origin = origin_from_url(url)

        if not net.allowed:
            if net.reason_code == "UNSUPPORTED_SCHEME":
                exc_cls: type[PolicyViolation] = UnsupportedScheme
                verdict = "unsupported_scheme"
            elif net.reason_code in ("PRIVATE_NETWORK_BLOCKED", "DNS_RESOLUTION_FAILED"):
                exc_cls = PrivateNetworkBlocked
                verdict = "private_network_blocked"
            else:
                exc_cls = HostNotAllowed
                verdict = "host_not_allowed"
            self._deny(
                exc_cls,
                net.reason,
                origin=origin,
                verdict=verdict,
                action=action,
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
                reason_code=net.reason_code,
            )

        if check_robots and self.respect_robots:
            parser = self._get_robots_parser(
                origin,
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
            )
            if parser is not None and not parser.can_fetch(self.user_agent, url):
                self._deny(
                    RobotsDenied,
                    f"Navigation disallowed by robots.txt for {origin}",
                    origin=origin,
                    verdict="robots_denied",
                    action=action,
                    session_id=session_id,
                    target_id=target_id,
                    source=source,
                    tool=tool,
                    reason_code="ROBOTS_DENIED",
                )

        if pace:
            self._pace_host(net.host)
        self.audit.record(
            "navigation_allowed",
            origin=origin,
            verdict="allowed",
            action=action,
            session_id=session_id,
            target_id=target_id,
            source=source,
            tool=tool,
            reason_codes=["DESTINATION_ALLOWED"],
            outcome="success",
        )

    def _deny(
        self,
        exc_cls: type[PolicyViolation],
        message: str,
        *,
        origin: str,
        verdict: str,
        action: ActionCategory = "navigate",
        session_id: str | None = None,
        target_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
        reason_code: str = "",
    ) -> NoReturn:
        code = reason_code or exc_cls.error_code
        self.audit.record(
            "navigation_blocked",
            origin=origin,
            verdict=verdict,
            detail=message,
            action=action,
            session_id=session_id,
            target_id=target_id,
            source=source,
            tool=tool,
            reason_codes=[code],
            outcome="denied",
            error_code=code,
        )
        raise exc_cls(message, origin=origin, reason_code=code)

    def _peek_robots_cache(self, origin: str) -> RobotFileParser | None:
        now = time.monotonic()
        with self._robots_lock:
            cached = self._robots_cache.get(origin)
            if cached is not None and cached[0] > now:
                return cached[1]
        return None

    def _get_robots_parser(
        self,
        origin: str,
        *,
        session_id: str | None = None,
        target_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
    ) -> RobotFileParser | None:
        cached = self._peek_robots_cache(origin)
        if cached is not None:
            return cached
        with self._robots_lock:
            origin_lock = self._robots_origin_locks.setdefault(origin, threading.Lock())

        with origin_lock:
            cached = self._peek_robots_cache(origin)
            if cached is not None:
                return cached

            parser, cacheable = self._fetch_robots(
                origin,
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
            )
            if cacheable and self.robots_cache_seconds > 0:
                with self._robots_lock:
                    self._robots_cache[origin] = (
                        time.monotonic() + self.robots_cache_seconds,
                        parser,
                    )
            return parser

    def _fetch_robots(
        self,
        origin: str,
        *,
        session_id: str | None = None,
        target_id: str | None = None,
        source: str = "python",
        tool: str | None = None,
    ) -> tuple[RobotFileParser | None, bool]:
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
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
                reason_code="ROBOTS_UNAVAILABLE",
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if self.robots_error_mode == "allow":
                return None, False
            self._deny(
                RobotsUnavailable,
                f"Failed to fetch robots.txt from {origin}: {type(exc).__name__}",
                origin=origin,
                verdict="robots_unavailable",
                session_id=session_id,
                target_id=target_id,
                source=source,
                tool=tool,
                reason_code="ROBOTS_UNAVAILABLE",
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
