#!/usr/bin/env zsh
# Repeatable macOS setup script (UNTESTED on Windows host — verify on native macOS)
set -euo pipefail

if command -v brew >/dev/null 2>&1; then
  if ! brew list python@3.12 >/dev/null 2>&1; then
    echo "Installing python@3.12 via Homebrew (requires your approval)..."
    brew install python@3.12
  fi
  PY_PREFIX="$(brew --prefix python@3.12)"
  PY_BIN="$PY_PREFIX/bin/python3.12"
elif command -v python3.12 >/dev/null 2>&1; then
  PY_BIN="$(command -v python3.12)"
else
  echo "Python 3.12 not found. Install via Homebrew or python.org official installer."
  exit 1
fi

"$PY_BIN" --version
if [[ ! -x ".venv/bin/python" ]]; then
  "$PY_BIN" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
.venv/bin/python -c "import PySide6, google.genai, pydantic, PIL, keyring, Quartz, AppKit, pytest; print('Imports OK')"
echo "Setup complete. Launch with: ./scripts/launch.sh"
