"""Strict Pydantic models and response contracts for Gemini planning and verification.

Supports both classic safe actions and Skydive-style collaboration primitives
(`highlight`, `double_click`, allowlisted `press_key`).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import MAX_SCROLL_DELTA, MAX_TYPE_TEXT_LENGTH

ActionType = Literal[
    "click",
    "double_click",
    "type_text",
    "press_key",
    "scroll",
    "highlight",
    "open_url",
    "open_app",
    "close_app",
    "open_path",
    "browser_tab",
    "wait",
    "done",
    "ask_user",
]
OperatingMode = Literal["preview", "guide", "approve", "auto"]
VerificationStatus = Literal["passed", "failed", "uncertain"]
ApprovalDecision = Literal[
    "approved_once",
    "auto_approved",
    "guided_only",
    "rejected",
    "cancelled",
    "blocked",
    "expired",
    "invalidated",
    "none",
]
PermissionState = Literal["granted", "denied", "unavailable", "preview_only", "error"]

# Safe, allowlisted single navigation keys (no OS/shell combos like Alt+F4 or Win+R)
ALLOWED_SAFE_KEYS = frozenset({
    "enter",
    "tab",
    "escape",
    "backspace",
    "space",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PlannedAction(BaseModel):
    """Strict single-step action contract enforced on every Gemini response."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    action: ActionType
    target: str = Field(min_length=1, max_length=160)
    expected_change: str = Field(min_length=1, max_length=240)
    reason: str = Field(min_length=1, max_length=240)
    x: float | None = None
    y: float | None = None
    text: str | None = None
    key: str | None = None
    url: str | None = None
    app_name: str | None = None
    path: str | None = None
    new_window: bool | None = None
    tab_action: str | None = None
    scroll_delta: int | None = None
    box_w: float | None = None
    box_h: float | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from urllib.parse import urlparse

        cleaned = value.strip()
        if len(cleaned) < 8 or len(cleaned) > 500:
            raise ValueError("URL must be between 8 and 500 characters.")
        if any(ord(ch) < 32 or ch in (" ", '"', "'", "`", ";", "|", "&", "\n", "\r") for ch in cleaned):
            raise ValueError("URL contains disallowed characters or whitespace.")
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError("Only http:// and https:// URLs are permitted.")
        if not parsed.netloc or "." not in parsed.netloc and parsed.netloc.lower() != "localhost":
            raise ValueError("URL must include a valid hostname.")
        return cleaned

    @field_validator("x", "y", "box_w", "box_h")
    @classmethod
    def validate_coord(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("Coordinates and sizes must be finite numbers.")
        if value < 0.0 or value > 1.0:
            raise ValueError("Coordinates and sizes must be within [0.0, 1.0].")
        return float(value)

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in ALLOWED_SAFE_KEYS:
            raise ValueError(
                f"Disallowed key '{value}'. Allowed safe keys: {', '.join(sorted(ALLOWED_SAFE_KEYS))}."
            )
        return normalized

    @field_validator("scroll_delta")
    @classmethod
    def validate_scroll_delta(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("scroll_delta must be an integer, not a boolean.")
        if value == 0 or abs(value) > MAX_SCROLL_DELTA:
            raise ValueError(
                f"scroll_delta must be a non-zero integer in [{-MAX_SCROLL_DELTA}, {MAX_SCROLL_DELTA}]."
            )
        return int(value)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) == 0 or len(value) > MAX_TYPE_TEXT_LENGTH:
            raise ValueError(f"text must be between 1 and {MAX_TYPE_TEXT_LENGTH} characters.")
        for ch in value:
            code = ord(ch)
            if code < 32 and ch not in ("\n", "\t"):
                raise ValueError("text contains disallowed control characters.")
            if code == 127:
                raise ValueError("text contains disallowed DEL control character.")
        return value

    @model_validator(mode="after")
    def validate_action_fields(self) -> "PlannedAction":
        if self.action in ("click", "double_click"):
            if self.x is None or self.y is None:
                raise ValueError(f"{self.action} requires both x and y in [0.0, 1.0].")
            if any(v is not None for v in (self.text, self.scroll_delta, self.key, self.box_w, self.box_h)):
                raise ValueError(f"{self.action} must not include text, key, scroll_delta, or box dimensions.")
        elif self.action == "highlight":
            if self.x is None or self.y is None:
                raise ValueError("highlight requires x and y in [0.0, 1.0].")
            if any(v is not None for v in (self.text, self.scroll_delta, self.key)):
                raise ValueError("highlight must not include text, key, or scroll_delta.")
        elif self.action == "type_text":
            if self.text is None:
                raise ValueError("type_text requires bounded text.")
            if any(v is not None for v in (self.x, self.y, self.scroll_delta, self.key, self.box_w, self.box_h)):
                raise ValueError("type_text must not include coordinates, key, or scroll_delta.")
        elif self.action == "press_key":
            if self.key is None:
                raise ValueError("press_key requires an allowlisted safe key.")
            if any(v is not None for v in (self.x, self.y, self.text, self.scroll_delta, self.box_w, self.box_h)):
                raise ValueError("press_key must not include coordinates, text, or scroll_delta.")
        elif self.action == "open_url":
            if self.url is None:
                raise ValueError("open_url requires a validated http/https url.")
            if any(v is not None for v in (self.x, self.y, self.text, self.key, self.app_name, self.path, self.tab_action, self.scroll_delta, self.box_w, self.box_h)):
                raise ValueError("open_url must only include url (and optional new_window).")
        elif self.action == "browser_tab":
            if self.tab_action not in ("new_tab", "close_tab", "reopen_tab", "next_tab", "prev_tab"):
                raise ValueError("browser_tab requires tab_action in new_tab|close_tab|reopen_tab|next_tab|prev_tab.")
            if any(v is not None for v in (self.x, self.y, self.text, self.key, self.url, self.app_name, self.path, self.new_window, self.scroll_delta, self.box_w, self.box_h)):
                raise ValueError("browser_tab must only include tab_action.")
        elif self.action in ("open_app", "close_app"):
            if not self.app_name:
                raise ValueError(f"{self.action} requires app_name.")
            if any(v is not None for v in (self.x, self.y, self.text, self.key, self.url, self.path, self.new_window, self.tab_action, self.scroll_delta, self.box_w, self.box_h)):
                raise ValueError(f"{self.action} must only include app_name.")
        elif self.action == "open_path":
            if not self.path:
                raise ValueError("open_path requires path.")
            if any(v is not None for v in (self.x, self.y, self.text, self.key, self.url, self.app_name, self.tab_action, self.scroll_delta, self.box_w, self.box_h)):
                raise ValueError("open_path must only include path (and optional new_window).")
        elif self.action == "scroll":
            if self.scroll_delta is None:
                raise ValueError("scroll requires a small signed scroll_delta.")
            if any(v is not None for v in (self.text, self.key, self.url, self.app_name, self.path, self.new_window, self.tab_action, self.box_w, self.box_h)):
                raise ValueError("scroll must not include text, key, url, app_name, path, or box dimensions.")
            if (self.x is None) != (self.y is None):
                raise ValueError("scroll must provide both x and y, or neither.")
        elif self.action in ("wait", "done", "ask_user"):
            if any(
                v is not None
                for v in (self.x, self.y, self.text, self.key, self.url, self.app_name, self.path, self.new_window, self.tab_action, self.scroll_delta, self.box_w, self.box_h)
            ):
                raise ValueError(f"{self.action} must not include coordinates, text, key, url, app_name, path, or scroll_delta.")
        return self


class GeminiActionSchema(BaseModel):
    """JSON schema helper sent to Gemini for structured output.

    NOTE: Do NOT set extra='forbid' here — Gemini's response_schema API rejects
    JSON Schema 'additionalProperties'. Strict extra-field rejection runs locally
    inside PlannedAction after parsing Gemini's response.
    """

    action: ActionType
    target: str = Field(description="Short name of the visible UI element to act on or highlight.")
    expected_change: str = Field(description="Visible change expected after this single step.")
    reason: str = Field(description="Short user-facing rationale for this step.")
    x: float | None = Field(default=None, description="Normalized [0,1] X coordinate for click/double_click/highlight/scroll.")
    y: float | None = Field(default=None, description="Normalized [0,1] Y coordinate for click/double_click/highlight/scroll.")
    text: str | None = Field(default=None, description="Exact bounded text to enter for type_text.")
    key: str | None = Field(default=None, description="Allowlisted single key for press_key (enter, tab, escape, backspace, space, arrows).")
    url: str | None = Field(default=None, description="Safe http:// or https:// URL for open_url.")
    app_name: str | None = Field(default=None, description="Allowlisted ordinary app name for open_app/close_app (chrome, edge, explorer, notepad, calculator, paint, vscode, settings).")
    path: str | None = Field(default=None, description="Existing safe folder or non-executable file path for open_path.")
    new_window: bool | None = Field(default=None, description="Set true ONLY if the user explicitly asked for a new window; defaults to reusing the same window.")
    tab_action: str | None = Field(default=None, description="For browser_tab: new_tab, close_tab, reopen_tab, next_tab, or prev_tab.")
    scroll_delta: int | None = Field(default=None, description="Small signed integer scroll notches (-10..10).")
    box_w: float | None = Field(default=None, description="Optional normalized [0,1] highlight box width.")
    box_h: float | None = Field(default=None, description="Optional normalized [0,1] highlight box height.")


class VerificationResponse(BaseModel):
    """Structured result returned by Gemini or deterministic verifier."""

    status: VerificationStatus
    evidence: str = Field(min_length=1, max_length=400)
    reason: str = Field(min_length=1, max_length=240)


class ProbeSchema(BaseModel):
    """Tiny schema used to verify a selected Gemini model supports image + JSON output."""

    dominant_color: str = Field(min_length=1, max_length=40)
    has_shape: bool


class VoiceCommandSchema(BaseModel):
    """Schema for Gemini voice transcription + spoken reply + language + optional desktop task intent."""

    transcript: str = Field(description="Exact words spoken by the user (in original language: Telugu, English, or mixed).")
    english_command: str = Field(
        default="",
        description="Concise English equivalent of the command for fast local routing (e.g., 'close chrome').",
    )
    language: str = Field(default="en", description="Detected language code: 'en', 'te' (Telugu), or 'mixed'.")
    reply: str = Field(description="Short friendly spoken reply (1 sentence, under 20 words) in the user's language.")
    is_desktop_action: bool = Field(
        description="True if the user wants an action performed on a window/screen, False if just chatting/asking."
    )


def parse_planned_action(raw: str | dict[str, Any]) -> PlannedAction:
    """Parse and strictly validate a single PlannedAction JSON payload."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON from Gemini: {exc}") from exc
    else:
        data = raw

    if isinstance(data, list):
        raise ValueError("Multiple actions are rejected; expected a single JSON object.")
    if not isinstance(data, dict):
        raise ValueError("Expected a single JSON object matching the action contract.")

    for forbidden_key in ("actions", "steps", "commands", "plan", "batch"):
        if forbidden_key in data:
            raise ValueError(f"Multi-action or command key '{forbidden_key}' is rejected.")

    return PlannedAction.model_validate(data)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0


@dataclass(frozen=True)
class CropRect:
    """Crop rectangle in pixels relative to the captured client image."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    process_id: int
    process_name: str
    title: str
    sanitized_label: str
    client_rect_screen: Rect
    dpi_scale: float = 1.0
    is_elevated: bool = False
    is_practice_window: bool = False


@dataclass(frozen=True)
class CaptureGeometry:
    client_origin_x: int
    client_origin_y: int
    client_width_logical: int
    client_height_logical: int
    image_width_px: int
    image_height_px: int
    dpi_scale: float = 1.0
    backing_scale: float = 1.0
    virtual_origin_x: int = 0
    virtual_origin_y: int = 0
    virtual_width: int = 0
    virtual_height: int = 0


@dataclass(frozen=True)
class CapturedFrame:
    window_handle: int
    process_id: int
    frame_hash: str
    captured_at: float
    geometry: CaptureGeometry
    image: Any
    is_synthetic: bool = False


@dataclass(frozen=True)
class PermissionStatus:
    name: str
    key: str
    state: PermissionState
    detail: str
    why_needed: str
    can_open_settings: bool = False


@dataclass
class StepRecord:
    step_index: int
    timestamp: str
    action_type: str
    target: str
    expected_change: str
    reason: str
    sanitized_payload: dict[str, Any] = field(default_factory=dict)
    approval_decision: ApprovalDecision = "none"
    verification_status: VerificationStatus | Literal["skipped"] = "skipped"
    verification_evidence: str = ""
    before_image_rel: str | None = None
    after_image_rel: str | None = None


@dataclass
class RunRecord:
    run_id: str
    task: str
    model_id: str
    target_label: str
    started_at: str
    ended_at: str = ""
    stop_reason: str = ""
    save_images_opted_in: bool = False
    steps: list[StepRecord] = field(default_factory=list)
