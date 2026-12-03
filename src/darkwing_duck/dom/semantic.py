"""Semantic locators (get_by_role, get_by_label, get_by_text) via CDP AX & DOM."""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any

from ..cdp.connection import CDPSession
from ..exceptions import CDPError, SelectorError
from .selectors import DOMQueryContext, evaluate_object_ids

_LABELABLE_AX_ROLES = frozenset(
    {
        "textbox",
        "searchbox",
        "combobox",
        "checkbox",
        "radio",
        "spinbutton",
        "slider",
        "listbox",
        "switch",
        "button",
        "menuitemcheckbox",
        "menuitemradio",
    }
)

_DOM_ROLE_FALLBACK_JS = """
(() => {
  const role = %ROLE%.toLowerCase();
  const wantName = %NAME_JSON%;
  const exact = %EXACT%;
  const isRegex = %IS_REGEX%;
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const re = isRegex && wantName !== null ? new RegExp(wantName, exact ? "" : "i") : null;
  const matchesText = (cand) => {
    if (wantName === null) return true;
    const text = norm(cand);
    if (re) return re.test(text);
    if (exact) return text === norm(wantName);
    return text.toLowerCase().includes(norm(wantName).toLowerCase());
  };
  const implicitRole = (el) => {
    const explicit = el.getAttribute("role");
    if (explicit) return explicit.toLowerCase();
    const tag = (el.tagName || "").toUpperCase();
    const type = (el.getAttribute("type") || "text").toLowerCase();
    if (tag === "BUTTON") return "button";
    if (tag === "A" && el.hasAttribute("href")) return "link";
    if (tag === "SELECT") return el.multiple ? "listbox" : "combobox";
    if (tag === "TEXTAREA") return "textbox";
    if (tag === "INPUT") {
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "submit" || type === "button" || type === "reset") return "button";
      if (type === "search") return "searchbox";
      if (type === "range") return "slider";
      if (type === "number") return "spinbutton";
      return "textbox";
    }
    if (/^H[1-6]$/.test(tag)) return "heading";
    if (tag === "IMG") return "img";
    return "";
  };
  const accessibleName = (el) => {
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel) return ariaLabel;
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const joined = labelledBy
        .split(/\\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((n) => n.textContent || "")
        .join(" ");
      if (joined.trim()) return joined;
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) return lbl.textContent || "";
    }
    const parentLabel = el.closest("label");
    if (parentLabel) return parentLabel.textContent || "";
    const tag = (el.tagName || "").toUpperCase();
    if (tag === "INPUT" && ["submit", "button", "reset"].includes((el.type || "").toLowerCase())) {
      return el.value || "";
    }
    return el.getAttribute("alt") || el.getAttribute("title") || el.textContent || "";
  };
  return Array.from(document.querySelectorAll("*")).filter((el) => {
    if (implicitRole(el) !== role) return false;
    return matchesText(accessibleName(el));
  });
})()
"""

_DOM_LABEL_FALLBACK_JS = """
(() => {
  const want = %TEXT_JSON%;
  const exact = %EXACT%;
  const isRegex = %IS_REGEX%;
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const re = isRegex ? new RegExp(want, exact ? "" : "i") : null;
  const matchesText = (cand) => {
    const text = norm(cand);
    if (!text) return false;
    if (re) return re.test(text);
    if (exact) return text === norm(want);
    return text.toLowerCase().includes(norm(want).toLowerCase());
  };
  const seen = new Set();
  const out = [];
  const push = (el) => {
    if (el && !seen.has(el)) {
      seen.add(el);
      out.push(el);
    }
  };
  const selectors = (
    "input, textarea, select, button, "
    + "[role='textbox'], [role='combobox'], [role='checkbox'], [role='radio'], [role='searchbox']"
  );
  for (const el of document.querySelectorAll(selectors)) {
    const aria = el.getAttribute("aria-label");
    if (aria && matchesText(aria)) {
      push(el);
      continue;
    }
    const lb = el.getAttribute("aria-labelledby");
    if (lb) {
      const joined = lb
        .split(/\\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((n) => n.textContent || "")
        .join(" ");
      if (matchesText(joined)) {
        push(el);
        continue;
      }
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && matchesText(lbl.textContent || "")) {
        push(el);
        continue;
      }
    }
    const wrap = el.closest("label");
    if (wrap && matchesText(wrap.textContent || "")) {
      push(el);
      continue;
    }
    const ph = el.getAttribute("placeholder");
    if (ph && matchesText(ph)) {
      push(el);
    }
  }
  return out;
})()
"""

