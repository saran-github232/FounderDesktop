"""Execution coordinator: single-step planning, approval binding, safety enforcement, Stop/Cancel."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Callable

from PIL import Image

from app.adapters.base import CaptureError, DesktopAdapter, InputBlockedError, crop_norm_to_screen_point
from app.approvals import ApprovalToken, issue_approval_token, validate_and_consume_token
from app.artifacts import ArtifactStore
from app.config import MAX_RUN_SECONDS, MAX_STEPS_PER_RUN, MAX_UNCHANGED_FRAMES
from app.credentials import CredentialStore
from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError
from app.models import (
    CapturedFrame,
    CropRect,
    PlannedAction,
    RunRecord,
    StepRecord,
    WindowInfo,
    utc_now_iso,
)
from app.policy import SafetyPolicy
from app.redaction import (
    apply_crop_and_masks,
    images_are_unchanged,
    sanitize_action_payload,
)
from app.verifier import PracticeSnapshot, StepVerifier


class RunController:
    """Thread-safe controller coordinating Gemini planning, policy, approval, execution, and verification."""

    def __init__(
        self,
        *,
        adapter: DesktopAdapter,
        credentials: CredentialStore,
        gemini: GeminiAssistantClient,
        policy: SafetyPolicy | None = None,
        artifacts: ArtifactStore | None = None,
        verifier: StepVerifier | None = None,
        practice_snapshot_fn: Callable[[], PracticeSnapshot] | None = None,
    ) -> None:
        self.adapter = adapter
        self.credentials = credentials
        self.gemini = gemini
        self.policy = policy or SafetyPolicy(
            max_steps=MAX_STEPS_PER_RUN,
            max_unchanged_frames=MAX_UNCHANGED_FRAMES,
            max_run_seconds=MAX_RUN_SECONDS,
        )
        self.artifacts = artifacts or ArtifactStore()
        self.verifier = verifier or StepVerifier(gemini)
        self.practice_snapshot_fn = practice_snapshot_fn

        self._lock = threading.RLock()
        self.generation = 0
        self.paused = False
        self.stopped = False
        self.input_enabled = False  # Always starts in preview mode (prompt rule 16)
        self.stop_mechanism_ok = True
        self.operating_mode: str = "preview"  # preview | guide | approve | auto
        self.last_agent_cursor: tuple[int, int] | None = None
        self._last_esc_ts: float = 0.0
        self.cursor_takeover_threshold_px: int = 28

        self.active_run: RunRecord | None = None
        self.run_started_monotonic: float = 0.0
        self.unchanged_frames: int = 0
        self.recent_verified_steps: list[str] = []
        self.last_before_crop: Image.Image | None = None
        self.pending_token: ApprovalToken | None = None
        self.pending_action: PlannedAction | None = None
        self.pending_crop_image: Image.Image | None = None

    def start_run(
        self,
        *,
        task: str,
        window: WindowInfo,
        save_images_opted_in: bool = False,
    ) -> RunRecord:
        policy_res = self.policy.check_target_window(window)
        if not policy_res.allowed:
            raise InputBlockedError(policy_res.reason)
        if not self.gemini.selected_model:
            raise GeminiUnavailableError(
                "No Gemini model selected. Open Permissions / Gemini settings to choose a Gemini model. AI work is paused."
            )

        with self._lock:
            self.generation += 1
            self.paused = False
            self.stopped = False
            self.unchanged_frames = 0
            self.recent_verified_steps = []
            self.pending_token = None
            self.pending_action = None
            self.pending_crop_image = None
            self.last_before_crop = None
            self.run_started_monotonic = time.monotonic()

            run = RunRecord(
                run_id=uuid.uuid4().hex[:12],
                task=task.strip(),
                model_id=self.gemini.selected_model,
                target_label=window.sanitized_label,
                started_at=utc_now_iso(),
                save_images_opted_in=save_images_opted_in,
            )
            self.active_run = run
            self.artifacts.save_run(run)
            return run

    def is_stale(self, expected_generation: int) -> bool:
        with self._lock:
            return self.stopped or self.paused or expected_generation != self.generation

    def pause(self, reason: str = "Paused by user.") -> None:
        with self._lock:
            self.paused = True
            self.generation += 1
            if self.pending_token is not None:
                self.pending_token.revoked = True
                self.pending_token = None
            self.pending_action = None
            if self.active_run and not self.active_run.stop_reason:
                self.active_run.stop_reason = reason
                self.artifacts.save_run(self.active_run)

    def emergency_stop(self, reason: str = "Stopped by emergency stop.") -> None:
        """Immediately cancel pending work, revoke approvals, release held inputs, and discard late responses."""
        with self._lock:
            self.stopped = True
            self.paused = True
            self.generation += 1
            if self.pending_token is not None:
                self.pending_token.revoked = True
                self.pending_token = None
            self.pending_action = None
            self.pending_crop_image = None
            self.last_agent_cursor = None
            run = self.active_run
            if run is not None:
                run.ended_at = utc_now_iso()
                run.stop_reason = reason
                self.artifacts.save_run(run)

        try:
            self.adapter.release_held_inputs()
        except Exception:
            self.stop_mechanism_ok = False
            self.input_enabled = False

    def check_limits(self) -> str | None:
        run = self.active_run
        if run is None:
            return None
        elapsed = max(0.0, time.monotonic() - self.run_started_monotonic)
        return self.policy.check_run_limits(
            step_count=len(run.steps),
            unchanged_frames=self.unchanged_frames,
            elapsed_seconds=elapsed,
        )

    def prepare_step_with_gemini(
        self,
        *,
        expected_generation: int,
        window: WindowInfo,
        captured_frame: CapturedFrame,
        crop: CropRect | None,
        masks: list[CropRect],
    ) -> tuple[PlannedAction | None, ApprovalToken | None, Image.Image, str]:
        """Call Gemini on a consented redacted crop, enforce policy, and issue a single-use approval token.

        Returns (action, token, redacted_crop, status_message).
        Returns (None, None, ...) if cancelled/stale/limit reached.
        """
        run = self.active_run
        if run is None:
            raise RuntimeError("No active run.")
        limit_msg = self.check_limits()
        if limit_msg:
            self.emergency_stop(limit_msg)
            return None, None, captured_frame.image, limit_msg

        redacted_crop, effective_crop = apply_crop_and_masks(
            captured_frame.image, crop=crop, masks=masks
        )
        api_key = self.credentials.get_key()

        action = self.gemini.plan_next_step(
            api_key=api_key,
            task=run.task,
            approved_image=redacted_crop,
            recent_steps=self.recent_verified_steps,
            model_id=run.model_id,
        )

        # Discard late responses if Stop/Pause happened while waiting on Gemini
        if self.is_stale(expected_generation):
            return None, None, redacted_crop, "Late Gemini response discarded after pause/stop."

        decision = self.policy.check_action(action, window=window)
        if not decision.allowed:
            step = StepRecord(
                step_index=len(run.steps) + 1,
                timestamp=utc_now_iso(),
                action_type=action.action,
                target=action.target,
                expected_change=action.expected_change,
                reason=decision.reason,
                sanitized_payload=sanitize_action_payload(action),
                approval_decision="blocked",
                verification_status="skipped",
                verification_evidence=decision.category,
            )
            before_rel = self.artifacts.save_step_image(run, step.step_index, "before", redacted_crop)
            step.before_image_rel = before_rel
            run.steps.append(step)
            run.stop_reason = decision.reason
            self.artifacts.save_run(run)
            self.pause(decision.reason)
            return action, None, redacted_crop, decision.reason

        if action.action in ("done", "ask_user"):
            step = StepRecord(
                step_index=len(run.steps) + 1,
                timestamp=utc_now_iso(),
                action_type=action.action,
                target=action.target,
                expected_change=action.expected_change,
                reason=action.reason,
                sanitized_payload=sanitize_action_payload(action),
                approval_decision="none",
                verification_status="passed" if action.action == "done" else "skipped",
                verification_evidence=action.reason,
            )
            before_rel = self.artifacts.save_step_image(run, step.step_index, "before", redacted_crop)
            step.before_image_rel = before_rel
            run.steps.append(step)
            run.ended_at = utc_now_iso()
            run.stop_reason = "Task marked done by Gemini." if action.action == "done" else f"Paused for user: {action.reason}"
            self.artifacts.save_run(run)
            self.paused = True
            return action, None, redacted_crop, run.stop_reason

        token = issue_approval_token(
            run_id=run.run_id,
            window_handle=captured_frame.window_handle,
            process_id=captured_frame.process_id,
            frame_hash=captured_frame.frame_hash,
            action=action,
            geometry=captured_frame.geometry,
            crop=effective_crop,
        )
        with self._lock:
            if self.stopped or self.paused or expected_generation != self.generation:
                token.revoked = True
                return None, None, redacted_crop, "Late response discarded."
            self.pending_token = token
            self.pending_action = action
            self.pending_crop_image = redacted_crop
        return action, token, redacted_crop, "Awaiting single-action approval."

    def reject_pending(self, decision: str = "rejected") -> None:
        with self._lock:
            token = self.pending_token
            action = self.pending_action
            crop_img = self.pending_crop_image
            self.pending_token = None
            self.pending_action = None
            self.pending_crop_image = None
            if token is not None:
                token.revoked = True
            run = self.active_run
        if run is not None and action is not None:
            step = StepRecord(
                step_index=len(run.steps) + 1,
                timestamp=utc_now_iso(),
                action_type=action.action,
                target=action.target,
                expected_change=action.expected_change,
                reason=action.reason,
                sanitized_payload=sanitize_action_payload(action),
                approval_decision="cancelled" if decision == "cancelled" else "rejected",
                verification_status="skipped",
                verification_evidence="User declined action; no input dispatched.",
            )
            if crop_img is not None:
                step.before_image_rel = self.artifacts.save_step_image(run, step.step_index, "before", crop_img)
            run.steps.append(step)
            run.ended_at = utc_now_iso()
            run.stop_reason = "Action rejected by user." if decision == "rejected" else "Action cancelled by user."
            self.artifacts.save_run(run)

    def record_escape_press(self, now: float | None = None) -> bool:
        """Skydive-style double-press Esc stop trigger (twice within 0.65 seconds)."""
        ts = time.monotonic() if now is None else now
        if self._last_esc_ts > 0.0 and (ts - self._last_esc_ts) <= 0.65:
            self._last_esc_ts = 0.0
            self.emergency_stop("Stopped by double-press Esc emergency trigger.")
            return True
        self._last_esc_ts = ts
        return False

    def detect_cursor_takeover(self) -> bool:
        """Return True if the human physically moved the mouse away from the agent's last position."""
        if self.last_agent_cursor is None:
            return False
        cur = self.adapter.get_cursor_position()
        if cur is None:
            return False
        dx = abs(cur[0] - self.last_agent_cursor[0])
        dy = abs(cur[1] - self.last_agent_cursor[1])
        return (dx * dx + dy * dy) ** 0.5 > self.cursor_takeover_threshold_px

    def execute_guide_highlight(
        self,
        *,
        action: PlannedAction,
        window: WindowInfo,
        redacted_crop: Image.Image,
    ) -> StepRecord:
        """Record a Skydive Guide Mode highlight step without dispatching any OS input."""
        run = self.active_run
        if run is None:
            raise RuntimeError("No active run.")
        step_idx = len(run.steps) + 1
        before_rel = self.artifacts.save_step_image(run, step_idx, "before", redacted_crop)
        step = StepRecord(
            step_index=step_idx,
            timestamp=utc_now_iso(),
            action_type=action.action,
            target=action.target,
            expected_change=action.expected_change,
            reason=action.reason,
            sanitized_payload=sanitize_action_payload(action),
            approval_decision="guided_only",
            verification_status="passed",
            verification_evidence="On-screen highlight overlay displayed (zero OS input dispatched).",
            before_image_rel=before_rel,
        )
        run.steps.append(step)
        self.recent_verified_steps.append(
            f"Step {step_idx}: guided '{action.target}' via overlay (no click sent)."
        )
        self.artifacts.save_run(run)
        return step

    def execute_approved_once(
        self,
        *,
        token: ApprovalToken,
        action: PlannedAction,
        window: WindowInfo,
        masks: list[CropRect],
        allow_gemini_verify: bool = True,
    ) -> tuple[StepRecord, Image.Image | None]:
        """Restore target, recheck focus/geometry/frame, execute ONCE, recapture, and verify."""
        run = self.active_run
        if run is None:
            raise RuntimeError("No active run.")
        if not self.input_enabled or not self.stop_mechanism_ok:
            token.revoked = True
            raise InputBlockedError("Input is disabled (preview mode or stop mechanism unavailable).")
        if self.stopped or self.paused:
            token.revoked = True
            raise InputBlockedError("Run is paused or stopped; approved action cancelled.")
        if self.adapter.is_protected_desktop():
            token.revoked = True
            raise InputBlockedError("Protected desktop (UAC/Lock screen) detected; stopped.")

        # Re-check policy defense in depth
        pol = self.policy.check_action(action, window=window)
        if not pol.allowed:
            token.revoked = True
            raise InputBlockedError(pol.reason)

        # Restore target window and verify foreground focus
        focused = self.adapter.restore_and_focus_window(window.handle)
        fg_handle = self.adapter.get_foreground_handle()
        if not focused and fg_handle != window.handle:
            token.revoked = True
            raise InputBlockedError("Could not restore focus to the approved target window; approval invalidated.")

        # Recapture current geometry & frame to validate binding
        try:
            current_frame = self.adapter.capture_window_client(window.handle)
        except CaptureError as exc:
            token.revoked = True
            raise InputBlockedError(f"Pre-execution recapture failed ({exc}); approval invalidated.") from exc

        check = validate_and_consume_token(
            token,
            run_id=run.run_id,
            window_handle=current_frame.window_handle,
            process_id=current_frame.process_id,
            current_frame_hash=current_frame.frame_hash,
            action=action,
            current_geometry=current_frame.geometry,
            foreground_handle=fg_handle,
        )
        if not check.valid:
            step = StepRecord(
                step_index=len(run.steps) + 1,
                timestamp=utc_now_iso(),
                action_type=action.action,
                target=action.target,
                expected_change=action.expected_change,
                reason=action.reason,
                sanitized_payload=sanitize_action_payload(action),
                approval_decision="invalidated",
                verification_status="skipped",
                verification_evidence=check.reason,
            )
            run.steps.append(step)
            run.stop_reason = check.reason
            self.artifacts.save_run(run)
            self.pause(check.reason)
            return step, None

        # Clear pending reference immediately (single-use)
        with self._lock:
            self.pending_token = None
            self.pending_action = None
            self.last_agent_cursor = None

        before_crop, _ = apply_crop_and_masks(current_frame.image, crop=token.crop, masks=masks)
        practice_before = (
            self.practice_snapshot_fn()
            if (window.is_practice_window and self.practice_snapshot_fn is not None)
            else None
        )

        # Execute exactly ONE approved action
        if action.action == "click":
            assert action.x is not None and action.y is not None
            sx, sy = crop_norm_to_screen_point(action.x, action.y, token.crop, current_frame.geometry)
            self.adapter.click_screen(sx, sy)
            self.last_agent_cursor = (sx, sy)
        elif action.action == "double_click":
            assert action.x is not None and action.y is not None
            sx, sy = crop_norm_to_screen_point(action.x, action.y, token.crop, current_frame.geometry)
            self.adapter.double_click_screen(sx, sy)
            self.last_agent_cursor = (sx, sy)
        elif action.action == "type_text":
            assert action.text is not None
            self.adapter.type_unicode_text(action.text)
        elif action.action == "press_key":
            assert action.key is not None
            self.adapter.press_safe_key(action.key)
        elif action.action == "highlight":
            # Highlight never dispatches OS input
            pass
        elif action.action == "scroll":
            assert action.scroll_delta is not None
            if action.x is not None and action.y is not None:
                sx, sy = crop_norm_to_screen_point(action.x, action.y, token.crop, current_frame.geometry)
                self.last_agent_cursor = (sx, sy)
            else:
                sx, sy = None, None
            self.adapter.scroll_at(sx, sy, action.scroll_delta)
        elif action.action == "wait":
            time.sleep(0.5)

        time.sleep(0.18)

        # Recapture and verify expected change
        after_crop: Image.Image | None = None
        try:
            after_frame = self.adapter.capture_window_client(window.handle)
            after_crop, _ = apply_crop_and_masks(after_frame.image, crop=token.crop, masks=masks)
        except CaptureError:
            after_crop = None

        practice_after = (
            self.practice_snapshot_fn()
            if (window.is_practice_window and self.practice_snapshot_fn is not None)
            else None
        )

        if after_crop is None:
            ver_status = "uncertain"
            ver_evidence = "Post-action recapture failed; pausing rather than repeating an uncertain action."
        else:
            ver = self.verifier.verify(
                action=action,
                before_crop=before_crop,
                after_crop=after_crop,
                api_key=self.credentials.get_key(),
                practice_before=practice_before,
                practice_after=practice_after,
                allow_gemini_verify=allow_gemini_verify,
                model_id=run.model_id,
            )
            ver_status = ver.status
            ver_evidence = ver.evidence
            if ver_status == "passed" and practice_before is not None and practice_after is not None:
                # Deterministic state transition confirmed even if pixel delta is subtle (e.g., focus border)
                self.unchanged_frames = 0
            elif images_are_unchanged(before_crop, after_crop):
                self.unchanged_frames += 1
            else:
                self.unchanged_frames = 0

        step_idx = len(run.steps) + 1
        before_rel = self.artifacts.save_step_image(run, step_idx, "before", before_crop)
        after_rel = (
            self.artifacts.save_step_image(run, step_idx, "after", after_crop)
            if after_crop is not None
            else None
        )
        step = StepRecord(
            step_index=step_idx,
            timestamp=utc_now_iso(),
            action_type=action.action,
            target=action.target,
            expected_change=action.expected_change,
            reason=action.reason,
            sanitized_payload=sanitize_action_payload(action),
            approval_decision="approved_once",
            verification_status=ver_status,  # type: ignore[arg-type]
            verification_evidence=ver_evidence,
            before_image_rel=before_rel,
            after_image_rel=after_rel,
        )
        run.steps.append(step)
        self.recent_verified_steps.append(
            f"Step {step_idx}: {action.action} '{action.target}' -> {ver_status} ({ver_evidence[:80]})"
        )
        self.artifacts.save_run(run)

        if ver_status in ("uncertain", "failed"):
            self.pause(f"Verification {ver_status}: {ver_evidence}")
        else:
            limit_msg = self.check_limits()
            if limit_msg:
                self.emergency_stop(limit_msg)

        return step, after_crop
