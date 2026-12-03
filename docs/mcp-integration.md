# MCP Server Integration

`darkwing-duck mcp` runs a dependency-free stdio JSON-RPC 2.0 MCP server (`2024-11-05` through `2025-11-25`) that isolates `stdout` exclusively for protocol frames.

## Security Model for MCP Clients

By default, `darkwing-duck mcp` starts under **`profile="restricted"`**:

1. **Operator allowlist required:** Pass `--allowed-host example.com` (repeatable) or set `DARKWING_ALLOWED_HOSTS=example.com,api.example.com`. Without an allowlist, `browser_launch` fails closed (`POLICY_CONFIGURATION_ERROR`).
2. **No client privilege escalation:** `executable_path`, `user_data_dir`, `audit_path`, and `respect_robots` overrides are stripped from client tool schemas. Unknown arguments return `UNSUPPORTED_TOOL_ARGUMENT`.
3. **Intersection narrowing:** If a client passes `allowed_hosts` to `browser_launch`, only subsets within the operator's allowlist are permitted.
4. **Action defaults & approval:** `dom_fill` is disabled unless `--allow-fill` is passed; sensitive password/OTP/secret inputs are always blocked; `dom_click(..., consequential=True)` requires an explicit `approval_handler` (`APPROVAL_REQUIRED` / `APPROVAL_DENIED`); `dom_fill` never echoes typed values.
5. **Screenshot confinement:** `page_screenshot` returns an MCP `image` content block (`base64`) plus sanitized metadata. Saving to disk via `path` is refused unless the operator passed `--screenshot-dir` (with traversal and overwrite protection).

## Quick Auto-Setup for Coding Agents

Preview changes:

```bash
darkwing-duck mcp-setup --client all --allowed-host example.com
```

Apply configuration files:

```bash
darkwing-duck mcp-setup --client claude,codex,cursor,vscode --allowed-host example.com --apply
```

Supported client identifiers: `opencode`, `antigravity`, `codex`, `claude`, `claude-desktop`, `cursor`, `vscode`, `windsurf`.

## Available MCP Tools (19)

| Category | Tools |
| --- | --- |
| Diagnostics & Policy | `darkwing_doctor`, `policy_evaluate`, `audit_summary` |
| Browser Lifecycle | `browser_launch`, `browser_status`, `browser_close`, `page_new` |
| Navigation & Waits | `page_navigate`, `page_history`, `page_wait` |
| Inspection | `page_state`, `page_accessibility`, `page_screenshot`, `dom_query` |
| DOM & Input | `dom_click`, `dom_fill`, `dom_select`, `input_press`, `input_scroll` |
