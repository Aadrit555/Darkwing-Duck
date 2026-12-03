# Configuration Reference

## `LaunchConfig`

Passed via `Browser.launch(..., config=LaunchConfig(...))` or `AsyncBrowser.connect(..., config=...)`:

| Field | Default | Purpose |
| --- | --- | --- |
| `headless` | `True` | Launch Chromium headless (`--headless=new`) |
| `executable_path` | `None` | Explicit browser binary path |
| `user_data_dir` | `None` | Persistent profile directory (`None` uses auto-cleaned temp dir) |
| `args` | `()` | Extra Chrome flags (forbids `--disable-web-security`, non-loopback `--remote-debugging-address`, manual `--remote-debugging-port`) |
| `slow_mo_ms` | `0.0` | Delay before actions in milliseconds |
| `startup_timeout_seconds` | `15.0` | Startup discovery wait |
| `command_timeout_seconds` | `30.0` | Default CDP RPC timeout |
| `navigation_timeout_seconds` | `30.0` | Default navigation & wait timeout |
| `viewport_width` / `viewport_height` | `1280` / `720` | Initial tab dimensions |
| `max_contexts` / `max_pages` | `16` / `32` | Context and open tab bounds (`ResourceLimitError`) |
| `max_pending_commands` | `256` | Max concurrent unacknowledged CDP RPC commands |
| `max_event_listeners` | `256` | Max listeners/waiters per `EventDispatcher` |
| `max_output_chars` | `16000` | Default bounded text/snapshot inspection size |
| `max_screenshot_bytes` | `5242880` | Max decoded screenshot size (`5 MiB`) |
| `screenshot_dir` | `None` | Root directory confining disk screenshot writes |

## CLI Subcommands

### `darkwing-duck doctor`

Inspects Python, `websockets`, `certifi` CA bundle, Chromium discovery, policy readiness, audit writability, existing MCP configs, and optional `--cdp-url`:

```bash
darkwing-duck doctor --profile restricted --allowed-host example.com --audit-path logs/audit.jsonl
```

### `darkwing-duck mcp`

```bash
darkwing-duck mcp \
  --profile restricted \
  --allowed-host example.com \
  --audit-path logs/mcp.jsonl \
  --screenshot-dir ./shots \
  --allow-fill \
  --rps 1.0
```

Environment variables supported by `darkwing-duck mcp`:
- `DARKWING_ALLOWED_HOSTS` (comma-separated hosts)
- `DARKWING_AUDIT_PATH`
- `DARKWING_POLICY_PROFILE` (`restricted`, `standard`, `development`)
- `DARKWING_CHROMIUM_EXECUTABLE`

### `darkwing-duck proxy`

Runs the local allowlisting HTTP/CONNECT egress proxy:

```bash
darkwing-duck proxy --allowed-host example.com --port 8899 --audit-path logs/proxy.jsonl
```

### `darkwing-duck report` & `darkwing-duck bundle`

```bash
darkwing-duck report logs/audit.jsonl
darkwing-duck bundle logs/audit.jsonl -o support-bundle.zip
```
