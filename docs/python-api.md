# Python API Reference

Darkwing-Duck provides symmetric synchronous (`Browser`, `Page`, `Locator`) and asynchronous (`AsyncBrowser`, `AsyncPage`, `AsyncLocator`) interfaces over one shared CDP core.

## Entrypoints

### `Browser` / `AsyncBrowser`

- `launch(*, policy=None, headless=True, executable_path=None, user_data_dir=None, args=(), slow_mo_ms=0.0, config=None)`
- `connect(endpoint_url, *, policy=None, config=None, transport=None)`
- `.policy -> Policy`: Access effective policy and dry-run `browser.policy.evaluate(...)`.
- `.config -> LaunchConfig`
- `.contexts -> list[BrowserContext | AsyncBrowserContext]`
- `.pages -> list[Page | AsyncPage]`
- `.new_context() -> BrowserContext | AsyncBrowserContext`: Creates an isolated Chromium `BrowserContext`.
- `.new_page(url="about:blank") -> Page | AsyncPage`
- `.version() -> dict[str, Any]`
- `.is_connected() -> bool`
- `.close() -> None`

## Pages & Navigation (`Page` / `AsyncPage`)

- `.goto(url, *, wait_until="load", timeout=None) -> Response | None`
- `.reload(*, wait_until="load", timeout=None)` / `.go_back(...)` / `.go_forward(...)`
- `.title() -> str`, `.content() -> str`, `.evaluate(expression) -> Any`
- `.wait_for_url(pattern, *, timeout=None) -> str` (supports exact/substring/glob strings, compiled `re.Pattern`, or callable)
- `.wait_for_response(predicate_or_url, *, timeout=None) -> Response`
- `.wait_for_selector(selector, *, state="visible", timeout=None)`
- `.wait_for_load_state(state="load", *, timeout=None)`
- `.wait_for_timeout(timeout_ms)`
- `.accessibility_snapshot(*, interesting_only=True, max_depth=None, max_nodes=500, max_chars=None) -> dict[str, Any]`
- `.screenshot(*, path=None, full_page=False, format="png", quality=None, overwrite=False, mask_sensitive=True, max_bytes=None) -> bytes`
- `.set_viewport_size(width, height)` / `.bring_to_front()` / `.close()`

## Locators (`Locator` / `AsyncLocator`)

Strictness: multiple matches raise `SelectorError` unless disambiguated via `.first`, `.last`, or `.nth(index)`.

- CSS: `page.locator(selector)`, `page.query_selector(selector)`, `page.query_selector_all(selector)`
- Semantic:
  - `page.get_by_role(role, *, name=None, exact=False)`
  - `page.get_by_label(text, *, exact=False)`
  - `page.get_by_text(text, *, exact=False)`
- Actions & queries:
  - `.click(...)`, `.dblclick(...)`, `.hover()`, `.fill(value)`, `.type(text, delay_ms=0)`, `.clear()`
  - `.select_option(values)`, `.check()`, `.uncheck()`, `.press(key)`
  - `.text_content()`, `.inner_text()`, `.inner_html()`, `.get_attribute(name)`
  - `.input_value(allow_sensitive=False)` (raises `SensitiveDataBlockedError` on password/OTP/token fields by default)
  - `.is_visible()`, `.is_enabled()`, `.bounding_box()`, `.count()`, `.wait_for(state="visible", timeout=None)`

## Exceptions

All domain failures inherit from `DarkwingDuckError` and expose `.error_code`:

- **Policy / security:** `PolicyViolation` -> `PolicyConfigurationError`, `HostNotAllowed`, `PrivateNetworkBlocked`, `UnsupportedScheme`, `RobotsDenied`, `RobotsUnavailable`, `ActionNotAllowed`, `ApprovalRequiredError`, `SensitiveDataBlockedError`
- **Response verdicts:** `RateLimited` (`.retry_after`), `AccessDenied`, `ChallengeEncountered` (`.marker`), `ServerFailure`
- **Transport / runtime / limits:** `BrowserLaunchError`, `CDPError`, `ConnectionClosedError`, `NavigationError`, `SelectorError`, `ElementNotFoundError`, `DarkwingTimeoutError`, `ResourceLimitError`, `AuditWriteError`
