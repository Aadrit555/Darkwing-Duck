"""Unit tests for action permission categories, profile defaults, and approval gates."""

from __future__ import annotations

import pytest

from darkwing_duck.security import (
    ApprovalRequest,
    build_permission_map,
    default_permissions_for_profile,
    evaluate_action_permission,
)


def test_profile_permission_defaults_and_validation() -> None:
    restricted = default_permissions_for_profile("restricted")
    assert restricted["observe"] == "allow"
    assert restricted["fill_ordinary"] == "deny"
    assert restricted["fill_sensitive"] == "deny"
    assert restricted["submit_consequential"] == "approval_required"
    assert restricted["file_access"] == "deny"
    assert restricted["browser_admin"] == "deny"

    standard = default_permissions_for_profile("standard")
    assert standard["fill_ordinary"] == "allow"
    assert standard["fill_sensitive"] == "deny"

    merged = build_permission_map("restricted", {"fill_ordinary": "allow"})
    assert merged["fill_ordinary"] == "allow"

    with pytest.raises(ValueError, match="Unknown action category"):
        build_permission_map("restricted", {"bogus": "allow"})  # type: ignore[dict-item]


def test_action_approval_flow_and_dry_run() -> None:
    perms = default_permissions_for_profile("restricted")
    calls: list[ApprovalRequest] = []

    dry = evaluate_action_permission(
        "submit_consequential",
        perms,
        origin="https://example.com",
        approval_handler=lambda req: calls.append(req) or True,
        dry_run=True,
    )
    assert dry.verdict == "approval_required"
    assert dry.reason_code == "APPROVAL_REQUIRED"
    assert calls == []

    no_handler = evaluate_action_permission("submit_consequential", perms)
    assert no_handler.verdict == "approval_required"
    assert no_handler.reason_code == "APPROVAL_REQUIRED"

    approved = evaluate_action_permission(
        "submit_consequential",
        perms,
        origin="https://example.com",
        summary="Click submit button",
        approval_handler=lambda req: calls.append(req) or True,
    )
    assert approved.verdict == "allowed"
    assert approved.reason_code == "ACTION_APPROVED"
    assert len(calls) == 1

    denied = evaluate_action_permission(
        "submit_consequential",
        perms,
        approval_handler=lambda _req: False,
    )
    assert denied.verdict == "approval_required"
    assert denied.reason_code == "APPROVAL_DENIED"
