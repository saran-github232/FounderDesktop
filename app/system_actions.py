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
        ("కొత్త ట్యాబ్ తెరువు", "open new tab"),
        ("కొత్త ట్యాబ్ ఓపెన్ చేయి", "open new tab"),
        ("ట్యాబ్ మూసివేయి", "close tab"),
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


def is_compound_command(command: str) -> bool:
    """Return True if the user asked for multiple chained steps (e.g., 'open chrome, search..., play...')."""
    low = normalize_multilingual_command(command).lower().strip()
    if "," in low or " then " in low or " and then " in low:
        return True
    if " and " in low and not re.match(r"^(?:open\s+(?:youtube|google)\s+and\s+search(?:\s+for)?\s+[^,]+)$", low):
        return True
    return False


def parse_youtube_search_play(command: str) -> tuple[str, bool] | None:
    """Extract (search_query, should_auto_play) from YouTube search/play compound commands.

    Handles natural English and Tanglish phrasings including:
      - "open Chrome, search for YouTube, search the best song in YouTube, and open it and play that video"
        -> ("best song", True)
      - "Open Chrome in YouTube and open YouTube in Chrome and play the Rathinam song"
        -> ("rathinam song", True)
      - "open chrome and play trending songs on youtube"
        -> ("trending songs", True)
      - "play kesariya on youtube"
        -> ("kesariya", True)
      - "youtube lo kesariya play cheyi"
        -> ("kesariya", True)
      - "search lo-fi beats on youtube"
        -> ("lo-fi beats", False)
    """
    raw = normalize_multilingual_command(command)
    if not raw:
        return None
    low = re.sub(r"[.!?]+$", "", raw.lower()).strip()
    if "youtube" not in low:
        return None

    wants_play = bool(
        re.search(r"\b(play|watch|open\s+(?:it|the\s+first|first\s+video|that\s+video|a\s+video|top\s+video))\b", low)
    )

    def _clean_q(cand: str) -> str:
        c = re.sub(r"^(?:the|a|an|for|me|song\s+called)\s+", "", cand.strip()).strip()
        c = re.sub(r"\s+(?:and\s+(?:open|play).*|on\s+youtube|in\s+youtube|in\s+chrome|on\s+chrome|chey|cheyi|cheyandi)$", "", c).strip()
        c = re.sub(r"\s+", " ", c).strip(" ,.-")
        if c in ("", "youtube", "chrome", "it", "that", "that video", "first video", "the video", "video"):
            return ""
        return c

    query = ""
    # Priority 1: explicit "search (for) <query>"
    for m in re.findall(r"search(?:\s+for)?\s+([^,]+?)(?:\s+(?:in|on)\s+youtube\b|\s*,|\s+and\b|$)", low):
        c = _clean_q(m)
        if c:
            query = c
    # Priority 2: Tanglish "<query> play cheyi"
    if not query:
        m_tan = re.search(r"\byoutube\s+lo\s+(.+?)\s+(?:play|open)\b", low)
        if m_tan:
            query = _clean_q(m_tan.group(1))
    # Priority 3: "play <query> (on|in) youtube"
    if not query:
        m_play = re.search(r"\bplay\s+(?:me\s+)?(.+?)\s+(?:on|in)\s+youtube\b", low)
        if m_play:
            query = _clean_q(m_play.group(1))
    # Priority 4: final "play <query>" anywhere AFTER youtube was mentioned
    if not query:
        all_plays = re.findall(r"\bplay\s+([^,]+?)(?:\s+and\s+(?:open|watch|pause)|$)", low)
        for m in reversed(all_plays):
            c = _clean_q(m)
            if c:
                query = c
                break
    # Priority 5: "youtube ... search <query>"
    if not query:
        m_after = re.search(r"\byoutube\s+(?:.*?\s+)?(?:search(?:\s+for)?)\s+([^,]+?)(?:\s+and\s+(?:open|play)|$)", low)
        if m_after:
            query = _clean_q(m_after.group(1))

    if not query:
        return None
    return query, wants_play


def resolve_youtube_top_video_url(query: str, *, timeout: float = 5.0) -> str | None:
    """Resolve the top YouTube watch URL (`watch?v=<id>`) directly without consuming Gemini quota."""
    import urllib.request

    q = (query or "").strip()
    if not q:
        return None
    search_url = f"https://www.youtube.com/results?search_query={quote_plus(q)}"
    try:
        req = urllib.request.Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if m:
            vid = m.group(1)
            return f"https://www.youtube.com/watch?v={vid}&autoplay=1"
    except Exception:
        return None
    return None


