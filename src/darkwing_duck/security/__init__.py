"""Security primitives for Darkwing-Duck policy enforcement, redaction, and permissions."""

from __future__ import annotations

from .egress_proxy import EgressAllowlistProxy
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
from .permissions import (
    ALL_ACTION_CATEGORIES,
    ALL_PERMISSION_LEVELS,
    ALL_POLICY_PROFILES,
    ActionCategory,
    ActionDecision,
    ApprovalHandler,
    ApprovalRequest,
    PermissionLevel,
    PolicyProfile,
    build_permission_map,
    default_permissions_for_profile,
    evaluate_action_permission,
)
from .redaction import (
    REDACTED,
    Redactor,
    bound_text,
    is_sensitive_field,
    sanitize_url_summary,
)

__all__ = [
    "ALL_ACTION_CATEGORIES",
    "ALL_PERMISSION_LEVELS",
    "ALL_POLICY_PROFILES",
    "ActionCategory",
    "ActionDecision",
    "ApprovalHandler",
    "ApprovalRequest",
    "DestinationCheck",
    "EgressAllowlistProxy",
    "HostRule",
    "PermissionLevel",
    "PolicyProfile",
    "REDACTED",
    "Redactor",
    "bound_text",
    "build_permission_map",
    "check_destination_network",
    "default_permissions_for_profile",
    "evaluate_action_permission",
    "is_blocked_ip",
    "is_loopback_host",
    "is_sensitive_field",
    "normalize_host",
    "parse_host_rule",
    "parse_ip_literal",
    "sanitize_url_summary",
]
