# Setup Report (Sanitized)

- **Host OS**: Microsoft Windows 11 Pro (`10.0.26300`, Build `26300`, `26H2`)
- **Architecture**: `X64` (`AMD64`, 64-bit)
- **Shell**: Windows PowerShell `5.1.26100.10248`
- **Desktop Session**: Interactive local console desktop confirmed (no WSL, container, or SSH)
- **Workspace**: `c:\AndroidPro\FounderDesktop` (writable, ~52.68 GB free on `C:`)
- **Installed Runtime**: Python `3.12.10` (64-bit, per-user via `winget` `Python.Python.3.12`, hash verified; official source `python.org`)
- **Pre-existing Runtime**: Python `3.14.7` left untouched
- **Virtual Environment**: `.venv` (isolated Python `3.12.10`)
- **Direct Packages**: `PySide6`, `google-genai`, `pydantic`, `Pillow`, `keyring`, `pywin32`, `pytest` (+ `pyinstaller` for optional Windows packaging)
- **Lockfile**: `requirements-windows-x64.lock`
- **Exclusive AI Provider**: Google Gemini via `google-genai` (no automatic provider switching)
- **macOS Status**: Adapter and zsh launchers included, **untested until run on native macOS**

No usernames, secrets, API keys, or raw environment dumps are included in this report.
