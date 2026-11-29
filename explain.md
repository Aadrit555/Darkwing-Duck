# Darkwing-Duck — Architecture & Technical Specification

**Version:** 0.1.0  
**Status:** Alpha (Native CDP)  
**Distribution:** `darkwing-duck`  
**Python package:** `darkwing_duck` (`src/darkwing_duck/`)  
**CLI command:** `darkwing-duck` (`report`, `doctor`, `mcp`, `mcp-setup`)  
**Runtime dependencies:** `websockets>=13,<18`, `certifi>=2024.0` (plus Python 3.10+ standard library)  
**License:** MIT

---

## 1. Project overview

Darkwing-Duck is a self-contained, policy-first Chromium automation framework built directly on the **Chrome DevTools Protocol (CDP)**. It manages the full lifecycle natively without Playwright, Selenium, or Puppeteer:

1. **Chromium discovery & launch:** Locates Google Chrome or Chromium across Windows/macOS/Linux, spawns with ephemeral loopback debugging (`--remote-debugging-port=0 --remote-debugging-address=127.0.0.1`), and reads `DevToolsActivePort` (or `/json/version`) for WebSocket discovery.
2. **Multiplexed CDP transport:** Maintains a single asynchronous WebSocket connection (`websockets.asyncio.client`) with concurrent request ID matching, `sessionId` demultiplexing, timeouts, and clean teardown.
3. **Policy-gated navigation:** Intercepts `Document` navigations at `Fetch.requestPaused` to enforce host allowlists, `robots.txt`, and per-host pacing before requests hit the network, while `Network` events monitor requests, redirects, timing, and failures.
4. **Navigation, DOM, and physical input engines:** Drives `Page`, `Runtime`, `DOM`, `Emulation`, and `Input` CDP domains directly for lifecycle tracking, CSS locators, element inspection, form filling, physical mouse events, and keyboard chords.
5. **Dual sync & async APIs:** Shares one async CDP implementation core across `AsyncBrowser` (`async_api`) and `Browser` (`sync_api`, bridged over a dedicated background asyncio loop thread `_LoopPortal`).

## 2. Design philosophy & boundaries

Darkwing-Duck prioritizes **predictable, bounded, diagnosable automation** over stealth:

- Does **not** patch Chromium, inject page-side anti-detection JavaScript, spoof Canvas/WebGL/Navigator fingerprints, or conceal automation.
- Does **not** solve CAPTCHAs, rotate proxies/identities, or retry blindly around access denials.
- Surfacing explicit stop conditions (`ChallengeEncountered`, `RateLimited`, `AccessDenied`, `RobotsDenied`, `HostNotAllowed`, `ServerFailure`) allows operator review or approved API integration.

## 3. Repository layout

```text
Darkwing-Duck/
├── README.md
├── explain.md
├── LICENSE
├── opencode.json
├── .mcp.json
├── .codex/config.toml
├── .cursor/mcp.json
├── .vscode/mcp.json
├── pyproject.toml
├── .gitignore
├── assets/
│   ├── logo-dark.jpg
│   └── logo-light.jpg
├── src/
│   └── darkwing_duck/
│       ├── __init__.py
│       ├── __main__.py
│       ├── config.py
│       ├── exceptions.py
│       ├── policy.py
│       ├── classify.py
│       ├── audit.py
│       ├── cli.py
│       ├── mcp_server.py
│       ├── mcp_setup.py
│       ├── async_api.py
│       ├── sync_api.py
│       ├── py.typed
│       ├── cdp/
│       │   ├── __init__.py
│       │   ├── protocol.py
│       │   ├── events.py
│       │   ├── transport.py
│       │   └── connection.py
│       ├── browser/
│       │   ├── __init__.py
│       │   ├── launcher.py
│       │   ├── manager.py
│       │   ├── target.py
│       │   ├── context.py
│       │   └── browser.py
│       ├── network/
│       │   ├── __init__.py
│       │   ├── response.py
│       │   └── monitor.py
│       ├── dom/
│       │   ├── __init__.py
│       │   ├── selectors.py
│       │   ├── element.py
│       │   └── locator.py
│       ├── input/
│       │   ├── __init__.py
│       │   ├── mouse.py
│       │   └── keyboard.py
│       └── page/
│           ├── __init__.py
│           ├── lifecycle.py
│           ├── navigation.py
│           ├── frame.py
│           └── page.py
├── examples/
│   ├── async_example.py
│   └── sync_example.py
└── tests/
    ├── fixtures/
    │   ├── __init__.py
    │   └── http_server.py
    ├── unit/
    │   ├── test_audit.py
    │   ├── test_browser_context.py
    │   ├── test_cdp_connection.py
    │   ├── test_cdp_protocol.py
    │   ├── test_classify.py
    │   ├── test_cli.py
    │   ├── test_config.py
    │   ├── test_dom_locator.py
    │   ├── test_exceptions.py
    │   ├── test_input.py
    │   ├── test_launcher.py
    │   ├── test_navigation.py
    │   ├── test_network_monitor.py
    │   ├── test_policy.py
    │   ├── test_sync_async_api.py
    │   └── test_target_manager.py
    └── integration/
        ├── conftest.py
        └── test_chromium_e2e.py
```

