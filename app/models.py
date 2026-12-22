"""Strict Pydantic models and response contracts for Gemini planning and verification."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import MAX_SCROLL_DELTA, MAX_TYPE_TEXT_LENGTH

ActionType = Literal["click", "type_text", "scroll", "wait", "done", "ask_user"]
VerificationStatus = Literal["passed", "failed", "uncertain"]
ApprovalDecision = Literal["approved_once", "rejected", "cancelled", "blocked", "expired", "invalidated", "none"]
PermissionState = Literal["granted", "denied", "unavailable", "preview_only", "error"]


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
    scroll_delta: int | None = None

    @field_validator("x", "y")
    @classmethod
    def validate_coord(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("Coordinates must be finite numbers.")
        if value < 0.0 or value > 1.0:
            raise ValueError("Coordinates must be within [0.0, 1.0].")
        return float(value)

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
        if self.action == "click":
            if self.x is None or self.y is None:
                raise ValueError("click requires both x and y in [0.0, 1.0].")
            if self.text is not None or self.scroll_delta is not None:
                raise ValueError("click must not include text or scroll_delta.")
        elif self.action == "type_text":
            if self.text is None:
                raise ValueError("type_text requires bounded text.")
            if self.x is not None or self.y is not None or self.scroll_delta is not None:
                raise ValueError("type_text must not include x, y, or scroll_delta.")
        elif self.action == "scroll":
            if self.scroll_delta is None:
                raise ValueError("scroll requires a small signed scroll_delta.")
            if self.text is not None:
                raise ValueError("scroll must not include text.")
            if (self.x is None) != (self.y is None):
                raise ValueError("scroll must provide both x and y, or neither.")
        elif self.action in ("wait", "done", "ask_user"):
            if any(v is not None for v in (self.x, self.y, self.text, self.scroll_delta)):
                raise ValueError(f"{self.action} must not include x, y, text, or scroll_delta.")
        return self


class GeminiActionSchema(BaseModel):
    """JSON schema helper sent to Gemini for structured output.

    Uses explicit flat fields compatible with Google Gen AI response_schema
    and then validated strictly through PlannedAction.
    """

    model_config = ConfigDict(extra="forbid")

    action: ActionType
    target: str = Field(description="Short name of the visible UI element to act on.")
    expected_change: str = Field(description="Visible change expected after this single step.")
    reason: str = Field(description="Short user-facing rationale for this step.")
    x: float | None = Field(default=None, description="Normalized [0,1] X coordinate for click/scroll.")
    y: float | None = Field(default=None, description="Normalized [0,1] Y coordinate for click/scroll.")
    text: str | None = Field(default=None, description="Exact bounded text to enter for type_text.")
    scroll_delta: int | None = Field(default=None, description="Small signed integer scroll notches (-10..10).")


class VerificationResponse(BaseModel):
    """Structured result returned by Gemini or deterministic verifier."""

    model_config = ConfigDict(extra="forbid")

    status: VerificationStatus
    evidence: str = Field(min_length=1, max_length=400)
    reason: str = Field(min_length=1, max_length=240)


class ProbeSchema(BaseModel):
    """Tiny schema used to verify a selected Gemini model supports image + JSON output."""

    model_config = ConfigDict(extra="forbid")

    dominant_color: str = Field(min_length=1, max_length=40)
    has_shape: bool


def parse_planned_action(raw: str | dict[str, Any]) -> PlannedAction:
    """Parse and strictly validate a single PlannedAction JSON payload.

    Rejects arrays (multiple actions), non-objects, unknown fields, and invalid bounds.
    """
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

    # Reject multi-action wrapper keys explicitly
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
    # PIL Image object stored as Any to keep models lightweight for imports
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
