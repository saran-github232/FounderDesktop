"""Sub-second local system action router & safe executor for ordinary apps, folders, and URLs.

Handles everyday reversible commands instantaneously (<100ms) without unnecessary cloud round-trips,
while strictly blocking shells, elevated/system processes, script executables, and destructive actions.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote_plus

from app.adapters.windows import detect_installed_browsers, open_url_in_browser
from app.models import PlannedAction

# Safe ordinary apps mapped to display name, Windows exe/URI hints, and process names for graceful close
SAFE_APPS: dict[str, dict[str, object]] = {
    "chrome": {
        "display": "Google Chrome",
        "procs": ["chrome.exe"],
        "paths": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        "cmd": "chrome.exe",
    },
    "edge": {
        "display": "Microsoft Edge",
        "procs": ["msedge.exe"],
        "paths": [
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ],
        "cmd": "msedge.exe",
    },
    "brave": {
        "display": "Brave",
        "procs": ["brave.exe"],
        "paths": [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"],
        "cmd": "brave.exe",
    },
    "firefox": {
        "display": "Firefox",
        "procs": ["firefox.exe"],
        "paths": [r"C:\Program Files\Mozilla Firefox\firefox.exe"],
        "cmd": "firefox.exe",
    },
    "explorer": {
        "display": "File Explorer",
        "procs": ["explorer.exe"],
        "paths": [r"C:\Windows\explorer.exe"],
        "cmd": "explorer.exe",
    },
    "notepad": {
        "display": "Notepad",
        "procs": ["notepad.exe"],
        "paths": [r"C:\Windows\System32\notepad.exe"],
        "cmd": "notepad.exe",
    },
    "calculator": {
        "display": "Calculator",
        "procs": ["calculatorapp.exe", "calc.exe"],
        "paths": [r"C:\Windows\System32\calc.exe"],
        "cmd": "calc.exe",
    },
    "paint": {
        "display": "Paint",
        "procs": ["mspaint.exe"],
        "paths": [r"C:\Windows\System32\mspaint.exe"],
        "cmd": "mspaint.exe",
    },
    "vscode": {
        "display": "VS Code",
        "procs": ["code.exe"],
        "paths": [],
        "cmd": "code",
    },
    "settings": {
        "display": "Windows Settings",
        "procs": ["systemsettings.exe"],
        "paths": [],
        "uri": "ms-settings:",
    },
}

# Friendly spoken/typed aliases -> canonical key in SAFE_APPS
_APP_ALIASES: dict[str, str] = {
    "google chrome": "chrome",
    "chrome": "chrome",
    "browser": "chrome",
    "web browser": "chrome",
    "microsoft edge": "edge",
    "edge": "edge",
    "brave": "brave",
    "firefox": "firefox",
    "file explorer": "explorer",
    "explorer": "explorer",
    "files": "explorer",
    "my files": "explorer",
    "this pc": "explorer",
    "notepad": "notepad",
    "notes": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "paint": "paint",
    "vs code": "vscode",
    "vscode": "vscode",
    "visual studio code": "vscode",
    "settings": "settings",
}

# File extensions NEVER auto-launched via open_path (safety boundary)
_BLOCKED_EXTENSIONS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".msi", ".msp", ".scr", ".reg", ".hta", ".com", ".pif",
})

# Common well-known user folders
def _user_folder_map() -> dict[str, Path]:
    home = Path.home()
    return {
        "downloads": home / "Downloads",
        "download": home / "Downloads",
        "documents": home / "Documents",
        "document": home / "Documents",
        "docs": home / "Documents",
        "desktop": home / "Desktop",
        "pictures": home / "Pictures",
        "photos": home / "Pictures",
        "images": home / "Pictures",
        "videos": home / "Videos",
        "music": home / "Music",
        "home": home,
        "workspace": Path.cwd(),
        "project": Path.cwd(),
        "founderdesktop": Path.cwd(),
    }


def _quick_site_map() -> dict[str, str]:
    return {
        "youtube": "https://www.youtube.com",
        "google": "https://www.google.com",
        "github": "https://github.com",
        "gmail": "https://mail.google.com",
        "reddit": "https://www.reddit.com",
        "wikipedia": "https://www.wikipedia.org",
        "maps": "https://maps.google.com",
        "google maps": "https://maps.google.com",
        "calendar": "https://calendar.google.com",
        "drive": "https://drive.google.com",
        "google drive": "https://drive.google.com",
    }


def resolve_app_key(name: str) -> str | None:
    low = re.sub(r"\s+", " ", (name or "").strip().lower())
    low = re.sub(r"^(?:the|my|app|application)\s+", "", low)
    low = re.sub(r"\s+(?:app|application|window|browser)$", "", low)
    if low in _APP_ALIASES:
        return _APP_ALIASES[low]
    if low in SAFE_APPS:
        return low
    return None


def is_safe_open_path(path_str: str) -> tuple[bool, Path | None, str]:
    """Validate that a local folder/file exists and is NOT a script/executable."""
    try:
        p = Path(path_str).expanduser().resolve()
    except Exception:
        return False, None, "Invalid file path."
    if not p.exists():
        return False, None, f"Path does not exist: {path_str}"
    if p.is_file() and p.suffix.lower() in _BLOCKED_EXTENSIONS:
        return False, None, f"Refusing to auto-launch executable or script file ({p.suffix})."
    return True, p, ""


def normalize_multilingual_command(command: str) -> str:
    """Normalize common Telugu (తెలుగు) and Tanglish phrases into crisp English routing forms."""
    text = (command or "").strip()
    if not text:
        return text
    # Direct script / phrase mappings (zero barriers for Telugu speakers!)
    replacements = [
        ("క్రోమ్ తెరువు", "open chrome"),
        ("గూగుల్ క్రోమ్ తెరువు", "open google chrome"),
        ("క్రోమ్ మూసివేయి", "close chrome"),
        ("క్రోమ్ మూయి", "close chrome"),
        ("గూగుల్ క్రోమ్ మూసివేయి", "close google chrome"),
        ("యూట్యూబ్ తెరువు", "open youtube"),
        ("గూగుల్ తెరువు", "open google"),
        ("ఫైల్ ఎక్స్‌ప్లోరర్ తెరువు", "open file explorer"),
        ("ఫైల్ ఎక్స్ప్లోరర్ తెరువు", "open file explorer"),
        ("డౌన్‌లోడ్స్ తెరువు", "open downloads"),
        ("డౌన్లోడ్స్ తెరువు", "open downloads"),
        ("డాక్యుమెంట్స్ తెరువు", "open documents"),
        ("డెస్క్‌టాప్ తెరువు", "open desktop"),
        ("నోట్‌ప్యాడ్ తెరువు", "open notepad"),
        ("నోట్‌ప్యాడ్ మూసివేయి", "close notepad"),
        ("కాలిక్యులేటర్ తెరువు", "open calculator"),
        ("సెట్టింగ్స్ తెరువు", "open settings"),
        ("తెరువు", "open"),
        ("ఓపెన్ చేయి", "open"),
        ("ఓపెన్ చెయ్", "open"),
        ("మూసివేయి", "close"),
        ("క్లోజ్ చేయి", "close"),
        ("క్లోజ్ చెయ్", "close"),
    ]
    out = text
    for src, dst in replacements:
        if src in out:
            out = out.replace(src, dst)
    # Tanglish verb endings: "chrome open cheyi" -> "open chrome", "chrome close cheyi" -> "close chrome"
    m_tan_open = re.match(r"^(.+?)\s+open\s+(?:chey|cheyi|cheyandi|chay)\b[.!?]*$", out, re.I)
    if m_tan_open:
        return f"open {m_tan_open.group(1).strip()}"
    m_tan_close = re.match(r"^(.+?)\s+close\s+(?:chey|cheyi|cheyandi|chay)\b[.!?]*$", out, re.I)
    if m_tan_close:
        return f"close {m_tan_close.group(1).strip()}"
    return out


def try_local_fast_route(command: str, aliases: dict[str, str] | None = None) -> PlannedAction | None:
    """Parse common everyday commands (English, Telugu & Tanglish) locally in <1ms without calling Gemini.

    Returns a validated PlannedAction for safe open/close/folder/URL commands, or None
    to fall through to Gemini reasoning.
    """
    raw = normalize_multilingual_command(command)
    if not raw:
        return None
    low = re.sub(r"[.!?]+$", "", raw.lower()).strip()

    # 1) Exact user-learned alias
    if aliases:
        for phrase, target in aliases.items():
            if low == f"open {phrase}" or low == phrase:
                if target.startswith(("http://", "https://")):
                    return PlannedAction(
                        action="open_url",
                        target=phrase,
                        url=target,
                        expected_change=f"Open saved shortcut '{phrase}'",
                        reason=f"Matched local memory shortcut for '{phrase}'.",
                    )
                ok, p, _ = is_safe_open_path(target)
                if ok and p is not None:
                    return PlannedAction(
                        action="open_path",
                        target=p.name or str(p),
                        path=str(p),
                        expected_change=f"Open saved folder/file '{p.name}'",
                        reason=f"Matched local memory shortcut for '{phrase}'.",
                    )

    # 2) Close ordinary app: "close chrome", "close google chrome", "exit notepad", "quit edge"
    m_close = re.match(r"^(?:close|quit|exit|shut down)\s+(.+)$", low)
    if m_close:
        app_key = resolve_app_key(m_close.group(1))
        if app_key:
            display = str(SAFE_APPS[app_key]["display"])
            return PlannedAction(
                action="close_app",
                target=display,
                app_name=app_key,
                expected_change=f"{display} closes gracefully",
                reason=f"Sending graceful close request to {display}.",
            )

    # 3) Search YouTube / Google directly
    m_yt = re.match(r"^(?:open\s+youtube\s+and\s+search(?:\s+for)?|search\s+youtube\s+for|youtube\s+search)\s+(.+)$", low)
    if m_yt:
        q = m_yt.group(1).strip()
        return PlannedAction(
            action="open_url",
            target=f"YouTube: {q[:60]}",
            url=f"https://www.youtube.com/results?search_query={quote_plus(q)}",
            expected_change="YouTube search results open in browser",
            reason=f"Fast-opening YouTube search for '{q[:50]}'.",
        )

    m_gg = re.match(r"^(?:open\s+google\s+and\s+search(?:\s+for)?|search\s+google\s+for|search\s+for|google)\s+(.+)$", low)
    if m_gg:
        q = m_gg.group(1).strip()
        if q not in ("chrome", "maps", "drive", "calendar"):
            return PlannedAction(
                action="open_url",
                target=f"Google: {q[:60]}",
                url=f"https://www.google.com/search?q={quote_plus(q)}",
                expected_change="Google search results open in browser",
                reason=f"Fast-opening Google search for '{q[:50]}'.",
            )

    # 4) Open known folder / explicit safe path / known app / known site
    m_open = re.match(r"^(?:open|launch|start|show|go to)\s+(.+)$", raw, re.I)
    if m_open:
        target_raw = m_open.group(1).strip().strip('"').strip("'")
        target_low = re.sub(r"[.!?]+$", "", target_raw.lower()).strip()

        # Quick site
        sites = _quick_site_map()
        if target_low in sites:
            return PlannedAction(
                action="open_url",
                target=target_low.title(),
                url=sites[target_low],
                expected_change=f"{target_low.title()} opens in browser",
                reason=f"Fast-opening {target_low.title()}.",
            )

        # Bare domain like "openai.com" or full URL
        if target_low.startswith(("http://", "https://")):
            return PlannedAction(
                action="open_url",
                target=target_low[:60],
                url=target_raw,
                expected_change="URL opens in browser",
                reason="Fast-opening requested URL.",
            )
        if re.match(r"^[a-z0-9\-]+\.(?:com|org|net|io|dev|ai|edu|gov|co)$", target_low):
            return PlannedAction(
                action="open_url",
                target=target_low,
                url=f"https://{target_low}",
                expected_change=f"{target_low} opens in browser",
                reason=f"Fast-opening {target_low}.",
            )

        # Known user folder
        cleaned_folder = re.sub(r"^(?:the|my)\s+", "", target_low)
        cleaned_folder = re.sub(r"\s+folder$", "", cleaned_folder)
        folders = _user_folder_map()
        if cleaned_folder in folders and folders[cleaned_folder].exists():
            fp = folders[cleaned_folder]
            return PlannedAction(
                action="open_path",
                target=f"{cleaned_folder.title()} folder",
                path=str(fp),
                expected_change=f"File Explorer opens {fp.name}",
                reason=f"Opening your {cleaned_folder} folder locally.",
            )

        # Explicit drive/absolute path
        if re.match(r"^[a-zA-Z]:\\", target_raw) or target_raw.startswith("~"):
            ok, p, _ = is_safe_open_path(target_raw)
            if ok and p is not None:
                return PlannedAction(
                    action="open_path",
                    target=p.name or str(p),
                    path=str(p),
                    expected_change=f"Open {p.name}",
                    reason=f"Opening verified local path.",
                )

        # Ordinary safe app
        app_key = resolve_app_key(target_low)
        if app_key:
            display = str(SAFE_APPS[app_key]["display"])
            return PlannedAction(
                action="open_app",
                target=display,
                app_name=app_key,
                expected_change=f"{display} opens",
                reason=f"Launching {display} locally.",
            )

    # 5) "Remember ..." instruction saving
    return None


def execute_open_app(app_name: str) -> str:
    """Launch an allowlisted ordinary desktop app without shell=True."""
    key = resolve_app_key(app_name)
    if not key or key not in SAFE_APPS:
        raise ValueError(f"App '{app_name}' is not in the safe application allowlist.")
    spec = SAFE_APPS[key]
    display = str(spec["display"])

    if sys.platform == "win32":
        uri = spec.get("uri")
        if isinstance(uri, str):
            os.startfile(uri)  # type: ignore[attr-defined]
            return f"Opened {display}."
        paths = spec.get("paths") or []
        for p in paths:  # type: ignore[union-attr]
            if os.path.exists(p):
                subprocess.Popen([p], close_fds=True)
                return f"Opened {display}."
        cmd = spec.get("cmd")
        if isinstance(cmd, str):
            import shutil

            resolved = shutil.which(cmd)
            if resolved:
                subprocess.Popen([resolved], close_fds=True)
                return f"Opened {display}."
            # Try shell-less Explorer launch for Windows built-ins
            subprocess.Popen(["explorer.exe", cmd], close_fds=True)
            return f"Opened {display}."
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-a", display])
        return f"Opened {display}."
    raise RuntimeError(f"Could not locate {display} on this system.")


def execute_close_app(app_name: str) -> str:
    """Gracefully close an allowlisted ordinary app (WM_CLOSE only; never force-kills system/elevated windows)."""
    key = resolve_app_key(app_name)
    if not key or key not in SAFE_APPS:
        raise ValueError(f"App '{app_name}' is not in the safe application allowlist.")
    spec = SAFE_APPS[key]
    display = str(spec["display"])
    target_procs = {str(p).lower() for p in (spec.get("procs") or [])}  # type: ignore[union-attr]

    if sys.platform == "win32":
        import win32con
        import win32gui
        import win32process
        from app.adapters.windows import _get_process_image_name

        closed = 0
        # Special guard: never close the desktop shell itself (explorer.exe main tray); only folder windows!
        def _cb(hwnd: int, _extra: object) -> bool:
            nonlocal closed
            if not win32gui.IsWindowVisible(hwnd):
                return True
            try:
                cls = win32gui.GetClassName(hwnd)
                if key == "explorer" and cls != "CabinetWClass":
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                pname = _get_process_image_name(pid).lower()
                if pname in target_procs:
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    closed += 1
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        if closed > 0:
            return f"Closed {closed} {display} window(s)."
        return f"No open {display} window found."

    if sys.platform == "darwin":
        subprocess.Popen(["osascript", "-e", f'quit app "{display}"'])
        return f"Requested {display} to close."
    raise RuntimeError(f"Close not implemented on {sys.platform}.")


def execute_open_path(path_str: str) -> str:
    """Open a verified existing folder or non-executable file in File Explorer / Finder."""
    ok, p, err = is_safe_open_path(path_str)
    if not ok or p is None:
        raise ValueError(err)
    if sys.platform == "win32":
        if p.is_dir():
            subprocess.Popen(["explorer.exe", str(p)], close_fds=True)
        else:
            os.startfile(str(p))  # type: ignore[attr-defined]
        return f"Opened {p.name or str(p)}."
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
        return f"Opened {p.name or str(p)}."
    raise RuntimeError(f"Open path not implemented on {sys.platform}.")


def execute_open_url(url: str) -> str:
    browsers = detect_installed_browsers()
    preferred = browsers[0][1] if browsers else None
    open_url_in_browser(url, preferred_exe=preferred)
    bname = browsers[0][0] if browsers else "browser"
    return f"Opened URL in {bname}."