## 4. Native CDP transport (`cdp/`)

- **`protocol.py`**: Thread-safe `RequestIdGenerator`, `encode_command()` JSON-RPC envelope builder (with optional `sessionId`), `decode_message()` returning `CDPResponseMessage` or `CDPEventMessage`, and `CDPErrorPayload`.
- **`events.py`**: `EventDispatcher` providing `on()`, `once()`, `off()`, `wait_for(..., predicate=..., timeout=...)`, and wildcard `"*"` forwarding. Async listener callbacks are tracked in a task set and cancelled cleanly on `close()`.
- **`transport.py`**: `WebSocketTransport` protocol plus `WebsocketsAsyncTransport` wrapping `websockets.asyncio.client.connect(..., max_size=64 MiB)` and mapping WebSocket errors to `ConnectionClosedError`.
- **`connection.py`**:
  - `CDPConnection` runs a single background `_reader_loop` task that reads frames continuously, correlates response `"id"`s to pending `asyncio.Future`s (failing with `CDPError` on JSON-RPC errors), and routes events by `"sessionId"`.
  - Serializes WebSocket frame writes under `_send_lock`, enforces per-command timeouts (`DarkwingTimeoutError`), cleans up pending futures on cancellation or disconnect, and reacts to `Target.detachedFromTarget` by closing the matching `CDPSession`.
  - `CDPSession` binds a target's `sessionId` for multiplexed page/target CDP commands and events.

## 5. Chromium launcher, targets, and contexts (`browser/`, `config.py`)

- **`config.py` (`LaunchConfig`)**: Validates timeouts, viewport dimensions, `slow_mo_ms`, `executable_path`, `user_data_dir`, and Chromium CLI `args` (explicitly rejecting non-loopback `--remote-debugging-address`, user-supplied `--remote-debugging-port`, or duplicate `--user-data-dir`).
- **`launcher.py`**:
  - `find_chromium_executable()` checks explicit path, environment overrides (`DARKWING_CHROMIUM_PATH`, `CHROME_PATH`, `CHROMIUM_PATH`), and platform-standard Chrome/Chromium/Edge paths.
  - `launch_chromium()` allocates a temporary `user_data_dir` when omitted (or creates/preserves persistent `user_data_dir`), records pre-existing `DevToolsActivePort` `mtime_ns` so stale crash files cannot fool startup, spawns Chromium with `--remote-debugging-port=0 --remote-debugging-address=127.0.0.1` and stderr redirected to a non-blocking temporary file, detects premature process exit immediately, parses `DevToolsActivePort`, and verifies loopback TCP readiness before returning `LaunchedChromium`.
  - `discover_ws_endpoint()` resolves `ws://`, `wss://`, or `http://127.0.0.1:<port>/json/version` via `urllib.request`.
- **`manager.py` (`BrowserProcessManager`)**: Monitors process liveness on a polling task, waits gracefully after `Browser.close`, escalates to `terminate()` -> `kill()` if needed, closes stderr file descriptors, and removes temporary profiles (retrying briefly on Windows file locks) while leaving persistent user profiles untouched.
- **`target.py` (`TargetManager`)**: Enables `Target.setDiscoverTargets(discover=True)`, tracks `TargetInfo` across `Target.targetCreated`, `targetInfoChanged`, and `targetDestroyed`, creates/disposes isolated `BrowserContext`s via `Target.createBrowserContext(disposeOnDetach=True)` / `disposeBrowserContext`, attaches flat sessions (`Target.attachToTarget(..., flatten=True)`), and supports switching (`Target.activateTarget`) and closing (`Target.closeTarget`).
- **`context.py` (`AsyncBrowserContext`) & `browser.py` (`AsyncBrowser`)**: Manage isolated contexts, tab lists, popup target attachment (when `opener_id` is set), `Browser.getVersion()`, and deterministic full-stack shutdown.

## 6. Network monitoring & policy integration (`network/`, `policy.py`, `classify.py`, `audit.py`)

