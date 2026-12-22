"""Native credential storage via keyring (Windows Credential Manager / macOS Keychain) with memory-only fallback."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import KEYRING_ACCOUNT, KEYRING_SERVICE

try:
    import keyring
    from keyring.errors import KeyringError, NoKeyringError
except Exception:  # pragma: no cover
    keyring = None  # type: ignore[assignment]
    KeyringError = Exception  # type: ignore[assignment,misc]
    NoKeyringError = Exception  # type: ignore[assignment,misc]


@dataclass(frozen=True)
class KeyStorageInfo:
    backend_name: str
    is_persistent_secure: bool
    detail: str


class CredentialStore:
    """Stores the Gemini API key in OS secure storage or memory only. Never logs key values."""

    def __init__(self, service: str = KEYRING_SERVICE, account: str = KEYRING_ACCOUNT) -> None:
        self._service = service
        self._account = account
        self._memory_key: str | None = None
        self._memory_only_forced: bool = False

    def inspect_backend(self) -> KeyStorageInfo:
        if keyring is None:
            return KeyStorageInfo(
                backend_name="Memory only (keyring unavailable)",
                is_persistent_secure=False,
                detail="keyring package could not be imported; keys stay in memory only.",
            )
        try:
            kr = keyring.get_keyring()
            name = f"{kr.__class__.__module__}.{kr.__class__.__name__}"
            lowered = name.lower()
            is_secure = (
                "fail" not in lowered
                and "null" not in lowered
                and "plaintext" not in lowered
                and (
                    "winvault" in lowered
                    or "macos" in lowered
                    or "keychain" in lowered
                    or "chainer" in lowered
                )
            )
            # If ChainerKeyring, inspect primary priority backend
            if "chainer" in lowered and getattr(kr, "backends", None):
                top = kr.backends[0]
                top_name = f"{top.__class__.__module__}.{top.__class__.__name__}"
                top_low = top_name.lower()
                is_secure = "winvault" in top_low or "macos" in top_low or "keychain" in top_low
                name = top_name
            if is_secure:
                return KeyStorageInfo(
                    backend_name=name,
                    is_persistent_secure=True,
                    detail="OS native credential vault verified.",
                )
            return KeyStorageInfo(
                backend_name=name,
                is_persistent_secure=False,
                detail="No verified OS vault backend active; memory-only storage recommended.",
            )
        except Exception as exc:
            return KeyStorageInfo(
                backend_name="Unavailable",
                is_persistent_secure=False,
                detail=f"Keyring backend probe failed ({type(exc).__name__}); using memory only.",
            )

    def set_key(self, api_key: str, *, memory_only: bool = False) -> str:
        """Save the Gemini API key. Returns storage mode description (never the key)."""
        cleaned = (api_key or "").strip()
        if not cleaned:
            raise ValueError("API key must not be empty.")
        self._memory_key = cleaned
        self._memory_only_forced = memory_only

        if memory_only:
            return "memory-only"

        info = self.inspect_backend()
        if not info.is_persistent_secure or keyring is None:
            self._memory_only_forced = True
            return "memory-only (OS vault unavailable)"

        try:
            keyring.set_password(self._service, self._account, cleaned)
            return f"keyring ({info.backend_name})"
        except (KeyringError, NoKeyringError, Exception):
            self._memory_only_forced = True
            return "memory-only (vault write failed)"

    def get_key(self) -> str | None:
        if self._memory_key:
            return self._memory_key
        if self._memory_only_forced or keyring is None:
            return None
        info = self.inspect_backend()
        if not info.is_persistent_secure:
            return None
        try:
            val = keyring.get_password(self._service, self._account)
            if val:
                self._memory_key = val
                return val
        except (KeyringError, NoKeyringError, Exception):
            return None
        return None

    def has_key(self) -> bool:
        return bool(self.get_key())

    def clear_key(self) -> None:
        self._memory_key = None
        if keyring is not None:
            info = self.inspect_backend()
            if info.is_persistent_secure:
                try:
                    keyring.delete_password(self._service, self._account)
                except Exception:
                    pass
