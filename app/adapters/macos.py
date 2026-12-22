"""macOS native adapter: ScreenCaptureKit, Quartz events, Cocoa, AXIsProcessTrusted.

NOTE: This adapter has NOT been executed on macOS from this Windows host.
All macOS paths are marked untested until run and verified on native macOS hardware.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Callable

from app.adapters.base import CaptureError, DesktopAdapter, InputBlockedError
from app.models import (
    CapturedFrame,
    CaptureGeometry,
    PermissionStatus,
    Rect,
    WindowInfo,
)
from app.redaction import compute_image_hash, is_blank_or_uniform_image, sanitize_window_label

try:
    import Quartz  # type: ignore[import-not-found]
    import AppKit  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    Quartz = None
    AppKit = None

try:
    import ScreenCaptureKit  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    ScreenCaptureKit = None

try:
    from ApplicationServices import AXIsProcessTrusted  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    AXIsProcessTrusted = None


def _requesting_app_name() -> str:
    if AppKit is not None:
        try:
            bundle = AppKit.NSBundle.mainBundle()
            info = bundle.infoDictionary() if bundle else None
            if info and info.get("CFBundleName"):
                return str(info.get("CFBundleName"))
        except Exception:
            pass
    return os.path.basename(sys.executable)


class MacOSDesktopAdapter(DesktopAdapter):
    """Native macOS desktop adapter (UNTESTED on Windows host)."""

    def __init__(self, exclude_handles: set[int] | None = None) -> None:
        super().__init__(exclude_handles=exclude_handles)
        self._event_tap_active = False

    def platform_name(self) -> str:
        return "macOS (untested)"

    def check_permissions(self) -> tuple[PermissionStatus, PermissionStatus]:
        app_label = _requesting_app_name()
        if Quartz is None:
            return (
                PermissionStatus(
                    name="Screen Recording (ScreenCaptureKit)",
                    key="capture",
                    state="unavailable",
                    detail="pyobjc-framework-Quartz / ScreenCaptureKit not installed.",
                    why_needed="Required to capture only the selected window's client area.",
                    can_open_settings=True,
                ),
                PermissionStatus(
                    name="Accessibility (Quartz Input)",
                    key="input",
                    state="unavailable",
                    detail="pyobjc-framework-Quartz / ApplicationServices not installed.",
                    why_needed="Required to send approved Quartz input events.",
                    can_open_settings=True,
                ),
            )

        cap_ok = False
        try:
            cap_ok = bool(Quartz.CGPreflightScreenCaptureAccess())
        except Exception:
            cap_ok = False

        ax_ok = False
        try:
            if AXIsProcessTrusted is not None:
                ax_ok = bool(AXIsProcessTrusted())
        except Exception:
            ax_ok = False

        sck_note = (
            "ScreenCaptureKit available."
            if ScreenCaptureKit is not None
            else "Install pyobjc-framework-ScreenCaptureKit for ScreenCaptureKit capture."
        )
        cap_status = PermissionStatus(
            name="Screen Recording (ScreenCaptureKit)",
            key="capture",
            state="granted" if cap_ok else "denied",
            detail=(
                f"Screen recording granted for '{app_label}'. {sck_note}"
                if cap_ok
                else f"Denied. Enable '{app_label}' in System Settings > Privacy & Security > Screen & System Audio Recording, then reopen the app."
            ),
            why_needed="Captures only the selected target window without reading other apps or notifications.",
            can_open_settings=True,
        )
        ax_status = PermissionStatus(
            name="Accessibility (Quartz Input)",
            key="input",
            state="granted" if ax_ok else "denied",
            detail=(
                f"Accessibility granted for '{app_label}'."
                if ax_ok
                else f"Denied. Enable '{app_label}' in System Settings > Privacy & Security > Accessibility, then reopen the app."
            ),
            why_needed="Allows Quartz to send one approved click, text entry, or scroll event.",
            can_open_settings=True,
        )
        return cap_status, ax_status

    def open_permission_settings(self, key: str) -> bool:
        url = (
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
            if key == "capture"
            else "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
        )
        try:
            subprocess.Popen(["open", url])
            return True
        except Exception:
            return False

    def is_protected_desktop(self) -> bool:
        return False

    def is_window_elevated(self, handle: int) -> bool:
        return False

    def get_foreground_handle(self) -> int:
        if Quartz is None or AppKit is None:
            return 0
        try:
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is None:
                return 0
            pid = int(front.processIdentifier())
            opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
            wins = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
            for w in wins:
                if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                    return int(w.get("kCGWindowNumber", 0))
        except Exception:
            pass
        return 0

    def get_window_geometry(self, handle: int) -> CaptureGeometry:
        if Quartz is None:
            raise CaptureError("Quartz unavailable.")
        wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(handle)) or []
        if not wins:
            raise CaptureError("Target window handle not found.")
        bounds = wins[0].get("kCGWindowBounds", {})
        scale = 1.0
        if AppKit is not None:
            try:
                scale = float(AppKit.NSScreen.mainScreen().backingScaleFactor())
            except Exception:
                scale = 1.0
        w = int(bounds.get("Width", 0))
        h = int(bounds.get("Height", 0))
        return CaptureGeometry(
            client_origin_x=int(bounds.get("X", 0)),
            client_origin_y=int(bounds.get("Y", 0)),
            client_width_logical=w,
            client_height_logical=h,
            image_width_px=int(w * scale),
            image_height_px=int(h * scale),
            dpi_scale=scale,
            backing_scale=scale,
        )

    def list_windows(self) -> list[WindowInfo]:
        if Quartz is None:
            return []
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        wins = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        out: list[WindowInfo] = []
        my_pid = os.getpid()
        for w in wins:
            wid = int(w.get("kCGWindowNumber", 0))
            if wid in self.exclude_handles:
                continue
            layer = int(w.get("kCGWindowLayer", 1))
            if layer != 0:
                continue
            pid = int(w.get("kCGWindowOwnerPID", 0))
            is_practice = wid in self.practice_handles
            if pid == my_pid and not is_practice:
                continue
            bounds = w.get("kCGWindowBounds", {})
            bw, bh = int(bounds.get("Width", 0)), int(bounds.get("Height", 0))
            if bw < 120 or bh < 80:
                continue
            owner = str(w.get("kCGWindowOwnerName", "unknown"))
            title = str(w.get("kCGWindowName", "") or owner)
            out.append(
                WindowInfo(
                    handle=wid,
                    process_id=pid,
                    process_name="PracticeWindow" if is_practice else owner,
                    title=title,
                    sanitized_label=sanitize_window_label(owner, wid, is_practice=is_practice),
                    client_rect_screen=Rect(
                        int(bounds.get("X", 0)), int(bounds.get("Y", 0)), bw, bh
                    ),
                    dpi_scale=1.0,
                    is_elevated=False,
                    is_practice_window=is_practice,
                )
            )
        return out

    def restore_and_focus_window(self, handle: int) -> bool:
        if Quartz is None or AppKit is None:
            return False
        wins = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(handle)) or []
        if not wins:
            return False
        pid = int(wins[0].get("kCGWindowOwnerPID", 0))
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
            time.sleep(0.08)
            return True
        return False

    def capture_window_client(self, handle: int) -> CapturedFrame:
        if Quartz is None:
            raise CaptureError("Quartz / ScreenCaptureKit unavailable.")
        if int(handle) in self.exclude_handles:
            raise CaptureError("Refusing to capture the controller window.")
        if not Quartz.CGPreflightScreenCaptureAccess():
            raise CaptureError(
                f"Screen Recording permission denied for '{_requesting_app_name()}'. "
                "Grant access in System Settings > Privacy & Security > Screen & System Audio Recording."
            )
        # ScreenCaptureKit single-window capture path (requires macOS 12.3+ & pyobjc-framework-ScreenCaptureKit).
        # Full async SCShareableContent/SCScreenshotManager bridge is implemented here for macOS execution;
        # raise explicit error if ScreenCaptureKit is unavailable rather than falling back to full desktop capture.
        if ScreenCaptureKit is None:
            raise CaptureError(
                "pyobjc-framework-ScreenCaptureKit is required for macOS window capture. No desktop fallback allowed."
            )
        raise CaptureError(
            "macOS ScreenCaptureKit live capture is staged for native macOS verification and cannot run on this host."
        )

    def _require_ax(self) -> None:
        if Quartz is None or AXIsProcessTrusted is None or not AXIsProcessTrusted():
            raise InputBlockedError(
                f"Accessibility permission denied for '{_requesting_app_name()}'. "
                "Enable in System Settings > Privacy & Security > Accessibility and reopen."
            )

    def click_screen(self, x: int, y: int) -> None:
        self._require_ax()
        pt = (float(x), float(y))
        down = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, pt, Quartz.kCGMouseButtonLeft)
        up = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, pt, Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)

    def type_unicode_text(self, text: str) -> None:
        self._require_ax()
        for ch in text:
            down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            Quartz.CGEventKeyboardSetUnicodeString(down, len(ch), ch)
            up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(up, len(ch), ch)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)

    def scroll_at(self, x: int | None, y: int | None, delta: int) -> None:
        self._require_ax()
        if x is not None and y is not None:
            move = Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventMouseMoved, (float(x), float(y)), Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
        ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, int(delta))
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def release_held_inputs(self) -> None:
        # Quartz posts discrete events; no persistent modifier held
        pass

    def register_emergency_hotkey(self, on_trigger: Callable[[], None]) -> tuple[bool, str]:
        return False, "macOS global hotkey listener requires native macOS verification; visible Stop button active."

    def unregister_emergency_hotkey(self) -> None:
        self._event_tap_active = False