- **`NetworkMonitor`**:
  - Enables `Network.enable` and `Fetch.enable(patterns=[{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}])`.
  - On `Fetch.requestPaused` (`Document`), runs `Policy.before_navigation(url)` in `asyncio.to_thread()` (scheme check, `allowed_hosts`, per-origin locked `robots.txt` check/cache, monotonic per-host pacing). Allowed requests resume via `Fetch.continueRequest`; policy rejections record the `PolicyViolation` in a per-page queue and abort cleanly via `Fetch.failRequest(..., errorReason="Aborted")` (preventing Chromium's `chrome-error://` page from interrupting subsequent navigations).
  - On `Network.requestWillBeSent`, records `Request` objects including `RedirectHop` chains (`redirectResponse`).
  - On `Network.responseReceived`, builds `Response` with lowercased headers and `timing`, emits `"response"`, and for `Document` responses deduplicates per-request/loader audit logging while computing `Verdict` via `classify_response()`.
  - On `Network.loadingFailed`, records `failure_text`, notifies `PageLifecycle` for `Document` failures, and emits `"requestfailed"`.

### Covered vs. uncovered network scope

- **Covered by `Policy` (`Fetch`):** All `Document` requests (direct `goto`, `reload`, history navigations, HTTP redirects, iframe loads, and link-clicked/JS-initiated navigations).
- **Observed without `Policy` gating (`Network`):** Subresources (`Script`, `Stylesheet`, `Image`, `Font`, `XHR`, `Fetch`, etc.) emit `"request"`, `"response"`, and `"requestfailed"` events without per-asset allowlist blocking or pacing.
- **Not covered:** Unattached targets or traffic bypassing Chromium's page CDP session (e.g., browser background updates).

## 7. Page lifecycle, frames, and navigation (`page/`)

- **`lifecycle.py` (`PageLifecycle`)**: Subscribes to `Page.domContentEventFired`, `Page.loadEventFired`, `Page.frameStartedLoading`, `Page.frameStoppedLoading`, `Page.frameNavigated`, `Page.frameAttached`, `Page.frameDetached`, and `Runtime.executionContext*` events. Handles `BackForwardCacheRestore` restores (`Page.frameNavigated` `type == "BackForwardCacheRestore"`) so `go_back()`/`go_forward()` resolve immediately without waiting on a load event that BFCache does not re-emit.
- **`navigation.py` (`NavigationController`)**:
  - Pre-validates non-HTTP(S) / malformed URLs before `Page.navigate` so `UnsupportedScheme` raises cleanly and audits once.
  - Supports `goto(..., wait_until="load"|"domcontentloaded"|"commit")`, `reload()`, `go_back()`, and `go_forward()` (`Page.getNavigationHistory` + `Page.navigateToHistoryEntry`).
  - Integrates `run_action_and_check_navigation()` for interactive locator clicks/presses that trigger page navigations.
  - Checks page markup via `detect_challenge_markup()` when response verdict is not already `"challenge"`, raising `ChallengeEncountered`, `RateLimited`, `AccessDenied`, or `ServerFailure`.
- **`frame.py` (`AsyncFrame`) & `page.py` (`AsyncPage`)**: Enable `Page`, `DOM`, `Runtime`, `Network`, `Fetch`, and `Emulation.setDeviceMetricsOverride`, maintain frame execution context IDs, bridge CDP session events onto `page.on(...)`, and coordinate cleanup on `close()`.

## 8. DOM, Locator, and Input engines (`dom/`, `input/`)

- **`input/mouse.py` (`AsyncMouse`)**: Dispatches `Input.dispatchMouseEvent` (`mouseMoved`, `mousePressed`, `mouseReleased`, `mouseWheel`) with deterministic linear multi-step moves (`steps >= 1`) and button mask tracking.
- **`input/keyboard.py` (`AsyncKeyboard`)**: Maps named keys (`Enter`, `Tab`, `Escape`, `Backspace`, arrows, modifiers, `F1`–`F12`), modifier chords (`"Control+a"`), and Unicode text to `Input.dispatchKeyEvent` (`keyDown`, `rawKeyDown`, `keyUp`).
- **`dom/selectors.py`**: Validates CSS selectors, wraps `Runtime.evaluate` / `Runtime.getProperties`, cleans temporary array object IDs, and converts JS selector syntax errors into `SelectorError`.
- **`dom/element.py` (`AsyncElementHandle`)**: Separates **DOM-backed operations** (`text_content`, `inner_text`, `inner_html`, `get_attribute`, `input_value`, `is_visible`, `is_enabled`, `is_checked`, `bounding_box` via `DOM.getBoxModel` with `getBoundingClientRect` fallback, `scroll_into_view` via `DOM.scrollIntoViewIfNeeded`, `focus`, `clear`, `fill` with native setter + `input`/`change` events, `select_option` handling single and `<select multiple>` DOM semantics, and `dispose`) from **physical CDP input operations** (`click`, `dblclick`, `hover`, `type_text`, `press`).
- **`dom/locator.py` (`AsyncLocator`)**: Lazy CSS locator supporting `.first`, `.last`, `.nth()`, `count()`, `wait_for(state="attached"|"detached"|"visible"|"hidden")`, strict ambiguity errors (`SelectorError` when >1 element matches without narrowing), automatic wait-until-visible retries, and temporary handle disposal.

## 9. Synchronous, asynchronous & MCP interfaces (`async_api.py`, `sync_api.py`, `mcp_server.py`, `mcp_setup.py`)

`async_api.py` exposes `AsyncBrowser`, `AsyncBrowserContext`, `AsyncPage`, `AsyncFrame`, `AsyncLocator`, `AsyncElementHandle`, `AsyncMouse`, and `AsyncKeyboard` directly on the caller's `asyncio` loop.

`sync_api.py` runs one dedicated background `asyncio` event loop thread (`_LoopPortal`) per `Browser` instance, forwarding synchronous calls via `asyncio.run_coroutine_threadsafe` and dispatching user event callbacks on a dedicated callback worker executor so callbacks never deadlock the CDP loop thread. Blocking synchronous calls from inside the portal loop thread fail fast with `DarkwingDuckError`.

`mcp_server.py` implements a dependency-free JSON-RPC 2.0 stdio MCP server (`DarkwingMCPServer`, `run_stdio_server`) exposed via `darkwing-duck mcp`. It supports MCP versions `2024-11-05` through `2025-11-25`, dispatches requests concurrently so `ping`/`notifications/cancelled`/discovery calls (`resources/list`, `prompts/list`, `logging/setLevel`) stay non-blocking while stateful browser/DOM/input tools serialize under `_tool_lock`, isolates Python `sys.stdout` to `sys.stderr` to protect JSON-RPC framing, enforces optional server-locked host allowlists (`--allowed-host` / `DARKWING_ALLOWED_HOSTS`), exposes 15 tools, and maps policy/challenge exceptions into structured `isError` results.

`mcp_setup.py` powers `darkwing-duck mcp-setup` to generate or safely merge MCP entries across Antigravity, Codex, OpenCode, Claude Code, Claude Desktop, Cursor, VS Code, and Windsurf without clobbering existing client configs.

## 10. CDP domains used

- **`Browser`**: `getVersion`, `close`
- **`Target`**: `setDiscoverTargets`, `createBrowserContext`, `disposeBrowserContext`, `createTarget`, `attachToTarget`, `activateTarget`, `closeTarget`, `targetCreated`, `targetInfoChanged`, `targetDestroyed`, `attachedToTarget`, `detachedFromTarget`
- **`Page`**: `enable`, `getFrameTree`, `navigate`, `reload`, `getNavigationHistory`, `navigateToHistoryEntry`, `bringToFront`, `domContentEventFired`, `loadEventFired`, `frameStartedLoading`, `frameStoppedLoading`, `frameNavigated`, `frameAttached`, `frameDetached`
- **`Runtime`**: `enable`, `evaluate`, `callFunctionOn`, `getProperties`, `releaseObject`, `executionContextCreated`, `executionContextDestroyed`, `executionContextsCleared`
- **`DOM`**: `enable`, `getBoxModel`, `scrollIntoViewIfNeeded`, `focus`
- **`Network`**: `enable`, `requestWillBeSent`, `responseReceived`, `loadingFailed`
- **`Fetch`**: `enable`, `continueRequest`, `failRequest`, `requestPaused`
- **`Input`**: `dispatchMouseEvent`, `dispatchKeyEvent`
- **`Emulation`**: `setDeviceMetricsOverride`

## 11. Testing & verification

- **Unit suite (`tests/unit/`, 60 tests):** Tests pure-Python policy, classification, audit logging, CLI `report` & `doctor` & `mcp` & `mcp-setup`, stdio MCP server protocol/concurrency/errors, `LaunchConfig`, CDP protocol framing, `EventDispatcher`, multiplexed `CDPConnection` + loopback `WebsocketsAsyncTransport`, `BrowserProcessManager`, `TargetManager`, `NetworkMonitor`, `AsyncMouse`/`AsyncKeyboard`, `AsyncLocator`, `NavigationController`, `AsyncBrowser`, and `Browser` sync portal.
- **Integration suite (`tests/integration/`, 2 tests):** Uses local `ThreadingHTTPServer` (`tests/fixtures/http_server.py`) and real headless Chrome (`Chrome/158.0.8127.38` on the development host) to verify `Browser.launch` & `AsyncBrowser.launch`, temp/persistent profile management, navigation, redirects, BFCache history moves, DOM inspection, form controls, physical mouse/keyboard events, context storage isolation, policy enforcement, and CLI reporting.
