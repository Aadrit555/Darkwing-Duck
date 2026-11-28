<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
    <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="480" />
  </picture>
</p>

# 🦆 Darkwing-Duck

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange.svg)](./explain.md)

> *A policy-first Playwright facade for authorized automation — bounded, diagnosable, and built to stand down safely rather than evade controls.*

---

## 🌟 Highlights

- **Navigation policy boundary:** Enforce optional host allowlists (`example.com`, `*.example.com`), `robots.txt` rules, and per-host pacing automatically across `goto()` and link-driven navigations.
- **Stand down, don't escalate:** Turn Cloudflare `cf-mitigated: challenge` headers, known challenge markup, HTTP `429` (`Retry-After`), `401`/`403`, and `5xx` responses into typed Python exceptions instead of blind retries.
- **Privacy-preserving audit trail:** Record sanitized origins (`scheme://host[:port]`), status codes, and decisions in memory or JSON Lines — omitting paths, query strings, credentials, cookies, and page bodies.
- **Familiar Playwright ergonomics:** Drop in `sync_playwright(policy=...)` or `async_playwright(policy=...)` with minimal changes to existing browser, context, page, frame, and locator code.
- **Built-in log diagnostics:** Summarize persisted JSON Lines runs and get actionable next steps with `darkwing-duck report`.

---

## ℹ️ Overview

Ordinary Playwright scripts often fail with generic navigation errors when a destination rate-limits requests, disallows a path in `robots.txt`, or serves a challenge page. Retrying blindly adds unnecessary load and hides the root cause.

Darkwing-Duck wraps common Playwright workflows to make authorized automation predictable and transparent. Rather than spoofing browser fingerprints or bypassing anti-bot protections like stealth-browser projects, Darkwing-Duck verifies local policy before navigation, classifies server refusal signals, logs sanitized diagnostics, and hands control back to your code or an operator (`page.pause()`).

For full architecture notes, module responsibilities, and engineering trade-offs, read [explain.md](./explain.md).

### ✍️ Authors

Created by [@Aadrit555](https://github.com/Aadrit555) and contributors under the [MIT License](./LICENSE).

---

## 🚀 Usage

Keep your existing Playwright flow and attach a [`Policy`](./explain.md#8-configuration-the-policy-object):

```python
from darkwing_duck import ChallengeEncountered, Policy, RateLimited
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
    except ChallengeEncountered:
        # Stop automation; let an authorized operator inspect manually.
        page.pause()
    except RateLimited as exc:
        print(f"Slow down; retry-after={exc.retry_after}")
    finally:
        print(policy.audit.summary())
        browser.close()
```

### Asynchronous workflow

```python
import asyncio
from darkwing_duck import ChallengeEncountered, Policy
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
        except ChallengeEncountered:
            await page.pause()
        finally:
            print(policy.audit.summary())
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
```

### CLI diagnostics

Inspect a recorded JSON Lines audit file and get operator recommendations:

```bash
darkwing-duck report artifacts/darkwing-duck.jsonl
```

More runnable scripts live in [`examples/sync_example.py`](./examples/sync_example.py) and [`examples/async_example.py`](./examples/async_example.py).

---

## ⬇️ Installation

Requires **Python 3.10+** (Windows, macOS, or Linux) and Playwright's Chromium binary:

```bash
pip install -e ".[playwright]"
python -m playwright install chromium
```

---

## 🛡️ Policy & Configuration Summary

`Policy(...)` controls how navigations behave before and after each request:

- `allowed_hosts`: Optional sequence of exact (`example.com`) or wildcard (`*.example.com`, matching apex and subdomains) hostnames.
- `respect_robots`: Fetch and cache `<origin>/robots.txt` per host (HTTP 404 = no rules; `robots_error_mode="deny"` fails closed by default, or `"allow"` on documented exceptions).
- `requests_per_second`: Independent per-host pacing for navigation requests (default `0.5` — one navigation every two seconds).
- `audit_path`: Optional JSON Lines destination; `policy.audit.events()` and `policy.audit.summary()` are always available in memory.
- **Typed exceptions (`DarkwingDuckError`):** `UnsupportedScheme`, `HostNotAllowed`, `RobotsDenied`, `RobotsUnavailable`, `ChallengeEncountered`, `RateLimited`, `AccessDenied`, and `ServerFailure`.

---

## ⚠️ Compatibility & Non-Goals

Darkwing-Duck is an **alpha facade**, not a drop-in guarantee for every Playwright edge case:

- Wraps `Playwright`, `BrowserType`, `Browser`, `BrowserContext`, `Page`, `Frame`, `Locator`, and `FrameLocator`. Raw CDP sessions, service workers, and unwrapped types are not governed.
- Installs a `**/*` page route handler checking `is_navigation_request()`; subresources pass through without pacing, and existing `page.route()` handlers require checking route ordering.
- **Intentionally excluded:** No fingerprint spoofing, stealth patches, user-agent impersonation, proxy rotation, CAPTCHA solving, challenge bypass, or automated retries after access denial.

---

## 🛠️ Development

Set up an editable install with test, lint, and type-checking tools:

```bash
pip install -e ".[playwright,test,dev]"
pytest
ruff check src tests examples
mypy src examples
```

---

## 💭 Feedback and Contributing

Questions, ideas, or bug reports? Jump in:

- Start a conversation in [GitHub Discussions](https://github.com/Aadrit555/Darkwing-Duck/discussions)
- Report bugs or propose features via [GitHub Issues](https://github.com/Aadrit555/Darkwing-Duck/issues)
- Review architecture notes in [explain.md](./explain.md) before opening a pull request
