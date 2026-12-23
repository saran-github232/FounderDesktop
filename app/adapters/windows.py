"""Windows native adapter: PrintWindow client-only capture, SendInput, DPI/elevation/UAC checks.

Runs strictly at normal user privileges. Never requests elevation and never falls back to raw desktop BitBlt.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import threading
import time
from typing import Callable

from PIL import Image

from app.adapters.base import CaptureError, DesktopAdapter, InputBlockedError
from app.config import DEFAULT_HOTKEY_LABEL
from app.models import (
    CapturedFrame,
    CaptureGeometry,
    PermissionStatus,
    Rect,
    WindowInfo,
)
from app.redaction import (
    compute_image_hash,
    is_blank_or_uniform_image,
    sanitize_window_label,
)

try:
    import win32api
    import win32con
    import win32gui
    import win32process
    import win32ui
except Exception:  # pragma: no cover
    win32api = None  # type: ignore[assignment]
    win32con = None  # type: ignore[assignment]
    win32gui = None  # type: ignore[assignment]
    win32process = None  # type: ignore[assignment]
    win32ui = None  # type: ignore[assignment]

# Windows API constants
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
WHEEL_DELTA = 120

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_F12 = 0x7B
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_TAB = 0x09
MOD_ALT = 0x0001

_SAFE_VK_MAP = {
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "backspace": 0x08,
    "space": 0x20,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
}

_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wt.DWORD)]


def _enable_per_monitor_dpi_awareness() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _get_process_image_name(pid: int) -> str:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return "unknown"
    try:
        buf_len = wt.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return "unknown"
    finally:
        kernel32.CloseHandle(handle)


# Background OS overlay/shell hosts excluded from ordinary target picker
_IGNORED_PROCESS_NAMES = frozenset({
    "nvidia overlay.exe",
    "nvidia share.exe",
    "textinputhost.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "lockapp.exe",
    "systemsettingsbroker.exe",
})

# Supported ordinary browsers (explicit user permission required before controlling)
BROWSER_PROCESS_NAMES = frozenset({
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "firefox.exe",
    "opera.exe",
})


def detect_installed_browsers() -> list[tuple[str, str]]:
    """Return list of (display_name, executable_path) for installed desktop browsers."""
    import shutil

    specs = [
        ("Google Chrome", [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"], "chrome"),
        ("Microsoft Edge", [r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"], "msedge"),
        ("Brave", [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"], "brave"),
        ("Firefox", [r"C:\Program Files\Mozilla Firefox\firefox.exe"], "firefox"),
    ]
    found: list[tuple[str, str]] = []
    for name, paths, cmd in specs:
        exe = next((p for p in paths if os.path.exists(p)), None) or shutil.which(cmd)
        if exe:
            found.append((name, exe))
    return found


def open_url_in_browser(url: str, preferred_exe: str | None = None) -> bool:
    """Open a validated http/https URL in the user's approved browser (no shell=True)."""
    import subprocess
    import webbrowser
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise InputBlockedError("Only validated http/https URLs may be opened.")
    if preferred_exe and os.path.exists(preferred_exe):
        subprocess.Popen([preferred_exe, url], close_fds=True)
        return True
    return bool(webbrowser.open(url, new=2))


