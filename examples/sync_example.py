"""Minimal synchronous example using Darkwing-Duck's native CDP Browser API."""

from __future__ import annotations

from darkwing_duck import (
    AccessDenied,
    Browser,
    ChallengeEncountered,
    HostNotAllowed,
    Policy,
    RateLimited,
    RobotsDenied,
)


def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com", "*.example.com"],
        requests_per_second=0.5,
        respect_robots=True,
        audit_path="artifacts/darkwing-duck-sync.jsonl",
    )

    with Browser.launch(policy=policy, headless=False, slow_mo_ms=100) as browser:
        page = browser.new_page()
        try:
            page.goto("https://example.com")
            print(page.title())
            page.locator("a").first.click()
        except HostNotAllowed as exc:
            print(f"Navigation blocked by allowlist: {exc}")
        except RobotsDenied as exc:
            print(f"Navigation disallowed by robots.txt: {exc}")
        except RateLimited as exc:
            print(f"Server asked us to slow down; retry-after={exc.retry_after}")
        except ChallengeEncountered as exc:
            print(f"Challenge encountered ({exc.marker or 'header'}). Stopping automation.")
        except AccessDenied as exc:
            print(f"Access denied: {exc}")
        finally:
            print(policy.audit.summary())


if __name__ == "__main__":
    main()
