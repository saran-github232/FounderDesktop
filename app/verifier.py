"""Action result verifier: deterministic local checks first, Gemini crop comparison fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PIL import Image

from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError
from app.models import PlannedAction, VerificationResponse
from app.redaction import images_are_unchanged


@dataclass(frozen=True)
class PracticeSnapshot:
    field_text: str
    saved_text: str
    save_count: int
    field_focused: bool


class StepVerifier:
    """Verifies whether an executed action produced the expected change."""

    def __init__(self, gemini_client: GeminiAssistantClient) -> None:
        self._gemini = gemini_client

    def verify(
        self,
        *,
        action: PlannedAction,
        before_crop: Image.Image,
        after_crop: Image.Image,
        api_key: str | None,
        practice_before: PracticeSnapshot | None = None,
        practice_after: PracticeSnapshot | None = None,
        allow_gemini_verify: bool = True,
        model_id: str | None = None,
    ) -> VerificationResponse:
        # 1) Deterministic check for built-in Practice Window
        if practice_before is not None and practice_after is not None:
            det = self._verify_practice(action, practice_before, practice_after)
            if det is not None:
                return det

        # 2) Quick visual unchanged check for actions expecting visible change
        if action.action == "wait":
            return VerificationResponse(
                status="passed",
                evidence="Wait step completed.",
                reason="Wait requires no UI mutation.",
            )

        unchanged = images_are_unchanged(before_crop, after_crop)
        if not allow_gemini_verify:
            if unchanged:
                return VerificationResponse(
                    status="uncertain",
                    evidence="Before and after crops appear visually unchanged (Gemini verify skipped).",
                    reason="Outcome could not be confirmed deterministically; pause and inspect manually.",
                )
            return VerificationResponse(
                status="uncertain",
                evidence="Visual change detected, but Gemini verification was not consented.",
                reason="Confirm result visually before continuing.",
            )

        # 3) Gemini before/after comparison on consented redacted crops
        try:
            return self._gemini.verify_step_change(
                api_key=api_key,
                before_image=before_crop,
                after_image=after_crop,
                expected_change=action.expected_change,
                model_id=model_id,
            )
        except GeminiUnavailableError as exc:
            return VerificationResponse(
                status="uncertain",
                evidence=f"Visual verification paused: {exc}",
                reason="Gemini unavailable during verification; never repeating an uncertain action.",
            )

    @staticmethod
    def _verify_practice(
        action: PlannedAction,
        before: PracticeSnapshot,
        after: PracticeSnapshot,
    ) -> VerificationResponse | None:
        if action.action == "type_text" and action.text is not None:
            if action.text in after.field_text:
                return VerificationResponse(
                    status="passed",
                    evidence=f"Deterministic check: Practice field updated ({len(after.field_text)} chars).",
                    reason="Field contains the expected text value.",
                )
            if after.field_text != before.field_text:
                return VerificationResponse(
                    status="failed",
                    evidence=f"Deterministic check: Practice field changed to {len(after.field_text)} chars, mismatching expected length.",
                    reason="Field text did not match the approved input.",
                )
            return VerificationResponse(
                status="failed",
                evidence="Deterministic check: Practice field value remained unchanged.",
                reason="Typed text did not appear in the Practice field.",
            )

        if action.action == "click":
            target_low = action.target.lower()
            if "save" in target_low:
                if after.save_count > before.save_count:
                    return VerificationResponse(
                        status="passed",
                        evidence=f"Deterministic check: Practice Save count incremented to {after.save_count}.",
                        reason="Local Save button click registered.",
                    )
                return VerificationResponse(
                    status="failed",
                    evidence="Deterministic check: Save count did not change.",
                    reason="Click did not trigger the local Save button.",
                )
            if "field" in target_low or "input" in target_low or "text" in target_low:
                if after.field_focused:
                    return VerificationResponse(
                        status="passed",
                        evidence="Deterministic check: Practice text field now has keyboard focus.",
                        reason="Field focus confirmed.",
                    )
                if not before.field_focused and not after.field_focused:
                    return VerificationResponse(
                        status="failed",
                        evidence="Deterministic check: Practice text field did not gain focus.",
                        reason="Click landed outside the text field.",
                    )
        return None
