<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
  <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="480" />
</picture>

# Darkwing-Duck

### A policy-first native CDP Chromium automation framework

**Independent Chromium launching, CDP WebSocket multiplexing, DOM/input engines, and policy governance.**<br>
Deterministic, diagnosable, and built without Playwright, Selenium, or Puppeteer.

[![Python 3.10+](https://img.shields.io/badge/python-%3E%3D3.10-blue?logo=python&logoColor=white)](https://www.python.org/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Transport: Native CDP](https://img.shields.io/badge/protocol-Native%20CDP-4285F4?logo=googlechrome&logoColor=white)](https://chromedevtools.github.io/devtools-protocol/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Tests: 56 passing](https://img.shields.io/badge/tests-56%20passing-brightgreen)](./tests)&nbsp;&nbsp;&nbsp;&nbsp;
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

## Built natively on the Chrome DevTools Protocol

Darkwing-Duck owns its entire browser automation stack in Python:

1. **Managed Chromium launcher:** Discovers installed Chrome/Chromium binaries (`find_chromium_executable`), spawns with `--remote-debugging-port=0` bound strictly to `127.0.0.1`, discovers endpoints via `DevToolsActivePort` or `/json/version`, and cleans temporary profiles safely on shutdown.
2. **Multiplexed CDP transport:** Connects over `websockets` (`WebsocketsAsyncTransport`), correlates concurrent command IDs with `asyncio.Future`s, dispatches async CDP events, and routes flat target `sessionId`s (`Target.attachToTarget`).
3. **Policy gate & network monitor:** Intercepts `Document` requests via `Fetch.enable` (`Fetch.requestPaused`) to enforce `allowed_hosts`, `robots.txt`, and per-host pacing before requests leave the browser, while `Network.enable` tracks requests, redirects, timing, and failures.
4. **Navigation, DOM & physical input:** Drives `Page`, `Runtime`, `DOM`, `Emulation`, and `Input` CDP domains directly for CSS locators, form controls, DOM inspection, physical mouse clicks/scrolling, and keyboard chords.
5. **Sync & async ergonomics:** Exposes `AsyncBrowser` for `asyncio` applications and `Browser` (via a dedicated background event-loop portal) for synchronous scripts — sharing one CDP core with zero duplicated protocol logic.

> [!NOTE]
> `Fetch.enable` intercepts `resourceType="Document"` navigation requests (top-level
> navigations, redirects, iframes, and link clicks), while `Network.enable` monitors all
> network activity (`Document` plus scripts, stylesheets, images, XHR/Fetch).
> Runtime package dependencies are minimal: `websockets>=13,<18` and `certifi>=2024.0`.

&nbsp;

## Usage

### Installation

Requires **Python 3.10+** and a local **Google Chrome** or **Chromium** installation:

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e .
darkwing-duck doctor
```

Or install directly from GitHub:

```sh
pip install "git+https://github.com/Aadrit555/Darkwing-Duck.git"
```

On Windows PowerShell, activate `.venv\Scripts\Activate.ps1`. Use `LaunchConfig(executable_path=...)` or `DARKWING_CHROMIUM_PATH` if Chrome/Chromium is in a custom location.

### Synchronous API

```python
from darkwing_duck import Browser, ChallengeEncountered, Policy, RateLimited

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
    except ChallengeEncountered as exc:
        print(f"Challenge detected ({exc.marker or 'header'}). Stopping automation.")
    except RateLimited as exc:
        print(f"Slow down; retry-after={exc.retry_after}")
    finally:
        print(policy.audit.summary())
```

### Asynchronous API

```python
import asyncio
from darkwing_duck import ChallengeEncountered, Policy
from darkwing_duck.async_api import AsyncBrowser


async def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        audit_path="artifacts/darkwing-duck.jsonl",
    )
    async with await AsyncBrowser.launch(policy=policy) as browser:
        page = await browser.new_page()
        await page.goto("https://example.com")
        print(await page.title())

        # Direct CDP command & event subscription
        page.on("Page.loadEventFired", lambda params: print("Loaded:", params))
        await page.locator("#search").fill("darkwing")
        await page.keyboard.press("Enter")


if __name__ == "__main__":
    asyncio.run(main())
```

### CLI diagnostics

```sh
# Check Python, websockets, and Chrome/Chromium discovery
darkwing-duck doctor

# Summarize a persisted JSON Lines audit log
darkwing-duck report artifacts/darkwing-duck.jsonl
```

Runnable scripts live in [`examples/sync_example.py`](./examples/sync_example.py) and [`examples/async_example.py`](./examples/async_example.py).

&nbsp;

## Public API & Configuration

### Core objects (`Browser` / `AsyncBrowser`)

| Object | Capabilities |
| --- | --- |
| `Browser` / `AsyncBrowser` | `launch()`, `connect()`, `new_context()`, `new_page()`, `contexts`, `pages`, `version()`, `is_connected()`, `close()` |
| `BrowserContext` / `AsyncBrowserContext` | Isolated storage/cookie contexts via `Target.createBrowserContext`, `new_page()`, `pages`, `close()` |
| `Page` / `AsyncPage` | `goto()`, `reload()`, `go_back()`, `go_forward()`, `title()`, `content()`, `evaluate()`, `locator()`, `query_selector()`, `wait_for_selector()`, `wait_for_load_state()`, `set_viewport_size()`, `bring_to_front()`, `on()`/`once()`/`off()`, `close()` |
| `Frame` / `AsyncFrame` | Frame-scoped `evaluate()`, `title()`, `content()`, `locator()`, `query_selector()`, `goto()` |
| `Locator` / `AsyncLocator` | CSS selectors, `.first`/`.last`/`.nth()`, `count()`, `wait_for()`, `text_content()`, `inner_text()`, `inner_html()`, `get_attribute()`, `input_value()`, `is_visible()`, `is_enabled()`, `is_disabled()`, `is_checked()`, `bounding_box()`, `scroll_into_view()`, `fill()`, `clear()`, `select_option()`, `click()`, `dblclick()`, `hover()`, `type_text()`, `press()`, `check()`, `uncheck()` |
| `ElementHandle` / `AsyncElementHandle` | Concrete `Runtime` RemoteObject handles with DOM and CDP Input operations plus `dispose()` |
| `Mouse` / `AsyncMouse` | Physical `Input.dispatchMouseEvent`: `move()`, `down()`, `up()`, `click()`, `dblclick()`, `wheel()` |
| `Keyboard` / `AsyncKeyboard` | Physical `Input.dispatchKeyEvent`: `down()`, `up()`, `press()` (chords like `"Control+a"`), `type_text()` |
| `Request`, `Response`, `RedirectHop` | Network metadata (`status`, lowercased `headers`, `redirect_chain`, `timing`, `failure_text`, `verdict`) |

### `Policy` & `LaunchConfig`

- **`Policy`**: `allowed_hosts`, `respect_robots`, `requests_per_second` (`0.5`), `user_agent` (sent only on `robots.txt` fetches), `robots_timeout_seconds`, `robots_cache_seconds`, `robots_error_mode` (`"deny"` / `"allow"`), `audit_path`.
- **`LaunchConfig`**: `headless` (`True`), `executable_path`, `user_data_dir` (temporary profile when omitted, preserved when provided), `args` (rejects non-loopback `--remote-debugging-address`), `slow_mo_ms`, `startup_timeout_seconds`, `command_timeout_seconds`, `navigation_timeout_seconds`, `viewport_width`, `viewport_height`.
- **Typed exceptions (`DarkwingDuckError`)**: `UnsupportedScheme`, `HostNotAllowed`, `RobotsDenied`, `RobotsUnavailable`, `ChallengeEncountered`, `RateLimited`, `AccessDenied`, `ServerFailure`, `BrowserLaunchError`, `ConnectionClosedError`, `CDPError`, `NavigationError`, `DarkwingTimeoutError`, `SelectorError`, `ElementNotFoundError`.

&nbsp;

## Known limitations

- **CSS selectors only:** `Locator` and `query_selector()` accept CSS selectors (not Playwright role/text/XPath engines).
- **Document-level Fetch policy:** `Fetch.enable` pauses `Document` navigations to enforce `Policy`; non-document subresources (`Script`, `Image`, `XHR`, `Fetch`) are observed via `Network` without per-request pacing or allowlist blocking.
- **Heuristic challenge classification:** `classify.py` detects explicit HTTP statuses (`401`/`403`/`429`/`5xx`), `cf-mitigated: challenge`, and a fixed marker list (`cf-chl-`, `cf_chl_`, `challenges.cloudflare.com`, `checking your browser`, `verify you are human`, `g-recaptcha`, `hcaptcha`, `arkoselabs`, `px-captcha`, `datadome`).
- **Process-local policy state:** Per-host pacing schedules and `robots.txt` caches live in memory per `Policy` instance.
- **No multi-browser support:** Targets Chromium/Chrome CDP exclusively (Firefox/WebKit are out of scope).

&nbsp;

## Development & testing

```sh
pip install -e '.[test,dev]'
pytest
ruff check src tests examples
mypy src examples/sync_example.py examples/async_example.py
python -m build
```

- **Unit tests (`tests/unit/`, 54 tests):** Mock-transport and pure-Python tests covering CDP framing, session multiplexing, timeouts, disconnects, Chromium discovery, `LaunchConfig`, `NetworkMonitor`, DOM/locators, mouse/keyboard input, navigation lifecycle, policy engine, audit log, and CLI.
- **Integration tests (`tests/integration/`, 2 end-to-end tests):** Launch real headless Chrome against a local `ThreadingHTTPServer` (`tests/fixtures/http_server.py`) verifying sync & async navigation, redirects, BFCache `go_back()`/`go_forward()`, DOM selection, form controls, physical mouse/keyboard input, context isolation, policy exceptions, temp/persistent profile cleanup, and CLI reporting.

## License & feedback

Released under the [MIT License](./LICENSE). For full technical architecture details see [`explain.md`](./explain.md). Feedback and bug reports are welcome via [GitHub Issues](https://github.com/Aadrit555/Darkwing-Duck/issues) and [GitHub Discussions](https://github.com/Aadrit555/Darkwing-Duck/discussions).
