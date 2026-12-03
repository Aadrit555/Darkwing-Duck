"""Hostname normalization, IDNA handling, strict wildcards, IP/SSRF, and DNS checks."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_EXTRA_BLOCKED_NETS = (
    ipaddress.ip_network("100.64.0.0/10"),  # Shared address space / CGNAT
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local & cloud metadata IPv4
    ipaddress.ip_network("fe80::/10"),  # IPv6 link-local
    ipaddress.ip_network("fc00::/7"),  # IPv6 ULA
)
_METADATA_IPS = frozenset({"169.254.169.254", "169.254.170.2", "fd00:ec2::254"})

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


@dataclass(frozen=True, slots=True)
class HostRule:
    """Normalized destination host/port allowlist rule."""

    raw: str
    host_pattern: str
    is_wildcard: bool
    port: int | None = None

    def matches(self, host: str, port: int | None = None) -> bool:
        """Return True if normalized host (and optional port) matches this rule."""
        if self.port is not None and port != self.port:
            return False
        if self.is_wildcard:
            base = self.host_pattern
            return host == base or host.endswith(f".{base}")
        return host == self.host_pattern


@dataclass(frozen=True, slots=True)
class DestinationCheck:
    """Result of evaluating a URL destination against network rules."""

    allowed: bool
    reason_code: str
    reason: str
    scheme: str = ""
    host: str = ""
    port: int | None = None


def is_loopback_host(hostname: str) -> bool:
    """Return True if a hostname or IP literal refers strictly to loopback."""
    cleaned = hostname.strip().strip("[]").rstrip(".").lower()
    if cleaned in _LOOPBACK_HOSTS:
        return True
    ip = parse_ip_literal(cleaned)
    return ip is not None and ip.is_loopback


def normalize_host(raw_host: str) -> str:
    """Normalize a hostname or IP literal via lowercase IDNA punycode encoding."""
    cleaned = raw_host.strip()
    if not cleaned:
        raise ValueError("Hostname must not be empty")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("Hostname contains whitespace or control characters")

    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    cleaned = cleaned.rstrip(".").lower()
    if not cleaned:
        raise ValueError("Hostname must not be empty")

    ip = parse_ip_literal(cleaned)
    if ip is not None:
        return str(ip)

    try:
        ascii_host = cleaned.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"Invalid internationalized hostname: {raw_host!r}") from exc
    if not ascii_host or ".." in ascii_host:
        raise ValueError(f"Invalid hostname syntax: {raw_host!r}")
    return ascii_host


def parse_ip_literal(raw_host: str) -> IPAddress | None:
    """Parse standard, IPv4-mapped IPv6, or legacy numeric IPv4 literals."""
    cleaned = raw_host.strip().strip("[]")
    if not cleaned:
        return None
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        # Handle decimal/octal/hex IPv4 forms such as 2130706433 or 0x7f.0.0.1
        try:
            packed = socket.inet_aton(cleaned)
        except OSError:
            return None
        return ipaddress.IPv4Address(packed)

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_blocked_ip(ip: IPAddress) -> bool:
    """Return True for loopback, private, link-local, multicast, metadata, or reserved IPs."""
    candidate = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
    if str(candidate) in _METADATA_IPS:
        return True
    if (
        candidate.is_private
        or candidate.is_loopback
        or candidate.is_link_local
        or candidate.is_multicast
        or candidate.is_reserved
        or candidate.is_unspecified
    ):
        return True
    return any(candidate in net for net in _EXTRA_BLOCKED_NETS)


def parse_host_rule(raw_rule: str) -> HostRule:
    """Parse an allowlist pattern (`example.com`, `*.example.com`, `example.com:8443`)."""
    stripped = raw_rule.strip().lower()
    if not stripped:
        raise ValueError("allowed_hosts entries must be non-empty")
    if "://" in stripped or "/" in stripped or "?" in stripped or "#" in stripped:
        raise ValueError(f"allowed_hosts entry must be a host pattern, not a URL: {raw_rule!r}")

    port: int | None = None
    host_part = stripped
    if stripped.startswith("["):
        end_bracket = stripped.find("]")
        if end_bracket == -1:
            raise ValueError(f"Malformed IPv6 host pattern: {raw_rule!r}")
        host_part = stripped[1:end_bracket]
        tail = stripped[end_bracket + 1 :]
        if tail:
            if not tail.startswith(":") or not tail[1:].isdigit():
                raise ValueError(f"Invalid port in host pattern: {raw_rule!r}")
            port = int(tail[1:])
    elif stripped.count(":") == 1:
        host_part, _, port_str = stripped.partition(":")
        if not port_str.isdigit():
            raise ValueError(f"Invalid port in host pattern: {raw_rule!r}")
        port = int(port_str)
    elif ":" in stripped:
        # Unbracketed IPv6 address literal without port
        host_part = stripped

    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Port out of range in host pattern: {raw_rule!r}")

    is_wildcard = host_part.startswith("*.")
    if is_wildcard:
        base = host_part[2:]
        if not base or "*" in base:
            raise ValueError(f"Invalid wildcard pattern: {raw_rule!r}")
        normalized_host = normalize_host(base)
    else:
        if "*" in host_part:
            raise ValueError(f"Wildcards are only valid as leading '*.': {raw_rule!r}")
        normalized_host = normalize_host(host_part)

    return HostRule(
        raw=stripped,
        host_pattern=normalized_host,
        is_wildcard=is_wildcard,
        port=port,
    )


def _effective_port(scheme: str, explicit_port: int | None) -> int | None:
    if explicit_port is not None:
        return explicit_port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def check_destination_network(
    url: str,
    *,
    allowed_rules: Sequence[HostRule] | None,
    allowed_schemes: Sequence[str] = ("http", "https"),
    allow_private_networks: bool = False,
    check_dns: bool = False,
    fail_on_dns_error: bool = True,
) -> DestinationCheck:
    """Validate URL scheme, credentials, host allowlist, IP literal, and optional DNS targets."""
    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        raw_host = parsed.hostname
        raw_port = parsed.port
    except ValueError:
        return DestinationCheck(
            allowed=False,
            reason_code="UNSUPPORTED_SCHEME",
            reason="Malformed navigation URL",
        )

    if scheme not in allowed_schemes or not raw_host:
        return DestinationCheck(
            allowed=False,
            reason_code="UNSUPPORTED_SCHEME",
            reason=f"Unsupported navigation scheme: {scheme or '<missing>'}",
            scheme=scheme,
        )

    if parsed.username is not None or parsed.password is not None:
        return DestinationCheck(
            allowed=False,
            reason_code="UNSUPPORTED_SCHEME",
            reason="Embedded URL credentials are not permitted",
            scheme=scheme,
        )

    try:
        host = normalize_host(raw_host)
    except ValueError as exc:
        return DestinationCheck(
            allowed=False,
            reason_code="HOST_NOT_ALLOWED",
            reason=str(exc),
            scheme=scheme,
        )

    eff_port = _effective_port(scheme, raw_port)
    if allowed_rules is not None and not any(
        rule.matches(host, eff_port) for rule in allowed_rules
    ):
        return DestinationCheck(
            allowed=False,
            reason_code="HOST_NOT_ALLOWED",
            reason=f"Host {host!r} is not in allowed_hosts",
            scheme=scheme,
            host=host,
            port=eff_port,
        )

    if not allow_private_networks:
        literal_ip = parse_ip_literal(host)
        if literal_ip is not None and is_blocked_ip(literal_ip):
            return DestinationCheck(
                allowed=False,
                reason_code="PRIVATE_NETWORK_BLOCKED",
                reason=f"Private, loopback, or metadata IP blocked: {literal_ip}",
                scheme=scheme,
                host=host,
                port=eff_port,
            )

        if check_dns and literal_ip is None:
            lookup_port = eff_port or 443
            try:
                infos = socket.getaddrinfo(host, lookup_port, type=socket.SOCK_STREAM)
            except OSError:
                if fail_on_dns_error:
                    return DestinationCheck(
                        allowed=False,
                        reason_code="DNS_RESOLUTION_FAILED",
                        reason=f"Failed to resolve destination host {host!r}",
                        scheme=scheme,
                        host=host,
                        port=eff_port,
                    )
                infos = []

            for info in infos:
                addr = info[4][0]
                if not isinstance(addr, str):
                    continue
                resolved_ip = parse_ip_literal(addr.split("%", 1)[0])
                if resolved_ip is not None and is_blocked_ip(resolved_ip):
                    return DestinationCheck(
                        allowed=False,
                        reason_code="PRIVATE_NETWORK_BLOCKED",
                        reason=(
                            f"Host {host!r} resolved to blocked private/metadata IP {resolved_ip}"
                        ),
                        scheme=scheme,
                        host=host,
                        port=eff_port,
                    )

    return DestinationCheck(
        allowed=True,
        reason_code="DESTINATION_ALLOWED",
        reason="Destination allowed",
        scheme=scheme,
        host=host,
        port=eff_port,
    )
