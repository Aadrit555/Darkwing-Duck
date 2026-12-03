# Supported Platforms & Compatibility Matrix

## Runtime Requirements

| Dimension | Supported Target | Notes |
| --- | --- | --- |
| **Python** | `3.10`, `3.11`, `3.12`, `3.13` | `strict` typing checked with `mypy` (`python_version = "3.10"`) |
| **Operating Systems** | Linux (Ubuntu), Windows 10/11, macOS | Tested via unit, security, and Chromium e2e suites |
| **Browsers** | Google Chrome, Chromium, Microsoft Edge (Chromium CDP) | Non-CDP browsers are out of scope |
| **Dependencies** | `certifi>=2024.0`, `websockets>=13,<18` | Pure Python stdlib + 2 runtime wheels (zero Playwright) |

## API & Schema Stability Policy

- **`0.x` releases:** Pre-1.0 alpha; security defaults and schemas may tighten cleanly between minor versions.
- **`1.0.0+` releases:** Semantic versioning applies to `darkwing_duck.__all__`, CLI subcommands (`doctor`, `report`, `mcp`, `mcp-setup`, `proxy`, `bundle`), and JSON Lines audit `"schema_version": "1.0"`.
