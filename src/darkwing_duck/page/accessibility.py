"""Redacted, size-bounded CDP Accessibility tree inspection helpers."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Sequence
from typing import Any

from ..cdp.connection import CDPSession
from ..exceptions import CDPError
from ..policy import Policy
from ..security.redaction import REDACTED, bound_text, is_sensitive_field

_TRIVIAL_ROLES = frozenset({"none", "generic", "InlineTextBox", "LineBreak"})


def _extract_ax_str(field: Any) -> str:
    if isinstance(field, dict):
        val = field.get("value")
        return str(val) if val is not None else ""
    if field is not None:
        return str(field)
    return ""


def _extract_properties(raw_props: Any) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if not isinstance(raw_props, list):
        return props
    for item in raw_props:
        if not isinstance(item, dict):
            continue
        pname = item.get("name")
        if not isinstance(pname, str) or not pname:
            continue
        val_obj = item.get("value")
        if isinstance(val_obj, dict) and "value" in val_obj:
            props[pname] = val_obj["value"]
        elif val_obj is not None:
            props[pname] = val_obj
    return props


async def fetch_ax_nodes(
    session: CDPSession,
    *,
    max_depth: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch raw CDP Accessibility nodes from the active page session."""
    with contextlib.suppress(CDPError):
        await session.send("Accessibility.enable")
    params: dict[str, Any] = {}
    if max_depth is not None:
        if max_depth < 0:
            raise ValueError("max_depth must be >= 0")
        params["depth"] = max_depth
    res = await session.send("Accessibility.getFullAXTree", params)
    raw_nodes = res.get("nodes", [])
    return [n for n in raw_nodes if isinstance(n, dict)]


def _sanitize_node_fields(
    raw: dict[str, Any],
    *,
    policy: Policy,
) -> tuple[dict[str, Any], bool]:
    role = _extract_ax_str(raw.get("role")) or "generic"
    name = _extract_ax_str(raw.get("name"))
    description = _extract_ax_str(raw.get("description"))
    value = _extract_ax_str(raw.get("value")) if "value" in raw else ""
    props = _extract_properties(raw.get("properties"))

    redacted = False
    is_protected = bool(props.get("protected")) or bool(
        props.get("inputType") == "password"
    )
    sensitive = is_protected or is_sensitive_field(
        input_type=str(props.get("inputType", props.get("type", ""))),
        name=name,
        aria_label=name,
        custom_patterns=policy.sensitive_selectors,
    )

    if name:
        name, changed_n = policy.redactor.redact_text(name)
        redacted = redacted or changed_n
    if description:
        description, changed_d = policy.redactor.redact_text(description)
        redacted = redacted or changed_d

    safe_value: str | None = None
    if value:
        if sensitive:
            safe_value = REDACTED
            redacted = True
        else:
            safe_value, changed_v = policy.redactor.redact_text(value)
            redacted = redacted or changed_v
    elif sensitive and "value" in raw:
        safe_value = ""

    clean_props, changed_p = policy.redactor.redact_data(props)
    redacted = redacted or changed_p

    node_dict: dict[str, Any] = {
        "node_id": str(raw.get("nodeId", "")),
        "role": role,
    }
    if name:
        node_dict["name"] = name
    if safe_value is not None:
        node_dict["value"] = safe_value
    if description:
        node_dict["description"] = description
    if isinstance(raw.get("backendDOMNodeId"), int):
        node_dict["backend_dom_node_id"] = raw["backendDOMNodeId"]
    if isinstance(clean_props, dict) and clean_props:
        node_dict["properties"] = clean_props
    return node_dict, redacted


