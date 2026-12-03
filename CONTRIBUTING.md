# Contributing to Darkwing-Duck

Thank you for helping improve Darkwing-Duck.

## Core Principles

- **Native CDP only:** Runtime dependencies are strictly minimal (`websockets` and `certifi`). Do not add Playwright or stealth/bypass tooling.
- **Fail-closed defaults:** Never weaken default `restricted` security checks, IP/SSRF protections, sensitive-data redaction, or audit guarantees.
- **No challenge bypasses:** Features that evade CAPTCHAs, WAFs, `robots.txt`, or authentication controls are explicitly out of scope.
- **Verify changes locally:** Every PR should pass linting, strict type-checking, unit tests, and security/integration checks.

## Development Setup

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
```

## Verification Checks

Run all checks before committing:

```bash
ruff check src tests examples
mypy src examples/sync_example.py examples/async_example.py
pytest tests/unit tests/security/test_policy_and_mcp_security.py
```

When Chromium/Chrome is installed locally, also run real-browser suites:

```bash
darkwing-duck doctor
pytest tests/security tests/integration
```

## Pull Request Guidelines

1. Keep commits focused, reviewable, and covered by unit or integration tests.
2. Document public API, MCP tool schema, or policy behavior changes in `docs/`.
3. Preserve backward compatibility guarantees described in [docs/supported-platforms.md](docs/supported-platforms.md).
4. Adhere to our [Code of Conduct](CODE_OF_CONDUCT.md) and [Security Policy](SECURITY.md).
