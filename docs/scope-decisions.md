# Darkwing-Duck v1.0 Scope Decisions

All 9 open architecture and security decisions from Section 20 of the Final Product Scope are locked here before Milestone 1 implementation.

1. **Supported Python & Chromium versions:** Python `3.10`, `3.11`, `3.12`, and `3.13` with local stable Google Chrome, Chromium, or Microsoft Edge (`--headless=new` / headed CDP).
2. **External egress isolation:** Production `restricted` deployments requiring an OS/network guarantee combine Darkwing-Duck's CDP policy layer with an external allowlisting proxy (`darkwing-duck proxy` or container firewall/namespace). Darkwing-Duck never claims CDP Fetch interception alone equals OS network isolation.
3. **Request channel enforcement vs. delegation:**
   - **Enforced in-process via CDP `Fetch.enable(urlPattern="*")`:** `Document`, `Stylesheet`, `Script`, `Image`, `Font`, `Media`, `XHR`, `Fetch`, `Ping`, `EventSource`, `WebSocket` initial handshakes, iframes, and HTTP redirects at every hop.
   - **Enforced at target lifecycle:** Popup tabs / `window.open` targets attached by `TargetManager` / `AsyncBrowserContext`.
   - **Delegated / restricted:** Service-worker background fetches outside page CDP sessions, post-handshake WebSocket frames, and arbitrary OS UDP/DNS sockets require external egress isolation (`darkwing-duck proxy` / container firewall); unapproved schemes (`file:`, `javascript:`, `data:` except `about:blank` initial tab) are denied by default in `restricted` mode.
4. **Wildcard, IP literal, IDN, DNS, and redirect semantics:**
   - Hostnames normalize via lowercase IDNA (`idna` codec) with trailing dots stripped and brackets stripped on IPv6 literals.
   - Exact patterns (`example.com`) match only that host (plus explicit optional `:port` rules when specified).
   - Wildcard patterns (`*.example.com`) match `*.example.com` subdomains; reject ambiguous suffix matches such as `example.com.evil.test`.
   - IP literals and DNS-resolved addresses in loopback (`127.0.0.0/8`, `::1`), RFC1918/ULA private (`10/8`, `172.16/12`, `192.168/16`, `fc00::/7`), link-local / cloud metadata (`169.254.0.0/16`, `fe80::/10`), multicast, and unspecified ranges are **denied by default in `restricted` mode** unless `allow_private_networks=True` is explicitly set.
   - Every HTTP redirect hop is re-evaluated through the same rule set.
5. **Consequential actions & approval in `restricted` mode:** `submit_consequential`, `fill_sensitive`, `file_access`, and `browser_admin` deny by default unless explicitly permitted or authorized by a trusted server-side `approval_handler` callback/token (never inferred from model prose).
6. **Public audit schema:** JSON Lines with `"schema_version": "1.0"`, correlation fields (`run_id`, `session_id`, `target_id`), `source`, `tool`, `action`, sanitized `origin`, `policy_verdict`, `reason_codes`, `status`, `duration_ms`, `error_code`, and `redacted`. Mandatory audit writes in `restricted` mode fail closed with `AuditWriteError` unless `audit_degraded_mode=True` is configured.
7. **Screenshots:** Support bounded PNG/JPEG byte returns + MCP `image` content blocks, and optional disk save strictly inside an operator-configured `screenshot_dir` (rejecting path traversal); screenshots are documented as potentially capturing on-screen PII/tokens.
8. **Sync / Async API surface:** Preserve all existing symbols in `darkwing_duck` (`Browser` / `AsyncBrowser`, etc.) and maintain 1:1 parity for `policy.evaluate`, `accessibility_snapshot`, `get_by_role`, `get_by_label`, `get_by_text`, `screenshot`, `wait_for_url`, `wait_for_response`, and non-echoing `fill`.
9. **Support matrix & release commitments:** CI validates Ubuntu, Windows, and macOS on Python `3.10`–`3.13` (lint, strict `mypy`, unit, security, Chromium e2e where Chrome/Chromium is available, and wheel install smoke checks).
