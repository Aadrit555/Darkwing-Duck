# Darkwing-Duck — Complete Project Explanation

**Version:** 0.1.0  
**Status:** Alpha  
**Distribution:** `darkwing-duck`  
**Python package:** `darkwing_duck` (`src/darkwing_duck/`)  
**CLI command:** `darkwing-duck`  
**Core dependency:** Playwright for Python (`playwright>=1.45,<2` optional extra)  
**License:** MIT

---

## 1. Project at a glance

Darkwing-Duck is a Python library that wraps common parts of Playwright and adds a policy and diagnostics layer around browser navigation. It is intended for authorized browser automation, test workflows, data collection where permitted, and internal tools that need predictable navigation behavior and useful failure reports.

It combines five main capabilities:

1. **Navigation policy:** optional host allowlists, `robots.txt` checks, and per-host navigation pacing.
2. **Response classification:** recognizes explicit challenge, rate-limit, access-denial, and server-error signals.
3. **Typed failures:** turns those signals into specific Python exceptions rather than leaving every failure as an undifferentiated browser error.
4. **Audit trail:** records navigation decisions and response classifications in memory and optionally in JSON Lines format.
5. **Playwright-shaped interfaces:** offers synchronous and asynchronous entry points that preserve familiar Playwright usage for common wrapped objects.

The core idea is not to make automated traffic invisible. The idea is to make automation **understandable, bounded, and capable of stopping safely** when the destination refuses or challenges access.

## 2. Why the project exists

Ordinary automation scripts often fail with very little diagnostic context. A navigation may fail because the host was mistyped, an allowlist was incomplete, the site's `robots.txt` disallows the path, the server is rate-limiting requests, the site requires human review, or the server has an internal error.

If a script treats all of these as generic navigation failures, an operator may respond by adding retries or changing browser settings without understanding the actual problem. That can increase load, obscure the cause, and conflict with the website's access policy.

Darkwing-Duck takes the opposite approach:

- check configured policy before navigating;
- pace navigations to avoid unnecessarily rapid request patterns;
- identify selected server-side refusal signals;
- stop and surface a typed error when a restriction is detected;
- leave the next step to an authorized operator or an approved integration.

This is a reliability and governance approach, not a stealth approach.

## 3. Goals and non-goals

### Goals

- Keep a familiar Playwright programming model for common operations.
- Support both synchronous and asynchronous Python workflows with consistent semantics.
- Make destination-host policy configurable.
- Respect published `robots.txt` rules by default.
- Pace navigations independently for each hostname.
- Detect a limited set of common challenge and HTTP response signals.
- Provide exceptions that application code can catch explicitly.
- Keep an audit history useful for debugging and operational review.
- Avoid recording sensitive browser data such as cookies, form values, response bodies, user credentials, URL paths, or URL query strings.

### Non-goals

Darkwing-Duck does **not**:

- distribute or compile a modified Chromium build;
- spoof Canvas, WebGL, Audio, fonts, screen, GPU, platform, or other browser fingerprint values;
- hide Playwright or CDP activity;
- rotate proxies, identities, sessions, or browser fingerprints to get around blocks;
- solve reCAPTCHA, hCaptcha, Cloudflare challenges, DataDome, or similar systems;
- automatically retry a navigation after access has been denied;
- synthesize randomized mouse paths or typing delays to disguise an automated session;
- guarantee that a website will accept automated traffic;
- replace the full Playwright API or enforce policy on every possible non-navigation subresource request.

## 4. Naming and package identity

Python packaging uses three related spellings for different contexts:

| Context | Name | Example |
|---|---|---|
| Project / distribution name | `darkwing-duck` | `python -m pip install -e ".[playwright]"` |
| Python import package | `darkwing_duck` | `from darkwing_duck import Policy` |
| Command-line executable | `darkwing-duck` | `darkwing-duck report audit.jsonl` |

## 5. High-level architecture

```text
User script
    |
    v
sync_playwright(policy=...)  or  async_playwright(policy=...)
    |
    v
Playwright manager proxy (_SyncManager / _AsyncManager)
    |
    +---- Browser / BrowserContext / Page / Frame / Locator / FrameLocator proxies
    |          |
    |          +---- PageStateRegistry (isolated per-Page PageState)
    |          |
    |          +---- page route guard (**/*)
    |          |        |
    |          |        v
    |          |    Policy.before_navigation(url)
    |          |        +---- URL scheme & port validation
    |          |        +---- host allowlist check
    |          |        +---- thread-safe robots.txt check/cache
    |          |        +---- per-host pacing
    |          |
    |          +---- navigation response observer (deduplicated per Response)
    |                   |
    |                   v
    |              Response classifier & challenge markup scanner
    |                   +---- challenge (header or markup)
    |                   +---- HTTP 429 (with Retry-After)
    |                   +---- HTTP 401/403
    |                   +---- HTTP 5xx
    |
    +---- Typed exceptions returned to user code
    |
    +---- AuditLog (thread-safe in-memory and optional JSONL file)
```

