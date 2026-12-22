"""Platform adapter factory."""

from __future__ import annotations

import sys

from app.adapters.base import DesktopAdapter


def create_platform_adapter(exclude_handles: set[int] | None = None) -> DesktopAdapter:
    excluded = exclude_handles if exclude_handles is not None else set()
    if sys.platform == "win32":
        from app.adapters.windows import WindowsDesktopAdapter

        return WindowsDesktopAdapter(exclude_handles=excluded)
    if sys.platform == "darwin":
        from app.adapters.macos import MacOSDesktopAdapter

        return MacOSDesktopAdapter(exclude_handles=excluded)
    raise NotImplementedError(f"Unsupported desktop platform: {sys.platform}")