def try_local_fast_route(command: str, aliases: dict[str, str] | None = None) -> PlannedAction | None:
    """Parse common everyday commands (English, Telugu & Tanglish) locally in <1ms without calling Gemini.

    Returns a validated PlannedAction for safe single-step open/close/folder/URL commands, or None
    for compound/multi-step commands so they never get truncated to just step 1.
    """
    raw = normalize_multilingual_command(command)
    if not raw:
        return None
    # Never truncate compound multi-step commands like "open chrome, search youtube, and play..."
    if is_compound_command(raw):
        return None
    low = re.sub(r"[.!?]+$", "", raw.lower()).strip()

    # Detect explicit "in a new window" vs default "same window" reuse
    wants_new_window = bool(re.search(r"\b(?:in\s+)?(?:a\s+)?new\s+window\b", low))
    # Strip trailing filler phrases like "in the same window", "in this window", "in new tab", "here"
    def _strip_window_qualifiers(s: str) -> str:
        s = re.sub(
            r"\s+(?:in\s+)?(?:the\s+|a\s+|this\s+)?(?:same\s+window|current\s+window|new\s+window|same\s+tab|new\s+tab|here|same\s+window\s+lo)\b",
            "",
            s,
            flags=re.I,
        )
        s = re.sub(r"\s+same\s+window\s+lo\b", "", s, flags=re.I)
        return s.strip()

    low_clean = _strip_window_qualifiers(low)

    # 0) Browser tab controls inside the SAME existing browser window (check BEFORE stripping qualifiers!)
    if re.search(r"\b(?:open\s+(?:a\s+)?new\s+tab|new\s+tab|kotha\s+tab)\b", low):
        return PlannedAction(
            action="browser_tab",
            target="New tab",
            tab_action="new_tab",
            expected_change="New tab opens in the current browser window",
            reason="Opening a new tab inside the active browser window.",
        )
    if re.search(r"\b(?:reopen|restore)\s+(?:closed\s+)?tab\b", low):
        return PlannedAction(
            action="browser_tab",
            target="Reopen tab",
            tab_action="reopen_tab",
            expected_change="Last closed tab reopens in the current browser window",
            reason="Reopening last closed browser tab.",
        )
    if re.search(r"\bclose\s+(?:this\s+|the\s+|current\s+)?tab\b", low):
        return PlannedAction(
            action="browser_tab",
            target="Close tab",
            tab_action="close_tab",
            expected_change="Active browser tab closes",
            reason="Closing active browser tab.",
        )
    if re.search(r"\bnext\s+tab\b", low):
        return PlannedAction(
            action="browser_tab",
            target="Next tab",
            tab_action="next_tab",
            expected_change="Switches to next browser tab",
            reason="Switching to next tab.",
        )
    if re.search(r"\b(?:previous|prev)\s+tab\b", low):
        return PlannedAction(
            action="browser_tab",
            target="Previous tab",
            tab_action="prev_tab",
            expected_change="Switches to previous browser tab",
            reason="Switching to previous tab.",
        )

    # 1) Exact user-learned alias
    if aliases:
        for phrase, target in aliases.items():
            if low_clean == f"open {phrase}" or low_clean == phrase:
                if target.startswith(("http://", "https://")):
                    return PlannedAction(
                        action="open_url",
                        target=phrase,
                        url=target,
                        new_window=wants_new_window or None,
                        expected_change=f"Open saved shortcut '{phrase}'",
                        reason=f"Matched local memory shortcut for '{phrase}'.",
                    )
                ok, p, _ = is_safe_open_path(target)
                if ok and p is not None:
                    return PlannedAction(
                        action="open_path",
                        target=p.name or str(p),
                        path=str(p),
                        new_window=wants_new_window or None,
                        expected_change=f"Open saved folder/file '{p.name}'",
                        reason=f"Matched local memory shortcut for '{phrase}'.",
                    )

    # 2) Close ordinary app: "close chrome", "close google chrome", "exit notepad", "quit edge"
    m_close = re.match(r"^(?:close|quit|exit|shut down)\s+(.+)$", low_clean)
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
    m_yt = re.match(r"^(?:open\s+youtube\s+and\s+search(?:\s+for)?|search\s+youtube\s+for|youtube\s+search)\s+(.+)$", low_clean)
    if m_yt:
        q = m_yt.group(1).strip()
        return PlannedAction(
            action="open_url",
            target=f"YouTube: {q[:60]}",
            url=f"https://www.youtube.com/results?search_query={quote_plus(q)}",
            new_window=wants_new_window or None,
            expected_change="YouTube search results open in browser",
            reason=f"Fast-opening YouTube search for '{q[:50]}'.",
        )

    m_gg = re.match(r"^(?:open\s+google\s+and\s+search(?:\s+for)?|search\s+google\s+for|search\s+for|google)\s+(.+)$", low_clean)
    if m_gg:
        q = m_gg.group(1).strip()
        if q not in ("chrome", "maps", "drive", "calendar"):
            return PlannedAction(
                action="open_url",
                target=f"Google: {q[:60]}",
                url=f"https://www.google.com/search?q={quote_plus(q)}",
                new_window=wants_new_window or None,
                expected_change="Google search results open in browser",
                reason=f"Fast-opening Google search for '{q[:50]}'.",
            )

    # 4) Open known folder / explicit safe path / known app / known site
    m_open = re.match(r"^(?:open|launch|start|show|go to)\s+(.+)$", raw, re.I)
    if m_open:
        target_raw = _strip_window_qualifiers(m_open.group(1).strip().strip('"').strip("'"))
        target_low = re.sub(r"[.!?]+$", "", target_raw.lower()).strip()

        # Quick site
        sites = _quick_site_map()
        if target_low in sites:
            return PlannedAction(
                action="open_url",
                target=target_low.title(),
                url=sites[target_low],
                new_window=wants_new_window or None,
                expected_change=f"{target_low.title()} opens in browser",
                reason=f"Fast-opening {target_low.title()}.",
            )

        # Bare domain like "openai.com" or full URL
        if target_low.startswith(("http://", "https://")):
            return PlannedAction(
                action="open_url",
                target=target_low[:60],
                url=target_raw,
                new_window=wants_new_window or None,
                expected_change="URL opens in browser",
                reason="Fast-opening requested URL.",
            )
        if re.match(r"^[a-z0-9\-]+\.(?:com|org|net|io|dev|ai|edu|gov|co)$", target_low):
            return PlannedAction(
                action="open_url",
                target=target_low,
                url=f"https://{target_low}",
                new_window=wants_new_window or None,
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
                new_window=wants_new_window or None,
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
                    new_window=wants_new_window or None,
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


def _send_chord(vks: list[int]) -> None:
    """Send a safe key chord (e.g., Ctrl+T) via Windows SendInput."""
    import ctypes
    import time
    from app.adapters.windows import INPUT_KEYBOARD, KEYEVENTF_KEYUP, _INPUT, _KEYBDINPUT

    events: list[_INPUT] = []
    for vk in vks:
        ev = _INPUT(type=INPUT_KEYBOARD)
        ev.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0)
        events.append(ev)
    for vk in reversed(vks):
        ev = _INPUT(type=INPUT_KEYBOARD)
        ev.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP)
        events.append(ev)
    arr = (_INPUT * len(events))(*events)
    ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    time.sleep(0.05)


