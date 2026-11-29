"""Policy-enforcing Model Context Protocol (MCP) stdio server for Darkwing-Duck."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import traceback
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .browser import AsyncBrowser
from .browser.launcher import find_chromium_executable
from .config import LaunchConfig
from .exceptions import (
    BrowserLaunchError,
    ChallengeEncountered,
    DarkwingDuckError,
    RateLimited,
)
from .page import AsyncPage
from .policy import Policy

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_STATELESS_TOOLS = frozenset({"darkwing_doctor", "browser_status", "audit_summary"})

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
        "Check local Chrome/Chromium availability and Darkwing-Duck runtime diagnostics.",
        {"executable_path": {"type": "string", "description": "Optional browser binary path."}},
    ),
    _tool_spec(
        "browser_launch",
        "Launch a managed Chromium browser governed by Darkwing-Duck navigation policy.",
        {
            "headless": {"type": "boolean", "default": False},
            "allowed_hosts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional host allowlist (locked if configured at server startup).",
            },
            "respect_robots": {"type": "boolean", "default": True},
            "requests_per_second": {"type": "number", "default": 0.5},
            "audit_path": {"type": "string"},
            "executable_path": {"type": "string"},
            "user_data_dir": {"type": "string"},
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
]


class DarkwingMCPServer:
    """Stateful MCP server holding a single managed AsyncBrowser and Policy."""

    def __init__(
        self,
        *,
        locked_allowed_hosts: Sequence[str] | None = None,
        default_respect_robots: bool = True,
        default_requests_per_second: float = 0.5,
        default_audit_path: str | Path | None = None,
        default_executable_path: str | Path | None = None,
    ) -> None:
        self._locked_allowed_hosts = (
            tuple(locked_allowed_hosts) if locked_allowed_hosts is not None else None
        )
        self._default_respect_robots = default_respect_robots
        self._default_requests_per_second = default_requests_per_second
        self._default_audit_path = default_audit_path
        self._default_executable_path = default_executable_path

        self._browser: AsyncBrowser | None = None
        self._active_target_id: str | None = None
        self._tool_lock = asyncio.Lock()
        self._policy = Policy(
            allowed_hosts=self._locked_allowed_hosts,
            respect_robots=default_respect_robots,
            requests_per_second=default_requests_per_second,
            audit_path=default_audit_path,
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

            try:
                handler = self._handlers[tool_name]
                if tool_name in _STATELESS_TOOLS:
                    payload = await handler(arguments)
                else:
                    async with self._tool_lock:
                        payload = await handler(arguments)
                return _jsonrpc_result(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                        "isError": False,
                    },
                )
            except DarkwingDuckError as exc:
                err_payload: dict[str, Any] = {
                    "error_type": type(exc).__name__,
                    "message": str(exc),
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
                err_payload = {
                    "error_type": type(exc).__name__,
                    "message": str(exc),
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

    # ---- MCP Tool implementations ----

    async def _tool_doctor(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_exe = args.get("executable_path") or self._default_executable_path
        try:
            exe = str(find_chromium_executable(raw_exe))
            return {"status": "ok", "chromium_executable": exe, "version": __version__}
        except BrowserLaunchError as exc:
            return {"status": "missing_chromium", "error": str(exc), "version": __version__}

    async def _tool_browser_launch(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._browser is not None and self._browser.is_connected():
            return await self._tool_browser_status({})

        allowed = (
            self._locked_allowed_hosts
            if self._locked_allowed_hosts is not None
            else args.get("allowed_hosts")
        )
        respect_robots = bool(args.get("respect_robots", self._default_respect_robots))
        rps = float(args.get("requests_per_second", self._default_requests_per_second))
        audit_path = args.get("audit_path", self._default_audit_path)
        self._policy = Policy(
            allowed_hosts=allowed,
            respect_robots=respect_robots,
            requests_per_second=rps,
            audit_path=audit_path,
        )

        exe_path = args.get("executable_path") or self._default_executable_path
        cfg = LaunchConfig(
            headless=bool(args.get("headless", False)),
            executable_path=exe_path,
            user_data_dir=args.get("user_data_dir"),
        )
        self._browser = await AsyncBrowser.launch(policy=self._policy, config=cfg)
        page = await self._browser.new_page()
        self._active_target_id = page.target_id
        ver = await self._browser.version()
        return {
            "status": "launched",
            "product": ver.get("product"),
            "active_target_id": self._active_target_id,
            "allowed_hosts": list(self._policy.allowed_hosts)
            if self._policy.allowed_hosts is not None
            else None,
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
        max_chars = max(100, int(args.get("max_chars", 8000)))
        text = await page.evaluate("document.body ? document.body.innerText : ''")
        text_str = str(text or "")
        payload: dict[str, Any] = {
            "target_id": page.target_id,
            "url": page.url,
            "title": await page.title(),
            "text": text_str[:max_chars],
            "truncated": len(text_str) > max_chars,
        }
        if args.get("include_html"):
            html = await page.content()
            payload["html"] = html[:max_chars]
        return payload

    async def _tool_dom_query(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        selector = str(args["selector"])
        limit = max(1, min(50, int(args.get("limit", 10))))
        loc = page.locator(selector)
        total = await loc.count()
        items: list[dict[str, Any]] = []
        handles = await loc.element_handles()
        try:
            for idx, handle in enumerate(handles[:limit]):
                items.append(
                    {
                        "index": idx,
                        "text": (await handle.text_content() or "").strip(),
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
        loc = self._get_locator(page, str(args["selector"]), args.get("index"))
        await loc.click()
        return {"status": "clicked", "url": page.url, "title": await page.title()}

    async def _tool_dom_fill(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        loc = self._get_locator(page, str(args["selector"]), args.get("index"))
        await loc.fill(str(args["value"]))
        return {"status": "filled", "value": await loc.input_value()}

    async def _tool_dom_select(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        loc = self._get_locator(page, str(args["selector"]), args.get("index"))
        values = [str(v) for v in args.get("values", [])]
        selected = await loc.select_option(values)
        return {"status": "selected", "selected": selected}

    async def _tool_input_press(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
        if "text" in args and args["text"] is not None:
            await page.keyboard.type_text(str(args["text"]))
            return {"status": "typed"}
        if "key" in args and args["key"] is not None:
            await page.keyboard.press(str(args["key"]))
            return {"status": "pressed", "key": str(args["key"])}
        raise ValueError("Specify either 'key' or 'text'")

    async def _tool_input_scroll(self, args: dict[str, Any]) -> dict[str, Any]:
        page = await self._resolve_page(args.get("target_id"))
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
