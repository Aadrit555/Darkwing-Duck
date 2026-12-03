"""Example: Connect to the Darkwing-Duck stdio MCP server from Python."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any


def _call(proc: subprocess.Popen[bytes], req_id: int, method: str, params: dict[str, Any]) -> Any:
    assert proc.stdin is not None and proc.stdout is not None
    frame = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
    proc.stdin.write(frame.encode("utf-8"))
    proc.stdin.flush()
    line = proc.stdout.readline()
    return json.loads(line.decode("utf-8"))


def main() -> None:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "darkwing_duck",
            "mcp",
            "--profile",
            "restricted",
            "--allowed-host",
            "example.com",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        init = _call(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
        print("MCP server:", init["result"]["serverInfo"])

        dry_run = _call(
            proc,
            2,
            "tools/call",
            {
                "name": "policy_evaluate",
                "arguments": {"action": "navigate", "destination": "https://example.com/docs"},
            },
        )
        print("Dry-run tool output:", dry_run["result"]["content"][0]["text"])
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        proc.wait(timeout=5)


if __name__ == "__main__":
    main()
