"""Single-action approval binding and re-verification (prompt rule 19)."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass

from app.config import APPROVAL_TTL_SECONDS
from app.models import CaptureGeometry, CropRect, PlannedAction


def compute_action_digest(action: PlannedAction) -> str:
    payload = action.model_dump(mode="json")
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass
class ApprovalToken:
    token_id: str
    run_id: str
    window_handle: int
    process_id: int
    frame_hash: str
    action_digest: str
    geometry: CaptureGeometry
    crop: CropRect
    created_at: float
    expires_at: float
    consumed: bool = False
    revoked: bool = False


@dataclass(frozen=True)
class ApprovalCheckResult:
    valid: bool
    reason: str = ""


def geometry_matches(expected: CaptureGeometry, current: CaptureGeometry, tolerance_px: int = 2) -> bool:
    """Confirm window origin, size, DPI scale, and backing scale haven't shifted unexpectedly."""
    if abs(expected.client_origin_x - current.client_origin_x) > tolerance_px:
        return False
    if abs(expected.client_origin_y - current.client_origin_y) > tolerance_px:
        return False
    if abs(expected.client_width_logical - current.client_width_logical) > tolerance_px:
        return False
    if abs(expected.client_height_logical - current.client_height_logical) > tolerance_px:
        return False
    if abs(expected.dpi_scale - current.dpi_scale) > 0.05:
        return False
    if abs(expected.backing_scale - current.backing_scale) > 0.05:
        return False
    return True


def issue_approval_token(
    *,
    run_id: str,
    window_handle: int,
    process_id: int,
    frame_hash: str,
    action: PlannedAction,
    geometry: CaptureGeometry,
    crop: CropRect,
    ttl_seconds: float = APPROVAL_TTL_SECONDS,
    now: float | None = None,
) -> ApprovalToken:
    ts = time.monotonic() if now is None else now
    return ApprovalToken(
        token_id=uuid.uuid4().hex,
        run_id=run_id,
        window_handle=window_handle,
        process_id=process_id,
        frame_hash=frame_hash,
        action_digest=compute_action_digest(action),
        geometry=geometry,
        crop=crop,
        created_at=ts,
        expires_at=ts + ttl_seconds,
    )


def validate_and_consume_token(
    token: ApprovalToken,
    *,
    run_id: str,
    window_handle: int,
    process_id: int,
    current_frame_hash: str,
    action: PlannedAction,
    current_geometry: CaptureGeometry,
    foreground_handle: int,
    now: float | None = None,
) -> ApprovalCheckResult:
    """Validate single-use approval binding against current run, window, focus, geometry, frame, and expiry."""
    ts = time.monotonic() if now is None else now
    if token.revoked:
        return ApprovalCheckResult(False, "Approval token was revoked.")
    if token.consumed:
        return ApprovalCheckResult(False, "Approval token was already used (single-action limit).")
    if ts > token.expires_at:
        token.revoked = True
        return ApprovalCheckResult(False, "Approval token expired before execution.")
    if token.run_id != run_id:
        token.revoked = True
        return ApprovalCheckResult(False, "Approval does not belong to the active run.")
    if token.window_handle != window_handle or token.process_id != process_id:
        token.revoked = True
        return ApprovalCheckResult(False, "Target window or process identity changed.")
    if foreground_handle != window_handle:
        token.revoked = True
        return ApprovalCheckResult(False, "Foreground focus moved away from the approved window.")
    if token.action_digest != compute_action_digest(action):
        token.revoked = True
        return ApprovalCheckResult(False, "Action payload changed after approval.")
    if not geometry_matches(token.geometry, current_geometry):
        token.revoked = True
        return ApprovalCheckResult(False, "Window position, size, or DPI scale changed after approval.")
    if token.frame_hash != current_frame_hash:
        token.revoked = True
        return ApprovalCheckResult(False, "Window visual state changed after approval.")

    token.consumed = True
    return ApprovalCheckResult(True)
