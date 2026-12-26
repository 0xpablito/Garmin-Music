#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"
nohup "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/desktop_app.py" >/dev/null 2>&1 &
