"""Gemini Live API bridge foundation using google-genai (v1beta bidirectional streaming).

Exclusive provider rule: uses Google Gemini exclusively — zero provider switching.
Supports checking whether a selected model supports Live bidirectional audio/video streaming
and builds the official LiveConnectConfig when Live mode is invoked.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.gemini_client import GeminiUnavailableError

try:
    from google import genai
    from google.genai import types
except Exception:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]


def is_live_capable_model(model_id: str | None) -> bool:
    """Return True if the selected Gemini model identifier supports bidirectional Live streaming."""
    if not model_id:
        return False
    low = model_id.lower()
    return "gemini" in low and ("live" in low or "native-audio" in low)


@dataclass(frozen=True)
class LiveSessionStatus:
    supported: bool
    sdk_ready: bool
    model_id: str | None
    detail: str


class GeminiLiveBridge:
    """Encapsulates Gemini Live API capability inspection and connection setup."""

    def inspect(self, model_id: str | None) -> LiveSessionStatus:
        sdk_ready = bool(
            genai is not None
            and types is not None
            and hasattr(types, "LiveConnectConfig")
        )
        if not sdk_ready:
            return LiveSessionStatus(
                supported=False,
                sdk_ready=False,
                model_id=model_id,
                detail="Installed google-genai SDK lacks LiveConnectConfig. Using fast structured generate_content loop.",
            )
        if not model_id:
            return LiveSessionStatus(
                supported=False,
                sdk_ready=True,
                model_id=None,
                detail="Select a Gemini model to check Live streaming support.",
            )
        if is_live_capable_model(model_id):
            return LiveSessionStatus(
                supported=True,
                sdk_ready=True,
                model_id=model_id,
                detail=f"Model '{model_id}' supports Gemini Live API (v1beta bidirectional audio/video).",
            )
        return LiveSessionStatus(
            supported=False,
            sdk_ready=True,
            model_id=model_id,
            detail=(
                f"Model '{model_id}' uses rapid frame-by-frame Gemini generate_content mode. "
                "Pick a Gemini Live model for bidirectional audio/video streaming."
            ),
        )

    def create_live_client(self, api_key: str | None):
        if not api_key:
            raise GeminiUnavailableError(
                "No Gemini API key configured. Add your key in Permissions & Gemini.",
                category="missing_key",
            )
        if genai is None:
            raise GeminiUnavailableError("google-genai SDK unavailable.", category="missing_sdk")
        return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
