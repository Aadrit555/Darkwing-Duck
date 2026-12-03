"""Example: Policy dry-run evaluation, ordinary fill, allowlist denial, and audit review."""

from __future__ import annotations

from darkwing_duck import Browser, HostNotAllowed, Policy


def main() -> None:
    policy = Policy(
        profile="restricted",
        allowed_hosts=["example.com"],
        requests_per_second=1.0,
        respect_robots=True,
        action_permissions={"fill_ordinary": "allow"},
    )

    with Browser.launch(policy=policy, headless=True) as browser:
        # 1. Dry-run decisions without touching network or browser state
        ok = browser.policy.evaluate("navigate", "https://example.com/")
        blocked = browser.policy.evaluate("navigate", "https://unauthorized.example/")
        print("Dry-run allowed:", ok.verdict, ok.reason_codes)
        print("Dry-run blocked:", blocked.verdict, blocked.reason_codes)

        # 2. Navigate allowed origin
        page = browser.new_page()
        page.goto("https://example.com/")
        print("Page title:", page.title())

        # 3. Attempt blocked navigation -> fails pre-request
        try:
            page.goto("https://unauthorized.example/")
        except HostNotAllowed as exc:
            print("Stopped safely:", exc.error_code, exc)

        # 4. Inspect schema v1.0 audit summary & events
        print("Audit summary:", policy.audit.summary())
        print("Recorded events:", len(policy.audit.events()))


if __name__ == "__main__":
    main()
