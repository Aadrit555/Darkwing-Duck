# Getting Started

This guide runs your first policy-enforced Chromium session using Darkwing-Duck.

## 1. Synchronous Automation (`Browser`)

By default, `Policy()` uses `profile="restricted"`, which requires a non-empty `allowed_hosts` list, blocks private/loopback networks unless enabled explicitly, checks `robots.txt`, and paces requests per host.

```python
from darkwing_duck import Browser, HostNotAllowed, Policy

policy = Policy(
    profile="restricted",
    allowed_hosts=["example.com"],
    requests_per_second=1.0,
    audit_path="logs/getting-started.jsonl",
)

# Side-effect-free dry-run before opening any tab
check = policy.evaluate("navigate", "https://other.org/")
print(check.verdict, check.reason_codes)  # denied ('HOST_NOT_ALLOWED',)

with Browser.launch(policy=policy, headless=True) as browser:
    page = browser.new_page()
    resp = page.goto("https://example.com")
    print(resp.status if resp else None, page.title())

    # Accessibility snapshot for agents
    ax = page.accessibility_snapshot()
    print("AX nodes:", ax["node_count"])

    # Viewport screenshot bytes
    png_bytes = page.screenshot()
    print("PNG bytes:", len(png_bytes))

    # Disallowed destination raises HostNotAllowed pre-request
    try:
        page.goto("https://other.org/")
    except HostNotAllowed as exc:
        print("Stopped cleanly:", exc.error_code)
```

## 2. Asynchronous Automation (`AsyncBrowser`)

```python
import asyncio
from darkwing_duck import AsyncBrowser, Policy

async def main() -> None:
    policy = Policy(profile="restricted", allowed_hosts=["example.com"])
    async with await AsyncBrowser.launch(policy=policy, headless=True) as browser:
        page = await browser.new_page("https://example.com")
        print(await page.title())

asyncio.run(main())
```

## 3. Summarize Audit Logs

```bash
darkwing-duck report logs/getting-started.jsonl
```

Next steps:
- [Python API Reference](python-api.md)
- [Policy Engine & Dry-Run](policy-engine.md)
- [MCP Server Integration](mcp-integration.md)
