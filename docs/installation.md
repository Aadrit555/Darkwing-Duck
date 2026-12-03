# Installation

## Requirements

- **Python:** 3.10 or newer (`3.10`, `3.11`, `3.12`, `3.13`)
- **Runtime dependencies:** `websockets>=13,<18` and `certifi>=2024.0` (no Playwright required)
- **Browser:** Local Google Chrome, Chromium, or Microsoft Edge

## Install Package

### From PyPI / wheel

```bash
pip install darkwing-duck
```

### From Source (Development)

```bash
git clone https://github.com/Aadrit555/Darkwing-Duck.git
cd Darkwing-Duck

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
```

## Verify Setup

Run the built-in diagnostic check:

```bash
darkwing-duck doctor
```

If Chrome/Chromium is installed in a non-standard location, pass or set the executable path:

```bash
# Env var:
export DARKWING_CHROMIUM_EXECUTABLE="/path/to/chrome"
# Or explicit check:
darkwing-duck doctor --executable-path "/path/to/chrome"
```

## Optional: Policy & Audit Readiness Check

```bash
darkwing-duck doctor \
  --profile restricted \
  --allowed-host example.com \
  --audit-path ./logs/darkwing.jsonl
```