_DOM_TEXT_JS = """
(() => {
  const want = %TEXT_JSON%;
  const exact = %EXACT%;
  const isRegex = %IS_REGEX%;
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const re = isRegex ? new RegExp(want, exact ? "" : "i") : null;
  const matches = (cand) => {
    const text = norm(cand);
    if (!text) return false;
    if (re) return re.test(text);
    if (exact) return text === norm(want);
    return text.toLowerCase().includes(norm(want).toLowerCase());
  };
  const skipTags = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const out = [];
  const all = Array.from(document.querySelectorAll("*"));
  for (const el of all) {
    if (skipTags.has((el.tagName || "").toUpperCase())) continue;
    const rawText = el.innerText !== undefined ? el.innerText : el.textContent;
    if (!matches(rawText || "")) continue;
    const childMatches = Array.from(el.children).some((child) => {
      if (skipTags.has((child.tagName || "").toUpperCase())) return false;
      const ctext = child.innerText !== undefined ? child.innerText : child.textContent;
      return matches(ctext || "");
    });
    if (!childMatches) {
      out.push(el);
    }
  }
  return out;
})()
"""


def _extract_ax_str(field: Any) -> str:
    if isinstance(field, dict):
        val = field.get("value")
        return str(val) if val is not None else ""
    return str(field) if field is not None else ""


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _matches_target(
    candidate: str,
    target: str | re.Pattern[str],
    *,
    exact: bool,
) -> bool:
    norm_cand = _normalize_ws(candidate)
    if isinstance(target, re.Pattern):
        return target.search(norm_cand) is not None
    norm_target = _normalize_ws(target)
    if exact:
        return norm_cand == norm_target
    return norm_target.lower() in norm_cand.lower()


def validate_semantic_arg(value: str | re.Pattern[str], label: str) -> str | re.Pattern[str]:
    """Validate non-empty string or compiled regex for semantic locators."""
    if isinstance(value, re.Pattern):
        return value
    if not isinstance(value, str) or not value.strip():
        raise SelectorError(f"Semantic {label} pattern must be a non-empty string or regex")
    return value


def format_semantic_selector(
    kind: str,
    primary: str | re.Pattern[str],
    *,
    name: str | re.Pattern[str] | None = None,
) -> str:
    """Build a human-readable descriptor for diagnostics and error messages."""
    p_desc = primary.pattern if isinstance(primary, re.Pattern) else primary
    if name is not None:
        n_desc = name.pattern if isinstance(name, re.Pattern) else name
        return f"{kind}={p_desc}[name={n_desc!r}]"
    return f"{kind}={p_desc!r}"


async def _resolve_backend_ids_to_object_ids(
    session: CDPSession,
    backend_ids: list[int],
) -> list[str]:
    object_ids: list[str] = []
    for bid in backend_ids:
        with contextlib.suppress(CDPError):
            res = await session.send("DOM.resolveNode", {"backendNodeId": bid})
            obj = res.get("object", {})
            oid = obj.get("objectId") if isinstance(obj, dict) else None
            if isinstance(oid, str) and oid:
                object_ids.append(oid)
    return object_ids


