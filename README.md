<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
  <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="480" />
</picture>

# Darkwing-Duck

### A policy-first Playwright automation facade

**Check navigation policy, pace requests, classify blocks, and stand down cleanly.**<br>
Deterministic, diagnosable, and built for authorized browser workflows.

[![Python 3.10+](https://img.shields.io/badge/python-%3E%3D3.10-blue?logo=python&logoColor=white)](https://www.python.org/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Playwright 1.45+](https://img.shields.io/badge/playwright-%3E%3D1.45%2C%3C2-2EAD33?logo=playwright&logoColor=white)](https://playwright.dev/python/)&nbsp;&nbsp;&nbsp;&nbsp;
[![Tests: 37 passing](https://img.shields.io/badge/tests-37%20passing-brightgreen)](./tests)&nbsp;&nbsp;&nbsp;&nbsp;
[![Architecture: explain.md](https://img.shields.io/badge/docs-explain.md-blue)](./explain.md)&nbsp;&nbsp;&nbsp;&nbsp;
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

</div>

-----

&nbsp;

> [!IMPORTANT]
> Darkwing-Duck is **not** an anti-detect or stealth browser. It does not spoof browser
> fingerprints, hide Playwright/CDP automation, solve CAPTCHAs, rotate proxies, or
> defeat WAF controls. Use it only on systems and websites you own or are explicitly
> authorized to automate. See [Responsible use & non-goals](#-responsible-use--non-goals).

## Enforce policy at the navigation boundary

Darkwing-Duck wraps common Playwright workflows and runs every navigation through a five-stage pipeline:

1. **Validate** scheme (`http`/`https`), hostname, port, and configured `allowed_hosts` patterns (`example.com`, `*.example.com`).
2. **Consult** the destination origin's `/robots.txt` under a thread-safe per-origin cache.
3. **Pace** navigations independently per hostname using a monotonic slot scheduler.
4. **Classify** responses for Cloudflare `cf-mitigated: challenge` headers, challenge markup, HTTP `429` (`Retry-After`), `401`/`403`, and `5xx` errors — raising typed `DarkwingDuckError` exceptions instead of retrying blindly.
5. **Audit** sanitized origins (`scheme://host[:port]`), statuses, and verdicts in memory and optional JSON Lines — omitting paths, query strings, credentials, cookies, headers, and response bodies.

> [!NOTE]
> The route guard inspects requests where `is_navigation_request()` is true, allowing page
> subresources (scripts, stylesheets, images, XHR/fetch) through without per-asset pacing.
> `Policy`, `AuditLog`, `classify_response`, and `darkwing-duck report` require only the
> Python standard library; Playwright is needed only when driving browsers via `sync_api` or `async_api`.

&nbsp;

## Usage

### Installation

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e '.[playwright]'
python -m playwright install chromium
```

Or install directly from GitHub:

```sh
pip install "git+https://github.com/Aadrit555/Darkwing-Duck.git[playwright]"
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. Pure-Python policy evaluation, response classification, and CLI log reporting work with zero external dependencies (`pip install -e .`).

### Synchronous automation

```python
from darkwing_duck import (
    AccessDenied,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
)
from darkwing_duck.sync_api import sync_playwright

policy = Policy(
    allowed_hosts=["example.com", "*.example.com"],
    requests_per_second=0.5,
    respect_robots=True,
    audit_path="artifacts/darkwing-duck.jsonl",
)

with sync_playwright(policy=policy) as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()
    try:
        page.goto("https://example.com")
        page.get_by_role("link", name="More information").click()
    except (HostNotAllowed, RobotsDenied) as exc:
        print(f"Blocked by local policy: {exc}")
    except RateLimited as exc:
        print(f"Slow down; retry-after={exc.retry_after}")
    except ChallengeEncountered:
        # Stop automation; an authorized operator may inspect manually.
        page.pause()
    except AccessDenied as exc:
        print(f"Access denied (HTTP {exc.status}): {exc}")
    finally:
        print(policy.audit.summary())
        browser.close()
```

### Asynchronous automation

```python
import asyncio
from darkwing_duck import ChallengeEncountered, Policy, RateLimited
from darkwing_duck.async_api import async_playwright


async def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com"],
        audit_path="artifacts/darkwing-duck.jsonl",
    )
    async with async_playwright(policy=policy) as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        try:
            await page.goto("https://example.com")
        except RateLimited as exc:
            print(f"Rate limited; retry-after={exc.retry_after}")
        except ChallengeEncountered:
            await page.pause()
        finally:
            print(policy.audit.summary())
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
```

### Diagnostic CLI

Summarize a persisted JSON Lines audit log and print remediation suggestions:

```sh
darkwing-duck report artifacts/darkwing-duck.jsonl
# or without console-script PATH:
python -m darkwing_duck report artifacts/darkwing-duck.jsonl
```

Runnable scripts are also included in [`examples/sync_example.py`](./examples/sync_example.py) and [`examples/async_example.py`](./examples/async_example.py).

&nbsp;

## Configuration & classification

### `Policy` options

| Parameter | Default | Behavior |
| --- | --- | --- |
| `allowed_hosts` | `None` | Sequence of exact (`example.com`) or wildcard (`*.example.com`, matches apex + subdomains) host patterns; rejects plain strings. |
| `respect_robots` | `True` | Fetches `<origin>/robots.txt` with `user_agent` and checks `RobotFileParser.can_fetch()`. HTTP 404 is treated as no rules. |
| `requests_per_second` | `0.5` | Finite positive navigation rate limit enforced independently per hostname (`1 / requests_per_second` seconds). |
| `user_agent` | `"DarkwingDuck/0.1"` | Sent only on `robots.txt` fetches and parser checks; never alters Chromium's browser `User-Agent`. |
| `robots_timeout_seconds` | `5.0` | Timeout in seconds for `robots.txt` HTTP retrieval. |
| `robots_cache_seconds` | `900.0` | In-memory TTL in seconds for parsed per-origin `robots.txt` rules. |
| `robots_error_mode` | `"deny"` | `"deny"` raises `RobotsUnavailable` on non-404 fetch errors; `"allow"` proceeds without caching the failure. |
| `audit_path` | `None` | Optional JSON Lines (`.jsonl`) append path; parent directories are created automatically. |

### Response & policy outcomes

| Condition | `Verdict` / Audit | Typed exception |
| --- | --- | --- |
| Malformed URL or non-`http(s)` scheme | `unsupported_scheme` | `UnsupportedScheme` (`PolicyViolation`) |
| Host outside `allowed_hosts` | `host_not_allowed` | `HostNotAllowed` (`PolicyViolation`) |
| Disallowed by `robots.txt` | `robots_denied` | `RobotsDenied` (`PolicyViolation`) |
| `robots.txt` fetch failed (`"deny"`) | `robots_unavailable` | `RobotsUnavailable` (`PolicyViolation`) |
| `cf-mitigated: challenge` or challenge HTML marker | `challenge` | `ChallengeEncountered` |
| HTTP `429` (`Retry-After` delta or HTTP-date) | `rate_limited` | `RateLimited` (`.retry_after`) |
| HTTP `401` or `403` without challenge marker | `access_denied` | `AccessDenied` |
| HTTP `500`–`599` | `server_error` | `ServerFailure` |

&nbsp;

## How Darkwing-Duck works

Full technical architecture is documented in [`explain.md`](./explain.md); in short:

1. **Per-page isolation.** `PageStateRegistry` tracks an independent `PageState` per `Page` (inherited by its `Frame`, `Locator`, and `FrameLocator` proxies) so concurrent navigations on separate pages never cross-contaminate blocked errors or verdicts.
2. **Route guard & context hooking.** Wrapping a `Page` registers a `**/*` route handler and `"response"` listener; wrapping a `BrowserContext` also hooks its `"page"` event so dynamically opened popups receive guards automatically.
3. **Deduplicated response auditing.** `PageState.observe_response()` caches the latest 64 audited `Response` objects by identity so listener callbacks plus direct `goto()` return values emit one `navigation_response` event.
4. **Non-blocking async facade.** `async_api` distinguishes coroutine methods from synchronous Playwright methods (`page.locator()`, `page.get_by_role()`) via `inspect.iscoroutinefunction()`, installs guards lazily under an `asyncio.Lock`, and runs `Policy.before_navigation()` in `asyncio.to_thread()`.
5. **Action-triggered navigation checks.** Direct navigations (`goto`, `reload`, `go_back`, `go_forward`) and navigation-capable interactions (`click`, `dblclick`, `press`, `check`, `uncheck`, `select_option`, `tap`) pop queued `PolicyViolation` blocks or translate the latest verdict into typed exceptions.

&nbsp;

## Compatibility & limitations

- **Alpha proxy scope:** Wraps `Playwright`, `BrowserType`, `Browser`, `BrowserContext`, `Page`, `Frame`, `Locator`, and `FrameLocator`. Raw CDP sessions, service-worker traffic, and unwrapped Playwright objects are not governed.
- **Custom route handlers:** If your code calls `page.route()` or `page.unroute()`, verify handler ordering alongside Darkwing-Duck's `**/*` route.
- **Heuristic challenge scan:** `detect_challenge_markup()` scans for known strings (`cf-chl-`, `cf_chl_`, `challenges.cloudflare.com`, `checking your browser`, `verify you are human`, `g-recaptcha`, `hcaptcha`, `arkoselabs`, `px-captcha`, `datadome`); custom WAF pages without these markers are not flagged automatically.
- **Mock-backed test suite:** Current unit and CLI tests verify pure-Python modules, CLI output, and sync/async facades using faithful Playwright test doubles plus real Playwright driver startup/shutdown, rather than a live Chromium integration suite.
- **Process-local state:** Pacing schedules and `robots.txt` caches live in memory per `Policy` instance.

&nbsp;

## Development

```sh
pip install -e '.[playwright,test,dev]'
pytest
ruff check src tests examples
mypy src examples/sync_example.py examples/async_example.py
python -m build
```

## Responsible use & non-goals

Darkwing-Duck is designed strictly for transparent, authorized automation, QA workflows, and internal tooling:

- **No stealth or evasion:** Does not patch Chromium, alter navigator/WebGL/Canvas fingerprints, conceal CDP, or spoof human mouse/keyboard jitter.
- **No challenge solving or bypass:** Detected CAPTCHAs and WAF challenges stop execution immediately so an operator can review manually or arrange official API/allowlist access.

## License & feedback

Released under the [MIT License](./LICENSE). Questions, bug reports, and design feedback are welcome via [GitHub Issues](https://github.com/Aadrit555/Darkwing-Duck/issues) and [GitHub Discussions](https://github.com/Aadrit555/Darkwing-Duck/discussions).
