"""Security primitives for Darkwing-Duck policy enforcement, redaction, and permissions."""

from __future__ import annotations

from .network_rules import (
    DestinationCheck,
    HostRule,
    check_destination_network,
    is_blocked_ip,
    is_loopback_host,
    normalize_host,
    parse_host_rule,
    parse_ip_literal,
)

__all__ = [
    "DestinationCheck",
    "HostRule",
    "check_destination_network",
    "is_blocked_ip",
    "is_loopback_host",
    "normalize_host",
    "parse_host_rule",
    "parse_ip_literal",
]
