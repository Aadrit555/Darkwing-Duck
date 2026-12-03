# Architecture

Darkwing-Duck replaces external automation drivers with an in-house native Chrome DevTools Protocol (CDP) stack designed around explicit security boundaries and clean lifecycle handling.

For the extended deep-dive walkthrough, see [explain.md](../explain.md) and [Architecture & Security Decisions](scope-decisions.md).

## Component Layers

```text
  Sync API (Browser, Page, Locator)      MCP Server (darkwing-duck mcp)
        | (_LoopPortal thread)                | (stdio JSON-RPC 2.0 + _tool_lock)
        +------------------+------------------+
                           |
                           v
           Async Core (AsyncBrowser, AsyncBrowserContext, AsyncPage)
            |-- Policy Engine & Dry-Run (Policy, HostRule, Permissions, Redactor)
            |-- TargetManager (Target.setAutoAttach waitForDebuggerOnStart=True)
            |-- PageLifecycle + NavigationController + Accessibility + Screenshot
            |-- DOM Engine (Selectors, AsyncLocator, Semantic AX/DOM, ElementHandle)
            |-- Input Engine (AsyncMouse, AsyncKeyboard)
            |-- NetworkMonitor + Browser Fetch Gate (Fetch.enable + Network.enable)
                           |
                           v
           CDP Connection Multiplexer (CDPConnection, CDPSession, EventDispatcher)
                           |
                           v
           WebSocket Transport (websockets, loopback proxy=None) <-> Local Chromium
```

## Module Map

- `src/darkwing_duck/cdp/`: Wire framing, ID correlation, `EventDispatcher`, session multiplexing, and bounded pending command/listener queues.
- `src/darkwing_duck/browser/`: Chromium executable discovery, loopback `--remote-debugging-port=0` process supervisor, zero-race `TargetManager`, and isolated `AsyncBrowserContext`.
- `src/darkwing_duck/security/`: Pure IDNA/port `HostRule`, IP/DNS SSRF blocking, secret/token `Redactor`, `ActionCategory` permission defaults, and `EgressAllowlistProxy`.
- `src/darkwing_duck/policy.py` & `audit.py`: Central `Policy.evaluate()` / enforcement engine, `robots.txt` cache, per-host pacing, and schema `1.0` JSONL `AuditLog`.
- `src/darkwing_duck/page/`, `dom/`, `input/`, `network/`: Page lifecycle, navigation verdicts, AX snapshots, bounded screenshots, CSS & semantic locators, physical input, and network interception.
- `src/darkwing_duck/mcp_server.py` & `cli.py`: Restricted-by-default stdio MCP server, `doctor`, `report`, `bundle`, `mcp-setup`, and `proxy`.