def build_accessibility_tree(
    raw_nodes: Sequence[dict[str, Any]],
    *,
    policy: Policy,
    interesting_only: bool = True,
    max_depth: int | None = None,
    max_nodes: int = 500,
) -> tuple[dict[str, Any] | None, int, bool, bool]:
    """Convert raw CDP AX nodes into a redacted, depth/count-bounded hierarchy."""
    if max_nodes < 1:
        raise ValueError("max_nodes must be >= 1")
    by_id: dict[str, dict[str, Any]] = {}
    child_ids_seen: set[str] = set()
    for node in raw_nodes:
        nid = str(node.get("nodeId", ""))
        if not nid:
            continue
        by_id[nid] = node
        for cid in node.get("childIds", []) or []:
            child_ids_seen.add(str(cid))

    if not by_id:
        return None, 0, False, False

    root_id = next((nid for nid in by_id if nid not in child_ids_seen), next(iter(by_id)))
    count = 0
    truncated = False
    any_redacted = False

    def _visit(nid: str, depth: int) -> list[dict[str, Any]]:
        nonlocal count, truncated, any_redacted
        raw = by_id.get(nid)
        if raw is None:
            return []
        if max_depth is not None and depth > max_depth:
            truncated = True
            return []

        role = _extract_ax_str(raw.get("role")) or "generic"
        name = _extract_ax_str(raw.get("name"))
        is_ignored = bool(raw.get("ignored", False))
        raw_children = [str(c) for c in (raw.get("childIds", []) or [])]

        skip_self = interesting_only and (
            is_ignored or (role in _TRIVIAL_ROLES and not name and nid != root_id)
        )
        if skip_self:
            hoisted: list[dict[str, Any]] = []
            for cid in raw_children:
                if count >= max_nodes:
                    truncated = True
                    break
                hoisted.extend(_visit(cid, depth))
            return hoisted

        if count >= max_nodes:
            truncated = True
            return []

        count += 1
        sanitized, node_redacted = _sanitize_node_fields(raw, policy=policy)
        any_redacted = any_redacted or node_redacted

        children: list[dict[str, Any]] = []
        if max_depth is None or depth < max_depth:
            for cid in raw_children:
                if count >= max_nodes:
                    truncated = True
                    break
                children.extend(_visit(cid, depth + 1))
        elif raw_children:
            truncated = True

        if children:
            sanitized["children"] = children
        return [sanitized]

    built = _visit(root_id, 0)
    return (built[0] if built else None), count, truncated, any_redacted


async def capture_accessibility_snapshot(
    session: CDPSession,
    *,
    policy: Policy,
    url: str,
    interesting_only: bool = True,
    max_depth: int | None = None,
    max_nodes: int = 500,
    max_chars: int = 32000,
) -> dict[str, Any]:
    """Capture, redact, and bound a CDP Accessibility tree snapshot for AI agents."""
    raw_nodes = await fetch_ax_nodes(session, max_depth=max_depth)
    tree, node_count, truncated, redacted = build_accessibility_tree(
        raw_nodes,
        policy=policy,
        interesting_only=interesting_only,
        max_depth=max_depth,
        max_nodes=max_nodes,
    )

    payload: dict[str, Any] = {
        "url": policy.redactor.redact_text(url)[0],
        "root": tree,
        "node_count": node_count,
        "truncated": truncated,
        "redacted": redacted,
    }
    encoded = json.dumps(payload, ensure_ascii=True)
    if len(encoded) > max_chars:
        # Shrink node budget proportionally so large nodes still fit max_chars when possible
        seen_limits: set[int] = set()
        shrink_candidates = [
            max(1, node_count // 2),
            max(1, node_count // 4),
            10,
            3,
            1,
        ]
        for limit in shrink_candidates:
            if limit >= node_count or limit in seen_limits:
                continue
            seen_limits.add(limit)
            shrunk, count_s, _, red_s = build_accessibility_tree(
                raw_nodes,
                policy=policy,
                interesting_only=interesting_only,
                max_depth=max_depth,
                max_nodes=limit,
            )
            candidate: dict[str, Any] = {
                "url": payload["url"],
                "root": shrunk,
                "node_count": count_s,
                "truncated": True,
                "redacted": redacted or red_s,
            }
            if len(json.dumps(candidate, ensure_ascii=True)) <= max_chars:
                return candidate
        excerpt, _ = bound_text(encoded, max_chars=max_chars)
        return {
            "url": payload["url"],
            "root": None,
            "excerpt": excerpt,
            "node_count": node_count,
            "truncated": True,
            "redacted": redacted,
        }
    return payload
