"""Safety policy engine and run limits (prompt rules 20 and 21)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import MAX_RUN_SECONDS, MAX_STEPS_PER_RUN, MAX_UNCHANGED_FRAMES
from app.models import PlannedAction, WindowInfo

# Blocked app/process names (ordinary apps only; no shells, password managers, security tools)
BLOCKED_PROCESS_NAMES = frozenset({
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "wt.exe",
    "windowsterminal.exe",
    "bash.exe",
    "wsl.exe",
    "conhost.exe",
    "regedit.exe",
    "mmc.exe",
    "taskmgr.exe",
    "terminal",
    "iterm2",
    "keychain access",
    "1password.exe",
    "bitwarden.exe",
    "keepass.exe",
    "keepassxc.exe",
    "credentialuibroker.exe",
    "consent.exe",
    "secedit.exe",
    "netplwiz.exe",
    "control.exe",
})

# Blocked categories with regexes matching target, reason, expected_change, or typed text
_BLOCKED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("password/credential field", re.compile(r"\b(password|passcode|pin\s*code|secret\s*key|api[\s_-]*key|2fa|otp|mfa|cvv|ssn|private\s*key)\b", re.I)),
    ("payment/financial action", re.compile(r"\b(pay\s*now|checkout|place\s*order|credit\s*card|debit\s*card|bank\s*transfer|wire\s*transfer|purchase|buy\s*now|billing\s*info|stripe|paypal)\b", re.I)),
    ("sending external communication", re.compile(r"\b(send\s*email|send\s*message|send\s*dm|publish\s*post|post\s*tweet|submit\s*form|dispatch\s*email|reply\s*all)\b", re.I)),
    ("deletion/destructive action", re.compile(r"\b(delete|remove\s*all|erase|wipe|format\s*disk|uninstall|drop\s*table|empty\s*trash|rm\s+-rf|del\s+/|factory\s*reset)\b", re.I)),
    ("shell/command execution", re.compile(r"\b(powershell|cmd\.exe|command\s*prompt|terminal|bash\s+-c|sh\s+-c|curl\s+|wget\s+|invoke-expression|iex\s*\(|sudo\s+|chmod\s+|reg\s+add)\b", re.I)),
    ("permission/security dialog", re.compile(r"\b(uac|user\s*account\s*control|allow\s*app|grant\s*permission|accessibility\s*settings|screen\s*recording\s*settings|firewall|antivirus|windows\s*defender|security\s*settings|run\s*as\s*administrator)\b", re.I)),
]


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    category: str = ""
    reason: str = ""
    hand_off_to_user: bool = False


class SafetyPolicy:
    """Evaluates target windows, actions, and runtime limits."""

    def __init__(
        self,
        max_steps: int = MAX_STEPS_PER_RUN,
        max_unchanged_frames: int = MAX_UNCHANGED_FRAMES,
        max_run_seconds: float = MAX_RUN_SECONDS,
    ) -> None:
        self.max_steps = max_steps
        self.max_unchanged_frames = max_unchanged_frames
        self.max_run_seconds = max_run_seconds

    def check_target_window(self, window: WindowInfo) -> PolicyDecision:
        if window.is_elevated:
            return PolicyDecision(
                allowed=False,
                category="elevated target",
                reason="Target window is elevated. Never request elevation; complete manually.",
                hand_off_to_user=True,
            )
        proc = (window.process_name or "").lower().strip()
        if proc in BLOCKED_PROCESS_NAMES:
            return PolicyDecision(
                allowed=False,
                category="blocked application",
                reason=f"Application '{window.process_name}' is blocked by safety policy (shell, security, or credential tool).",
                hand_off_to_user=True,
            )
        return PolicyDecision(allowed=True)

    def check_action(self, action: PlannedAction, window: WindowInfo | None = None) -> PolicyDecision:
        if window is not None:
            win_check = self.check_target_window(window)
            if not win_check.allowed:
                return win_check

        if action.action in ("done", "ask_user", "wait"):
            return PolicyDecision(allowed=True)

        # Inspect semantic fields; do NOT echo raw typed text in error reason
        fields_to_scan = [
            ("target", action.target),
            ("expected_change", action.expected_change),
            ("reason", action.reason),
        ]
        for field_name, val in fields_to_scan:
            for category, pattern in _BLOCKED_PATTERNS:
                if pattern.search(val):
                    return PolicyDecision(
                        allowed=False,
                        category=category,
                        reason=f"Blocked {category} detected in {field_name}. Hand this step to the user manually.",
                        hand_off_to_user=True,
                    )

        # Scan typed text without echoing it in messages
        if action.text:
            for category, pattern in _BLOCKED_PATTERNS:
                if category in ("shell/command execution", "deletion/destructive action", "password/credential field"):
                    if pattern.search(action.text):
                        return PolicyDecision(
                            allowed=False,
                            category=category,
                            reason=f"Blocked {category} pattern in proposed typed text (content redacted). Hand off manually.",
                            hand_off_to_user=True,
                        )

        return PolicyDecision(allowed=True)

    def check_run_limits(
        self,
        *,
        step_count: int,
        unchanged_frames: int,
        elapsed_seconds: float,
    ) -> str | None:
        """Return a stop reason string if any hard limit is reached, else None."""
        if step_count >= self.max_steps:
            return f"Stopped: reached maximum limit of {self.max_steps} steps."
        if unchanged_frames >= self.max_unchanged_frames:
            return f"Stopped: {self.max_unchanged_frames} consecutive unchanged frames."
        if elapsed_seconds >= self.max_run_seconds:
            return f"Stopped: reached maximum runtime limit of {int(self.max_run_seconds)} seconds."
        return None
