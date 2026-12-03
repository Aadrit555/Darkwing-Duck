"""Policy-enforcing Model Context Protocol (MCP) stdio server for Darkwing-Duck."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from . import __version__
from .browser import AsyncBrowser
from .browser.launcher import find_chromium_executable
from .config import LaunchConfig
from .exceptions import (
    ActionNotAllowed,
    BrowserLaunchError,
    ChallengeEncountered,
    DarkwingDuckError,
    HostNotAllowed,
    PolicyConfigurationError,
    RateLimited,
)
from .page import AsyncPage
from .page.screenshot import ImageFormat
from .policy import Policy
from .security.network_rules import HostRule, parse_host_rule
from .security.permissions import (
    ALL_ACTION_CATEGORIES,
    ActionCategory,
    ApprovalHandler,
    PermissionLevel,
    PolicyProfile,
)
from .security.redaction import (
    REDACTED,
    bound_text,
    is_sensitive_field,
    sanitize_url_summary,
)

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_STATELESS_TOOLS = frozenset(
    {"darkwing_doctor", "browser_status", "audit_summary", "policy_evaluate"}
)

_ToolFn = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def _tool_spec(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
    }


_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool_spec(
        "darkwing_doctor",
        "Check local Chrome/Chromium availability, policy readiness, and runtime diagnostics.",
        {},
    ),
    _tool_spec(
        "browser_launch",
        "Launch a managed Chromium browser governed by server Darkwing-Duck policy.",
        {
            "headless": {"type": "boolean", "default": True},
            "allowed_hosts": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional host list to narrow (never expand) server allowed_hosts."
                ),
            },
            "requests_per_second": {
                "type": "number",
                "description": "Optional per-host rate cap <= server requests_per_second.",
            },
        },
    ),
    _tool_spec(
        "browser_status",
        "Return active browser connection state, open tabs, active target_id, and audit summary.",
        {},
    ),
    _tool_spec(
        "browser_close",
        "Close the active Chromium browser session and clean up temporary profiles.",
        {},
    ),
    _tool_spec(
        "page_new",
        "Open a new browser tab, optionally navigating to an initial HTTP/HTTPS URL.",
        {
            "url": {"type": "string", "default": "about:blank"},
            "wait_until": {"type": "string", "enum": ["load", "domcontentloaded", "commit"]},
        },
    ),
    _tool_spec(
        "page_navigate",
        "Navigate a tab to an HTTP/HTTPS URL with host allowlist, robots.txt, and pacing checks.",
        {
            "url": {"type": "string"},
            "target_id": {"type": "string"},
            "wait_until": {
                "type": "string",
                "enum": ["load", "domcontentloaded", "commit"],
                "default": "load",
            },
        },
        required=["url"],
    ),
    _tool_spec(
        "page_history",
        "Navigate backward, forward, or reload the current page.",
        {
            "action": {"type": "string", "enum": ["back", "forward", "reload"]},
            "target_id": {"type": "string"},
            "wait_until": {
                "type": "string",
                "enum": ["load", "domcontentloaded", "commit"],
                "default": "load",
            },
        },
        required=["action"],
    ),
    _tool_spec(
        "page_state",
        "Inspect current URL, document title, visible text excerpt, and optional HTML.",
        {
            "target_id": {"type": "string"},
            "include_html": {"type": "boolean", "default": False},
            "max_chars": {"type": "integer", "default": 8000},
        },
    ),
    _tool_spec(
        "dom_query",
        "Query DOM elements by CSS selector and return counts, text, state, and bounding boxes.",
        {
            "selector": {"type": "string"},
            "target_id": {"type": "string"},
            "limit": {"type": "integer", "default": 10},
        },
        required=["selector"],
    ),
    _tool_spec(
        "dom_click",
        "Scroll element matching CSS selector into view and click it using CDP mouse events.",
        {
            "selector": {"type": "string"},
            "index": {"type": "integer"},
            "target_id": {"type": "string"},
            "consequential": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Mark click as submitting a consequential action for approval checks."
                ),
            },
        },
        required=["selector"],
    ),
    _tool_spec(
        "dom_fill",
        "Fill an input or textarea matching a CSS selector and dispatch input/change events.",
        {
            "selector": {"type": "string"},
            "value": {"type": "string"},
            "index": {"type": "integer"},
            "target_id": {"type": "string"},
        },
        required=["selector", "value"],
    ),
    _tool_spec(
        "dom_select",
        "Select option(s) by value or label on a <select> element matching a CSS selector.",
        {
            "selector": {"type": "string"},
            "values": {"type": "array", "items": {"type": "string"}},
            "index": {"type": "integer"},
            "target_id": {"type": "string"},
        },
        required=["selector", "values"],
    ),
    _tool_spec(
        "input_press",
        "Dispatch physical CDP keyboard press/chord or type_text into the active page.",
        {
            "key": {
                "type": "string",
                "description": "Key or chord such as 'Enter' or 'Control+a'.",
            },
            "text": {
                "type": "string",
                "description": "Text string to type character by character.",
            },
            "target_id": {"type": "string"},
        },
    ),
    _tool_spec(
        "input_scroll",
        "Scroll the page via CDP mouse wheel delta_x / delta_y.",
        {
            "delta_x": {"type": "number", "default": 0.0},
            "delta_y": {"type": "number", "default": 300.0},
            "target_id": {"type": "string"},
        },
    ),
    _tool_spec(
        "audit_summary",
        "Return sanitized Darkwing-Duck audit summary and recent events (no secrets or queries).",
        {"limit": {"type": "integer", "default": 20}},
    ),
    _tool_spec(
        "policy_evaluate",
        "Dry-run Policy.evaluate check without side effects, navigation, or browser mutation.",
        {
            "action": {"type": "string", "enum": list(ALL_ACTION_CATEGORIES)},
            "destination": {"type": "string"},
            "selector": {"type": "string"},
            "target_id": {"type": "string"},
            "summary": {"type": "string"},
        },
        required=["action"],
    ),
    _tool_spec(
        "page_accessibility",
        "Return a redacted, size-bounded CDP accessibility tree snapshot.",
        {
            "target_id": {"type": "string"},
            "interesting_only": {"type": "boolean", "default": True},
            "max_depth": {"type": "integer"},
            "max_nodes": {"type": "integer", "default": 300},
            "max_chars": {"type": "integer", "default": 16000},
        },
    ),
    _tool_spec(
        "page_screenshot",
        "Capture a bounded viewport or full-page screenshot returned as MCP image content.",
        {
            "target_id": {"type": "string"},
            "full_page": {"type": "boolean", "default": False},
            "format": {
                "type": "string",
                "enum": ["png", "jpeg", "webp"],
                "default": "png",
            },
            "quality": {"type": "integer"},
            "path": {"type": "string"},
            "overwrite": {"type": "boolean", "default": False},
            "mask_sensitive": {"type": "boolean", "default": True},
        },
    ),
    _tool_spec(
        "page_wait",
        "Wait for a URL pattern, DOM selector state, or page load state.",
        {
            "target_id": {"type": "string"},
            "url": {"type": "string"},
            "selector": {"type": "string"},
            "state": {
                "type": "string",
                "enum": ["attached", "detached", "visible", "hidden"],
                "default": "visible",
            },
            "load_state": {"type": "string", "enum": ["load", "domcontentloaded"]},
            "timeout_ms": {"type": "number", "default": 5000.0},
        },
    ),
]

_TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    spec["name"]: frozenset(spec["inputSchema"]["properties"].keys()) for spec in _TOOL_DEFINITIONS
}

_TOOL_ACTION_MAP: dict[str, ActionCategory] = {
    "darkwing_doctor": "observe",
    "browser_launch": "browser_admin",
    "browser_status": "observe",
    "browser_close": "browser_admin",
    "page_new": "navigate",
    "page_navigate": "navigate",
    "page_history": "navigate",
    "page_state": "inspect",
    "page_accessibility": "inspect",
    "page_screenshot": "inspect",
    "page_wait": "inspect",
    "dom_query": "inspect",
    "dom_click": "interact",
    "dom_fill": "fill_ordinary",
    "dom_select": "interact",
    "input_press": "interact",
    "input_scroll": "interact",
    "audit_summary": "observe",
    "policy_evaluate": "observe",
}


class DarkwingMCPServer:
    """Stateful MCP server holding a single managed AsyncBrowser and authoritative Policy."""

    def __init__(
        self,
        *,
        profile: PolicyProfile = "restricted",
        locked_allowed_hosts: Sequence[str] | None = None,
        default_respect_robots: bool = True,
        default_requests_per_second: float = 0.5,
        default_audit_path: str | Path | None = None,
        default_executable_path: str | Path | None = None,
        allow_private_networks: bool | None = None,
        check_dns: bool = False,
        action_permissions: Mapping[ActionCategory, PermissionLevel] | None = None,
        approval_handler: ApprovalHandler | None = None,
        sensitive_selectors: Sequence[str] = (),
        fail_on_audit_error: bool | None = None,
        default_headless: bool = True,
        screenshot_dir: str | Path | None = None,
    ) -> None:
        self._profile: PolicyProfile = profile
        self._locked_allowed_hosts = (
            tuple(locked_allowed_hosts) if locked_allowed_hosts is not None else None
        )
        self._default_respect_robots = default_respect_robots
        self._default_requests_per_second = default_requests_per_second
        self._default_audit_path = default_audit_path
        self._default_executable_path = default_executable_path
        self._default_headless = default_headless
        self._screenshot_dir = screenshot_dir

        self._browser: AsyncBrowser | None = None
        self._active_target_id: str | None = None
        self._narrowed_hosts: tuple[HostRule, ...] | None = None
        self._tool_lock = asyncio.Lock()
        self._config_error: str | None = None

        try:
            self._policy = Policy(
                profile=profile,
                allowed_hosts=self._locked_allowed_hosts,
                respect_robots=default_respect_robots,
                requests_per_second=default_requests_per_second,
                audit_path=default_audit_path,
                allow_private_networks=allow_private_networks,
                check_dns=check_dns,
                action_permissions=action_permissions,
                approval_handler=approval_handler,
                sensitive_selectors=sensitive_selectors,
                fail_on_audit_error=fail_on_audit_error,
            )
        except PolicyConfigurationError as exc:
            self._config_error = str(exc)
            deny_all: dict[ActionCategory, PermissionLevel] = {
                cat: "deny" for cat in ALL_ACTION_CATEGORIES
            }
            self._policy = Policy(
                profile="standard",
                allowed_hosts=(),
                respect_robots=default_respect_robots,
                requests_per_second=default_requests_per_second,
                audit_path=default_audit_path,
                allow_private_networks=False,
                action_permissions=deny_all,
                sensitive_selectors=sensitive_selectors,
                fail_on_audit_error=fail_on_audit_error,
            )

        self._handlers: dict[str, _ToolFn] = {
            "darkwing_doctor": self._tool_doctor,
            "browser_launch": self._tool_browser_launch,
            "browser_status": self._tool_browser_status,
            "browser_close": self._tool_browser_close,
            "page_new": self._tool_page_new,
            "page_navigate": self._tool_page_navigate,
            "page_history": self._tool_page_history,
            "page_state": self._tool_page_state,
            "dom_query": self._tool_dom_query,
            "dom_click": self._tool_dom_click,
            "dom_fill": self._tool_dom_fill,
            "dom_select": self._tool_dom_select,
            "input_press": self._tool_input_press,
            "input_scroll": self._tool_input_scroll,
            "audit_summary": self._tool_audit_summary,
            "policy_evaluate": self._tool_policy_evaluate,
            "page_accessibility": self._tool_page_accessibility,
            "page_screenshot": self._tool_page_screenshot,
            "page_wait": self._tool_page_wait,
        }

    async def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 MCP message and return a response dict (or None)."""
        msg_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if not isinstance(method, str):
            if msg_id is not None:
                return _jsonrpc_error(msg_id, -32600, "Invalid Request: missing method")
            return None

        if method == "notifications/initialized" or msg_id is None:
            return None

        if method == "initialize":
            req_ver = str(params.get("protocolVersion", "2024-11-05"))
            chosen_ver = (
                req_ver
                if req_ver in _SUPPORTED_PROTOCOL_VERSIONS
                else _SUPPORTED_PROTOCOL_VERSIONS[-1]
            )
            return _jsonrpc_result(
                msg_id,
                {
                    "protocolVersion": chosen_ver,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "darkwing-duck", "version": __version__},
                },
            )

        if method == "ping":
            return _jsonrpc_result(msg_id, {})

        if method == "logging/setLevel":
            return _jsonrpc_result(msg_id, {})

        if method == "resources/list":
            return _jsonrpc_result(msg_id, {"resources": []})

        if method == "resources/templates/list":
            return _jsonrpc_result(msg_id, {"resourceTemplates": []})

        if method == "prompts/list":
            return _jsonrpc_result(msg_id, {"prompts": []})

        if method == "tools/list":
            return _jsonrpc_result(msg_id, {"tools": _TOOL_DEFINITIONS})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or tool_name not in self._handlers:
                return _jsonrpc_error(msg_id, -32602, f"Unknown tool: {tool_name!r}")
            if not isinstance(arguments, dict):
                return _jsonrpc_error(msg_id, -32602, "Tool arguments must be an object")

            started_at = time.monotonic()
            tool_action = _TOOL_ACTION_MAP.get(tool_name, "interact")
            should_audit = tool_name not in ("audit_summary", "darkwing_doctor", "policy_evaluate")
            try:
                allowed_keys = _TOOL_ALLOWED_ARGS[tool_name]
                unknown_keys = sorted(set(arguments.keys()) - allowed_keys)
                if unknown_keys:
                    raise PolicyConfigurationError(
                        f"Unsupported argument(s) for {tool_name}: {', '.join(unknown_keys)}",
                        reason_code="UNSUPPORTED_TOOL_ARGUMENT",
                    )
                handler = self._handlers[tool_name]
                if tool_name in _STATELESS_TOOLS:
                    payload = await handler(arguments)
                else:
                    async with self._tool_lock:
                        payload = await handler(arguments)
                image_block = payload.pop("_mcp_image", None)
                safe_payload, _ = self._policy.redactor.redact_data(payload)
                content_blocks: list[dict[str, Any]] = [
                    {"type": "text", "text": json.dumps(safe_payload, indent=2)}
                ]
                if isinstance(image_block, dict):
                    content_blocks.append(image_block)
                if should_audit:
                    self._record_mcp_audit(
                        tool_name=tool_name,
                        action=tool_action,
                        verdict="allowed",
                        outcome="success",
                        duration_ms=(time.monotonic() - started_at) * 1000.0,
                        reason_codes=("ACTION_PERMITTED",),
                    )
                return _jsonrpc_result(
                    msg_id,
                    {
                        "content": content_blocks,
                        "isError": False,
                    },
                )
            except DarkwingDuckError as exc:
                safe_msg, _ = self._policy.redactor.redact_text(str(exc))
                if should_audit:
                    self._record_mcp_audit(
                        tool_name=tool_name,
                        action=tool_action,
                        verdict="denied",
                        outcome="denied",
                        duration_ms=(time.monotonic() - started_at) * 1000.0,
                        reason_codes=(exc.error_code,),
                        error_code=exc.error_code,
                        detail=safe_msg,
                    )
                err_payload: dict[str, Any] = {
                    "error_type": type(exc).__name__,
                    "error_code": exc.error_code,
                    "message": safe_msg,
                }
                if isinstance(exc, RateLimited):
                    err_payload["retry_after"] = exc.retry_after
                    err_payload["status"] = exc.status
                elif isinstance(exc, ChallengeEncountered):
                    err_payload["marker"] = exc.marker
                    err_payload["status"] = exc.status
                return _jsonrpc_result(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(err_payload, indent=2)}],
                        "isError": True,
                    },
                )
            except Exception as exc:
                safe_msg, _ = self._policy.redactor.redact_text(str(exc))
                if should_audit:
                    self._record_mcp_audit(
                        tool_name=tool_name,
                        action=tool_action,
                        verdict="failed",
                        outcome="failed",
                        duration_ms=(time.monotonic() - started_at) * 1000.0,
                        reason_codes=("INTERNAL_ERROR",),
                        error_code="INTERNAL_ERROR",
                        detail=safe_msg,
                    )
                err_payload = {
                    "error_type": type(exc).__name__,
                    "error_code": "INTERNAL_ERROR",
                    "message": safe_msg,
                }
                return _jsonrpc_result(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(err_payload, indent=2)}],
                        "isError": True,
                    },
                )

        return _jsonrpc_error(msg_id, -32601, f"Method not found: {method!r}")

    def _require_browser(self) -> AsyncBrowser:
        if self._browser is None or not self._browser.is_connected():
            raise DarkwingDuckError("No active browser. Call browser_launch first.")
        return self._browser

    async def _resolve_page(self, target_id: str | None = None) -> AsyncPage:
        browser = self._require_browser()
        pages = browser.pages
        if not pages:
            page = await browser.new_page()
            self._active_target_id = page.target_id
            return page

        lookup_id = target_id or self._active_target_id
        if lookup_id is not None:
            for page in pages:
                if page.target_id == lookup_id:
                    self._active_target_id = page.target_id
                    return page

        self._active_target_id = pages[-1].target_id
        return pages[-1]

    def _get_locator(self, page: AsyncPage, selector: str, index: int | None) -> Any:
        loc = page.locator(selector)
        if index is not None:
            return loc.nth(index)
        return loc

    def _record_mcp_audit(
        self,
        *,
        tool_name: str,
        action: ActionCategory,
        verdict: str,
        outcome: str,
        duration_ms: float,
        reason_codes: tuple[str, ...],
        error_code: str | None = None,
        detail: str = "",
    ) -> None:
        origin = ""
        if self._browser is not None and self._browser.is_connected():
            for page in self._browser.pages:
                if page.target_id == self._active_target_id:
                    origin = page.url
                    break
        with contextlib.suppress(Exception):
            self._policy.audit.record(
                "mcp_tool_call",
                origin=origin,
                verdict=verdict,
                detail=detail,
                target_id=self._active_target_id,
                source="mcp",
                tool=tool_name,
                action=action,
                reason_codes=reason_codes,
                outcome=outcome,
                duration_ms=duration_ms,
                error_code=error_code,
            )

    # ---- MCP Tool implementations ----

    async def _tool_doctor(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            exe = str(find_chromium_executable(self._default_executable_path))
            return {
                "status": "ok",
                "chromium_executable": exe,
                "version": __version__,
                "policy_profile": self._profile,
                "browser_launch_ready": self._config_error is None,
                "policy_error": self._config_error,
            }
        except BrowserLaunchError as exc:
            return {
                "status": "missing_chromium",
                "error": str(exc),
                "version": __version__,
                "policy_profile": self._profile,
                "browser_launch_ready": False,
                "policy_error": self._config_error,
            }

    async def _tool_browser_launch(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._config_error is not None:
            self._policy.audit.record(
                "escalation_blocked",
                verdict="policy_configuration_error",
                detail=self._config_error,
                source="mcp",
                tool="browser_launch",
                action="browser_admin",
                reason_codes=["POLICY_CONFIGURATION_ERROR"],
                outcome="denied",
                error_code="POLICY_CONFIGURATION_ERROR",
            )
            raise PolicyConfigurationError(
                self._config_error,
                reason_code="POLICY_CONFIGURATION_ERROR",
            )

        if self._browser is not None and self._browser.is_connected():
            return await self._tool_browser_status({})

        narrowed: tuple[HostRule, ...] | None = None
        if "allowed_hosts" in args and args["allowed_hosts"] is not None:
            raw_client_hosts = args["allowed_hosts"]
            if not isinstance(raw_client_hosts, list) or not all(
                isinstance(h, str) for h in raw_client_hosts
            ):
                raise PolicyConfigurationError("allowed_hosts must be a list of host strings")
            req_rules = tuple(parse_host_rule(h) for h in raw_client_hosts)
            narrowed = self._policy.narrow_hosts(raw_client_hosts)
            if self._policy.allowed_hosts is not None and len(narrowed or ()) != len(req_rules):
                self._policy.audit.record(
                    "escalation_blocked",
                    verdict="host_not_allowed",
                    detail="Client allowed_hosts attempted to expand server allowlist",
                    source="mcp",
                    tool="browser_launch",
                    action="browser_admin",
                    reason_codes=["HOST_NOT_ALLOWED"],
                    outcome="denied",
                    error_code="HOST_NOT_ALLOWED",
                )
                raise HostNotAllowed(
                    "Client allowed_hosts cannot expand server allowlist",
                    reason_code="HOST_NOT_ALLOWED",
                )
            if self._policy.profile == "restricted" and not narrowed:
                raise HostNotAllowed(
                    "Narrowed allowed_hosts cannot be empty in restricted profile",
                    reason_code="HOST_NOT_ALLOWED",
                )

        if "requests_per_second" in args and args["requests_per_second"] is not None:
            req_rps = float(args["requests_per_second"])
            if req_rps <= 0:
                raise PolicyConfigurationError("requests_per_second must be positive")
            if req_rps > self._policy.requests_per_second:
                raise PolicyConfigurationError(
                    "Client requests_per_second cannot exceed server rate limit",
                    reason_code="POLICY_CONFIGURATION_ERROR",
                )

        self._narrowed_hosts = narrowed
        cfg = LaunchConfig(
            headless=bool(args.get("headless", self._default_headless)),
            executable_path=self._default_executable_path,
            screenshot_dir=self._screenshot_dir,
        )
        self._browser = await AsyncBrowser.launch(policy=self._policy, config=cfg)
        if narrowed is not None:
            self._browser._default_context.set_narrowed_hosts(narrowed)
        page = await self._browser.new_page()
        self._active_target_id = page.target_id
        ver = await self._browser.version()
        effective_hosts = (
            [r.raw for r in narrowed]
            if narrowed is not None
            else (
                list(self._policy.allowed_hosts)
                if self._policy.allowed_hosts is not None
                else None
            )
        )
        return {
            "status": "launched",
            "product": ver.get("product"),
            "active_target_id": self._active_target_id,
            "policy_profile": self._policy.profile,
            "allowed_hosts": effective_hosts,
            "respect_robots": self._policy.respect_robots,
            "requests_per_second": self._policy.requests_per_second,
        }

    async def _tool_browser_status(self, args: dict[str, Any]) -> dict[str, Any]:
        connected = self._browser is not None and self._browser.is_connected()
        pages = (
            [{"target_id": p.target_id, "url": p.url} for p in self._browser.pages]
            if self._browser is not None and connected
            else []
        )
        return {
            "connected": connected,
            "active_target_id": self._active_target_id,
            "pages": pages,
            "audit_summary": self._policy.audit.summary(),
        }

    async def _tool_browser_close(self, args: dict[str, Any]) -> dict[str, Any]:
        await self.shutdown()
        return {"status": "closed", "audit_summary": self._policy.audit.summary()}

    async def _tool_page_new(self, args: dict[str, Any]) -> dict[str, Any]:
        browser = self._require_browser()
        url = str(args.get("url", "about:blank"))
        page = await browser.new_page()
        self._active_target_id = page.target_id
        status_code: int | None = None
        if url != "about:blank":
            wait_until = str(args.get("wait_until", "load"))
            resp = await page.goto(url, wait_until=wait_until)
            status_code = resp.status if resp is not None else None
        return {
            "target_id": page.target_id,
            "url": page.url,
            "title": await page.title(),
            "status": status_code,
        }

    async def _tool_page_navigate(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        url = str(args["url"])
        wait_until = str(args.get("wait_until", "load"))
        resp = await page.goto(url, wait_until=wait_until)
        return {
            "target_id": page.target_id,
            "url": page.url,
            "title": await page.title(),
            "status": resp.status if resp is not None else None,
            "redirects": [
                {"url": h.url, "status": h.status}
                for h in (resp.request.redirect_chain if resp and resp.request else ())
            ],
        }

    async def _tool_page_history(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        action = str(args["action"])
        wait_until = str(args.get("wait_until", "load"))
        if action == "back":
            resp = await page.go_back(wait_until=wait_until)
        elif action == "forward":
            resp = await page.go_forward(wait_until=wait_until)
        elif action == "reload":
            resp = await page.reload(wait_until=wait_until)
        else:
            raise ValueError(f"Unsupported history action: {action!r}")
        return {
            "target_id": page.target_id,
            "url": page.url,
            "title": await page.title(),
            "status": resp.status if resp is not None else None,
        }

    async def _tool_page_state(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        self._policy.enforce_action(
            "inspect",
            origin=page.url,
            target_id=page.target_id,
            source="mcp",
            tool="page_state",
        )
        max_allowed = (
            self._browser.config.max_output_chars if self._browser is not None else 8000
        )
        max_chars = max(100, min(int(args.get("max_chars", 8000)), max_allowed))
        raw_text = await page.evaluate("document.body ? document.body.innerText : ''")
        red_text, _ = self._policy.redactor.redact_text(str(raw_text or ""))
        bounded_text, truncated = bound_text(red_text, max_chars=max_chars)
        title_red, _ = self._policy.redactor.redact_text(await page.title())
        payload: dict[str, Any] = {
            "target_id": page.target_id,
            "url": page.url,
            "title": title_red,
            "text": bounded_text,
            "truncated": truncated,
        }
        if args.get("include_html"):
            raw_html = await page.content()
            red_html, _ = self._policy.redactor.redact_text(raw_html)
            bounded_html, html_trunc = bound_text(red_html, max_chars=max_chars)
            payload["html"] = bounded_html
            payload["html_truncated"] = html_trunc
        return payload

    async def _tool_dom_query(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        selector = str(args["selector"])
        self._policy.enforce_action(
            "inspect",
            origin=page.url,
            target_id=page.target_id,
            source="mcp",
            tool="dom_query",
            selector=selector,
        )
        limit = max(1, min(50, int(args.get("limit", 10))))
        loc = page.locator(selector)
        total = await loc.count()
        items: list[dict[str, Any]] = []
        handles = await loc.element_handles()
        try:
            for idx, handle in enumerate(handles[:limit]):
                meta = await handle.field_metadata()
                sensitive = is_sensitive_field(
                    selector=selector,
                    input_type=meta.get("type", ""),
                    name=meta.get("name", ""),
                    field_id=meta.get("id", ""),
                    autocomplete=meta.get("autocomplete", ""),
                    aria_label=meta.get("aria-label", ""),
                    custom_patterns=self._policy.sensitive_selectors,
                )
                if sensitive:
                    item_text = REDACTED
                else:
                    raw_item = (await handle.text_content() or "").strip()
                    red_item, _ = self._policy.redactor.redact_text(raw_item)
                    item_text, _ = bound_text(red_item, max_chars=500)
                items.append(
                    {
                        "index": idx,
                        "text": item_text,
                        "visible": await handle.is_visible(),
                        "enabled": await handle.is_enabled(),
                        "bounding_box": await handle.bounding_box(),
                    }
                )
        finally:
            for handle in handles:
                await handle.dispose()
        return {"selector": selector, "count": total, "items": items}

    async def _tool_dom_click(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        selector = str(args["selector"])
        if args.get("consequential"):
            self._policy.enforce_action(
                "submit_consequential",
                origin=page.url,
                target_id=page.target_id,
                source="mcp",
                tool="dom_click",
                summary=f"Consequential click on {selector}",
            )
        else:
            self._policy.enforce_action(
                "interact",
                origin=page.url,
                target_id=page.target_id,
                source="mcp",
                tool="dom_click",
            )
        loc = self._get_locator(page, selector, args.get("index"))
        await loc.click()
        return {"status": "clicked", "url": page.url, "title": await page.title()}

    async def _tool_dom_fill(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        selector = str(args["selector"])
        loc = self._get_locator(page, selector, args.get("index"))
        await loc.fill(str(args["value"]))
        return {"status": "filled", "selector": selector}

    async def _tool_dom_select(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        loc = self._get_locator(page, str(args["selector"]), args.get("index"))
        values = [str(v) for v in args.get("values", [])]
        selected = await loc.select_option(values)
        return {"status": "selected", "selected": selected}

    async def _tool_input_press(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        if "text" in args and args["text"] is not None:
            active_meta = await page.evaluate(
                """
                (() => {
                    const el = document.activeElement;
                    if (!el) return {};
                    const attr = (n) => (el.getAttribute ? (el.getAttribute(n) || "") : "");
                    return {
                        type: String(el.type || attr("type") || ""),
                        name: String(el.name || attr("name") || ""),
                        id: String(el.id || attr("id") || ""),
                        autocomplete: String(el.autocomplete || attr("autocomplete") || ""),
                        "aria-label": String(attr("aria-label") || "")
                    };
                })()
                """
            )
            meta = active_meta if isinstance(active_meta, dict) else {}
            action = self._policy.enforce_action(
                "fill_ordinary",
                origin=page.url,
                target_id=page.target_id,
                source="mcp",
                tool="input_press",
                field_metadata={str(k): str(v or "") for k, v in meta.items()},
            )
            text_val = str(args["text"])
            if action == "fill_sensitive":
                self._policy.redactor.register_secret(text_val)
            await page.keyboard.type_text(text_val)
            return {"status": "typed"}
        if "key" in args and args["key"] is not None:
            self._policy.enforce_action(
                "interact",
                origin=page.url,
                target_id=page.target_id,
                source="mcp",
                tool="input_press",
            )
            await page.keyboard.press(str(args["key"]))
            return {"status": "pressed", "key": str(args["key"])}
        raise ValueError("Specify either 'key' or 'text'")

    async def _tool_input_scroll(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        self._policy.enforce_action(
            "interact",
            origin=page.url,
            target_id=page.target_id,
            source="mcp",
            tool="input_scroll",
        )
        dx = float(args.get("delta_x", 0.0))
        dy = float(args.get("delta_y", 300.0))
        await page.mouse.wheel(delta_x=dx, delta_y=dy)
        return {"status": "scrolled", "delta_x": dx, "delta_y": dy}

    async def _tool_audit_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(0, int(args.get("limit", 20)))
        events = self._policy.audit.events()
        recent = events[-limit:] if limit > 0 else []
        return {
            "summary": self._policy.audit.summary(),
            "recent_events": recent,
        }

    async def _tool_policy_evaluate(self, args: dict[str, Any]) -> dict[str, Any]:
        action_raw = str(args["action"])
        if action_raw not in ALL_ACTION_CATEGORIES:
            raise ValueError(f"Unsupported action category: {action_raw!r}")
        action = action_raw
        narrowed = (
            self._browser._default_context._narrowed_hosts
            if self._browser is not None
            else None
        )
        decision = self._policy.evaluate(
            action,
            destination=args.get("destination"),
            target_id=args.get("target_id"),
            summary=str(args.get("summary") or ""),
            selector=str(args.get("selector") or ""),
            narrowed_hosts=narrowed,
        )
        return {
            "verdict": decision.verdict,
            "reason_codes": list(decision.reason_codes),
            "reasons": list(decision.reasons),
            "policy_profile": decision.policy_profile,
            "evaluated_action": decision.evaluated_action,
            "evaluated_destination": decision.evaluated_destination,
        }

    async def _tool_page_accessibility(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        raw_depth = args.get("max_depth")
        max_depth = int(raw_depth) if raw_depth is not None else None
        max_nodes = max(1, min(int(args.get("max_nodes", 300)), 1000))
        max_chars = max(256, min(int(args.get("max_chars", 16000)), 32000))
        return await page.accessibility_snapshot(
            interesting_only=bool(args.get("interesting_only", True)),
            max_depth=max_depth,
            max_nodes=max_nodes,
            max_chars=max_chars,
        )

    async def _tool_page_screenshot(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        raw_path = args.get("path")
        if raw_path is not None and self._screenshot_dir is None:
            raise ActionNotAllowed(
                "MCP screenshot file output requires operator-configured --screenshot-dir",
                reason_code="ACTION_NOT_ALLOWED",
            )
        fmt_raw = str(args.get("format", "png"))
        if fmt_raw not in ("png", "jpeg", "webp"):
            raise ValueError(f"Unsupported image format: {fmt_raw!r}")
        fmt = cast(ImageFormat, fmt_raw)
        quality = int(args["quality"]) if args.get("quality") is not None else None
        full_page = bool(args.get("full_page", False))
        img_bytes = await page.screenshot(
            path=raw_path,
            full_page=full_page,
            format=fmt,
            quality=quality,
            overwrite=bool(args.get("overwrite", False)),
            mask_sensitive=bool(args.get("mask_sensitive", True)),
        )
        b64 = base64.b64encode(img_bytes).decode("ascii")
        meta: dict[str, Any] = {
            "url": sanitize_url_summary(page.url),
            "format": fmt,
            "bytes": len(img_bytes),
            "full_page": full_page,
            "saved": raw_path is not None,
            "_mcp_image": {
                "type": "image",
                "data": b64,
                "mimeType": f"image/{fmt}",
            },
        }
        return meta

    async def _tool_page_wait(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        self._policy.enforce_action(
            "inspect",
            origin=page.url,
            target_id=page.target_id,
            source="mcp",
            tool="page_wait",
        )
        timeout_ms = float(args.get("timeout_ms", 5000.0))
        if timeout_ms <= 0 or timeout_ms > 60_000:
            raise ValueError("timeout_ms must be between 0 and 60000")
        timeout_s = timeout_ms / 1000.0

        if args.get("url") is not None:
            matched = await page.wait_for_url(str(args["url"]), timeout=timeout_s)
            safe_url, _ = self._policy.redactor.redact_text(matched)
            return {"status": "matched_url", "url": safe_url}
        if args.get("selector") is not None:
            state = str(args.get("state", "visible"))
            await page.wait_for_selector(str(args["selector"]), state=state, timeout=timeout_s)
            return {"status": "matched_selector", "selector": str(args["selector"]), "state": state}
        if args.get("load_state") is not None:
            load_state = str(args["load_state"])
            await page.wait_for_load_state(load_state, timeout=timeout_s)
            return {"status": "matched_load_state", "load_state": load_state}
        raise ValueError("Specify 'url', 'selector', or 'load_state'")

    async def shutdown(self) -> None:
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await self._browser.close()
            self._browser = None
            self._active_target_id = None


def _jsonrpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


async def run_stdio_server(server: DarkwingMCPServer) -> None:
    """Read newline-delimited JSON-RPC frames from stdin and write responses to stdout."""
    write_lock = asyncio.Lock()
    raw_out = getattr(sys.stdout, "buffer", None)
    orig_stdout = sys.stdout
    # Keep Python print() off stdout so dependencies/callbacks cannot corrupt JSON-RPC framing.
    if raw_out is not None and sys.stderr is not None:
        sys.stdout = sys.stderr

    async def _write(payload: dict[str, Any] | list[dict[str, Any]]) -> None:
        text = json.dumps(payload) + "\n"
        async with write_lock:
            if raw_out is not None:
                raw_out.write(text.encode("utf-8"))
                raw_out.flush()
            else:  # pragma: no cover
                orig_stdout.write(text)
                orig_stdout.flush()

    inflight_tasks: set[asyncio.Task[None]] = set()
    inflight_by_id: dict[str | int, asyncio.Task[None]] = {}

    async def _run_one(msg: dict[str, Any], req_key: str | int | None) -> None:
        try:
            response = await server.handle_message(msg)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if sys.stderr is not None:
                traceback.print_exc(file=sys.stderr)
            if msg.get("id") is not None:
                response = _jsonrpc_error(msg["id"], -32603, f"Internal error: {exc}")
            else:
                response = None
        finally:
            if req_key is not None:
                inflight_by_id.pop(req_key, None)

        if response is not None:
            await _write(response)

    async def _run_batch(batch: list[Any]) -> None:
        replies: list[dict[str, Any]] = []
        for item in batch:
            if not isinstance(item, dict):
                replies.append(
                    _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")
                )
                continue
            try:
                reply = await server.handle_message(item)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                if sys.stderr is not None:
                    traceback.print_exc(file=sys.stderr)
                if item.get("id") is not None:
                    reply = _jsonrpc_error(item["id"], -32603, f"Internal error: {exc}")
                else:
                    reply = None
            if reply is not None:
                replies.append(reply)
        if replies:
            await _write(replies)

    def _spawn(coro: Any, *, req_key: str | int | None = None) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        inflight_tasks.add(task)
        if req_key is not None:
            inflight_by_id[req_key] = task
        task.add_done_callback(inflight_tasks.discard)

    try:
        while True:
            raw_line = await asyncio.to_thread(sys.stdin.buffer.readline)
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").lstrip("\ufeff").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                await _write(_jsonrpc_error(None, -32700, f"Parse error: {exc}"))
                continue

            if isinstance(msg, list):
                if not msg:
                    await _write(_jsonrpc_error(None, -32600, "Invalid Request: empty batch"))
                    continue
                _spawn(_run_batch(msg))
                continue

            if not isinstance(msg, dict):
                await _write(_jsonrpc_error(None, -32600, "Invalid Request: expected JSON object"))
                continue

            if msg.get("method") == "notifications/cancelled":
                params = msg.get("params") or {}
                if isinstance(params, dict):
                    cancel_id = params.get("requestId")
                    if isinstance(cancel_id, (str, int)) and not isinstance(cancel_id, bool):
                        target = inflight_by_id.get(cancel_id)
                        if target is not None:
                            target.cancel()
                continue

            raw_id = msg.get("id")
            req_key = (
                raw_id
                if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool)
                else None
            )
            _spawn(_run_one(msg, req_key), req_key=req_key)

        if inflight_tasks:
            await asyncio.gather(*list(inflight_tasks), return_exceptions=True)
    finally:
        for task in list(inflight_tasks):
            if not task.done():
                task.cancel()
        if inflight_tasks:
            await asyncio.gather(*list(inflight_tasks), return_exceptions=True)
        sys.stdout = orig_stdout
        await server.shutdown()
