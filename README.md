<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
  <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="480" />
</picture>

# Darkwing-Duck

### A policy-first native CDP Chromium automation framework

**Independent Chromium launching, CDP WebSocket multiplexing, DOM/input engines, and policy governance.**<br>
Deterministic, diagnosable, and built from scratch on the Chrome DevTools Protocol.

[![Python 3.10+](https://img.shields.io/badge/python-%3E%3D3.10-blue?logo=python&logoColor=white)](https://www.python.org/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Transport: Native CDP](https://img.shields.io/badge/protocol-Native%20CDP-4285F4?logo=googlechrome&logoColor=white)](https://chromedevtools.github.io/devtools-protocol/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Tests: 62 passing](https://img.shields.io/badge/tests-62%20passing-brightgreen)](./tests)&nbsp;&nbsp;&nbsp;&nbsp;
[![Architecture: explain.md](https://img.shields.io/badge/docs-explain.md-blue)](./explain.md)&nbsp;&nbsp;&nbsp;&nbsp;
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

</div>

-----

&nbsp;

> [!IMPORTANT]
> Darkwing-Duck is **not** an anti-detect or stealth browser. It does not inject
> page-side stealth scripts, spoof browser fingerprints, hide automation, solve
> CAPTCHAs, rotate proxies, or bypass WAF controls. Use it only on systems and
> websites you own or are explicitly authorized to automate.

## 🌟 Highlights

- **Own Chromium process manager:** Locates Chrome/Chromium binaries (`find_chromium_executable`), binds remote debugging strictly to `127.0.0.1` on an OS-assigned port (`--remote-debugging-port=0`), discovers WebSocket URLs via `DevToolsActivePort` or `/json/version`, and safely cleans temporary profiles on exit.
- **Multiplexed native CDP transport:** Connects over `websockets` (`WebsocketsAsyncTransport`), correlates concurrent commands by request ID, routes flat target `sessionId`s (`Target.attachToTarget`), enforces command timeouts, and fails pending calls cleanly on disconnect.
- **Policy gate before the wire:** Intercepts `Document` requests at `Fetch.requestPaused` to validate schemes, host allowlists (`example.com`, `*.example.com`), cached `robots.txt` rules, and per-host navigation pacing (`requests_per_second`), while `Network.enable` records redirects, timings, and failures.
- **Stand down on blocks:** Maps Cloudflare `cf-mitigated: challenge` headers, challenge markup markers, HTTP `429` (`Retry-After`), `401`/`403`, and `5xx` errors into typed `DarkwingDuckError` exceptions instead of retrying blindly.
- **Real DOM, physical input, universal MCP & audit CLI:** Supports CSS locators, form controls, `Mouse`/`Keyboard` CDP input events, isolated `BrowserContext`s, a stdio MCP server (`darkwing-duck mcp`) with project configs and `mcp-setup` installer for Antigravity, Codex, OpenCode, Claude Code, Cursor, VS Code, and Windsurf, privacy-preserving JSON Lines logs, and `darkwing-duck report` / `doctor` diagnostics.

> [!NOTE]
> `Fetch.enable` intercepts `resourceType="Document"` navigation requests (top-level
> navigations, redirects, iframes, and link clicks), while `Network.enable` monitors all
> network activity (`Document` plus scripts, stylesheets, images, and XHR/Fetch).
> Runtime dependencies are minimal: `websockets>=13,<18` and `certifi>=2024.0`.

&nbsp;

## ℹ️ Overview

Darkwing-Duck replaces opaque browser-driver failures with explicit policy checks, deterministic navigation lifecycle handling, and structured diagnostics. Both `Browser` (synchronous, backed by a dedicated background asyncio portal) and `AsyncBrowser` (`asyncio`-native) share a single CDP core across `Browser`, `Target`, `Page`, `Runtime`, `DOM`, `Network`, `Fetch`, `Input`, and `Emulation` domains.

For detailed protocol architecture, module boundaries, and design decisions, read [`explain.md`](./explain.md).

### ✍️ Authors

Created by [@Aadrit555](https://github.com/Aadrit555) and contributors under the [MIT License](./LICENSE).

&nbsp;

## ⬇️ Installation

Requires **Python 3.10+** (Windows, macOS, or Linux) and a local **Google Chrome** or **Chromium** installation:

```sh
git clone https://github.com/Aadrit555/Darkwing-Duck.git
cd Darkwing-Duck
python -m venv .venv && . .venv/bin/activate
pip install -e .
darkwing-duck doctor
```

On Windows PowerShell, activate `.venv\Scripts\Activate.ps1`. If Chrome/Chromium lives in a non-standard directory, pass `LaunchConfig(executable_path=...)` or set `DARKWING_CHROMIUM_PATH`.

&nbsp;

## 🚀 Usage

### Synchronous API

```python
from darkwing_duck import (
    Browser,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
)

policy = Policy(
    allowed_hosts=["example.com", "*.example.com"],
    requests_per_second=0.5,
    respect_robots=True,
    audit_path="artifacts/darkwing-duck.jsonl",
)

with Browser.launch(policy=policy, headless=False) as browser:
    page = browser.new_page()
    try:
        page.goto("https://example.com")
        print(page.title())
        page.locator("a").first.click()
    except (HostNotAllowed, RobotsDenied) as exc:
        print(f"Blocked by local policy: {exc}")
    except ChallengeEncountered as exc:
        print(f"Challenge detected ({exc.marker or 'header'}). Stopping automation.")
    except RateLimited as exc:
        print(f"Slow down; retry-after={exc.retry_after}")
    finally:
        print(policy.audit.summary())
```

### Asynchronous API & Direct CDP Access

```python
import asyncio
from darkwing_duck import ChallengeEncountered, HostNotAllowed, Policy, RateLimited
from darkwing_duck.async_api import AsyncBrowser


async def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        audit_path="artifacts/darkwing-duck.jsonl",
    )
    async with await AsyncBrowser.launch(policy=policy) as browser:
        page = await browser.new_page()
        page.on("Page.loadEventFired", lambda params: print("Loaded:", params))
        try:
            await page.goto("https://example.com")
            print(await page.title())
            nav_history = await page.session.send("Page.getNavigationHistory")
            print("History entries:", len(nav_history["entries"]))
        except (HostNotAllowed, RateLimited, ChallengeEncountered) as exc:
            print(f"Stopped safely: {exc}")
        finally:
            print(policy.audit.summary())


if __name__ == "__main__":
    asyncio.run(main())
```

### DOM Locators, Input & Isolated Contexts

```python
from darkwing_duck import Browser, Policy

with Browser.launch(policy=Policy(respect_robots=False)) as browser:
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto("https://example.com")
    summary = page.locator("p").first.text_content()
    box = page.locator("a").first.bounding_box()
    print(summary, box)
    page.keyboard.press("Tab")
    ctx.close()
```

### CLI Diagnostics & Universal IDE / Agent MCP Setup

```sh
# Check Python, websockets, and local Chrome/Chromium discovery
darkwing-duck doctor

# Summarize a persisted JSON Lines audit file with remediation advice
darkwing-duck report artifacts/darkwing-duck.jsonl

# Run the policy-enforcing stdio MCP server directly (optionally locked to allowlisted hosts)
darkwing-duck mcp --allowed-host example.com --audit-path artifacts/darkwing-duck.jsonl

# Preview or install user-global MCP configs for Antigravity, Codex, OpenCode, Claude, Cursor, VS Code, Windsurf
darkwing-duck mcp-setup --scope user
darkwing-duck mcp-setup --scope user --apply
```

This repository includes project-level MCP configurations out of the box: [`opencode.json`](./opencode.json) (OpenCode), [`.mcp.json`](./.mcp.json) (Claude Code / portable MCP), [`.vscode/mcp.json`](./.vscode/mcp.json) (VS Code), [`.cursor/mcp.json`](./.cursor/mcp.json) (Cursor), and [`.codex/config.toml`](./.codex/config.toml) (Codex CLI). Install globally with `uv tool install --editable .` (or run `darkwing-duck mcp-setup --scope user --apply`) so Antigravity, Codex, OpenCode, VS Code, Cursor, Claude Code, and Windsurf can invoke `darkwing-duck mcp` from any workspace:

```sh
uv tool install --editable .
darkwing-duck mcp-setup --scope user --apply
opencode mcp list
codex mcp list
```

Available MCP tools (`15` total): `darkwing_doctor`, `browser_launch`, `browser_status`, `browser_close`, `page_new`, `page_navigate`, `page_history`, `page_state`, `dom_query`, `dom_click`, `dom_fill`, `dom_select`, `input_press`, `input_scroll`, and `audit_summary`. Pass `--allowed-host` (repeatable) or set `DARKWING_ALLOWED_HOSTS` when invoking `darkwing-duck mcp` to lock host allowlists server-side regardless of client `browser_launch` arguments.

Runnable scripts are also provided in [`examples/sync_example.py`](./examples/sync_example.py) and [`examples/async_example.py`](./examples/async_example.py).

&nbsp;

## ⚙️ Configuration & API Reference

### Core classes (`Browser` / `AsyncBrowser`)

| Component | Key Methods & Properties |
| --- | --- |
| `Browser` / `AsyncBrowser` | `launch()`, `connect()`, `new_context()`, `new_page()`, `contexts`, `pages`, `version()`, `is_connected()`, `on()`, `off()`, `close()` |
| `BrowserContext` / `AsyncBrowserContext` | Isolated storage/cookie contexts via `Target.createBrowserContext`, `new_page()`, `pages`, `close()` |
| `Page` / `AsyncPage` | `goto()`, `reload()`, `go_back()`, `go_forward()`, `title()`, `content()`, `evaluate()`, `locator()`, `query_selector()`, `query_selector_all()`, `wait_for_selector()`, `wait_for_load_state()`, `wait_for_timeout()`, `set_viewport_size()`, `bring_to_front()`, `on()`/`once()`/`off()`, `close()` (plus `AsyncPage.session` for raw CDP commands) |
| `Frame` / `AsyncFrame` | Frame-scoped `evaluate()`, `title()`, `content()`, `locator()`, `query_selector()`, `query_selector_all()`, `goto()` |
| `Locator` / `AsyncLocator` | CSS selectors, `.first`, `.last`, `.nth()`, `count()`, `wait_for()`, `text_content()`, `inner_text()`, `inner_html()`, `get_attribute()`, `input_value()`, `is_visible()`, `is_enabled()`, `is_disabled()`, `is_checked()`, `bounding_box()`, `scroll_into_view()`, `fill()`, `clear()`, `select_option()`, `click()`, `dblclick()`, `hover()`, `type_text()`, `press()`, `check()`, `uncheck()` |
| `ElementHandle` / `AsyncElementHandle` | Concrete `Runtime` RemoteObject handle separating DOM queries/mutations from CDP Input actions, plus `dispose()` |
| `Mouse` / `AsyncMouse` | Physical `Input.dispatchMouseEvent`: `move()`, `down()`, `up()`, `click()`, `dblclick()`, `wheel()` |
| `Keyboard` / `AsyncKeyboard` | Physical `Input.dispatchKeyEvent`: `down()`, `up()`, `press()` (including chords such as `"Control+a"`), `type_text()` |
| `Request`, `Response`, `RedirectHop` | Network metadata (`status`, lowercased `headers`, `redirect_chain`, `timing`, `failure_text`, `verdict`) |

### `Policy` & `LaunchConfig`

| Option | Default | Purpose |
| --- | --- | --- |
| `Policy.allowed_hosts` | `None` | Sequence of exact (`example.com`) or wildcard (`*.example.com`, apex + subdomains) hostnames. |
| `Policy.respect_robots` | `True` | Fetches `<origin>/robots.txt` (via `certifi` CA bundle for HTTPS) and caches per origin. |
| `Policy.requests_per_second` | `0.5` | Monotonic per-host navigation rate limit (`1 / requests_per_second` interval). |
| `Policy.robots_error_mode` | `"deny"` | `"deny"` raises `RobotsUnavailable` on non-404 errors; `"allow"` proceeds without caching failures. |
| `Policy.audit_path` | `None` | Optional JSON Lines output; `policy.audit.events()` and `policy.audit.summary()` stay in memory. |
| `LaunchConfig.headless` | `True` | Launches Chromium with `--headless=new` when `True`. |
| `LaunchConfig.executable_path` | `None` | Explicit Chrome/Chromium path overriding platform auto-discovery. |
| `LaunchConfig.user_data_dir` | `None` | Persistent profile path (preserved on exit); temporary profile created and cleaned when `None`. |
| `LaunchConfig.args` | `()` | Extra Chromium flags; rejects non-loopback `--remote-debugging-address` and conflicting flags. |

### Classification & Typed Exceptions

| Condition | Audit Verdict | Exception (`DarkwingDuckError`) |
| --- | --- | --- |
| Malformed URL or non-`http(s)` scheme | `unsupported_scheme` | `UnsupportedScheme` (`PolicyViolation`) |
| Destination host outside `allowed_hosts` | `host_not_allowed` | `HostNotAllowed` (`PolicyViolation`) |
| Disallowed by `/robots.txt` | `robots_denied` | `RobotsDenied` (`PolicyViolation`) |
| `/robots.txt` fetch error in `"deny"` mode | `robots_unavailable` | `RobotsUnavailable` (`PolicyViolation`) |
| `cf-mitigated: challenge` or challenge HTML marker | `challenge` | `ChallengeEncountered` (`.status`, `.marker`) |
| HTTP `429` (`Retry-After` seconds or HTTP-date) | `rate_limited` | `RateLimited` (`.retry_after`) |
| HTTP `401` / `403` without challenge marker | `access_denied` | `AccessDenied` |
| HTTP `500`–`599` | `server_error` | `ServerFailure` |
| Binary discovery, startup, CDP, DOM, or timeout errors | — | `BrowserLaunchError`, `ConnectionClosedError`, `CDPError`, `NavigationError`, `DarkwingTimeoutError`, `SelectorError`, `ElementNotFoundError` |

&nbsp;

## ⚠️ Known Limitations

- **CSS selectors only:** `Locator` and `query_selector()` accept CSS selectors (not XPath, role, or text selector engines).
- **Document-level Fetch policy:** `Fetch.enable` pauses `Document` navigations to enforce `Policy`; non-document subresources (`Script`, `Image`, `XHR`, `Fetch`) are observed via `Network` without per-request pacing or allowlist blocking.
- **Heuristic challenge classification:** `classify.py` checks HTTP status codes (`401`/`403`/`429`/`5xx`), `cf-mitigated: challenge`, and a fixed marker list (`cf-chl-`, `cf_chl_`, `challenges.cloudflare.com`, `checking your browser`, `verify you are human`, `g-recaptcha`, `hcaptcha`, `arkoselabs`, `px-captcha`, `datadome`).
- **Process-local policy state:** Per-host pacing schedules and `robots.txt` caches live in memory per `Policy` instance.
- **Chromium CDP only:** Supports Chromium-based browsers (Google Chrome, Chromium, Microsoft Edge); non-CDP browsers are out of scope.

&nbsp;

## 🛠️ Development & Testing

```sh
pip install -e '.[test,dev]'
pytest
ruff check src tests examples
mypy src examples/sync_example.py examples/async_example.py
python -m build
```

- **Unit tests ([`tests/unit/`](./tests/unit), 60 tests):** Mock-transport and pure-Python tests covering CDP framing, session multiplexing, timeouts, disconnects, Chromium discovery, `LaunchConfig`, `NetworkMonitor`, DOM/locators, mouse/keyboard input, navigation lifecycle, policy engine, audit log, CLI, stdio MCP server, and `mcp-setup`.
- **Integration tests ([`tests/integration/`](./tests/integration), 2 end-to-end tests):** Launch real headless Chrome against a local `ThreadingHTTPServer` ([`tests/fixtures/http_server.py`](./tests/fixtures/http_server.py)) verifying sync and async navigation, redirects, BFCache `go_back()`/`go_forward()`, DOM selection, form controls, physical mouse/keyboard input, context isolation, policy exceptions, temp/persistent profile cleanup, and CLI reporting.

## 📄 License & Feedback

Released under the [MIT License](./LICENSE). Feedback and bug reports are welcome via [GitHub Issues](https://github.com/Aadrit555/Darkwing-Duck/issues) and [GitHub Discussions](https://github.com/Aadrit555/Darkwing-Duck/discussions).
