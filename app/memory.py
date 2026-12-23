"""Local persistent assistant memory stored strictly on-device (never committed or logged).

Saves user preferences, standing instructions, learned folder/URL aliases, and one-time
session trust preference under user app data. Automatically scrubs any secrets before writing.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config import get_app_data_dir
from app.redaction import redact_secrets

MAX_INSTRUCTIONS = 30
MAX_ALIASES = 50
MAX_HISTORY = 40


@dataclass
class MemoryData:
    instructions: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    recent_commands: list[dict[str, str]] = field(default_factory=list)
    preferred_browser: str = "Google Chrome"
    session_trust_saved: bool = False
    updated_at: float = 0.0


class LocalMemoryStore:
    """Strictly local JSON memory store with automatic secret scrubbing."""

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
                self.data = MemoryData(
                    instructions=[redact_secrets(str(x))[:240] for x in raw.get("instructions", [])][-MAX_INSTRUCTIONS:],
                    aliases={
                        str(k).lower().strip()[:60]: redact_secrets(str(v))[:300]
                        for k, v in dict(raw.get("aliases", {})).items()
                    },
                    recent_commands=list(raw.get("recent_commands", []))[-MAX_HISTORY:],
                    preferred_browser=str(raw.get("preferred_browser", "Google Chrome"))[:40],
                    session_trust_saved=bool(raw.get("session_trust_saved", False)),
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

    def add_instruction(self, note: str) -> str:
        clean = redact_secrets((note or "").strip())[:240]
        if not clean:
            return ""
        if clean not in self.data.instructions:
            self.data.instructions.append(clean)
            self.data.instructions = self.data.instructions[-MAX_INSTRUCTIONS:]
            self.save()
        return clean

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

    def record_command(self, command: str, outcome: str) -> None:
        self.data.recent_commands.append({
            "command": redact_secrets(command.strip())[:160],
            "outcome": redact_secrets(outcome.strip())[:160],
        })
        self.data.recent_commands = self.data.recent_commands[-MAX_HISTORY:]
        self.save()

    def format_prompt_context(self) -> str:
        """Build concise safe context appended to Gemini prompts."""
        parts: list[str] = []
        if self.data.preferred_browser:
            parts.append(f"Preferred browser: {self.data.preferred_browser}")
        if self.data.instructions:
            parts.append("User standing instructions:\n" + "\n".join(f"- {x}" for x in self.data.instructions[-10:]))
        if self.data.aliases:
            items = list(self.data.aliases.items())[-12:]
            parts.append("User shortcuts:\n" + "\n".join(f"- {k} -> {v}" for k, v in items))
        return "\n".join(parts)

    def clear(self) -> None:
        self.data = MemoryData()
        try:
            if self.path.exists():
                self.path.unlink()
        except Exception:
            pass