def _find_open_browser_hwnd() -> int:
    """Return the handle of an existing visible ordinary browser window, or 0."""
    if sys.platform != "win32":
        return 0
    import win32gui
    import win32process
    from app.adapters.windows import BROWSER_PROCESS_NAMES, _get_process_image_name

    fg = int(win32gui.GetForegroundWindow())
    found: list[int] = []

    def _cb(hwnd: int, _extra: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            pname = _get_process_image_name(pid).lower()
            if pname in BROWSER_PROCESS_NAMES:
                if hwnd == fg:
                    found.insert(0, int(hwnd))
                else:
                    found.append(int(hwnd))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_cb, None)
    return found[0] if found else 0


def _focus_hwnd(hwnd: int) -> None:
    import time
    import win32con
    import win32gui

    if not hwnd:
        return
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.09)
    except Exception:
        pass


def execute_browser_tab(tab_action: str) -> str:
    """Perform a tab action inside the SAME existing browser window (opens browser if none exists)."""
    if sys.platform != "win32":
        raise RuntimeError(f"browser_tab not implemented on {sys.platform}.")
    VK_CONTROL = 0x11
    VK_SHIFT = 0x10
    VK_TAB = 0x09
    VK_T = 0x54
    VK_W = 0x57

    hwnd = _find_open_browser_hwnd()
    if not hwnd:
        if tab_action == "new_tab":
            execute_open_app("chrome")
            return "Opened browser with a new tab."
        return "No open browser window found."

    _focus_hwnd(hwnd)
    if tab_action == "new_tab":
        _send_chord([VK_CONTROL, VK_T])
        return "Opened a new tab in the same browser window."
    if tab_action == "close_tab":
        _send_chord([VK_CONTROL, VK_W])
        return "Closed the active tab."
    if tab_action == "reopen_tab":
        _send_chord([VK_CONTROL, VK_SHIFT, VK_T])
        return "Reopened the last closed tab."
    if tab_action == "next_tab":
        _send_chord([VK_CONTROL, VK_TAB])
        return "Switched to the next tab."
    if tab_action == "prev_tab":
        _send_chord([VK_CONTROL, VK_SHIFT, VK_TAB])
        return "Switched to the previous tab."
    raise ValueError(f"Unknown tab_action: {tab_action}")