async def resolve_by_role_object_ids(
    ctx: DOMQueryContext,
    role: str,
    *,
    name: str | re.Pattern[str] | None = None,
    exact: bool = False,
    use_ax_tree: bool = True,
) -> list[str]:
    """Resolve elements matching ARIA/AX role and optional accessible name."""
    target_role = role.strip().lower()
    if use_ax_tree:
        try:
            with contextlib.suppress(CDPError):
                await ctx.session.send("Accessibility.enable")
            res = await ctx.session.send("Accessibility.getFullAXTree", {})
            nodes = res.get("nodes", [])
            if isinstance(nodes, list) and nodes:
                backend_ids: list[int] = []
                for node in nodes:
                    if not isinstance(node, dict) or node.get("ignored"):
                        continue
                    node_role = _extract_ax_str(node.get("role")).lower()
                    if node_role != target_role:
                        continue
                    if name is not None:
                        ax_name = _extract_ax_str(node.get("name"))
                        if not _matches_target(ax_name, name, exact=exact):
                            continue
                    bid = node.get("backendDOMNodeId")
                    if isinstance(bid, int):
                        backend_ids.append(bid)
                if backend_ids:
                    resolved = await _resolve_backend_ids_to_object_ids(ctx.session, backend_ids)
                    if resolved:
                        return resolved
                if any(isinstance(n, dict) and "backendDOMNodeId" in n for n in nodes):
                    return []
        except CDPError:
            pass

    if isinstance(name, re.Pattern):
        name_json = json.dumps(name.pattern)
        is_regex = "true"
    elif name is not None:
        name_json = json.dumps(name)
        is_regex = "false"
    else:
        name_json = "null"
        is_regex = "false"

    expr = (
        _DOM_ROLE_FALLBACK_JS.replace("%ROLE%", json.dumps(target_role))
        .replace("%NAME_JSON%", name_json)
        .replace("%EXACT%", "true" if exact else "false")
        .replace("%IS_REGEX%", is_regex)
    )
    return await evaluate_object_ids(
        ctx.session,
        expr,
        context_id=ctx.execution_context_id,
        selector=format_semantic_selector("role", target_role, name=name),
    )


async def resolve_by_label_object_ids(
    ctx: DOMQueryContext,
    text: str | re.Pattern[str],
    *,
    exact: bool = False,
    use_ax_tree: bool = True,
) -> list[str]:
    """Resolve labelable controls matching accessible label or placeholder text."""
    if use_ax_tree:
        try:
            with contextlib.suppress(CDPError):
                await ctx.session.send("Accessibility.enable")
            res = await ctx.session.send("Accessibility.getFullAXTree", {})
            nodes = res.get("nodes", [])
            if isinstance(nodes, list) and nodes:
                backend_ids: list[int] = []
                for node in nodes:
                    if not isinstance(node, dict) or node.get("ignored"):
                        continue
                    node_role = _extract_ax_str(node.get("role")).lower()
                    if node_role not in _LABELABLE_AX_ROLES:
                        continue
                    ax_name = _extract_ax_str(node.get("name"))
                    if ax_name and _matches_target(ax_name, text, exact=exact):
                        bid = node.get("backendDOMNodeId")
                        if isinstance(bid, int):
                            backend_ids.append(bid)
                if backend_ids:
                    resolved = await _resolve_backend_ids_to_object_ids(ctx.session, backend_ids)
                    if resolved:
                        return resolved
        except CDPError:
            pass

    text_json = json.dumps(text.pattern if isinstance(text, re.Pattern) else text)
    is_regex = "true" if isinstance(text, re.Pattern) else "false"
    expr = (
        _DOM_LABEL_FALLBACK_JS.replace("%TEXT_JSON%", text_json)
        .replace("%EXACT%", "true" if exact else "false")
        .replace("%IS_REGEX%", is_regex)
    )
    return await evaluate_object_ids(
        ctx.session,
        expr,
        context_id=ctx.execution_context_id,
        selector=format_semantic_selector("label", text),
    )


async def resolve_by_text_object_ids(
    ctx: DOMQueryContext,
    text: str | re.Pattern[str],
    *,
    exact: bool = False,
) -> list[str]:
    """Resolve deepest visible DOM elements matching visible text content."""
    text_json = json.dumps(text.pattern if isinstance(text, re.Pattern) else text)
    is_regex = "true" if isinstance(text, re.Pattern) else "false"
    expr = (
        _DOM_TEXT_JS.replace("%TEXT_JSON%", text_json)
        .replace("%EXACT%", "true" if exact else "false")
        .replace("%IS_REGEX%", is_regex)
    )
    return await evaluate_object_ids(
        ctx.session,
        expr,
        context_id=ctx.execution_context_id,
        selector=format_semantic_selector("text", text),
    )
