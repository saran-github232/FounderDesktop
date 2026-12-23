"""Application configuration, safe user app data paths, and hard limits."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "FounderDesktop"
KEYRING_SERVICE = "FounderDesktop.Gemini"
KEYRING_ACCOUNT = "gemini_api_key"

# Hard safety limits (prompt rule 21)
MAX_STEPS_PER_RUN = 10
MAX_UNCHANGED_FRAMES = 2
MAX_RUN_SECONDS = 120.0

# Approval binding lifetime in seconds
APPROVAL_TTL_SECONDS = 60.0

# Artifact retention in days (prompt rule 23)
DEFAULT_RETENTION_DAYS = 7

# Text typing bounds (prompt rule 14)
MAX_TYPE_TEXT_LENGTH = 200
MAX_SCROLL_DELTA = 10

# Global keyboard shortcuts
DEFAULT_HOTKEY_LABEL = "Ctrl+Shift+F12"
PANEL_HOTKEY_LABEL = "Ctrl+Tab"
MIC_HOTKEY_LABEL = "Ctrl+Shift"

# Gemini destination disclosure (shown in consent UI)
GEMINI_API_DESTINATION = "Google Gen AI API (generativelanguage.googleapis.com)"


def get_app_data_dir() -> Path:
    """Return the per-user app data directory without exposing usernames in logs."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def get_runs_dir() -> Path:
    """Return directory where sanitized run artifacts are stored."""
    return get_app_data_dir() / "runs"


def ensure_app_data_dir() -> Path:
    """Create app data and runs directories if missing and return runs dir."""
    runs_dir = get_runs_dir()
    runs_dir.mkdir(parents=True, exist_ok=True)
    return runs_dir


def format_safe_storage_label() -> str:
    """Return a username-free display path for UI/reports."""
    if sys.platform == "win32":
        return f"%LOCALAPPDATA%\\{APP_NAME}\\runs"
    if sys.platform == "darwin":
        return f"~/Library/Application Support/{APP_NAME}/runs"
    return f"~/.local/share/{APP_NAME}/runs"
