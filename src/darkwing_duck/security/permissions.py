"""Explicit action permission categories and operator approval contracts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

PolicyProfile = Literal["restricted", "standard", "development"]
PermissionLevel = Literal["allow", "approval_required", "deny"]
ActionCategory = Literal[
    "observe",
    "inspect",
    "navigate",
    "interact",
    "fill_ordinary",
    "fill_sensitive",
    "submit_consequential",
    "file_access",
    "browser_admin",
]

ALL_POLICY_PROFILES: tuple[PolicyProfile, ...] = ("restricted", "standard", "development")
ALL_ACTION_CATEGORIES: tuple[ActionCategory, ...] = (
    "observe",
    "inspect",
    "navigate",
    "interact",
    "fill_ordinary",
    "fill_sensitive",
    "submit_consequential",
    "file_access",
    "browser_admin",
)
ALL_PERMISSION_LEVELS: tuple[PermissionLevel, ...] = ("allow", "approval_required", "deny")

_RESTRICTED_DEFAULTS: dict[ActionCategory, PermissionLevel] = {
    "observe": "allow",
    "inspect": "allow",
    "navigate": "allow",
    "interact": "allow",
    "fill_ordinary": "deny",
    "fill_sensitive": "deny",
    "submit_consequential": "approval_required",
    "file_access": "deny",
    "browser_admin": "deny",
}

_STANDARD_DEFAULTS: dict[ActionCategory, PermissionLevel] = {
    "observe": "allow",
    "inspect": "allow",
    "navigate": "allow",
    "interact": "allow",
    "fill_ordinary": "allow",
    "fill_sensitive": "deny",
    "submit_consequential": "approval_required",
    "file_access": "deny",
    "browser_admin": "allow",
}

_DEVELOPMENT_DEFAULTS: dict[ActionCategory, PermissionLevel] = {
    "observe": "allow",
    "inspect": "allow",
    "navigate": "allow",
    "interact": "allow",
    "fill_ordinary": "allow",
    "fill_sensitive": "allow",
    "submit_consequential": "allow",
    "file_access": "allow",
    "browser_admin": "allow",
}


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """Trusted server-side approval request describing a gated operation."""

    action: ActionCategory
    origin: str
    target_id: str | None = None
    summary: str = ""


ApprovalHandler = Callable[[ApprovalRequest], bool]


def default_permissions_for_profile(
    profile: PolicyProfile,
) -> dict[ActionCategory, PermissionLevel]:
    """Return a copy of the default action permission map for a PolicyProfile."""
    if profile == "restricted":
        return dict(_RESTRICTED_DEFAULTS)
    if profile == "standard":
        return dict(_STANDARD_DEFAULTS)
    if profile == "development":
        return dict(_DEVELOPMENT_DEFAULTS)
    raise ValueError(f"Unsupported policy profile: {profile!r}")


def build_permission_map(
    profile: PolicyProfile,
    overrides: Mapping[ActionCategory, PermissionLevel] | None = None,
) -> dict[ActionCategory, PermissionLevel]:
    """Build validated action permissions for profile, applying operator overrides cleanly."""
    merged = default_permissions_for_profile(profile)
    if overrides is None:
        return merged
    for action, level in overrides.items():
        if action not in ALL_ACTION_CATEGORIES:
            raise ValueError(f"Unknown action category: {action!r}")
        if level not in ALL_PERMISSION_LEVELS:
            raise ValueError(f"Invalid permission level {level!r} for action {action!r}")
        merged[action] = level
    return merged


@dataclass(frozen=True, slots=True)
class ActionDecision:
    """Decision record produced when checking an ActionCategory."""

    verdict: Literal["allowed", "denied", "approval_required"]
    reason_code: str
    reason: str


def evaluate_action_permission(
    action: ActionCategory,
    permissions: Mapping[ActionCategory, PermissionLevel],
    *,
    origin: str = "",
    target_id: str | None = None,
    summary: str = "",
    approval_handler: ApprovalHandler | None = None,
    dry_run: bool = False,
) -> ActionDecision:
    """Evaluate action permission, consulting trusted approval_handler when needed."""
    if action not in ALL_ACTION_CATEGORIES:
        return ActionDecision(
            verdict="denied",
            reason_code="ACTION_NOT_ALLOWED",
            reason=f"Unknown action category: {action!r}",
        )

    level = permissions.get(action, "deny")
    if level == "allow":
        return ActionDecision(
            verdict="allowed",
            reason_code="ACTION_PERMITTED",
            reason=f"Action {action!r} is permitted",
        )

    if level == "deny":
        code = "SENSITIVE_DATA_BLOCKED" if action == "fill_sensitive" else "ACTION_NOT_ALLOWED"
        return ActionDecision(
            verdict="denied",
            reason_code=code,
            reason=f"Action {action!r} is denied by policy",
        )

    # level == "approval_required"
    if dry_run:
        return ActionDecision(
            verdict="approval_required",
            reason_code="APPROVAL_REQUIRED",
            reason=f"Action {action!r} requires explicit operator approval",
        )

    if approval_handler is None:
        return ActionDecision(
            verdict="approval_required",
            reason_code="APPROVAL_REQUIRED",
            reason=f"Action {action!r} requires operator approval (no handler configured)",
        )

    approved = bool(
        approval_handler(
            ApprovalRequest(
                action=action,
                origin=origin,
                target_id=target_id,
                summary=summary,
            )
        )
    )
    if approved:
        return ActionDecision(
            verdict="allowed",
            reason_code="ACTION_APPROVED",
            reason=f"Action {action!r} approved by operator handler",
        )
    return ActionDecision(
        verdict="approval_required",
        reason_code="APPROVAL_DENIED",
        reason=f"Action {action!r} was not approved by operator handler",
    )