class WindowsDesktopAdapter(DesktopAdapter):
    """Native Windows desktop adapter operating at normal user privileges."""

    def __init__(self, exclude_handles: set[int] | None = None) -> None:
        super().__init__(exclude_handles=exclude_handles)
        _enable_per_monitor_dpi_awareness()
        self._hotkey_thread: threading.Thread | None = None
        self._hotkey_thread_id: int | None = None
        self._hotkey_registered = False
        self._hotkey_error = ""
        self._hotkey_id = 0xFD01
        self._activate_hotkey_id = 0xFD02
        self._activate_label = ""

    def platform_name(self) -> str:
        return "Windows"

    def check_permissions(self) -> tuple[PermissionStatus, PermissionStatus]:
        protected = self.is_protected_desktop()
        if win32gui is None:
            cap = PermissionStatus(
                name="Window Capture (PrintWindow)",
                key="capture",
                state="unavailable",
                detail="pywin32 is not installed.",
                why_needed="Required to capture only the selected window's client area.",
            )
            inp = PermissionStatus(
                name="Input Control (SendInput)",
                key="input",
                state="unavailable",
                detail="pywin32 is not installed.",
                why_needed="Required to send approved clicks, text, and scrolls at normal user privilege.",
            )
            return cap, inp

        if protected:
            cap = PermissionStatus(
                name="Window Capture (PrintWindow)",
                key="capture",
                state="denied",
                detail="Protected desktop (UAC/Lock screen) detected. Stopped for safety.",
                why_needed="Required to capture only the selected window's client area.",
                can_open_settings=True,
            )
            inp = PermissionStatus(
                name="Input Control (SendInput)",
                key="input",
                state="denied",
                detail="Input is blocked on protected/UAC desktops.",
                why_needed="Required to dispatch approved actions at normal user privilege.",
                can_open_settings=True,
            )
            return cap, inp

        cap = PermissionStatus(
            name="Window Capture (PrintWindow)",
            key="capture",
            state="granted",
            detail="Windows client-only PrintWindow API ready (ordinary non-elevated windows only).",
            why_needed="Captures only the selected window's client area, excluding the controller and notifications.",
            can_open_settings=True,
        )
        inp = PermissionStatus(
            name="Input Control (SendInput)",
            key="input",
            state="granted",
            detail="Windows SendInput available at normal user privilege (elevated/UAC targets are blocked).",
            why_needed="Sends one explicitly approved click, text entry, or scroll event.",
            can_open_settings=True,
        )
        return cap, inp

    def open_permission_settings(self, key: str) -> bool:
        try:
            if key == "capture":
                os.startfile("ms-settings:privacy")  # type: ignore[attr-defined]
                return True
            if key == "input":
                os.startfile("ms-settings:easeofaccess-keyboard")  # type: ignore[attr-defined]
                return True
            os.startfile("ms-settings:")  # type: ignore[attr-defined]
            return True
        except Exception:
            return False

    def is_protected_desktop(self) -> bool:
        """Detect UAC secure desktop / lock screen without requesting elevation."""
        try:
            user32 = ctypes.windll.user32
            hdesk = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
            if not hdesk:
                return True
            try:
                buf = ctypes.create_unicode_buffer(128)
                needed = wt.DWORD(0)
                if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                    name = buf.value.lower()
                    if name and name != "default":
                        return True
                return False
            finally:
                user32.CloseDesktop(hdesk)
        except Exception:
            return True

    def is_window_elevated(self, handle: int) -> bool:
        """Return True if the owning process is elevated (or inaccessible due to UIPI)."""
        if win32process is None:
            return False
        try:
            _, pid = win32process.GetWindowThreadProcessId(int(handle))
        except Exception:
            return True
        if pid == os.getpid():
            return False

        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not hproc:
            # Cannot query process -> treat as protected/elevated
            return True
        try:
            htok = wt.HANDLE()
            if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
                return True
            try:
                elev = _TOKEN_ELEVATION()
                ret_len = wt.DWORD(0)
                ok = advapi32.GetTokenInformation(
                    htok,
                    TOKEN_ELEVATION_CLASS,
                    ctypes.byref(elev),
                    ctypes.sizeof(elev),
                    ctypes.byref(ret_len),
                )
                if not ok:
                    return True
                return bool(elev.TokenIsElevated)
            finally:
                kernel32.CloseHandle(htok)
        finally:
            kernel32.CloseHandle(hproc)

    def _dpi_scale_for_window(self, handle: int) -> float:
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(wt.HWND(int(handle)))
            if dpi and dpi > 0:
                return round(dpi / 96.0, 3)
        except Exception:
            pass
        return 1.0

    def get_foreground_handle(self) -> int:
        if win32gui is None:
            return 0
        try:
            return int(win32gui.GetForegroundWindow())
        except Exception:
            return 0

    def get_window_geometry(self, handle: int) -> CaptureGeometry:
        if win32gui is None:
            raise CaptureError("pywin32 unavailable.")
        hwnd = int(handle)
        if not win32gui.IsWindow(hwnd):
            raise CaptureError("Target window handle is no longer valid.")
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        w = max(0, right - left)
        h = max(0, bottom - top)
        ox, oy = win32gui.ClientToScreen(hwnd, (0, 0))
        dpi = self._dpi_scale_for_window(hwnd)
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return CaptureGeometry(
            client_origin_x=int(ox),
            client_origin_y=int(oy),
            client_width_logical=int(w),
            client_height_logical=int(h),
            image_width_px=int(w),
            image_height_px=int(h),
            dpi_scale=dpi,
            backing_scale=1.0,
            virtual_origin_x=vx,
            virtual_origin_y=vy,
            virtual_width=vw,
            virtual_height=vh,
        )

    def list_windows(self) -> list[WindowInfo]:
        if win32gui is None or win32process is None:
            return []
        results: list[WindowInfo] = []
        my_pid = os.getpid()

        def _cb(hwnd: int, _extra: object) -> bool:
            if hwnd in self.exclude_handles:
                return True
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.IsIconic(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            try:
                l, t, r, b = win32gui.GetClientRect(hwnd)
                cw, ch = r - l, b - t
                if cw < 120 or ch < 80:
                    return True
                ox, oy = win32gui.ClientToScreen(hwnd, (0, 0))
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return True

            is_practice = hwnd in self.practice_handles
            # Exclude other windows of our own controller process except the registered practice window
            if pid == my_pid and not is_practice:
                return True

            proc_name = "PracticeWindow" if is_practice else _get_process_image_name(pid)
            if not is_practice and proc_name.lower() in _IGNORED_PROCESS_NAMES:
                return True
            results.append(
                WindowInfo(
                    handle=int(hwnd),
                    process_id=int(pid),
                    process_name=proc_name,
                    title=title,
                    sanitized_label=sanitize_window_label(proc_name, int(hwnd), is_practice=is_practice),
                    client_rect_screen=Rect(int(ox), int(oy), int(cw), int(ch)),
                    dpi_scale=self._dpi_scale_for_window(hwnd),
                    is_elevated=False if is_practice else self.is_window_elevated(hwnd),
                    is_practice_window=is_practice,
                )
            )
            return True

        try:
            win32gui.EnumWindows(_cb, None)
        except Exception:
            return results

        # Put Practice Window first for visibility
        results.sort(key=lambda w: (0 if w.is_practice_window else 1, w.sanitized_label.lower()))
        return results

    def restore_and_focus_window(self, handle: int) -> bool:
        if win32gui is None:
            return False
        hwnd = int(handle)
        if not win32gui.IsWindow(hwnd):
            return False
        if self.is_protected_desktop() or self.is_window_elevated(hwnd):
            return False
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.08)
            return int(win32gui.GetForegroundWindow()) == hwnd
        except Exception:
            return int(win32gui.GetForegroundWindow()) == hwnd

    def capture_window_client(self, handle: int) -> CapturedFrame:
        """Capture ONLY the selected window's client area via PrintWindow (no desktop fallback)."""
        if win32gui is None or win32ui is None or win32process is None:
            raise CaptureError("pywin32 capture backend unavailable.")
        hwnd = int(handle)
        if hwnd in self.exclude_handles:
            raise CaptureError("Refusing to capture the controller window.")
        if self.is_protected_desktop():
            raise CaptureError("Protected desktop (UAC/Lock screen) detected. Capture stopped.")
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            raise CaptureError("Target window is closed or hidden.")
        if win32gui.IsIconic(hwnd):
            raise CaptureError("Target window is minimized; restore it before capturing.")
        if hwnd not in self.practice_handles and self.is_window_elevated(hwnd):
            raise CaptureError("Target window is elevated or protected by UIPI; capture stopped.")

        geom = self.get_window_geometry(hwnd)
        w, h = geom.client_width_logical, geom.client_height_logical
        if w < 16 or h < 16:
            raise CaptureError("Target window client area is too small to capture.")

        _, pid = win32process.GetWindowThreadProcessId(hwnd)

        hwnd_dc = None
        mfc_dc = None
        save_dc = None
        bitmap = None
        try:
            hwnd_dc = win32gui.GetDC(hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(mfc_dc, w, h)
            save_dc.SelectObject(bitmap)

            user32 = ctypes.windll.user32
            hdc_val = save_dc.GetSafeHdc()
            # Try PW_CLIENTONLY | PW_RENDERFULLCONTENT first (works with modern Qt/DWM windows)
            res = user32.PrintWindow(wt.HWND(hwnd), wt.HDC(hdc_val), PW_CLIENTONLY | PW_RENDERFULLCONTENT)
            if not res:
                res = user32.PrintWindow(wt.HWND(hwnd), wt.HDC(hdc_val), PW_CLIENTONLY)
            if not res:
                raise CaptureError(
                    "PrintWindow failed for this window. No raw desktop fallback is permitted."
                )

            bmp_info = bitmap.GetInfo()
            bmp_bits = bitmap.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (bmp_info["bmWidth"], bmp_info["bmHeight"]),
                bmp_bits,
                "raw",
                "BGRX",
                0,
                1,
            ).copy()
        finally:
            try:
                if bitmap is not None:
                    win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
            try:
                if save_dc is not None:
                    save_dc.DeleteDC()
            except Exception:
                pass
            try:
                if mfc_dc is not None:
                    mfc_dc.DeleteDC()
            except Exception:
                pass
            try:
                if hwnd_dc is not None:
                    win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass

        if is_blank_or_uniform_image(img):
            # GPU-accelerated browsers (Chrome/Edge/Brave) often return blank from PrintWindow.
            # Safe fallback: ONLY if this exact non-elevated target window is foregrounded,
            # grab strictly its client rectangle (never full desktop, never other windows).
            if self.get_foreground_handle() == hwnd and not self.is_window_elevated(hwnd):
                try:
                    from PIL import ImageGrab

                    bbox = (
                        geom.client_origin_x,
                        geom.client_origin_y,
                        geom.client_origin_x + geom.client_width_logical,
                        geom.client_origin_y + geom.client_height_logical,
                    )
                    grab = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
                    if not is_blank_or_uniform_image(grab):
                        img = grab
                except Exception:
                    pass
        if is_blank_or_uniform_image(img):
            raise CaptureError(
                "Captured frame is blank or uniform (window may be obscured, hardware-protected, or minimized)."
            )

        updated_geom = CaptureGeometry(
            client_origin_x=geom.client_origin_x,
            client_origin_y=geom.client_origin_y,
            client_width_logical=geom.client_width_logical,
            client_height_logical=geom.client_height_logical,
            image_width_px=img.width,
            image_height_px=img.height,
            dpi_scale=geom.dpi_scale,
            backing_scale=round(img.width / max(1, geom.client_width_logical), 3),
            virtual_origin_x=geom.virtual_origin_x,
            virtual_origin_y=geom.virtual_origin_y,
            virtual_width=geom.virtual_width,
            virtual_height=geom.virtual_height,
        )
        return CapturedFrame(
            window_handle=hwnd,
            process_id=int(pid),
            frame_hash=compute_image_hash(img),
            captured_at=time.monotonic(),
            geometry=updated_geom,
            image=img,
        )

    def _normalize_virtual_desktop(self, x: int, y: int) -> tuple[int, int]:
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)) - 1)
        vh = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)) - 1)
        nx = int(round((x - vx) * 65535.0 / vw))
        ny = int(round((y - vy) * 65535.0 / vh))
        return max(0, min(65535, nx)), max(0, min(65535, ny))

    def _send_inputs(self, items: list[_INPUT]) -> None:
        if self.is_protected_desktop():
            raise InputBlockedError("Protected desktop (UAC/Lock screen) detected; input blocked.")
        arr = (_INPUT * len(items))(*items)
        sent = ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))
        if sent != len(items):
            raise InputBlockedError(f"SendInput dispatched {sent}/{len(items)} events (blocked by UIPI or OS).")

    def click_screen(self, x: int, y: int) -> None:
        nx, ny = self._normalize_virtual_desktop(x, y)
        move = _INPUT(type=INPUT_MOUSE)
        move.union.mi = _MOUSEINPUT(
            dx=nx, dy=ny, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        )
        down = _INPUT(type=INPUT_MOUSE)
        down.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN)
        up = _INPUT(type=INPUT_MOUSE)
        up.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP)
        self._send_inputs([move, down, up])

    def double_click_screen(self, x: int, y: int) -> None:
        self.click_screen(x, y)
        time.sleep(0.05)
        self.click_screen(x, y)

    def press_safe_key(self, key: str) -> None:
        vk = _SAFE_VK_MAP.get(key.strip().lower())
        if vk is None:
            raise InputBlockedError(f"Key '{key}' is not in the safe navigation allowlist.")
        down = _INPUT(type=INPUT_KEYBOARD)
        down.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0)
        up = _INPUT(type=INPUT_KEYBOARD)
        up.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP)
        self._send_inputs([down, up])

    def get_cursor_position(self) -> tuple[int, int] | None:
        try:
            pt = wt.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        except Exception:
            pass
        return None

    def type_unicode_text(self, text: str) -> None:
        events: list[_INPUT] = []
        for ch in text:
            code = ord(ch)
            if code > 0xFFFF:
                # Encode UTF-16 surrogate pair
                utf16 = ch.encode("utf-16-le")
                units = [int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)]
            else:
                units = [code]
            for unit in units:
                down = _INPUT(type=INPUT_KEYBOARD)
                down.union.ki = _KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE)
                up = _INPUT(type=INPUT_KEYBOARD)
                up.union.ki = _KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
                events.extend((down, up))
        if events:
            self._send_inputs(events)

    def scroll_at(self, x: int | None, y: int | None, delta: int) -> None:
        events: list[_INPUT] = []
        if x is not None and y is not None:
            nx, ny = self._normalize_virtual_desktop(x, y)
            move = _INPUT(type=INPUT_MOUSE)
            move.union.mi = _MOUSEINPUT(
                dx=nx, dy=ny, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
            )
            events.append(move)
        wheel_data = ctypes.c_uint32(int(delta) * WHEEL_DELTA).value
        wheel = _INPUT(type=INPUT_MOUSE)
        wheel.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=wheel_data, dwFlags=MOUSEEVENTF_WHEEL)
        events.append(wheel)
        self._send_inputs(events)

    def release_held_inputs(self) -> None:
        """Best-effort release of mouse buttons and common modifier keys on Stop."""
        try:
            events: list[_INPUT] = []
            for flags in (MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP):
                ev = _INPUT(type=INPUT_MOUSE)
                ev.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags)
                events.append(ev)
            for vk in (0x10, 0x11, 0x12):  # Shift, Ctrl, Alt
                ev = _INPUT(type=INPUT_KEYBOARD)
                ev.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP)
                events.append(ev)
            arr = (_INPUT * len(events))(*events)
            ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
        except Exception:
            pass

    def register_emergency_hotkey(
        self,
        on_trigger: Callable[[], None],
        on_activate: Callable[[], None] | None = None,
        on_mic_toggle: Callable[[], None] | None = None,
    ) -> tuple[bool, str]:
        """Register global hotkeys:
          - Ctrl+Shift+F12 : Emergency Stop
          - Ctrl+Tab : Toggle capsule ON / OFF
          - Ctrl+Shift (tap & release alone) : Toggle microphone ON / OFF
        """
        self.unregister_emergency_hotkey()
        ready = threading.Event()
        result: dict[str, object] = {"ok": False, "msg": ""}
        stop_evt = threading.Event()
        self._mod_stop_evt = stop_evt

        # Only scan real standard keyboard keys (avoids mouse/IME/reserved false triggers and cuts CPU)
        _NON_MOD_VKS = (
            VK_TAB,
            VK_SPACE,
            0x08,  # Backspace
            0x0D,  # Enter
            VK_ESCAPE,
            *range(0x21, 0x30),  # PgUp, PgDn, End, Home, Arrows, Select, Print, Ins, Del
            *range(0x30, 0x3A),  # 0-9
            *range(0x41, 0x5B),  # A-Z
            *range(0x60, 0x88),  # Numpad + F1-F24
            *range(0xBA, 0xC1),  # OEM ; = , - . / `
            *range(0xDB, 0xDF),  # OEM [ \ ] '
        )

        def _mod_tap_watcher() -> None:
            """Detect crisp Ctrl+Shift chord tap (released cleanly with no other key pressed)."""
            user32 = ctypes.windll.user32
            VK_CONTROL = 0x11
            VK_SHIFT = 0x10
            VK_MENU = 0x12
            VK_LWIN = 0x5B
            VK_RWIN = 0x5C
            chord_down = False
            chord_started = 0.0
            other_key_pressed = False
            last_toggle_at = 0.0

            while not stop_evt.is_set():
                ctrl = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                shift = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)

                if ctrl and shift:
                    alt = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
                    win = bool((user32.GetAsyncKeyState(VK_LWIN) & 0x8000) or (user32.GetAsyncKeyState(VK_RWIN) & 0x8000))
                    if alt or win:
                        other_key_pressed = True
                    elif not chord_down:
                        chord_down = True
                        chord_started = time.monotonic()
                        other_key_pressed = False
                    elif not other_key_pressed:
                        for vk in _NON_MOD_VKS:
                            if user32.GetAsyncKeyState(vk) & 0x8000:
                                other_key_pressed = True
                                break
                elif chord_down and not ctrl and not shift:
                    now = time.monotonic()
                    held = now - chord_started
                    if not other_key_pressed and 0.015 <= held <= 1.50 and (now - last_toggle_at) >= 0.20:
                        last_toggle_at = now
                        try:
                            if on_mic_toggle is not None:
                                on_mic_toggle()
                        except Exception:
                            pass
                    chord_down = False
                    other_key_pressed = False
                elif chord_down:
                    # One of Ctrl/Shift released while the other is still briefly held; watch for stray keys
                    if not other_key_pressed:
                        for vk in _NON_MOD_VKS:
                            if user32.GetAsyncKeyState(vk) & 0x8000:
                                other_key_pressed = True
                                break
                time.sleep(0.012)

        def _loop() -> None:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            tid = kernel32.GetCurrentThreadId()
            self._hotkey_thread_id = int(tid)
            ok = bool(user32.RegisterHotKey(None, self._hotkey_id, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_F12))
            if not ok:
                result["ok"] = False
                result["msg"] = f"Could not register global hotkey {DEFAULT_HOTKEY_LABEL} (may already be in use)."
                self._hotkey_registered = False
                self._hotkey_error = str(result["msg"])
                ready.set()
                return

            act_registered = False
            if on_activate is not None:
                if user32.RegisterHotKey(None, self._activate_hotkey_id, MOD_CONTROL | MOD_NOREPEAT, VK_TAB):
                    act_registered = True
                    self._activate_label = "Ctrl+Tab"
                elif user32.RegisterHotKey(None, self._activate_hotkey_id, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE):
                    act_registered = True
                    self._activate_label = "Ctrl+Shift+Space"
                elif user32.RegisterHotKey(None, self._activate_hotkey_id, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE):
                    act_registered = True
                    self._activate_label = "Ctrl+Alt+Space"

            extra_parts = []
            if act_registered:
                extra_parts.append(f"Panel: {self._activate_label}")
            if on_mic_toggle is not None:
                extra_parts.append("Mic: Ctrl+Shift")
                threading.Thread(target=_mod_tap_watcher, name="FounderDesktop-ModTap", daemon=True).start()
            extra = f" | {' · '.join(extra_parts)}" if extra_parts else ""
            result["ok"] = True
            result["msg"] = f"Global emergency hotkey {DEFAULT_HOTKEY_LABEL} active.{extra}"
            self._hotkey_registered = True
            self._hotkey_error = ""
            ready.set()

            msg = wt.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY:
                        if msg.wParam == self._hotkey_id:
                            try:
                                on_trigger()
                            except Exception:
                                pass
                        elif msg.wParam == self._activate_hotkey_id and on_activate is not None:
                            try:
                                on_activate()
                            except Exception:
                                pass
            finally:
                stop_evt.set()
                user32.UnregisterHotKey(None, self._hotkey_id)
                if act_registered:
                    user32.UnregisterHotKey(None, self._activate_hotkey_id)
                self._hotkey_registered = False

        self._hotkey_thread = threading.Thread(target=_loop, name="FounderDesktop-Hotkey", daemon=True)
        self._hotkey_thread.start()
        ready.wait(timeout=2.0)
        return bool(result["ok"]), str(result["msg"])

    def unregister_emergency_hotkey(self) -> None:
        evt = getattr(self, "_mod_stop_evt", None)
        if evt is not None:
            evt.set()
        tid = self._hotkey_thread_id
        if tid is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hotkey_thread is not None and self._hotkey_thread.is_alive():
            self._hotkey_thread.join(timeout=1.0)
        self._hotkey_thread = None
        self._hotkey_thread_id = None
        self._hotkey_registered = False
