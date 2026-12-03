<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.jpg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.jpg" />
  <img alt="Darkwing-Duck logo" src="assets/logo-light.jpg" width="460" />
</picture>

# Darkwing-Duck

**A policy-first, native CDP Chromium automation framework and fail-closed MCP server for Python.**

[![Version 1.0.0](https://img.shields.io/badge/version-1.0.0-0A7EA4)](./CHANGELOG.md)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white)](./docs/supported-platforms.md)
[![Native CDP](https://img.shields.io/badge/protocol-Native%20CDP-4285F4?logo=googlechrome&logoColor=white)](./docs/architecture.md)
[![CI](https://img.shields.io/github/actions/workflow/status/Aadrit555/Darkwing-Duck/ci.yml?branch=main&label=CI)](./.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

</div>

> [!IMPORTANT]
> Darkwing-Duck is **not** a stealth or anti-detect browser. When a destination violates your allowlist, `robots.txt`, rate limits, or triggers a CAPTCHA/WAF challenge, it stops and raises a typed error instead of bypassing protections.

---

## Why Darkwing-Duck

- **Fail-closed security (`restricted` default):** Enforces non-empty host allowlists, blocks private/loopback/metadata IPs (`169.254.169.254`) and unsafe schemes, and verifies subresources, redirects, WebSockets, and `window.open` popups before requests leave Chromium.
- **Native CDP, Playwright-free:** Talks directly over `websockets` + `certifi` with an in-house Chrome launcher, flat session multiplexer, DOM/input engine, accessibility tree snapshots, and bounded screenshots.
- **Agent-ready & dry-run capable:** Provides `browser.policy.evaluate(...)` dry-run checks, semantic locators (`get_by_role`, `get_by_label`, `get_by_text`), sensitive-data redaction, and an operator-governed stdio MCP server (`darkwing-duck mcp`).
- **Diagnosable by design:** Schema `1.0` JSONL audit logs (`0o600` on POSIX), `darkwing-duck doctor`, `darkwing-duck report`, `darkwing-duck bundle`, and `darkwing-duck proxy` external egress isolation.

## Architecture Overview

```text
  Sync API (Browser/Page)         MCP Server (darkwing-duck mcp)
            \                         /
             v                       v
      Async Core + Policy Engine (Allowlist, SSRF/DNS, Permissions, Redactor)
             |
             +-- TargetManager (Target.setAutoAttach waitForDebuggerOnStart=True)
             +-- Browser + Page Fetch Interception & Navigation Verdicts
             +-- DOM / Semantic Locators, A11y Snapshots, Bounded Screenshots
             |
             v
      Multiplexed CDP WebSocket (loopback proxy=None) <-> Chromium / Chrome / Edge
```

## Installation

```bash
pip install darkwing-duck
```

Verify Chrome/Chromium discovery:

```bash
darkwing-duck doctor
```

For full source installation steps, see [docs/installation.md](docs/installation.md).

## Minimal Python Example

```python
from darkwing_duck import Browser, HostNotAllowed, Policy

policy = Policy(
    profile="restricted",
    allowed_hosts=["example.com"],
    requests_per_second=1.0,
    audit_path="logs/run.jsonl",
)

# Dry-run policy evaluation (zero network or browser side effects)
decision = policy.evaluate("navigate", "https://unauthorized.test/")
print(decision.verdict, decision.reason_codes)  # denied ('HOST_NOT_ALLOWED',)

with Browser.launch(policy=policy, headless=True) as browser:
    page = browser.new_page("https://example.com/")
    print("Title:", page.title())
    print("AX nodes:", page.accessibility_snapshot()["node_count"])
    png = page.screenshot()

    try:
        page.goto("https://unauthorized.test/")
    except HostNotAllowed as exc:
        print("Stopped pre-request:", exc.error_code)
```

More runnable scripts live in [`examples/`](./examples) and [`docs/examples/`](./docs/examples).

## Minimal MCP Configuration

Configure coding agents with `darkwing-duck mcp-setup`, or add to `.mcp.json`:

```json
{
  "mcpServers": {
    "darkwing-duck": {
      "command": "darkwing-duck",
      "args": ["mcp", "--allowed-host", "example.com"]
    }
  }
}
```

MCP servers default to `profile="restricted"`, require explicit `--allowed-host` / `DARKWING_ALLOWED_HOSTS`, never echo `dom_fill` values, and support `policy_evaluate`, `page_accessibility`, `page_screenshot`, and `page_wait`. See [docs/mcp-integration.md](docs/mcp-integration.md).

## Terminal Walkthrough

```text
$ darkwing-duck doctor --profile restricted --allowed-host example.com
{ "darkwing_duck": "1.0.0", "status": "ok", "policy": { "profile": "restricted", "ready": true } }

$ darkwing-duck report logs/run.jsonl
{ "total_events": 2, "verdicts": { "allowed": 1, "host_not_allowed": 1 } }
```

## Supported Platforms

| OS | Python | Browsers (CDP) | Stability |
| --- | --- | --- | --- |
| Windows 10/11 | `3.10` – `3.13` | Chrome, Chromium, Edge | Tested on CI |
| Linux (`ubuntu-latest`) | `3.10` – `3.13` | Chrome, Chromium | Tested on CI |
| macOS (`macos-latest`) | `3.10` – `3.13` | Chrome, Chromium, Edge | CI unit/lint/type matrix |

See [docs/supported-platforms.md](docs/supported-platforms.md) for guarantees and caveats.

## Documentation

- [Getting Started](docs/getting-started.md) & [Installation](docs/installation.md)
- [Python API Reference](docs/python-api.md) & [Configuration Reference](docs/configuration.md)
- [Policy Engine & Dry-Run](docs/policy-engine.md) & [Network Security / Egress Isolation](docs/network-security.md)
- [MCP Server Integration](docs/mcp-integration.md) & [Audit Logging (Schema 1.0)](docs/audit-and-logging.md)
- [Architecture](docs/architecture.md) ([Deep Dive](explain.md)) & [Troubleshooting](docs/troubleshooting.md)

## Status, License & Contributing

**Version `1.0.0`** — MIT License ([LICENSE](./LICENSE)). Read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md) before contributing or reporting security issues.
