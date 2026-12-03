# Policy Engine & Dry-Run

Darkwing-Duck uses a central `Policy` engine shared across Python API calls, CDP `Fetch` interception, DOM interactions, and MCP tools.

## Policy Profiles

| Profile | Allowlist Required? | Private/Loopback IPs | Subresource Gate | Audit Failure Mode |
| --- | --- | --- | --- | --- |
| `restricted` (default) | Yes (non-empty `allowed_hosts`) | Blocked unless `allow_private_networks=True` | Enforced (`*`) | Fail closed (`AuditWriteError`) |
| `standard` | Optional (`None` = unrestricted hosts) | Blocked unless `allow_private_networks=True` | Enforced when allowlist set | Fail closed (`AuditWriteError`) |
| `development` | Optional (emits startup warning) | Allowed by default | Off unless enabled | Best-effort |

## Action Permission Matrix

| Action Category | `restricted` | `standard` | `development` |
| --- | --- | --- | --- |
| `observe` | `allow` | `allow` | `allow` |
| `inspect` | `allow` | `allow` | `allow` |
| `navigate` | `allow` | `allow` | `allow` |
| `interact` | `allow` | `allow` | `allow` |
| `fill_ordinary` | `deny` | `allow` | `allow` |
| `fill_sensitive` | `deny` | `deny` | `allow` |
| `submit_consequential` | `approval_required` | `approval_required` | `allow` |
| `file_access` | `deny` | `deny` | `allow` |
| `browser_admin` | `deny` | `allow` | `allow` |

## Sensitive Data Controls

Inputs detected by `is_sensitive_field` (`type="password"`, password/OTP/token/secret names, autocomplete attributes, or custom `sensitive_selectors`) promote fills to `fill_sensitive`, register typed secrets with `Redactor`, block ordinary `input_value()` readbacks (`SensitiveDataBlockedError`), and mask values in accessibility snapshots and screenshots.

## Approval Callbacks

Operations mapped to `approval_required` invoke `Policy.approval_handler(ApprovalRequest(...))`. Without a handler, `ApprovalRequiredError` is raised; returning `False` raises `ApprovalRequiredError` (`APPROVAL_DENIED`).

## Dry-Run Evaluation (`policy.evaluate`)

Evaluate any action before execution without opening pages, mutating state, or emitting audit events:

```python
decision = browser.policy.evaluate("navigate", "https://example.com/private")
print(decision.verdict)               # "allowed" | "denied" | "approval_required"
print(decision.reason_codes)          # ("HOST_NOT_ALLOWED",), ("PRIVATE_NETWORK_BLOCKED",), ...
print(decision.evaluated_destination) # sanitized scheme://host[:port]
```

Live execution (`before_navigation`, `enforce_action`) invokes the same underlying helpers (`_resolve_effective_action`, `_evaluate_destination`, `evaluate_action_permission`).
