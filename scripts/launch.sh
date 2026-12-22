#!/usr/bin/env zsh
# Repeatable macOS launcher (UNTESTED on Windows host)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ ! -x "$ROOT_DIR/.venv/bin/python" ]]; then
  echo "Virtual environment not found. Run ./scripts/setup.sh first." >&2
  exit 1
fi
exec "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/run.py" "$@"