The synchronous and asynchronous facades share `_facade.py`, `policy.py`, `classify.py`, `exceptions.py`, and `audit.py` so behavior stays consistent and logic is never duplicated.

## 6. Repository layout

```text
Darkwing-Duck/
├── README.md
├── explain.md
├── LICENSE
├── pyproject.toml
├── .gitignore
├── src/
│   └── darkwing_duck/
│       ├── __init__.py
│       ├── __main__.py
│       ├── _facade.py
│       ├── async_api.py
│       ├── audit.py
│       ├── classify.py
│       ├── cli.py
│       ├── exceptions.py
│       ├── policy.py
│       ├── py.typed
│       └── sync_api.py
├── examples/
│   ├── async_example.py
│   └── sync_example.py
├── assets/
│   ├── logo-dark.jpg
│   └── logo-light.jpg
└── tests/
    ├── test_async_api.py
    ├── test_audit.py
    ├── test_classify.py
    ├── test_cli.py
    ├── test_exceptions.py
    ├── test_facade.py
    ├── test_policy.py
    └── test_sync_api.py
```

### Module responsibilities

- **`__init__.py`** — public package exports (`Policy`, `AuditLog`, classifier helpers, exceptions, `__version__`).
- **`__main__.py`** — enables `python -m darkwing_duck`.
- **`_facade.py`** — shared `WRAPPED_TYPES`, navigation method sets, `PageState` (per-page blocked error queue and bounded response deduplication), `PageStateRegistry`, `raise_for_verdict`, and proxy argument unwrapping.
- **`policy.py`** — URL/port validation, host allowlist enforcement, thread-safe per-origin `robots.txt` retrieval/caching, per-host pacing, and `navigation_allowed`/`navigation_blocked` auditing.
- **`classify.py`** — HTTP response classification (`Verdict`), `Retry-After` delta-seconds and HTTP-date parsing, and `detect_challenge_markup()` scanning.
- **`exceptions.py`** — `DarkwingDuckError` typed exception hierarchy.
- **`audit.py`** — `origin_from_url()` sanitization, thread-safe `AuditLog` (in-memory + JSONL persistence), and `summarize_audit_file()` for CLI reporting.
- **`sync_api.py`** — synchronous Playwright manager, context popup hooking, page route guard, response observer, and proxy forwarding.
- **`async_api.py`** — asynchronous counterpart using `inspect.iscoroutinefunction()`, lazy per-page `asyncio.Lock` guard installation, and `asyncio.to_thread()` for blocking policy checks.
- **`cli.py`** — `darkwing-duck report <audit_file>` command-line entry point.

## 7. Installation and development environment

### Runtime requirements

- Python 3.10 or newer.
- Playwright for Python via the `playwright` optional extra (`playwright>=1.45,<2`).
- A Playwright browser binary installed via `python -m playwright install chromium` when executing live browser scripts.

### Install for use and development

```bash
python -m pip install -e ".[playwright,test,dev]"
pytest
```

The project uses Hatchling (`hatchling>=1.25`) as its build backend with a `src/` package layout (`packages = ["src/darkwing_duck"]`) and ships `py.typed` for PEP 561 type checking.

## 8. Configuration: the `Policy` object

```python
policy = Policy(
    allowed_hosts=["example.com", "*.example.com"],
    respect_robots=True,
    requests_per_second=0.5,
    user_agent="DarkwingDuck/0.1",
    robots_timeout_seconds=5.0,
    robots_cache_seconds=900.0,
    robots_error_mode="deny",
    audit_path="artifacts/darkwing-duck.jsonl",
)
```

### Parameters and validation

