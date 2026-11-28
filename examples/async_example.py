"""Minimal asynchronous example demonstrating Darkwing-Duck policy enforcement."""

from __future__ import annotations

import asyncio

from darkwing_duck import (
    AccessDenied,
    ChallengeEncountered,
    Policy,
    RateLimited,
    RobotsDenied,
)
from darkwing_duck.async_api import async_playwright


async def main() -> None:
    policy = Policy(
        allowed_hosts=["example.com", "*.example.com"],
        requests_per_second=0.5,
        respect_robots=True,
        audit_path="artifacts/darkwing-duck-async.jsonl",
    )

    async with async_playwright(policy=policy) as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        try:
            await page.goto("https://example.com")
            print(await page.title())
        except RobotsDenied as exc:
            print(f"Navigation disallowed by robots.txt: {exc}")
        except RateLimited as exc:
            print(f"Server rate limited; retry-after={exc.retry_after}")
        except ChallengeEncountered:
            # Human review only; never automate solving challenges.
            await page.pause()
        except AccessDenied as exc:
            print(f"Access denied: {exc}")
        finally:
            print(policy.audit.summary())
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
