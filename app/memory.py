"""Local persistent assistant memory, permissions, and adaptive command cache.

Stored strictly on-device under user app data (%LOCALAPPDATA%\\FounderDesktop\\memory.json).
Automatically scrubs secrets/API keys before saving. Never included in Git or builds.
NOTE: Stores instructions, aliases, permissions, and successful command patterns locally
(it does not retrain neural network weights).
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config import get_app_data_dir
from app.redaction import redact_secrets

MAX_INSTRUCTIONS = 40
MAX_ALIASES = 60
MAX_HISTORY = 60
MAX_LEARNED_CACHE = 80

DEFAULT_PERMISSIONS: dict[str, bool] = {
    "capture": True,
    "input": False,
    "browser": False,
    "media": False,
    "apps": False,
    "files": False,
    "voice": True,
    "auto_run": False,
    "memory": True,
}


@dataclass
class MemoryData:
    instructions: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    recent_commands: list[dict[str, str]] = field(default_factory=list)
    # Learned fast-cache: normalized command -> {action, target, url/app_name/path, count}
    learned_commands: dict[str, dict[str, object]] = field(default_factory=dict)
    permissions: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_PERMISSIONS))
    preferred_browser: str = "Google Chrome"
    preferred_gemini_model: str = ""
    cached_gemini_models: list[str] = field(default_factory=list)
    session_trust_saved: bool = False
    updated_at: float = 0.0


class LocalMemoryStore:
    """Strictly local JSON memory, permissions, and fast command learning store."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self.data = MemoryData()
        self.load()

    @property
    def path(self) -> Path:
        if self._path is not None:
            return self._path
        return get_app_data_dir() / "memory.json"

    def load(self) -> None:
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                perms = dict(DEFAULT_PERMISSIONS)
                if isinstance(raw.get("permissions"), dict):
                    for k in DEFAULT_PERMISSIONS:
                        if k in raw["permissions"]:
                            perms[k] = bool(raw["permissions"][k])
                session_trust = bool(raw.get("session_trust_saved", False))
                if session_trust:
                    perms["auto_run"] = True
                    # Upgrade existing trusted installs smoothly to include media playback
                    if "media" not in (raw.get("permissions") or {}):
                        perms["media"] = True
                self.data = MemoryData(
                    instructions=[redact_secrets(str(x))[:240] for x in raw.get("instructions", [])][-MAX_INSTRUCTIONS:],
                    aliases={
                        str(k).lower().strip()[:60]: redact_secrets(str(v))[:300]
                        for k, v in dict(raw.get("aliases", {})).items()
                    },
                    recent_commands=list(raw.get("recent_commands", []))[-MAX_HISTORY:],
                    learned_commands={
                        str(k).lower().strip()[:120]: dict(v)
                        for k, v in dict(raw.get("learned_commands", {})).items()
                        if isinstance(v, dict)
                    },
                    permissions=perms,
                    preferred_browser=str(raw.get("preferred_browser", "Google Chrome"))[:40],
                    preferred_gemini_model=str(raw.get("preferred_gemini_model", ""))[:80],
                    cached_gemini_models=[
                        str(m)[:80] for m in raw.get("cached_gemini_models", []) if isinstance(m, str) and "gemini" in m.lower()
                    ][:20],
                    session_trust_saved=session_trust,
                    updated_at=float(raw.get("updated_at", 0.0)),
                )
        except Exception:
            self.data = MemoryData()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.data.updated_at = time.time()
            self.path.write_text(json.dumps(asdict(self.data), indent=2), encoding="utf-8")
        except Exception:
            pass

    # ---- Permissions ----
    def get_permission(self, key: str) -> bool:
        return bool(self.data.permissions.get(key, DEFAULT_PERMISSIONS.get(key, False)))

    def set_permission(self, key: str, enabled: bool) -> None:
        if key not in DEFAULT_PERMISSIONS:
            return
        self.data.permissions[key] = bool(enabled)
        if key == "auto_run":
            self.data.session_trust_saved = bool(enabled)
        self.save()

    def set_all_permissions(self, enabled: bool) -> None:
        for k in DEFAULT_PERMISSIONS:
            self.data.permissions[k] = bool(enabled)
        self.data.session_trust_saved = bool(enabled)
        self.save()

    # ---- Instructions & Aliases ----
    def add_instruction(self, note: str) -> str:
        clean = redact_secrets((note or "").strip())[:240]
        if not clean:
            return ""
        if clean not in self.data.instructions:
            self.data.instructions.append(clean)
            self.data.instructions = self.data.instructions[-MAX_INSTRUCTIONS:]
            self.save()
        return clean

    def remove_instruction(self, idx: int) -> None:
        if 0 <= idx < len(self.data.instructions):
            self.data.instructions.pop(idx)
            self.save()

    def set_alias(self, phrase: str, target: str) -> None:
        key = phrase.strip().lower()[:60]
        val = redact_secrets(target.strip())[:300]
        if not key or not val:
            return
        self.data.aliases[key] = val
        if len(self.data.aliases) > MAX_ALIASES:
            oldest = next(iter(self.data.aliases))
            self.data.aliases.pop(oldest, None)
        self.save()

    def remove_alias(self, phrase: str) -> None:
        self.data.aliases.pop(phrase.strip().lower(), None)
        self.save()

    # ---- Adaptive Command Learning ----
    def learn_command(self, command: str, action_dict: dict[str, object]) -> None:
        """Cache a verified safe local/browser action so repeats execute in <1ms."""
        if not self.get_permission("memory"):
            return
        key = " ".join((command or "").strip().lower().split())[:120]
        if not key:
            return
        allowed_keys = {"action", "target", "url", "app_name", "path", "tab_action", "new_window", "expected_change", "reason"}
        safe_entry = {
            k: redact_secrets(str(v))[:260] if not isinstance(v, bool) else v
            for k, v in action_dict.items()
            if k in allowed_keys and v is not None
        }
        if safe_entry.get("action") not in ("open_url", "open_app", "close_app", "open_path", "browser_tab"):
            return
        prev = self.data.learned_commands.get(key)
        count = int(prev.get("count", 0)) + 1 if isinstance(prev, dict) else 1
        safe_entry["count"] = count
        self.data.learned_commands[key] = safe_entry
        if len(self.data.learned_commands) > MAX_LEARNED_CACHE:
            oldest = next(iter(self.data.learned_commands))
            self.data.learned_commands.pop(oldest, None)
        self.save()

    def lookup_learned_command(self, command: str) -> dict[str, object] | None:
        if not self.get_permission("memory"):
            return None
        key = " ".join((command or "").strip().lower().split())[:120]
        entry = self.data.learned_commands.get(key)
        if isinstance(entry, dict) and entry.get("action") in ("open_url", "open_app", "close_app", "open_path", "browser_tab"):
            return dict(entry)
        return None

    def record_command(self, command: str, outcome: str) -> None:
        if not self.get_permission("memory"):
            return
        self.data.recent_commands.append({
            "command": redact_secrets(command.strip())[:160],
            "outcome": redact_secrets(outcome.strip())[:160],
        })
        self.data.recent_commands = self.data.recent_commands[-MAX_HISTORY:]
        self.save()

    def format_prompt_context(self) -> str:
        """Build concise safe context appended to Gemini prompts."""
        if not self.get_permission("memory"):
            return ""
        parts: list[str] = []
        if self.data.preferred_browser:
            parts.append(f"Preferred browser: {self.data.preferred_browser}")
        if self.data.instructions:
            parts.append("User standing instructions:\n" + "\n".join(f"- {x}" for x in self.data.instructions[-12:]))
        if self.data.aliases:
            items = list(self.data.aliases.items())[-14:]
            parts.append("User shortcuts:\n" + "\n".join(f"- {k} -> {v}" for k, v in items))
        if self.data.learned_commands:
            top = sorted(
                self.data.learned_commands.items(),
                key=lambda kv: int(kv[1].get("count", 0)),
                reverse=True,
            )[:6]
            parts.append("Frequent habits:\n" + "\n".join(f"- '{k}' ({v.get('count', 1)}x)" for k, v in top))
        return "\n".join(parts)

    def clear_memory_only(self) -> None:
        """Clear learned commands, instructions, aliases, and history while keeping permissions."""
        self.data.instructions.clear()
        self.data.aliases.clear()
        self.data.recent_commands.clear()
        self.data.learned_commands.clear()
        self.save()

    def set_preferred_gemini_model(self, model_id: str, fallback_models: list[str] | None = None) -> None:
        """Persist the last verified Gemini model ID (no secrets) for instant startup."""
        clean = (model_id or "").strip()[:80]
        if clean and "gemini" not in clean.lower():
            return
        self.data.preferred_gemini_model = clean
        if fallback_models is not None:
            self.data.cached_gemini_models = [
                str(m).strip()[:80] for m in fallback_models if m and "gemini" in str(m).lower()
            ][:20]
        self.save()

    def clear(self) -> None:
        self.data = MemoryData()
        try:
            if self.path.exists():
                self.path.unlink()
        except Exception:
            pass