- **`allowed_hosts`**: sequence of hostname patterns (or `None` to allow any valid HTTP/HTTPS host). Exact patterns (`example.com`) match verbatim; wildcard patterns (`*.example.com`) match both the apex (`example.com`) and subdomains (`a.example.com`) case-insensitively without including port numbers. Passing a plain `str` or `bytes` or an empty entry raises `ValueError`.
- **`respect_robots`**: fetches `<origin>/robots.txt` using `urllib.request` with `User-Agent: <user_agent>` and evaluates `RobotFileParser.can_fetch(user_agent, url)`. HTTP 404 is treated as no published rules (cached). Other HTTP/network errors raise `RobotsUnavailable` under `"deny"` or proceed without caching the failure under `"allow"`.
- **`user_agent`**: non-empty string sent only on Darkwing-Duck's own `robots.txt` HTTP request and passed to `RobotFileParser`. It does **not** alter the Chromium browser's `User-Agent`.
- **`requests_per_second`**: finite positive number (`interval = 1 / requests_per_second`), enforced per hostname using `time.monotonic()` and a lock-protected slot table. Default: `0.5`.
- **`robots_timeout_seconds`**: finite positive timeout in seconds for `robots.txt` HTTP requests. Default: `5.0`.
- **`robots_cache_seconds`**: finite non-negative TTL in seconds for cached `robots.txt` rules per origin. Default: `900.0`.
- **`robots_error_mode`**: `"deny"` (fail-closed) or `"allow"`.
- **`audit_path`**: optional filesystem path for JSON Lines output.

## 9. Navigation policy lifecycle

`Policy.before_navigation(url)` executes in this order:

1. Parse `url` with `urllib.parse.urlsplit` and validate `.port` (malformed URLs/ports raise `UnsupportedScheme`).
2. Require `http` or `https` scheme and a non-empty hostname (`UnsupportedScheme` otherwise).
3. Compute sanitized `origin` (`scheme://host[:port]`, omitting userinfo, path, query, fragment).
4. Enforce `allowed_hosts` (`HostNotAllowed`).
5. When `respect_robots=True`, fetch or reuse cached `robots.txt` parser under per-origin locking and check `can_fetch()` (`RobotsDenied` or `RobotsUnavailable`).
6. Reserve the next per-host monotonic pacing slot and sleep outside the lock if scheduled in the future.
7. Record `navigation_allowed` in `AuditLog`.

Whenever any policy step rejects navigation, `Policy._deny()` records exactly one `navigation_blocked` audit event before raising the `PolicyViolation` subclass.

## 10. Response classification and typed exceptions

`classify.py` returns a frozen `Verdict(kind, status, retry_after, detail)` in strict priority order:

1. `cf-mitigated` header equal to `"challenge"` (case-insensitive) -> `kind="challenge"` -> `ChallengeEncountered`
2. HTTP `429` -> `kind="rate_limited"`, parsing numeric or HTTP-date `Retry-After` (past dates clamp to `0.0`; invalid/negative values return `None`) -> `RateLimited` (exposing `.retry_after`)
3. HTTP `401` or `403` -> `kind="access_denied"` -> `AccessDenied`
4. HTTP `500..599` -> `kind="server_error"` -> `ServerFailure`
5. Otherwise -> `kind="ok"`

For navigations whose verdict is not already `"challenge"`, the facade also checks page HTML via `detect_challenge_markup()` for known markers (`cf-chl-`, `cf_chl_`, `challenges.cloudflare.com`, `checking your browser`, `verify you are human`, `g-recaptcha`, `hcaptcha`, `arkoselabs`, `px-captcha`, `datadome`). When matched, `challenge_detected` is audited and `ChallengeEncountered` takes precedence (for example, an HTTP 403 Cloudflare challenge page without a `cf-mitigated` header raises `ChallengeEncountered` rather than `AccessDenied`).

### Exception hierarchy

```text
DarkwingDuckError
├── PolicyViolation
│   ├── UnsupportedScheme
│   ├── HostNotAllowed
│   ├── RobotsDenied
│   └── RobotsUnavailable
├── AccessDenied
├── RateLimited
├── ChallengeEncountered
└── ServerFailure
```

## 11. Sync and async Playwright facades

Both `sync_api.py` and `async_api.py` wrap Playwright's `Playwright`, `BrowserType`, `Browser`, `BrowserContext`, `Page`, `Frame`, `Locator`, and `FrameLocator` types using transparent forwarding proxies.

Key design guarantees:

- **Per-page isolation:** `PageStateRegistry` assigns an independent `PageState` to each raw `Page` (stored with weak references where supported). `Frame`, `Locator`, and `FrameLocator` inherit their owning `Page`'s state, preventing concurrent navigations on separate pages from mixing blocked errors or verdicts.
- **Deduplicated response auditing:** `PageState.observe_response()` caches the latest 64 audited `Response` instances by identity so a response observed by `page.on("response", ...)` and then returned by `goto()` emits a single `navigation_response` audit event.
- **Blocked-navigation exception translation:** When the route guard aborts a disallowed navigation, Playwright raises a generic abort error from `goto()` or an interaction (`click`, `dblclick`, `press`, `check`, `uncheck`, `select_option`, `tap`). The facade pops the page's queued `PolicyViolation` and raises it cleanly (`raise blocked from exc`).
- **Popup / new-page guarding:** Wrapping a `BrowserContext` hooks its `"page"` event once (via `PageStateRegistry.mark_context_hooked`) so dynamically opened pages receive guards.
- **Non-blocking async policy checks:** `async_api.py` distinguishes coroutine methods from synchronous Playwright methods (`page.locator(...)`, `page.get_by_role(...)`) via `inspect.iscoroutinefunction()`, installs guards lazily under a per-page `asyncio.Lock`, and runs `Policy.before_navigation()` inside `asyncio.to_thread()`.

