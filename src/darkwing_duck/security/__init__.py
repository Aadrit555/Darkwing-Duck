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
from .redaction import (
    REDACTED,
    Redactor,
    bound_text,
    is_sensitive_field,
    sanitize_url_summary,
)

__all__ = [
    "DestinationCheck",
    "HostRule",
    "REDACTED",
    "Redactor",
    "bound_text",
    "check_destination_network",
    "is_blocked_ip",
    "is_loopback_host",
    "is_sensitive_field",
    "normalize_host",
    "parse_host_rule",
    "parse_ip_literal",
    "sanitize_url_summary",
]
