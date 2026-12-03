# Changelog

All notable changes to Darkwing-Duck are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-03

### Added
- **Policy profiles & dry-run engine:** Added `PolicyProfile` (`restricted`, `standard`, `development`), 9 explicit `ActionCategory` controls, `ApprovalRequest` / `ApprovalHandler`, and side-effect-free `policy.evaluate()` / `browser.policy.evaluate()` with matching live-execution parity.
- **Hardened network & egress security:** Added pure IDNA & port-aware `HostRule` wildcards, IP literal & obfuscated IPv4/IPv6 SSRF/cloud-metadata checks, pre-request DNS resolution validation (`check_dns`), subresource/redirect/WebSocket interception in `NetworkMonitor`, `Target.setAutoAttach` + browser-level `Fetch.enable` zero-race popup/iframe blocking, and local `EgressAllowlistProxy` (`darkwing-duck proxy`).
- **Sensitive data protection & audit schema v1.0:** Added `is_sensitive_field`, `Redactor`, `bound_text`, sensitive `input_value()` guards (`SensitiveDataBlockedError`), fail-closed POSIX `0o600` JSONL audit logging with `run_id`/`session_id`/`target_id`/`source`/`tool`/`action`/`reason_codes`/`duration_ms`/`error_code`/`redacted`.
- **Agent capabilities & waits:** Added `wait_for_url`, correlated `wait_for_response`, bounded/redacted CDP `accessibility_snapshot`, semantic locators (`get_by_role`, `get_by_label`, `get_by_text`) with strict ambiguity checks, and bounded viewport/full-page `screenshot()` with directory confinement.
- **MCP server security & tooling:** Hardened `darkwing-duck mcp` to default to `restricted` profile without privilege escalation, added non-echoing `dom_fill`, consequential `dom_click` approval gating, and added `policy_evaluate`, `page_accessibility`, `page_screenshot` (MCP `image` + metadata), and `page_wait`.
- **Diagnostics, packaging & CI:** Extended `darkwing-duck doctor`, added redacted `darkwing-duck bundle`, cross-platform CI matrix (`.github/workflows/ci.yml`), wheel/sdist build smoke tests, governance files, and complete reference docs & examples.

### Changed
- Bumped package version to `1.0.0` (`Development Status :: 5 - Production/Stable`).
- Loopback CDP WebSockets and local `robots.txt` fetches bypass outbound `HTTP_PROXY` automatically.

## [0.1.0] - Initial Native CDP Foundation
- Native Chromium launcher, CDP WebSocket multiplexer, `Browser`/`AsyncBrowser`, DOM/input layers, response verdict classification, initial `Policy`, `AuditLog`, and stdio MCP server.
