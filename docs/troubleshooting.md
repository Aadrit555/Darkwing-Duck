# Troubleshooting

## `BrowserLaunchError`: Chromium executable not found

`find_chromium_executable` searches standard system paths and `DARKWING_CHROMIUM_EXECUTABLE`.

**Fix:**
1. Run `darkwing-duck doctor` to see searched candidates.
2. Install Chrome/Chromium/Edge or set `DARKWING_CHROMIUM_EXECUTABLE=/path/to/chrome`.
3. Alternatively pass `executable_path="..."` to `Browser.launch(...)` or `darkwing-duck mcp --executable-path ...`.

## `PolicyConfigurationError`: Restricted policy profile requires `allowed_hosts`

Under the default `restricted` profile, launching a browser or MCP server without an explicit host allowlist fails closed.

**Fix:**
- In Python: pass `Policy(allowed_hosts=["example.com"])`.
- In MCP CLI: pass `--allowed-host example.com` (or set `DARKWING_ALLOWED_HOSTS=example.com`).

## `PrivateNetworkBlocked` on Local Dev Servers

`restricted` blocks `127.0.0.1`, `localhost`, `::1`, RFC1918 private ranges, and cloud metadata IPs (`169.254.169.254`) by default to prevent SSRF.

**Fix (local testing only):**
- Set `Policy(..., allow_private_networks=True)` and add your local host/port (`127.0.0.1:8000`) to `allowed_hosts`.
- For MCP CLI: pass `--allow-private-network --allowed-host 127.0.0.1:8000`.

## `HostNotAllowed` or Blocked Subresources / Popups

In `restricted` mode, Darkwing-Duck blocks disallowed main-document redirects, child `<iframe>`s, scripts, XHR/WebSockets, and `window.open(...)` popups.

**Fix:** Check `audit_summary` or `darkwing-duck report <audit.jsonl>` to identify the blocked origin and add only trusted domains to `allowed_hosts`.

## `ChallengeEncountered`, `RateLimited`, or `RobotsDenied`

Darkwing-Duck intentionally stops rather than retrying or bypassing protections:
- `RobotsDenied`: The target origin's `robots.txt` disallows that URL path.
- `RateLimited`: Inspect `exc.retry_after` and lower `requests_per_second`.
- `ChallengeEncountered`: A WAF or anti-bot gate returned a challenge (`CF-Mitigated` header or known widget markup). Stop automation or switch to an explicit API/sandbox endpoint.

## `AuditWriteError`: Cannot persist audit log

When `fail_on_audit_error=True` (default in `restricted` and `standard`), failing to write JSONL entries aborts operations fail-closed.

**Fix:** Verify directory permissions via `darkwing-duck doctor --audit-path <path>` (or use `--degraded-audit` in non-critical dev sessions).

## Corporate `HTTP_PROXY` / `HTTPS_PROXY` Interfering with Local CDP

Loopback CDP WebSocket connections (`127.0.0.1`, `localhost`, `::1`) automatically bypass `HTTP_PROXY`/`HTTPS_PROXY` inside Darkwing-Duck (`proxy=None`). For external sites behind an enterprise proxy, see [Network Security & Egress Isolation](network-security.md).

## Collect a Redacted Support Bundle

```bash
darkwing-duck bundle path/to/audit.jsonl -o support-bundle.zip
```

This creates a zip containing redacted diagnostics, audit summary, and scrubbed JSONL events (secrets, tokens, and URL queries stripped).