def execute_open_path(path_str: str, *, new_window: bool = False) -> str:
    """Open a verified folder or non-executable file.

    For folders on Windows, REUSES an existing File Explorer window via Shell.Application
    COM `Navigate()` by default — only opens a new window if none exists or `new_window=True`.
    """
    ok, p, err = is_safe_open_path(path_str)
    if not ok or p is None:
        raise ValueError(err)
    if sys.platform == "win32":
        if p.is_dir():
            if not new_window:
                try:
                    import pythoncom
                    import win32com.client
                    import win32gui

                    pythoncom.CoInitialize()
                    try:
                        shell = win32com.client.Dispatch("Shell.Application")
                        fg = int(win32gui.GetForegroundWindow())
                        chosen = None
                        for win in shell.Windows():
                            try:
                                hwnd = int(win.HWND)
                                cls = win32gui.GetClassName(hwnd)
                                if cls != "CabinetWClass":
                                    continue
                                if hwnd == fg:
                                    chosen = win
                                    break
                                if chosen is None:
                                    chosen = win
                            except Exception:
                                continue
                        if chosen is not None:
                            chosen.Navigate(str(p))
                            _focus_hwnd(int(chosen.HWND))
                            return f"Opened {p.name or str(p)} in the same File Explorer window."
                    finally:
                        pythoncom.CoUninitialize()
                except Exception:
                    pass
            subprocess.Popen(["explorer.exe", str(p)], close_fds=True)
            return f"Opened {p.name or str(p)}."
        os.startfile(str(p))  # type: ignore[attr-defined]
        return f"Opened {p.name or str(p)}."
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
        return f"Opened {p.name or str(p)}."
    raise RuntimeError(f"Open path not implemented on {sys.platform}.")


def execute_open_url(url: str, *, new_window: bool = False) -> str:
    """Open a validated http/https URL — reuses existing browser window via new tab by default."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only validated http/https URLs may be opened.")

    if sys.platform == "win32" and not new_window:
        hwnd = _find_open_browser_hwnd()
        if hwnd:
            try:
                import time
                import win32clipboard

                _focus_hwnd(hwnd)
                _send_chord([0x11, 0x54])  # Ctrl+T (new tab in SAME window)
                time.sleep(0.08)
                # Copy URL to clipboard temporarily and Ctrl+V -> Enter (fast & reliable)
                old_clip = None
                try:
                    win32clipboard.OpenClipboard()
                    try:
                        old_clip = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
                    except Exception:
                        old_clip = None
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardText(url, win32clipboard.CF_UNICODETEXT)
                finally:
                    win32clipboard.CloseClipboard()
                _send_chord([0x11, 0x56])  # Ctrl+V
                time.sleep(0.04)
                _send_chord([0x0D])  # Enter
                # Restore previous clipboard if any
                if old_clip is not None:
                    try:
                        time.sleep(0.12)
                        win32clipboard.OpenClipboard()
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardText(old_clip, win32clipboard.CF_UNICODETEXT)
                    except Exception:
                        pass
                    finally:
                        try:
                            win32clipboard.CloseClipboard()
                        except Exception:
                            pass
                return "Opened in a new tab in the same browser window."
            except Exception:
                pass

    browsers = detect_installed_browsers()
    preferred = browsers[0][1] if browsers else None
    open_url_in_browser(url, preferred_exe=preferred)
    bname = browsers[0][0] if browsers else "browser"
    return f"Opened URL in {bname}."
