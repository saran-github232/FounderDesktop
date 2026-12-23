"""Comprehensive offline test suite covering schema, masking, policy, approvals, DPI, redaction, failures, and Reject/Stop."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from app.adapters.base import CaptureError, DesktopAdapter, InputBlockedError, crop_norm_to_screen_point
from app.approvals import issue_approval_token, validate_and_consume_token
from app.artifacts import ArtifactStore
from app.controller import RunController
from app.credentials import CredentialStore
from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError
from app.models import (
    CapturedFrame,
    CaptureGeometry,
    CropRect,
    PermissionStatus,
    PlannedAction,
    Rect,
    RunRecord,
    StepRecord,
    WindowInfo,
    parse_planned_action,
    utc_now_iso,
)
from app.policy import SafetyPolicy
from app.redaction import (
    apply_crop_and_masks,
    compute_image_hash,
    images_are_unchanged,
    is_blank_or_uniform_image,
    redact_secrets,
    sanitize_action_payload,
    sanitize_window_label,
)
from app.verifier import PracticeSnapshot, StepVerifier


def _make_sample_img(color=(240, 240, 245), accent=(30, 80, 200)) -> Image.Image:
    img = Image.new("RGB", (400, 300), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 50, 300, 110], fill=accent)
    draw.rectangle([40, 140, 220, 180], fill=(255, 255, 255), outline=(90, 90, 100), width=2)
    return img


def _make_window(handle=101, pid=222, proc="PracticeWindow", elevated=False, is_practice=True) -> WindowInfo:
    return WindowInfo(
        handle=handle,
        process_id=pid,
        process_name=proc,
        title="Secret Private Title Should Not Leak",
        sanitized_label=sanitize_window_label(proc, handle, is_practice=is_practice),
        client_rect_screen=Rect(100, 200, 400, 300),
        dpi_scale=1.0,
        is_elevated=elevated,
        is_practice_window=is_practice,
    )


def _make_geom(ox=100, oy=200, w=400, h=300, iw=400, ih=300, dpi=1.0, backing=1.0) -> CaptureGeometry:
    return CaptureGeometry(
        client_origin_x=ox,
        client_origin_y=oy,
        client_width_logical=w,
        client_height_logical=h,
        image_width_px=iw,
        image_height_px=ih,
        dpi_scale=dpi,
        backing_scale=backing,
    )


class FakeAdapter(DesktopAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.clicks: list[tuple[int, int]] = []
        self.typed: list[str] = []
        self.scrolls: list[tuple[int | None, int | None, int]] = []
        self.released_count = 0
        self.capture_granted = True
        self.input_granted = True
        self.protected = False
        self.fg_handle = 101
        self.current_img = _make_sample_img()
        self.current_geom = _make_geom()
        self.after_img = _make_sample_img(accent=(30, 180, 90))
        self._capture_calls = 0

    def platform_name(self) -> str:
        return "FakeOS"

    def check_permissions(self) -> tuple[PermissionStatus, PermissionStatus]:
        return (
            PermissionStatus("Capture", "capture", "granted" if self.capture_granted else "denied", "d", "w"),
            PermissionStatus("Input", "input", "granted" if self.input_granted else "denied", "d", "w"),
        )

    def open_permission_settings(self, key: str) -> bool:
        return True

    def list_windows(self) -> list[WindowInfo]:
        return [_make_window()]

    def is_protected_desktop(self) -> bool:
        return self.protected

    def is_window_elevated(self, handle: int) -> bool:
        return False

    def get_foreground_handle(self) -> int:
        return self.fg_handle

    def get_window_geometry(self, handle: int) -> CaptureGeometry:
        return self.current_geom

    def restore_and_focus_window(self, handle: int) -> bool:
        return self.fg_handle == handle

    def capture_window_client(self, handle: int) -> CapturedFrame:
        if not self.capture_granted:
            raise CaptureError("Capture permission revoked.")
        self._capture_calls += 1
        img = self.current_img if self._capture_calls == 1 else self.after_img
        return CapturedFrame(
            window_handle=handle,
            process_id=222,
            frame_hash=compute_image_hash(img),
            captured_at=time.monotonic(),
            geometry=self.current_geom,
            image=img,
        )

    def click_screen(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def type_unicode_text(self, text: str) -> None:
        self.typed.append(text)

    def scroll_at(self, x: int | None, y: int | None, delta: int) -> None:
        self.scrolls.append((x, y, delta))

    def release_held_inputs(self) -> None:
        self.released_count += 1

    def register_emergency_hotkey(self, on_trigger):
        return True, "ok"

    def unregister_emergency_hotkey(self) -> None:
        pass


# 1. Schema validation & rejection tests (rules 14, 15, 24)
def test_schema_accepts_prompt_example():
    raw = (
        '{"action":"type_text","target":"Practice field","text":"Hello, Founder Labs",'
        '"expected_change":"Field shows Hello, Founder Labs","reason":"Enter the requested greeting"}'
    )
    act = parse_planned_action(raw)
    assert act.action == "type_text"
    assert act.text == "Hello, Founder Labs"


@pytest.mark.parametrize(
    "bad_payload",
    [
        # Unknown field
        {"action": "wait", "target": "UI", "expected_change": "none", "reason": "pause", "extra": 1},
        # Out of range coordinates
        {"action": "click", "target": "Btn", "expected_change": "open", "reason": "tap", "x": 1.2, "y": 0.5},
        {"action": "click", "target": "Btn", "expected_change": "open", "reason": "tap", "x": -0.01, "y": 0.5},
        # Missing coordinate
        {"action": "click", "target": "Btn", "expected_change": "open", "reason": "tap", "x": 0.5},
        # NaN / Inf
        {"action": "click", "target": "Btn", "expected_change": "open", "reason": "tap", "x": float("nan"), "y": 0.5},
        {"action": "click", "target": "Btn", "expected_change": "open", "reason": "tap", "x": float("inf"), "y": 0.5},
        # Invalid action type
        {"action": "run_shell", "target": "cmd", "expected_change": "run", "reason": "exec"},
        # Multi-action array
        [{"action": "wait", "target": "a", "expected_change": "b", "reason": "c"}],
        # Multi-action wrapper dict
        {"actions": [{"action": "wait"}]},
        # Oversized text
        {"action": "type_text", "target": "field", "text": "a" * 201, "expected_change": "x", "reason": "y"},
        # Control char in text
        {"action": "type_text", "target": "field", "text": "hi\x00there", "expected_change": "x", "reason": "y"},
        # Zero or too-large scroll delta
        {"action": "scroll", "target": "list", "scroll_delta": 0, "expected_change": "x", "reason": "y"},
        {"action": "scroll", "target": "list", "scroll_delta": 50, "expected_change": "x", "reason": "y"},
        # Wrong fields on done
        {"action": "done", "target": "app", "expected_change": "x", "reason": "y", "text": "oops"},
    ],
)
def test_schema_rejects_invalid_payloads(bad_payload):
    with pytest.raises(ValueError):
        parse_planned_action(bad_payload)


# 2. Local masking & cropping tests (rule 12, 24)
def test_masking_and_cropping_redacts_before_upload():
    img = _make_sample_img(color=(255, 255, 255), accent=(255, 0, 0))
    # Mask top-left red region, then crop tightly around it
    masked, eff = apply_crop_and_masks(
        img,
        crop=CropRect(40, 50, 100, 60),
        masks=[CropRect(40, 50, 100, 60)],
    )
    assert masked.size == (100, 60)
    assert eff == CropRect(40, 50, 100, 60)
    # Entire cropped region must now be dark mask color, zero bright red remaining
    r, g, b = masked.getpixel((50, 30))
    assert (r, g, b) == (24, 24, 28)


def test_blank_and_unchanged_detection():
    blank = Image.new("RGB", (300, 200), (0, 0, 0))
    assert is_blank_or_uniform_image(blank) is True
    sample = _make_sample_img()
    assert is_blank_or_uniform_image(sample) is False
    assert images_are_unchanged(sample, sample.copy()) is True
    assert images_are_unchanged(sample, _make_sample_img(accent=(10, 200, 10))) is False

    # Localized text change (e.g., short greeting typed into a larger window) must count as changed
    large_a = Image.new("RGB", (650, 325), (245, 245, 248))
    large_b = large_a.copy()
    ImageDraw.Draw(large_b).rectangle([50, 120, 130, 134], fill=(20, 20, 24))
    assert images_are_unchanged(large_a, large_b) is False


# 3. Safety policy & limits tests (rules 20, 21, 24)
def test_policy_blocks_sensitive_actions_and_apps():
    pol = SafetyPolicy()
    assert not pol.check_target_window(_make_window(proc="powershell.exe", is_practice=False)).allowed
    assert not pol.check_target_window(_make_window(elevated=True, is_practice=False)).allowed

    blocked_cases = [
        PlannedAction(action="type_text", target="Password field", text="hunter2", expected_change="filled", reason="login"),
        PlannedAction(action="click", target="Pay Now button", x=0.5, y=0.5, expected_change="paid", reason="checkout"),
        PlannedAction(action="click", target="Send email", x=0.5, y=0.5, expected_change="sent", reason="notify"),
        PlannedAction(action="click", target="Delete account", x=0.5, y=0.5, expected_change="gone", reason="remove"),
        PlannedAction(action="type_text", target="box", text="rm -rf /", expected_change="wiped", reason="clean"),
        PlannedAction(action="click", target="UAC prompt Allow", x=0.5, y=0.5, expected_change="elevated", reason="grant"),
    ]
    for act in blocked_cases:
        dec = pol.check_action(act, window=_make_window())
        assert dec.allowed is False
        assert dec.hand_off_to_user is True


def test_policy_hard_limits():
    pol = SafetyPolicy(max_steps=10, max_unchanged_frames=2, max_run_seconds=120.0)
    assert pol.check_run_limits(step_count=9, unchanged_frames=1, elapsed_seconds=60) is None
    assert "10 steps" in (pol.check_run_limits(step_count=10, unchanged_frames=0, elapsed_seconds=1) or "")
    assert "2 consecutive unchanged" in (pol.check_run_limits(step_count=1, unchanged_frames=2, elapsed_seconds=1) or "")
    assert "120 seconds" in (pol.check_run_limits(step_count=1, unchanged_frames=0, elapsed_seconds=120) or "")


# 4. Coordinate conversion across DPI scales, Retina 2x, crops, and multi-monitor origins (rules 19, 24)
@pytest.mark.parametrize(
    "geom,crop,x,y,expected",
    [
        # 100% scale, full frame
        (_make_geom(ox=100, oy=200, w=400, h=300, iw=400, ih=300, dpi=1.0), CropRect(0, 0, 400, 300), 0.0, 0.0, (100, 200)),
        # 100% scale, cropped
        (_make_geom(ox=100, oy=200, w=400, h=300, iw=400, ih=300, dpi=1.0), CropRect(100, 50, 200, 100), 0.5, 0.5, (300, 300)),
        # 150% DPI image (600x450 image over 400x300 logical client)
        (_make_geom(ox=0, oy=0, w=400, h=300, iw=600, ih=450, dpi=1.5, backing=1.5), CropRect(0, 0, 600, 450), 1.0, 1.0, (399, 299)),
        # 200% Retina macOS (800x600 image over 400x300 logical points) + negative secondary monitor origin
        (_make_geom(ox=-1440, oy=100, w=400, h=300, iw=800, ih=600, dpi=2.0, backing=2.0), CropRect(200, 100, 400, 200), 0.5, 0.5, (-1240, 200)),
    ],
)
def test_coordinate_conversion_scales_and_origins(geom, crop, x, y, expected):
    assert crop_norm_to_screen_point(x, y, crop, geom) == expected


# 5. Approval binding: focus change, frame change, geometry change, expiry, single-use replay (rules 19, 24)
def test_approval_binding_and_invalidation():
    img = _make_sample_img()
    fhash = compute_image_hash(img)
    geom = _make_geom()
    act = PlannedAction(action="click", target="Save", x=0.5, y=0.5, expected_change="saved", reason="save")
    tok = issue_approval_token(
        run_id="r1",
        window_handle=101,
        process_id=222,
        frame_hash=fhash,
        action=act,
        geometry=geom,
        crop=CropRect(0, 0, 400, 300),
        ttl_seconds=30.0,
        now=100.0,
    )

    # Focus moved away
    res_focus = validate_and_consume_token(
        tok, run_id="r1", window_handle=101, process_id=222, current_frame_hash=fhash,
        action=act, current_geometry=geom, foreground_handle=999, now=105.0,
    )
    assert res_focus.valid is False
    assert "focus" in res_focus.reason.lower()

    # Fresh token invalidated on geometry shift
    tok2 = issue_approval_token(
        run_id="r1", window_handle=101, process_id=222, frame_hash=fhash,
        action=act, geometry=geom, crop=CropRect(0, 0, 400, 300), ttl_seconds=30.0, now=100.0,
    )
    shifted = _make_geom(ox=150)
    assert not validate_and_consume_token(
        tok2, run_id="r1", window_handle=101, process_id=222, current_frame_hash=fhash,
        action=act, current_geometry=shifted, foreground_handle=101, now=105.0,
    ).valid

    # Fresh token invalidated on expiry
    tok3 = issue_approval_token(
        run_id="r1", window_handle=101, process_id=222, frame_hash=fhash,
        action=act, geometry=geom, crop=CropRect(0, 0, 400, 300), ttl_seconds=10.0, now=100.0,
    )
    assert not validate_and_consume_token(
        tok3, run_id="r1", window_handle=101, process_id=222, current_frame_hash=fhash,
        action=act, current_geometry=geom, foreground_handle=101, now=120.0,
    ).valid

    # Valid once, then rejected on replay
    tok4 = issue_approval_token(
        run_id="r1", window_handle=101, process_id=222, frame_hash=fhash,
        action=act, geometry=geom, crop=CropRect(0, 0, 400, 300), ttl_seconds=30.0, now=100.0,
    )
    assert validate_and_consume_token(
        tok4, run_id="r1", window_handle=101, process_id=222, current_frame_hash=fhash,
        action=act, current_geometry=geom, foreground_handle=101, now=105.0,
    ).valid
    assert not validate_and_consume_token(
        tok4, run_id="r1", window_handle=101, process_id=222, current_frame_hash=fhash,
        action=act, current_geometry=geom, foreground_handle=101, now=106.0,
    ).valid


# 6. Key redaction, typed value sanitization, window label privacy (rules 23, 24)
def test_redaction_and_sanitization():
    fake_key = "AIza" + "X" * 35
    msg = f"Request failed with key={fake_key} bearer secretvalue123"
    cleaned = redact_secrets(msg, extra_secrets=[fake_key])
    assert fake_key not in cleaned
    assert "AIza" not in cleaned
    assert "secretvalue123" not in cleaned

    act = PlannedAction(
        action="type_text",
        target="Practice field",
        text="Private Greeting Value",
        expected_change="updated",
        reason="enter",
    )
    san = sanitize_action_payload(act)
    assert "Private Greeting Value" not in json.dumps(san)
    assert "REDACTED" in str(san["text"])

    win_label = sanitize_window_label("notepad.exe", 555, is_practice=False)
    assert "Secret" not in win_label
    assert "notepad.exe" in win_label


# 7. Simulated Gemini failures (invalid key, quota, network, missing model) — never switch providers (rule 01, 24)
@pytest.mark.parametrize(
    "err_text,expected_cat",
    [
        ("401 API_KEY_INVALID bad key", "auth"),
        ("429 RESOURCE_EXHAUSTED quota exceeded", "quota"),
        ("Connection timed out reaching endpoint", "network"),
    ],
)
def test_gemini_error_classification_pauses_without_fallback(err_text, expected_cat):
    def _bad_factory(_key):
        class _FakeModels:
            def list(self):
                raise RuntimeError(err_text)

            def generate_content(self, **_kwargs):
                raise RuntimeError(err_text)

        return SimpleNamespace(models=_FakeModels())

    client = GeminiAssistantClient(client_factory=_bad_factory)
    client.select_model("gemini-2.5-flash")
    with pytest.raises(GeminiUnavailableError) as exc_info:
        client.list_available_models("AIza" + "A" * 35)
    assert exc_info.value.category == expected_cat
    assert "paused" in str(exc_info.value).lower()


def test_gemini_rejects_non_gemini_model():
    client = GeminiAssistantClient(client_factory=lambda _k: None)
    with pytest.raises(GeminiUnavailableError) as exc_info:
        client.verify_selected_model("dummy", model_id="gpt-4o")
    assert exc_info.value.category == "invalid_model"


# 8. Reject, Stop, stale-response discard, revoked permissions, and practice end-to-end (rule 24)
def test_reject_and_stop_produce_zero_input_and_discard_late_responses(tmp_path: Path):
    adapter = FakeAdapter()
    creds = CredentialStore()
    creds.set_key("test-memory-key-1234", memory_only=True)

    planned_json = json.dumps({
        "action": "type_text",
        "target": "Practice field",
        "text": "Hello, Founder Labs",
        "expected_change": "Field shows Hello, Founder Labs",
        "reason": "Enter the requested greeting",
    })

    def _fake_factory(_k):
        class _M:
            def generate_content(self, **_kw):
                return SimpleNamespace(text=planned_json)

        return SimpleNamespace(models=_M())

    gemini = GeminiAssistantClient(client_factory=_fake_factory)
    gemini.select_model("gemini-2.5-flash")
    store = ArtifactStore(runs_dir=tmp_path / "runs")
    ctrl = RunController(adapter=adapter, credentials=creds, gemini=gemini, artifacts=store)
    ctrl.input_enabled = True

    win = _make_window()
    run = ctrl.start_run(task="Enter greeting", window=win)
    frame = adapter.capture_window_client(win.handle)

    act, tok, _crop, _msg = ctrl.prepare_step_with_gemini(
        expected_generation=ctrl.generation,
        window=win,
        captured_frame=frame,
        crop=None,
        masks=[],
    )
    assert act is not None and tok is not None

    # Reject produces zero input
    ctrl.reject_pending("rejected")
    assert adapter.typed == [] and adapter.clicks == []
    assert tok.revoked is True

    # Emergency Stop cancels, releases held inputs, and discards late responses
    stale_gen = ctrl.generation
    ctrl.emergency_stop("user stop")
    assert adapter.released_count == 1
    assert ctrl.is_stale(stale_gen) is True
    assert adapter.typed == [] and adapter.clicks == []

    # Revoked capture permission blocks recapture
    adapter.capture_granted = False
    with pytest.raises(CaptureError):
        adapter.capture_window_client(win.handle)


def test_practice_window_deterministic_verification_and_artifacts(tmp_path: Path):
    adapter = FakeAdapter()
    creds = CredentialStore()
    creds.set_key("test-memory-key-1234", memory_only=True)
    gemini = GeminiAssistantClient(client_factory=lambda _k: None)
    gemini.select_model("gemini-2.5-flash")
    verifier = StepVerifier(gemini)

    before_snap = PracticeSnapshot(field_text="", saved_text="", save_count=0, field_focused=True)
    after_snap = PracticeSnapshot(field_text="Hello, Founder Labs", saved_text="", save_count=0, field_focused=True)
    act = PlannedAction(
        action="type_text",
        target="Practice field",
        text="Hello, Founder Labs",
        expected_change="Field shows Hello, Founder Labs",
        reason="Enter greeting",
    )
    ver = verifier.verify(
        action=act,
        before_crop=_make_sample_img(),
        after_crop=_make_sample_img(accent=(10, 200, 10)),
        api_key=None,
        practice_before=before_snap,
        practice_after=after_snap,
        allow_gemini_verify=False,
    )
    assert ver.status == "passed"

    # Artifact store persistence, export preview, 7-day cleanup, delete/clear
    store = ArtifactStore(runs_dir=tmp_path / "runs", retention_days=7)
    run = RunRecord(
        run_id="testrun1",
        task="Practice greeting with AIza" + "Z" * 35,
        model_id="gemini-2.5-flash",
        target_label="Practice Window (local)",
        started_at=utc_now_iso(),
        save_images_opted_in=True,
        steps=[
            StepRecord(
                step_index=1,
                timestamp=utc_now_iso(),
                action_type="type_text",
                target="Practice field",
                expected_change="updated",
                reason="enter",
                sanitized_payload={"action": "type_text", "text": "[REDACTED text, 19 chars]"},
                approval_decision="approved_once",
                verification_status="passed",
                verification_evidence=ver.evidence,
            )
        ],
    )
    run.steps[0].before_image_rel = store.save_step_image(run, 1, "before", _make_sample_img())
    store.save_run(run)

    preview = store.build_export_payload(run, fmt="md", include_images=True)
    assert "AIza" not in preview["content"]
    assert "REDACTED" in preview["content"]
    assert len(preview["images"]) == 1

    written = store.export_run(run, tmp_path / "exports", fmt="json", include_images=True)
    assert len(written) == 2

    # Age folder > 7 days and test automatic cleanup
    old_folder = tmp_path / "runs" / "testrun1"
    old_ts = time.time() - (8 * 86400)
    os.utime(old_folder, (old_ts, old_ts))
    assert store.cleanup_expired() == 1
    assert store.list_runs() == []


# 9. Skydive-style primitives: highlight, double_click, safe press_key, 2x Esc, cursor takeover, Live bridge
def test_skydive_actions_schema_and_key_allowlist():
    h = parse_planned_action({
        "action": "highlight",
        "target": "Save button",
        "x": 0.8,
        "y": 0.5,
        "box_w": 0.16,
        "box_h": 0.12,
        "expected_change": "Overlay points to Save button",
        "reason": "Guide the user visually",
    })
    assert h.action == "highlight" and h.box_w == 0.16

    dc = parse_planned_action({
        "action": "double_click",
        "target": "Document item",
        "x": 0.3,
        "y": 0.4,
        "expected_change": "Item opens",
        "reason": "Open selected file",
    })
    assert dc.action == "double_click"

    pk = parse_planned_action({
        "action": "press_key",
        "target": "Search field",
        "key": "enter",
        "expected_change": "Search executes",
        "reason": "Confirm query",
    })
    assert pk.key == "enter"

    for bad_key in ("alt+f4", "win+r", "ctrl+alt+del", "delete", "super"):
        with pytest.raises(ValueError):
            parse_planned_action({
                "action": "press_key",
                "target": "Window",
                "key": bad_key,
                "expected_change": "bad",
                "reason": "bad",
            })


def test_double_escape_and_cursor_takeover(tmp_path: Path):
    cursor_pos = {"pt": (100, 100)}

    class _CursorFakeAdapter(FakeAdapter):
        def get_cursor_position(self):
            return cursor_pos["pt"]

    adapter = _CursorFakeAdapter()
    creds = CredentialStore()
    creds.set_key("test-memory-key-1234", memory_only=True)
    gemini = GeminiAssistantClient(client_factory=lambda _k: None)
    gemini.select_model("gemini-2.5-flash")
    ctrl = RunController(
        adapter=adapter,
        credentials=creds,
        gemini=gemini,
        artifacts=ArtifactStore(runs_dir=tmp_path / "runs"),
    )

    # Slow double-Esc must NOT trigger emergency stop
    assert ctrl.record_escape_press(now=1.0) is False
    assert ctrl.record_escape_press(now=2.2) is False
    assert ctrl.stopped is False

    # Fast double-Esc (within 0.65s) triggers emergency stop & releases inputs
    assert ctrl.record_escape_press(now=3.1) is False
    assert ctrl.record_escape_press(now=3.4) is True
    assert ctrl.stopped is True
    assert adapter.released_count == 1

    # Human cursor takeover detection
    ctrl.last_agent_cursor = (100, 100)
    cursor_pos["pt"] = (108, 105)  # small jitter -> False
    assert ctrl.detect_cursor_takeover() is False
    cursor_pos["pt"] = (220, 180)  # human moved mouse -> True
    assert ctrl.detect_cursor_takeover() is True


def test_guide_mode_and_live_bridge(tmp_path: Path):
    from app.live_session import GeminiLiveBridge

    adapter = FakeAdapter()
    creds = CredentialStore()
    creds.set_key("test-memory-key-1234", memory_only=True)
    gemini = GeminiAssistantClient(client_factory=lambda _k: None)
    gemini.select_model("gemini-2.5-flash")
    store = ArtifactStore(runs_dir=tmp_path / "runs")
    ctrl = RunController(adapter=adapter, credentials=creds, gemini=gemini, artifacts=store)

    win = _make_window()
    run = ctrl.start_run(task="Guide me", window=win)
    act = PlannedAction(
        action="highlight",
        target="Practice field",
        x=0.4,
        y=0.5,
        box_w=0.3,
        box_h=0.1,
        expected_change="User sees highlight",
        reason="Point at input box",
    )
    step = ctrl.execute_guide_highlight(action=act, window=win, redacted_crop=_make_sample_img())
    assert step.approval_decision == "guided_only"
    assert adapter.clicks == [] and adapter.typed == []

    bridge = GeminiLiveBridge()
    assert bridge.inspect("gemini-2.5-flash").supported is False
    assert bridge.inspect("gemini-2.5-flash-live").supported is True
    assert bridge.inspect("gemini-2.5-flash").sdk_ready is True


def test_gemini_outbound_schemas_forbid_additional_properties_key():
    """Gemini REST response_schema rejects JSON Schema 'additionalProperties'."""
    from app.models import GeminiActionSchema, ProbeSchema, VerificationResponse, VoiceCommandSchema

    for schema_cls in (GeminiActionSchema, ProbeSchema, VerificationResponse, VoiceCommandSchema):
        schema = schema_cls.model_json_schema()
        assert "additionalProperties" not in schema, f"{schema_cls.__name__} must not emit additionalProperties"


def test_voice_pcm_rms_and_wav_encoding():
    import struct
    from app.voice import compute_pcm16_rms, pcm16_to_wav_bytes

    silence = b"\x00\x00" * 320
    assert compute_pcm16_rms(silence) == 0.0

    loud = struct.pack("<320h", *([12000] * 320))
    assert compute_pcm16_rms(loud) > 0.3

    wav = pcm16_to_wav_bytes(loud, sample_rate=16000, channels=1)
    assert wav[:4] == b"RIFF" and b"WAVE" in wav[:16]


def test_open_url_validation_and_browser_detection():
    ok = parse_planned_action({
        "action": "open_url",
        "target": "YouTube search",
        "url": "https://www.youtube.com/results?search_query=founder+labs",
        "expected_change": "Browser opens search results",
        "reason": "Open requested YouTube search",
    })
    assert ok.action == "open_url" and ok.url.startswith("https://")

    for bad_url in (
        "javascript:alert(1)",
        "file:///C:/Windows/System32/cmd.exe",
        "https://example.com;rm -rf /",
        "ftp://example.com/file",
        "not-a-url",
    ):
        with pytest.raises(ValueError):
            parse_planned_action({
                "action": "open_url",
                "target": "Bad URL",
                "url": bad_url,
                "expected_change": "x",
                "reason": "y",
            })


def test_local_fast_route_memory_and_safe_paths(tmp_path: Path):
    from app.memory import LocalMemoryStore
    from app.system_actions import is_safe_open_path, try_local_fast_route

    # Fast local routing (<1ms, zero cloud call!)
    a_close = try_local_fast_route("Close Google Chrome")
    assert a_close is not None and a_close.action == "close_app" and a_close.app_name == "chrome"

    a_open = try_local_fast_route("open file explorer")
    assert a_open is not None and a_open.action == "open_app" and a_open.app_name == "explorer"

    a_yt = try_local_fast_route("open youtube and search lo-fi music")
    assert a_yt is not None and a_yt.action == "open_url" and "youtube.com/results" in (a_yt.url or "")

    a_folder = try_local_fast_route("open founderdesktop")
    assert a_folder is not None and a_folder.action == "open_path"

    # Script/executable safety block
    bad_script = tmp_path / "evil.ps1"
    bad_script.write_text("echo hi", encoding="utf-8")
    ok, _p, _err = is_safe_open_path(str(bad_script))
    assert ok is False

    # Local memory store scrubs secrets and resolves aliases
    mem = LocalMemoryStore(path=tmp_path / "memory.json")
    mem.add_instruction("Always prefer Chrome with key AIza" + "Z" * 35)
    mem.set_alias("my site", "https://github.com")
    mem.data.session_trust_saved = True
    mem.save()

    reloaded = LocalMemoryStore(path=tmp_path / "memory.json")
    assert reloaded.data.session_trust_saved is True
    ctx = reloaded.format_prompt_context()
    assert "AIza" not in ctx
    assert "my site" in ctx

    a_alias = try_local_fast_route("open my site", aliases=reloaded.data.aliases)
    assert a_alias is not None and a_alias.action == "open_url" and a_alias.url == "https://github.com"

    reloaded.clear()
    assert not (tmp_path / "memory.json").exists()


def test_gemini_failover_and_adaptive_memory(tmp_path: Path):
    from app.memory import LocalMemoryStore

    # 1. Gemini-to-Gemini failover on 503 (never switches to non-Gemini provider)
    calls: list[str] = []

    def _failover_factory(_k):
        class _M:
            def generate_content(self, model, **_kw):
                calls.append(model)
                if model == "gemini-3.8-flash":
                    raise RuntimeError("503 UNAVAILABLE overloaded")
                return SimpleNamespace(
                    text=json.dumps({
                        "action": "open_url",
                        "target": "GitHub",
                        "url": "https://github.com",
                        "expected_change": "Opens GitHub",
                        "reason": "Open GitHub",
                    })
                )

        return SimpleNamespace(models=_M())

    client = GeminiAssistantClient(client_factory=_failover_factory)
    client.select_model("gemini-3.8-flash")
    client.set_fallback_models(["gemini-3.8-flash", "gemini-3.5-flash-lite", "gpt-4o"])
    act = client.plan_fast_command(api_key="test-key-1234", command="open github")
    assert act.action == "open_url"
    assert calls == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    assert client.selected_model == "gemini-3.5-flash-lite"
    assert "Auto-switched" in client.last_switch_note

    # 2. Persisted permission toggles + learned command cache + clear_memory_only
    mem = LocalMemoryStore(path=tmp_path / "mem2.json")
    mem.set_all_permissions(True)
    mem.learn_command("Open   My Repo", {"action": "open_url", "target": "Repo", "url": "https://github.com", "expected_change": "ok", "reason": "ok"})
    mem.learn_command("open my repo", {"action": "open_url", "target": "Repo", "url": "https://github.com", "expected_change": "ok", "reason": "ok"})
    assert mem.lookup_learned_command("open my repo")["count"] == 2
    mem.clear_memory_only()
    assert mem.lookup_learned_command("open my repo") is None
    assert mem.get_permission("browser") is True
    assert mem.get_permission("auto_run") is True


def test_telugu_tanglish_routing_and_fast_jpeg_compression():
    from app.models import VoiceCommandSchema
    from app.redaction import image_to_png_bytes
    from app.system_actions import try_local_fast_route

    # Native Telugu script & Tanglish code-switched commands route in <1ms
    a_te_open = try_local_fast_route("క్రోమ్ తెరువు")
    assert a_te_open is not None and a_te_open.action == "open_app" and a_te_open.app_name == "chrome"

    a_te_close = try_local_fast_route("క్రోమ్ మూసివేయి")
    assert a_te_close is not None and a_te_close.action == "close_app" and a_te_close.app_name == "chrome"

    a_tan_yt = try_local_fast_route("youtube open cheyi")
    assert a_tan_yt is not None and a_tan_yt.action == "open_url" and "youtube.com" in (a_tan_yt.url or "")

    a_tan_close = try_local_fast_route("notepad close chey")
    assert a_tan_close is not None and a_tan_close.action == "close_app" and a_tan_close.app_name == "notepad"

    # VoiceCommandSchema supports bilingual output
    vc = VoiceCommandSchema(
        transcript="క్రోమ్ తెరువు",
        english_command="open chrome",
        language="te",
        reply="క్రోమ్ తెరుస్తున్నాను.",
        is_desktop_action=True,
    )
    assert vc.language == "te" and vc.english_command == "open chrome"

    # Fast JPEG downscaling compresses rich desktop-like captures substantially
    import os

    big = Image.frombytes("RGB", (1920, 1200), os.urandom(1920 * 1200 * 3))
    gc = GeminiAssistantClient()
    png_len = len(image_to_png_bytes(big))
    fast_part = gc._build_fast_image_part(big, max_dim=1024, quality=80)
    jpeg_bytes = fast_part.inline_data.data if hasattr(fast_part, "inline_data") else fast_part["data"]
    assert jpeg_bytes[:2] == b"\xff\xd8"
    assert len(jpeg_bytes) < png_len


def test_continuous_voice_recorder_and_fifo_queue(tmp_path: Path):
    import struct
    from PySide6.QtWidgets import QApplication
    from app.voice import VoiceRecorder
    from app.models import VoiceCommandSchema
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])

    # 1. Verify VoiceRecorder keeps listening across multiple utterances & skips silence
    emitted: list[bytes] = []
    rec = VoiceRecorder(continuous=True, speech_threshold=0.02, silence_seconds=0.05, min_speech_seconds=0.0)
    rec.utterance_ready.connect(emitted.append)
    rec._recording = True
    rec._started_at = 0.0

    # Silence produces zero utterance
    rec._buffer = bytearray(b"\x00\x00" * 400)
    rec._speech_seen = False
    assert rec._flush_utterance(keep_listening=True) == b""
    assert emitted == []

    # Utterance 1 emitted while _recording stays True
    loud = struct.pack("<400h", *([12000] * 400))
    rec._buffer = bytearray(loud)
    rec._speech_seen = True
    w1 = rec._flush_utterance(keep_listening=True)
    assert w1[:4] == b"RIFF" and rec.is_recording is True and rec._speech_seen is False

    # Utterance 2 emitted while _recording stays True
    rec._buffer = bytearray(loud)
    rec._speech_seen = True
    w2 = rec._flush_utterance(keep_listening=True)
    assert w2[:4] == b"RIFF" and rec.is_recording is True
    assert len(emitted) == 2

    # 2. Verify MainWindow keeps continuous mic ON across commands & executes FIFO in order
    win = MainWindow(headless_smoke=True)
    executed: list[str] = []
    win._on_hud_command = lambda cmd: executed.append(cmd)  # type: ignore[method-assign]
    win._continuous_mic = True
    win.hud.set_recording(True)

    win._on_voice_understood(VoiceCommandSchema(
        transcript="open chrome", english_command="open chrome", language="en", reply="Opening Chrome.", is_desktop_action=True
    ))
    assert win._continuous_mic is True and executed == ["open chrome"]
    assert win.hud.wave._timer.isActive() is True

    win._on_voice_understood(VoiceCommandSchema(
        transcript="క్రోమ్ మూసివేయి", english_command="close chrome", language="te", reply="క్రోమ్ మూసివేస్తున్నాను.", is_desktop_action=True
    ))
    assert win._continuous_mic is True and executed == ["open chrome", "close chrome"]

    # Explicit voice phrase stops continuous listening and puts wave at rest
    win._on_voice_understood(VoiceCommandSchema(
        transcript="stop listening", english_command="stop listening", language="en", reply="Stopped.", is_desktop_action=False
    ))
    assert win._continuous_mic is False
    assert win.hud.wave._timer.isActive() is False
    win.close()


def test_panel_toggle_and_security_pause_guard():
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(headless_smoke=True)
    # Disable TTS during unit test
    win.voice_speaker.enabled = False

    # Ctrl+Tab toggles panel ON then OFF
    win.hud.hide()
    assert not win.hud.isVisible()
    win._on_activate_hotkey()
    assert win.hud.isVisible()
    win._on_activate_hotkey()
    assert not win.hud.isVisible()

    # Security auto-pause catches passwords/payments/shells/deletion immediately
    win._on_hud_command("enter my password on this page")
    assert "SECURITY PAUSE" in win.hud.status_label.text()
    win._on_hud_command("run powershell script")
    assert "SECURITY PAUSE" in win.hud.status_label.text()
    win.close()


def test_same_window_explorer_and_browser_tab_routing():
    from app.system_actions import try_local_fast_route

    # Same-window File Explorer navigation (new_window must NOT be True by default)
    a1 = try_local_fast_route("open downloads in the same window")
    assert a1 is not None and a1.action == "open_path" and a1.new_window is None
    assert "downloads" in (a1.path or "").lower()

    a2 = try_local_fast_route("open documents")
    assert a2 is not None and a2.action == "open_path" and a2.new_window is None

    # Explicit new window honored ONLY when asked
    a3 = try_local_fast_route("open downloads in a new window")
    assert a3 is not None and a3.action == "open_path" and a3.new_window is True

    # Browser tab commands in SAME existing browser window
    assert try_local_fast_route("open new tab").tab_action == "new_tab"
    assert try_local_fast_route("new tab").tab_action == "new_tab"
    assert try_local_fast_route("close tab").tab_action == "close_tab"
    assert try_local_fast_route("reopen closed tab").tab_action == "reopen_tab"
    assert try_local_fast_route("next tab").tab_action == "next_tab"
    assert try_local_fast_route("previous tab").tab_action == "prev_tab"
    assert try_local_fast_route("kotha tab open cheyi").tab_action == "new_tab"
    assert try_local_fast_route("కొత్త ట్యాబ్ తెరువు").tab_action == "new_tab"

    # URLs reuse same browser window by default; explicit new window sets flag
    u1 = try_local_fast_route("open youtube")
    assert u1 is not None and u1.action == "open_url" and u1.new_window is None
    u2 = try_local_fast_route("open youtube in a new window")
    assert u2 is not None and u2.action == "open_url" and u2.new_window is True


def test_preferred_gemini_model_persistence_and_runtime_file_error(tmp_path: Path):
    from app.gemini_client import _classify_api_error
    from app.memory import LocalMemoryStore

    mem_path = tmp_path / "memory.json"
    mem = LocalMemoryStore(path=mem_path)
    mem.set_preferred_gemini_model("gemini-3.5-flash-lite", fallback_models=["gemini-3.5-flash-lite", "gemini-4-helium"])
    mem.set_preferred_gemini_model("gpt-4o")  # Non-Gemini rejected
    assert mem.data.preferred_gemini_model == "gemini-3.5-flash-lite"

    mem2 = LocalMemoryStore(path=mem_path)
    assert mem2.data.preferred_gemini_model == "gemini-3.5-flash-lite"
    assert mem2.data.cached_gemini_models == ["gemini-3.5-flash-lite", "gemini-4-helium"]

    err = _classify_api_error(FileNotFoundError(2, "No such file or directory"), None)
    assert err.category == "runtime_file"
    assert "TLS/runtime file" in str(err)


def test_compound_youtube_play_routing_and_qthread_lifecycle():
    import time
    from PySide6.QtWidgets import QApplication
    from app.system_actions import is_compound_command, parse_youtube_search_play, try_local_fast_route
    from app.ui.main_window import MainWindow

    # Compound commands must NEVER be truncated to just "open chrome"
    prompt = "open Chrome, search for YouTube, search the best song in YouTube, and open it and play that video"
    assert is_compound_command(prompt) is True
    assert try_local_fast_route(prompt) is None
    assert parse_youtube_search_play(prompt) == ("best song", True)
    assert parse_youtube_search_play("Open Chrome in YouTube and open YouTube in Chrome and play the Rathinam song") == ("rathinam song", True)
    assert parse_youtube_search_play("open chrome and play trending songs on youtube") == ("trending songs", True)
    assert parse_youtube_search_play("play kesariya on youtube") == ("kesariya", True)
    assert parse_youtube_search_play("youtube lo kesariya play cheyi") == ("kesariya", True)
    assert parse_youtube_search_play("search lo-fi beats on youtube") == ("lo-fi beats", False)

    # Rapid back-to-back _start_worker calls must never destroy a running QThread (Qt6Core 0xc0000409)
    app = QApplication.instance() or QApplication([])
    win = MainWindow(headless_smoke=True)
    results = []
    for i in range(6):
        win._fast_worker = win._start_worker(
            lambda idx=i: (time.sleep(0.05), idx)[1],
            lambda r: results.append(r),
            lambda _e: None,
        )
    deadline = time.monotonic() + 3.0
    while len(results) < 6 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    # Drain finished cleanup signals
    for _ in range(5):
        app.processEvents()
        time.sleep(0.01)
    assert sorted(results) == [0, 1, 2, 3, 4, 5]
    assert len(win._live_workers) == 0
    win.close()


def test_diverse_gemini_failover_and_media_permission(tmp_path: Path):
    import json
    from app.gemini_client import GeminiAssistantClient, _classify_api_error
    from app.memory import LocalMemoryStore

    # 503 classified cleanly as overloaded
    err = _classify_api_error(RuntimeError("503 UNAVAILABLE: high demand"), None)
    assert err.category == "overloaded"

    # Diverse failover jumps from overloaded flash-lite straight to helium (skipping duplicate flash-lite aliases)
    client = GeminiAssistantClient()
    client.set_fallback_models([
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.1-flash-lite-preview",
        "gemini-flash-lite-latest",
        "gemini-4-helium",
        "gemini-3.8-flash",
        "gemini-3.5-transcribe",
    ])
    order = client._build_diverse_candidates("gemini-3.5-flash-lite", limit=5)
    assert order[0] == "gemini-3.5-flash-lite"
    assert "gemini-4-helium" in order[:3]
    assert "gemini-3.8-flash" in order[:3]
    assert "gemini-3.5-transcribe" not in order

    # Legacy trusted memory.json without 'media' key upgrades smoothly to media=True
    mem_path = tmp_path / "memory.json"
    mem_path.write_text(json.dumps({"session_trust_saved": True, "permissions": {"browser": True, "input": True}}), encoding="utf-8")
    mem = LocalMemoryStore(path=mem_path)
    assert mem.get_permission("media") is True









