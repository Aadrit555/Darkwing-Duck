# Audit & Logging

Darkwing-Duck records structured security and automation telemetry using schema version **`"1.0"`** in memory (bounded ring buffer) and optional JSON Lines (`.jsonl`) files.

## Event Schema (`"1.0"`)

Each event dictionary includes:

| Field | Description |
| --- | --- |
| `schema_version` | `"1.0"` |
| `timestamp` | UTC ISO-8601 timestamp (`+00:00`) |
| `run_id` | Run correlation identifier (`run_...`) |
| `session_id` / `target_id` | CDP session and target identifiers where present |
| `source` | `"python"`, `"mcp"`, or `"browser"` |
| `tool` | MCP tool name or operation label |
| `action` | Normalized `ActionCategory` |
| `event` | Event kind (`navigation_allowed`, `mcp_tool_call`, `host_not_allowed`, etc.) |
| `origin` | Sanitized `scheme://host[:port]` (never paths, queries, fragments, or credentials) |
| `verdict` / `outcome` | Policy verdict and outcome (`allowed`, `denied`, `success`, `failed`, `observed`) |
| `reason_codes` / `error_code` | Stable machine-readable codes |
| `duration_ms` | Execution latency when measured |
| `redacted` | Boolean indicating whether `Redactor` masked sensitive content |

## Sensitive Data & Secret Handling

- `AuditLog` uses `Redactor` to scrub registered secrets, `Bearer` tokens, JWTs, URL query strings (`?token=...`), and sensitive keys (`password`, `token`, `cookie`, `authorization`, `api_key`, etc.) before storing or writing events.
- `dom_fill` never records filled plaintext values.

## File Permissions & Failure Semantics

- When creating `.jsonl` audit files on POSIX systems, `AuditLog` restricts permissions to owner-only (`0o600`).
- Under `restricted` and `standard` profiles, `fail_on_write_error=True` raises `AuditWriteError` fail-closed if audit persistence fails.

## Querying, Exporting, & Bundling

- Python: `policy.audit.events(event_type=..., outcome=..., limit=...)` and `policy.audit.export_jsonl(dest)`
- CLI report: `darkwing-duck report logs/audit.jsonl`
- Redacted diagnostic bundle: `darkwing-duck bundle logs/audit.jsonl -o diag.zip`
