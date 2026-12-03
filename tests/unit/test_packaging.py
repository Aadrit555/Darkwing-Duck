"""Packaging verification tests for wheel/sdist build, metadata, and clean imports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_wheel_and_sdist_build_metadata_and_isolated_smoke(tmp_path: Path) -> None:
    outdir = tmp_path / "dist"
    proc = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(outdir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    wheels = list(outdir.glob("*.whl"))
    sdists = list(outdir.glob("*.tar.gz"))
    assert len(wheels) == 1
    assert len(sdists) == 1

    unpack_dir = tmp_path / "unpacked"
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
        assert "darkwing_duck/__init__.py" in names
        assert "darkwing_duck/py.typed" in names
        assert "darkwing_duck/security/network_rules.py" in names
        assert "darkwing_duck/mcp_server.py" in names

        metadata_member = next(n for n in names if n.endswith(".dist-info/METADATA"))
        metadata_text = zf.read(metadata_member).decode("utf-8")
        req_lines = [
            line for line in metadata_text.splitlines() if line.startswith("Requires-Dist:")
        ]
        assert any("websockets" in line for line in req_lines)
        assert any("certifi" in line for line in req_lines)
        assert not any("playwright" in line.lower() for line in req_lines)

        entry_member = next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
        entry_text = zf.read(entry_member).decode("utf-8")
        assert "darkwing-duck = darkwing_duck.cli:main" in entry_text

        zf.extractall(unpack_dir)

    with tarfile.open(sdists[0], "r:gz") as tf:
        sdist_names = tf.getnames()
        assert any(name.endswith("/pyproject.toml") for name in sdist_names)
        assert any(name.endswith("/src/darkwing_duck/cli.py") for name in sdist_names)

    # Smoke test extracted wheel directly without source tree on sys.path
    fake_chrome = tmp_path / "fake-chrome"
    fake_chrome.write_text("bin", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(unpack_dir)

    ver_proc = subprocess.run(
        [sys.executable, "-m", "darkwing_duck", "--version"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ver_proc.returncode == 0, ver_proc.stderr
    assert "darkwing-duck" in ver_proc.stdout

    check_code = (
        "import pathlib, darkwing_duck; "
        f"p = pathlib.Path(darkwing_duck.__file__).resolve(); "
        f"u = pathlib.Path(r'{unpack_dir}').resolve(); "
        "assert p.is_relative_to(u), f'{p} not in {u}'; "
        "from darkwing_duck.cli import main; "
        f"raise SystemExit(main(['doctor', '--executable-path', r'{fake_chrome}']))"
    )
    doc_proc = subprocess.run(
        [sys.executable, "-c", check_code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert doc_proc.returncode == 0, doc_proc.stderr
    doc_payload = json.loads(doc_proc.stdout)
    assert doc_payload["chromium_executable"] == str(fake_chrome)