## 12. Audit log and CLI

Each recorded audit entry contains:

- `timestamp`: UTC ISO-8601 string
- `event`: e.g. `navigation_allowed`, `navigation_blocked`, `navigation_response`, `challenge_detected`
- `origin`: `scheme://host[:port]` (userinfo, path, query, and fragment stripped)
- `verdict`: classification or policy outcome string
- `status`: HTTP status code or `None`
- `detail`: concise diagnostic label
- `retry_after_seconds`: parsed float seconds for HTTP 429 or `None`

`darkwing-duck report <audit_file>` (or `python -m darkwing_duck report <audit_file>`) reads JSON Lines via `summarize_audit_file()`, skips blank or malformed lines (counting `malformed_lines`), aggregates event/verdict counts, distinct origins, and max `Retry-After`, and prints JSON with actionable operator recommendations.

## 13. Engineering improvements over earlier draft specifications

Compared to the initial alpha specification notes, this implementation resolves three identified concurrency and observability issues:

1. **No duplicate `navigation_response` logs:** `PageState.observe_response()` tracks recently audited `Response` objects so listener + direct `goto()` return values audit each navigation response once.
2. **Per-page blocked queues:** `PageStateRegistry` partitions `blocked_errors` and `last_verdict` per `Page` instead of sharing a manager-wide list.
3. **Thread-safe `robots.txt` caching:** `Policy` protects `_robots_cache` with `_robots_lock` and serializes concurrent fetches per origin with `_robots_origin_locks`.

## 14. Testing and verification

The test suite uses `pytest` and `pytest-asyncio` with local mocks/test doubles (no live network requests or Chromium binary downloads required):

- `tests/test_exceptions.py`: inheritance hierarchy and metadata attributes (`retry_after`, `status`, `marker`).
- `tests/test_audit.py`: origin sanitization, JSONL persistence, snapshot isolation, thread safety, malformed-line tolerance, and recommendations.
- `tests/test_classify.py`: `cf-mitigated` priority, 429/401/403/5xx/2xx classification, numeric and HTTP-date `Retry-After` parsing, and challenge markup markers.
- `tests/test_policy.py`: validation errors, unsupported schemes/malformed ports, exact/wildcard/port allowlists, `robots.txt` rules/404/error modes/thread-safe caching, and per-host pacing.
- `tests/test_facade.py`: proxy helpers, per-page isolation, response deduplication, and verdict exception mapping.
- `tests/test_sync_api.py` & `tests/test_async_api.py`: sync and async `with`/`.start()` workflows, subresource passthrough, multi-page isolation, concurrent guard installation lock, action-triggered navigations, popup page guarding, and all error mappings.
- `tests/test_cli.py`: `report` output, missing-file error exit, and `python -m darkwing_duck` execution.

## 15. Known limitations

- **Alpha compatibility surface:** Proxies wrap 8 Playwright class names (`Playwright`, `BrowserType`, `Browser`, `BrowserContext`, `Page`, `Frame`, `Locator`, `FrameLocator`). Raw CDP sessions, service-worker network traffic, or unproxied Playwright types are not governed.
- **Navigation-only enforcement:** Route policy guards inspect requests where `is_navigation_request()` is true, allowing page subresources (scripts, images, stylesheets, XHR/fetch) through without pacing or host blocking.
- **Mock-tested browser layer:** Unit tests validate the sync and async facades against faithful Playwright test doubles and real Playwright manager startup, not a live Chromium browser integration suite.
- **Custom route coexistence:** Installing application-specific `page.route()` or `page.unroute()` handlers alongside Darkwing-Duck's `**/*` route requires explicit testing for handler ordering.
- **Heuristic challenge classification:** `classify.py` checks HTTP status codes, `cf-mitigated: challenge`, and a small fixed list of markup markers; custom WAF pages without those signals are not automatically detected.
- **Process-local state:** Per-host pacing and `robots.txt` caches live in-memory inside each `Policy` instance and are not shared across processes.
