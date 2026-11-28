<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
    <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="480" />
  </picture>
</p>

# Darkwing-Duck

**A policy-first Playwright facade.** Darkwing-Duck is deliberately not an anti-detect browser. It does not spoof browser fingerprints, hide automation, solve CAPTCHAs, or defeat Cloudflare/WAF controls. Its job is to make authorized automation more diagnosable and predictable: check navigation policy, pace requests, stop on blocks, and produce an audit trail.

## Why it is different

Stealth and anti-detect browser projects focus on changing the browser's observable identity. Darkwing-Duck takes a different engineering direction:

- **Policy at the navigation boundary:** host allowlists, `robots.txt` checks, and per-host pacing apply to browser navigations, including link-driven navigations caught by Playwright routing.
- **Stand down, don't escalate:** challenge pages, HTTP 429, 401/403, and server errors become typed exceptions. Darkwing-Duck does not retry around them or attempt to solve them.
- **Actionable diagnostics:** a privacy-preserving audit ledger records decisions and response classifications without recording cookies, request bodies, or URL query strings.
- **Playwright-shaped imports:** sync and async entry points retain the familiar `sync_playwright()` / `async_playwright()` workflow for common browser, context, page, frame, and locator operations.
- **Operator-controlled recovery:** a developer can pause in headed mode and arrange an allowlist or official API integration with the site owner.

## Install

```bash
python -m pip install -e '.[playwright]'
python -m playwright install chromium
```

For development and tests:

```bash
python -m pip install -e '.[playwright,test,dev]'
pytest
```

## Synchronous usage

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
        # Stop automation. An authorized operator may inspect the page manually.
        # Do not attempt to solve or bypass the challenge in code.
        page.pause()
    except RateLimited as exc:
        print(f"Server asked us to slow down; retry-after={exc.retry_after}")
    finally:
        print(policy.audit.summary())
        browser.close()
```

## Asynchronous usage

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
            # Human review only; never automate the challenge-solving step.
            await page.pause()
        finally:
            print(policy.audit.summary())
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
```

## API surface

- `Policy(...)`: host allowlist, `robots.txt` policy, per-host request pacing, and JSON Lines audit destination.
- `sync_playwright(policy=...)`: synchronous Playwright facade (`darkwing_duck.sync_api`).
- `async_playwright(policy=...)`: asynchronous Playwright facade (`darkwing_duck.async_api`).
- Typed exceptions (`DarkwingDuckError` hierarchy): `UnsupportedScheme`, `HostNotAllowed`, `RobotsDenied`, `RobotsUnavailable`, `ChallengeEncountered`, `RateLimited`, `AccessDenied`, and `ServerFailure`.
- `policy.audit.events()` / `policy.audit.summary()`: in-memory audit details and counts.
- `darkwing-duck report path/to/audit.jsonl` (or `python -m darkwing_duck report ...`): summarize a persisted JSON Lines run and print suggested next steps.

## Policy behavior

1. Only absolute `http://` and `https://` navigations with a valid host/port are allowed.
2. When configured, destination hosts must match `allowed_hosts`. Wildcards such as `*.example.com` match the apex host and subdomains, case-insensitively.
3. `robots.txt` is checked before navigation when `respect_robots=True`. HTTP 404 is treated as no published rules. Fetch failures are fail-closed by default; set `robots_error_mode="allow"` only when you have a documented reason.
4. Navigation requests are paced independently per host. The default is `0.5` navigations/second (one every two seconds).
5. A challenge signal is a stop condition. `cf-mitigated: challenge`, known challenge markup markers, HTTP 429, 401/403, and 5xx responses are surfaced as typed exceptions; Darkwing-Duck does not rotate identities, retry around controls, or solve challenges.
6. The audit log records sanitized origins (`scheme://host[:port]`), statuses, decisions, and timestamps. It deliberately omits paths, query strings, credentials, cookies, headers, page content, and form data.

## Important compatibility notes

This is an **alpha facade**, not a drop-in replacement guarantee for every Playwright edge case. It wraps `Playwright`, `BrowserType`, `Browser`, `BrowserContext`, `Page`, `Frame`, `Locator`, and `FrameLocator` objects. It does not currently wrap every Playwright object or every possible navigation mechanism (for example, raw CDP sessions, service-worker-initiated requests, or navigations performed outside the wrapped APIs). Test it against your scripts before adopting it.

The wrapper installs a Playwright route handler (`**/*`) on each wrapped page and hooks new pages on wrapped `BrowserContext` objects. If your existing code also calls `page.route()` or `page.unroute()`, check route ordering carefully. Use Darkwing-Duck only on sites you are authorized to automate and comply with their terms and access policies.

## What it intentionally does not do

- No stealth patches, browser-fingerprint spoofing, user-agent impersonation, proxy rotation, or CDP concealment.
- No CAPTCHA solving, challenge bypass, or automatic retries after access denial.
- No randomized mouse/typing behavior intended to make automated activity appear human.

For visual QA and demos, use Playwright's normal headed mode and `slow_mo` launch option, or pause with `page.pause()` so a person can inspect and interact transparently.

## Development roadmap

- Add a richer policy hook interface for organization-specific allowlists.
- Add first-class local test-server fixtures and a compatibility suite against pinned Chromium/Playwright versions.
- Add additional audit export formats and per-workflow policy profiles.
