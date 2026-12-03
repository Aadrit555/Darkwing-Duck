# Security Policy

## Security Philosophy

Darkwing-Duck is designed around **policy-first, fail-closed browser automation**:

- Deny unapproved hosts, private/loopback/metadata IPs, and non-HTTP(S) schemes by default under `restricted` mode.
- Stop cleanly (`HostNotAllowed`, `RobotsDenied`, `RateLimited`, `ChallengeEncountered`, `ActionNotAllowed`, `ApprovalRequiredError`, `SensitiveDataBlockedError`) rather than bypassing security controls or bot challenges.
- Never silently echo secrets, password values, cookies, URL query tokens, or credentials into outputs or audit logs.
- Treat Chromium CDP `Fetch` interception as an application-layer gate and pair it with `darkwing-duck proxy` (OS/browser proxy egress isolation) for untrusted pages.

## Supported Versions

| Version | Supported |
| --- | --- |
| `1.0.x` | Yes |
| `< 1.0` | No (upgrade to `1.0.0`) |

## Reporting a Vulnerability

Do **not** open a public GitHub issue for security vulnerabilities.

Instead, report security findings privately via GitHub Security Advisories for the repository (or contact the maintainer directly) with:

1. Affected Darkwing-Duck version, Python version, OS, and Chromium version.
2. Minimal reproduction steps or proof-of-concept.
3. Impact assessment (allowlist bypass, SSRF, secret leakage, MCP escalation, path traversal, etc.).

Please allow reasonable time for investigation and coordinated remediation before public disclosure.
