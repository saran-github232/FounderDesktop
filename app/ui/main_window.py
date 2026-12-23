"""Main studio window for FounderDesktop (Skydive-style, Gemini-only desktop assistant)."""

from __future__ import annotations

from collections import deque
import json
import re
import time
from typing import Callable

from PIL import Image
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.adapters import create_platform_adapter
from app.adapters.base import (
    CaptureError,
    DesktopAdapter,
    InputBlockedError,
    create_sample_preview_image,
    crop_norm_to_screen_point,
)
from app.approvals import ApprovalToken
from app.artifacts import ArtifactStore
from app.config import APP_NAME, DEFAULT_HOTKEY_LABEL, GEMINI_API_DESTINATION
from app.controller import RunController
from app.credentials import CredentialStore
from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError
from app.live_session import GeminiLiveBridge
from app.memory import LocalMemoryStore
from app.models import CapturedFrame, CropRect, OperatingMode, PlannedAction, WindowInfo
from app.redaction import apply_crop_and_masks, redact_secrets
from app.system_actions import (
    execute_browser_tab,
    execute_close_app,
    execute_open_app,
    execute_open_path,
    execute_open_url,
    is_compound_command,
    parse_youtube_search_play,
    resolve_youtube_top_video_url,
    try_local_fast_route,
)
from app.ui.artifacts_tab import ArtifactsTab
from app.ui.floating_hud import FloatingCommandHUD
from app.ui.image_canvas import ImagePreviewCanvas, pil_to_qpixmap
from app.ui.memory_tab import MemoryTab
from app.ui.overlay_window import ScreenAnnotationOverlay
from app.ui.permissions_tab import PermissionsTab
from app.ui.practice_window import PracticeWindow
from app.ui.theme import GLOBAL_STYLESHEET
from app.voice import LocalVoiceSpeaker, VoiceRecorder


class _TaskWorker(QThread):
    """Runs blocking Gemini/capture calls off the UI thread."""

    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], object]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.finished_ok.emit(self._fn())
        except Exception as exc:
            self.failed.emit(redact_secrets(str(exc)))


class OutgoingConsentDialog(QDialog):
    """Displays the exact redacted image, task, model ID, and destination before sending to Gemini."""

    def __init__(
        self,
        *,
        image: Image.Image,
        task: str,
        model_id: str,
        destination: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Consent Before Sending to Gemini")
        self.resize(640, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        info = QLabel(
            f"<b>Destination:</b> {destination}<br>"
            f"<b>Gemini Model:</b> <code>{model_id}</code><br>"
            f"<b>Task:</b> {task}<br>"
            "<span style='color:#94a3b8;'>Only this locally cropped &amp; masked image will be sent. "
            "No raw desktop image is ever uploaded.</span>"
        )
        info.setWordWrap(True)
        info.setStyleSheet(
            "background: #151924; border: 1px solid #232a3b; border-radius: 10px; padding: 12px;"
        )
        layout.addWidget(info)

        img_label = QLabel()
        img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_label.setStyleSheet("background: #0d1018; border: 1px solid #232a3b; border-radius: 8px;")
        pix = pil_to_qpixmap(image).scaled(
            580, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        img_label.setPixmap(pix)
        layout.addWidget(img_label, 1)

        buttons = QDialogButtonBox()
        send_btn = buttons.addButton("Send This Image to Gemini", QDialogButtonBox.ButtonRole.AcceptRole)
        send_btn.setObjectName("PrimaryBtn")
        buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class MainWindow(QMainWindow):
    """Primary Skydive-style desktop studio window for FounderDesktop."""

    _hotkey_triggered_signal = Signal()
    _activate_hotkey_signal = Signal()
    _mic_hotkey_signal = Signal()

    def __init__(self, *, adapter: DesktopAdapter | None = None, headless_smoke: bool = False) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Gemini-Only Desktop Assistant")
        self.resize(1300, 820)
        self.setStyleSheet(GLOBAL_STYLESHEET)

        self.practice_window = PracticeWindow()
        self.overlay = ScreenAnnotationOverlay()
        self.hud = FloatingCommandHUD()
        self.voice_recorder = VoiceRecorder(self, continuous=True)
        self.voice_speaker = LocalVoiceSpeaker()
        self._continuous_mic: bool = False
        self._voice_wav_queue: deque[bytes] = deque()
        self._voice_worker_busy: bool = False
        self._command_queue: deque[str] = deque()
        self._command_busy: bool = False

        self.voice_recorder.level_changed.connect(self.hud.set_audio_level)
        self.voice_recorder.speech_detected.connect(
            lambda: self.hud.set_state(
                "LISTENING · EN/తె", "Hearing you... will keep listening after this task.", "#ef4444", show_drawer=True, active_pulse=True
            )
        )
        self.voice_recorder.utterance_ready.connect(self._on_voice_utterance_ready)
        self.voice_recorder.recording_finished.connect(self._on_voice_recorded)
        self.voice_recorder.error_occurred.connect(self._on_voice_error)

        self.hud.command_submitted.connect(self._on_hud_command)
        self.hud.mic_toggled.connect(self._on_hud_mic_toggle)
        self.hud.send_clicked.connect(self._on_hud_send_pressed)
        self.hud.approve_clicked.connect(self._on_approve_once)
        self.hud.reject_clicked.connect(lambda: self._on_reject("rejected"))
        self.hud.pause_clicked.connect(self._on_pause)
        self.hud.stop_clicked.connect(self._on_emergency_stop)
        self.hud.expand_clicked.connect(self._restore_from_hud)
        self.hud.mode_requested.connect(self._set_mode)
        self.hud.practice_requested.connect(self._show_practice_window)
        self.hud.browser_perm_requested.connect(self._prompt_browser_permission_toggle)
        self.hud.analyze_screen_requested.connect(lambda: self._run_quick_screen_analysis(""))
        self.hud.language_changed.connect(self._on_language_changed)
        self.hud.tts_toggled.connect(self._on_tts_toggled)
        self.hud.quit_requested.connect(self._quit_app)
        self._language_pref: str = "auto"

        self.memory = LocalMemoryStore()
        # One-time approval state (persisted locally in memory.json once user grants!)
        self.browser_control_granted: bool = bool(self.memory.data.session_trust_saved)
        self.session_trusted: bool = bool(self.memory.data.session_trust_saved)
        self._pending_browser_command: str | None = None
        self._awaiting_browser_permission: bool = False
        self._queued_command: str | None = None
        self._installed_browsers: list[tuple[str, str]] = []
        try:
            from app.adapters.windows import detect_installed_browsers

            self._installed_browsers = detect_installed_browsers()
        except Exception:
            self._installed_browsers = []

        self.adapter: DesktopAdapter = adapter or create_platform_adapter()
        self.credentials = CredentialStore()
        self._has_key_cached: bool = False if headless_smoke else self.credentials.has_key()
        self.gemini = GeminiAssistantClient()
        # Hydrate last verified Gemini model immediately (0ms startup readiness; no secrets stored)
        if self.memory.data.cached_gemini_models:
            self.gemini.set_fallback_models(self.memory.data.cached_gemini_models)
        if self.memory.data.preferred_gemini_model:
            self.gemini.select_model(self.memory.data.preferred_gemini_model)
        self.live_bridge = GeminiLiveBridge()
        self.artifacts = ArtifactStore()
        self.artifacts.cleanup_expired()

        self.controller = RunController(
            adapter=self.adapter,
            credentials=self.credentials,
            gemini=self.gemini,
            artifacts=self.artifacts,
            practice_snapshot_fn=self.practice_window.snapshot,
        )

        self._windows: list[WindowInfo] = []
        self._selected_window: WindowInfo | None = None
        self._last_frame: CapturedFrame | None = None
        self._crop: CropRect | None = None
        self._masks: list[CropRect] = []
        self._active_worker: _TaskWorker | None = None
        self._live_workers: set[_TaskWorker] = set()
        self._pending_token: ApprovalToken | None = None
        self._pending_action: PlannedAction | None = None
        self._hotkey_ok = False
        self._hotkey_msg = "Not registered yet."
        self._auto_loop_active = False
        self._mode: OperatingMode = "preview"

        self._hotkey_triggered_signal.connect(self._on_emergency_stop)
        self._activate_hotkey_signal.connect(self._on_activate_hotkey)
        self._mic_hotkey_signal.connect(self._on_mic_hotkey_toggle)

        # Live preview stream timer (1 FPS client-only preview when toggled on)
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(1000)
        self._live_timer.timeout.connect(self._poll_live_frame)

        # Auto loop continuation timer
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self._auto_next_step)

        # Exclude our own controller, overlay, and HUD windows from capture
        self.adapter.register_excluded_handle(int(self.winId()))
        self.adapter.register_excluded_handle(self.overlay.window_handle())
        self.adapter.register_excluded_handle(self.hud.window_handle())
        self.adapter.register_practice_handle(self.practice_window.window_handle())

        if not headless_smoke:
            try:
                ok, msg = self.adapter.register_emergency_hotkey(
                    lambda: self._hotkey_triggered_signal.emit(),
                    on_activate=lambda: self._activate_hotkey_signal.emit(),
                    on_mic_toggle=lambda: self._mic_hotkey_signal.emit(),
                )
            except TypeError:
                ok, msg = self.adapter.register_emergency_hotkey(lambda: self._hotkey_triggered_signal.emit())
            self._hotkey_ok = ok
            self._hotkey_msg = msg
        else:
            self._hotkey_ok = True
            self._hotkey_msg = "Smoke test mode."

        self._build_ui()
        self._set_mode("preview")
        self.refresh_windows()
        self._load_sample_preview()
        self._setup_tray(headless_smoke=headless_smoke)

        # Automatically verify/pick the best Gemini model if a key is already saved
        if not headless_smoke and self._has_key_cached:
            QTimer.singleShot(250, self._auto_select_gemini_model)

    # ------------------------------------------------------------------ UI Construction
    def _build_ui(self) -> None:
        central = QWidget()
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Left Navigation Rail
        outer.addWidget(self._build_nav_rail())

        # Right main column: Top bar + stacked pages + status bar
        right_col = QWidget()
        rl = QVBoxLayout(right_col)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self._build_top_bar())

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_command_studio())

        self.permissions_tab = PermissionsTab(
            adapter=self.adapter,
            credentials=self.credentials,
            gemini=self.gemini,
            artifacts=self.artifacts,
            get_hotkey_status=lambda: (self._hotkey_ok, self._hotkey_msg),
            memory=self.memory,
            get_browser_status=self._get_browser_permission_status,
            on_toggle_browser_perm=self._prompt_browser_permission_toggle,
        )
        self.permissions_tab.input_mode_changed.connect(self._on_input_mode_changed)
        self.permissions_tab.gemini_model_changed.connect(self._on_model_updated)
        self.permissions_tab.key_saved.connect(self._on_key_saved)
        self.permissions_tab.permissions_changed.connect(self._sync_permissions_from_memory)
        self.permissions_tab.request_hotkey_test.connect(self._test_hotkey)
        self.permissions_tab.request_sample_preview.connect(self._load_sample_preview)
        self.permissions_tab.status_message.connect(self._set_status)
        self.stack.addWidget(self.permissions_tab)

        self.memory_tab = MemoryTab(self.memory)
        self.stack.addWidget(self.memory_tab)

        self.artifacts_tab = ArtifactsTab(self.artifacts)
        self.stack.addWidget(self.artifacts_tab)

        rl.addWidget(self.stack, 1)
        outer.addWidget(right_col, 1)

        self.setCentralWidget(central)
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self._switch_page(0)
        self._set_status(
            "Preview mode active. Choose a window, configure Gemini in Permissions, or switch mode above."
        )

    def _build_nav_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("NavRail")
        rail.setFixedWidth(216)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(6)

        brand = QLabel("◈  FounderDesktop")
        brand.setStyleSheet("font-size: 16px; font-weight: 700; color: #f8fafc;")
        layout.addWidget(brand)

        sub = QLabel(f"Gemini-Only · {self.adapter.platform_name()}")
        sub.setStyleSheet("font-size: 11px; color: #64748b; padding-bottom: 12px;")
        layout.addWidget(sub)

        self._nav_buttons: list[QPushButton] = []
        for idx, text in enumerate(
            ("⌘  Command Studio", "◈  Permissions & Gemini", "◉  Local Memory", "◫  Artifacts")
        ):
            btn = QPushButton(text)
            btn.setObjectName("NavBtn")
            btn.clicked.connect(lambda _checked=False, i=idx: self._switch_page(i))
            layout.addWidget(btn)
            self._nav_buttons.append(btn)

        layout.addSpacing(12)
        sec_lbl = QLabel("TOOLS")
        sec_lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: #475569; padding-left: 8px;")
        layout.addWidget(sec_lbl)

        practice_btn = QPushButton("◱  Open Practice Lab")
        practice_btn.setObjectName("NavBtn")
        practice_btn.clicked.connect(self._show_practice_window)
        layout.addWidget(practice_btn)

        hud_btn = QPushButton("⬒  Floating HUD")
        hud_btn.setObjectName("NavBtn")
        hud_btn.clicked.connect(self._toggle_hud)
        layout.addWidget(hud_btn)

        layout.addStretch(1)

        # Safety card in sidebar footer
        safe = QFrame()
        safe.setObjectName("SubCard")
        sl = QVBoxLayout(safe)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(4)
        st = QLabel("HUMAN PRIORITY")
        st.setStyleSheet("font-size: 10px; font-weight: 700; color: #22d3ee;")
        sd = QLabel(f"• Move mouse to pause\n• 2× Esc or {DEFAULT_HOTKEY_LABEL}\n• Zero provider switching")
        sd.setStyleSheet("font-size: 11px; color: #94a3b8; line-height: 1.4;")
        sl.addWidget(st)
        sl.addWidget(sd)
        layout.addWidget(safe)
        return rail

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(58)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(18, 8, 18, 8)
        layout.setSpacing(10)

        self.mode_pill = QLabel("● PREVIEW MODE")
        self.mode_pill.setStyleSheet(
            "background: rgba(245,158,11,0.14); color: #fbbf24; border: 1px solid rgba(245,158,11,0.35);"
            "padding: 4px 10px; border-radius: 6px; font-weight: 700; font-size: 11px;"
        )
        layout.addWidget(self.mode_pill)

        self.model_chip = QLabel("Model: not selected")
        self.model_chip.setStyleSheet(
            "background: #1c2231; color: #94a3b8; border: 1px solid #232a3b;"
            "padding: 4px 10px; border-radius: 6px; font-size: 11px;"
        )
        layout.addWidget(self.model_chip)

        layout.addStretch(1)

        # Segmented operating mode switcher (Skydive-style)
        mode_wrap = QFrame()
        mode_wrap.setStyleSheet(
            "background: #0f121a; border: 1px solid #232a3b; border-radius: 8px;"
        )
        ml = QHBoxLayout(mode_wrap)
        ml.setContentsMargins(3, 3, 3, 3)
        ml.setSpacing(2)
        self._mode_buttons: dict[OperatingMode, QPushButton] = {}
        for m_key, m_label in (
            ("preview", "Preview"),
            ("guide", "Guide"),
            ("approve", "Approve"),
            ("auto", "Auto"),
        ):
            btn = QPushButton(m_label)
            btn.setObjectName("ModeBtn")
            btn.clicked.connect(lambda _c=False, k=m_key: self._set_mode(k))  # type: ignore[arg-type]
            ml.addWidget(btn)
            self._mode_buttons[m_key] = btn  # type: ignore[index]
        layout.addWidget(mode_wrap)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self._on_pause)
        layout.addWidget(self.pause_btn)

        self.stop_btn = QPushButton("STOP  2×Esc")
        self.stop_btn.setObjectName("StopBtn")
        self.stop_btn.clicked.connect(self._on_emergency_stop)
        layout.addWidget(self.stop_btn)
        return bar

    def _build_command_studio(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Hero Command Bar Card
        cmd_card = QFrame()
        cmd_card.setObjectName("Card")
        cl = QVBoxLayout(cmd_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        top_row = QHBoxLayout()
        hdr = QLabel("What should FounderDesktop do on your screen?")
        hdr.setStyleSheet("font-size: 14px; font-weight: 600; color: #f1f5f9;")
        top_row.addWidget(hdr, 1)

        top_row.addWidget(QLabel("Target:"))
        self.window_combo = QComboBox()
        self.window_combo.setMinimumWidth(220)
        self.window_combo.currentIndexChanged.connect(self._on_window_selected)
        top_row.addWidget(self.window_combo)

        refresh_win_btn = QPushButton("Refresh")
        refresh_win_btn.clicked.connect(self.refresh_windows)
        top_row.addWidget(refresh_win_btn)

        self.live_btn = QPushButton("Live Feed: Off")
        self.live_btn.setCheckable(True)
        self.live_btn.toggled.connect(self._toggle_live_feed)
        top_row.addWidget(self.live_btn)
        cl.addLayout(top_row)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)
        self.task_input = QPlainTextEdit()
        self.task_input.setPlaceholderText(
            "Type a natural-language desktop command (e.g., Click the blank practice field. Type Hello, Founder Labs exactly once. Verify and stop.)"
        )
        self.task_input.setFixedHeight(56)
        input_row.addWidget(self.task_input, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)
        self.propose_btn = QPushButton("Run / Next Step")
        self.propose_btn.setObjectName("PrimaryBtn")
        self.propose_btn.setMinimumSize(148, 36)
        self.propose_btn.clicked.connect(self._on_ask_gemini)
        btn_col.addWidget(self.propose_btn)

        cap_btn = QPushButton("Capture Frame")
        cap_btn.clicked.connect(self._capture_selected)
        btn_col.addWidget(cap_btn)
        input_row.addLayout(btn_col)
        cl.addLayout(input_row)

        # Quick suggestion chips
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for label, prompt in (
            (
                "Greet Practice Lab",
                "Click the blank practice field. Type Hello, Founder Labs exactly once. Verify the text and stop. Leave Save untouched.",
            ),
            (
                "Guide me on screen",
                "Highlight the blank practice field using an overlay annotation so I can click it myself.",
            ),
            (
                "Inspect window",
                "Inspect the active target window and tell me what controls are visible using ask_user.",
            ),
        ):
            chip = QPushButton(label)
            chip.setObjectName("ChipBtn")
            chip.clicked.connect(lambda _c=False, p=prompt: self.task_input.setPlainText(p))
            chips.addWidget(chip)
        chips.addStretch(1)
        self.live_cap_label = QLabel("Live API: check model in Permissions")
        self.live_cap_label.setStyleSheet("color: #64748b; font-size: 11px;")
        chips.addWidget(self.live_cap_label)
        cl.addLayout(chips)
        root.addWidget(cmd_card)

        # Main Split Workspace
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: Proposed Action Card + Session Feed
        left_panel = QWidget()
        lp = QVBoxLayout(left_panel)
        lp.setContentsMargins(0, 0, 0, 0)
        lp.setSpacing(10)

        prop_card = QFrame()
        prop_card.setObjectName("Card")
        pl = QVBoxLayout(prop_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(8)
        pt = QLabel("PROPOSED ACTION & APPROVAL")
        pt.setStyleSheet("font-size: 10px; font-weight: 700; color: #64748b;")
        pl.addWidget(pt)

        self.proposal_label = QLabel("No proposed action yet. Enter a command above to start.")
        self.proposal_label.setWordWrap(True)
        self.proposal_label.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        pl.addWidget(self.proposal_label)

        self.proposal_json = QPlainTextEdit()
        self.proposal_json.setReadOnly(True)
        self.proposal_json.setMaximumHeight(110)
        self.proposal_json.setStyleSheet(
            "font-family: Consolas, Menlo, monospace; font-size: 11px; color: #a5b4fc;"
        )
        pl.addWidget(self.proposal_json)

        approve_row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve Once")
        self.approve_btn.setObjectName("SuccessBtn")
        self.approve_btn.setEnabled(False)
        self.approve_btn.clicked.connect(self._on_approve_once)
        approve_row.addWidget(self.approve_btn)

        self.reject_btn = QPushButton("Reject")
        self.reject_btn.setEnabled(False)
        self.reject_btn.clicked.connect(lambda: self._on_reject("rejected"))
        approve_row.addWidget(self.reject_btn)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(lambda: self._on_reject("cancelled"))
        approve_row.addWidget(self.cancel_btn)
        pl.addLayout(approve_row)
        lp.addWidget(prop_card)

        hist_card = QFrame()
        hist_card.setObjectName("Card")
        hl = QVBoxLayout(hist_card)
        hl.setContentsMargins(14, 12, 14, 12)
        hl.setSpacing(6)
        ht = QLabel("LIVE STEP TIMELINE")
        ht.setStyleSheet("font-size: 10px; font-weight: 700; color: #64748b;")
        hl.addWidget(ht)
        self.history_list = QListWidget()
        hl.addWidget(self.history_list, 1)
        lp.addWidget(hist_card, 1)
        splitter.addWidget(left_panel)

        # Right: Live Window Monitor + Mask/Crop Controls
        right_panel = QFrame()
        right_panel.setObjectName("Card")
        rp = QVBoxLayout(right_panel)
        rp.setContentsMargins(14, 12, 14, 12)
        rp.setSpacing(8)

        mon_hdr = QHBoxLayout()
        mt = QLabel("TARGET WINDOW MONITOR")
        mt.setStyleSheet("font-size: 10px; font-weight: 700; color: #64748b;")
        mon_hdr.addWidget(mt)
        mon_hdr.addStretch(1)
        self.telemetry_label = QLabel("Client-only · Overlay ready")
        self.telemetry_label.setStyleSheet("font-size: 11px; color: #94a3b8;")
        mon_hdr.addWidget(self.telemetry_label)
        rp.addLayout(mon_hdr)

        self.canvas = ImagePreviewCanvas()
        self.canvas.mask_added.connect(self._on_mask_added)
        self.canvas.crop_changed.connect(self._on_crop_changed)
        rp.addWidget(self.canvas, 1)

        overlay_row = QHBoxLayout()
        self.mode_none_btn = QPushButton("View")
        self.mode_mask_btn = QPushButton("Draw Mask")
        self.mode_crop_btn = QPushButton("Draw Crop")
        clear_overlays_btn = QPushButton("Clear Overlays")
        self.mode_none_btn.clicked.connect(lambda: self.canvas.set_mode("none"))
        self.mode_mask_btn.clicked.connect(lambda: self.canvas.set_mode("mask"))
        self.mode_crop_btn.clicked.connect(lambda: self.canvas.set_mode("crop"))
        clear_overlays_btn.clicked.connect(self._clear_overlays)
        overlay_row.addWidget(self.mode_none_btn)
        overlay_row.addWidget(self.mode_mask_btn)
        overlay_row.addWidget(self.mode_crop_btn)
        overlay_row.addWidget(clear_overlays_btn)
        overlay_row.addStretch(1)
        self.save_images_cb = QCheckBox("Save redacted PNGs")
        self.save_images_cb.setChecked(False)
        overlay_row.addWidget(self.save_images_cb)
        rp.addLayout(overlay_row)

        splitter.addWidget(right_panel)
        splitter.setSizes([450, 620])
        root.addWidget(splitter, 1)
        return page

    # ------------------------------------------------------------------ Navigation & Modes
    def _switch_page(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", i == idx)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if idx == 2:
            self.memory_tab.refresh()
        elif idx == 3:
            self.artifacts_tab.refresh()

    def _sync_permissions_from_memory(self) -> None:
        self.browser_control_granted = self.memory.get_permission("browser") or self.memory.get_permission("auto_run")
        self.session_trusted = self.memory.get_permission("auto_run")
        self.voice_speaker.enabled = self.memory.get_permission("voice")
        self.permissions_tab.sync_permission_checkboxes()

    def _set_mode(self, mode: OperatingMode) -> None:
        if mode in ("approve", "auto") and not self.controller.input_enabled:
            cap, inp = self.adapter.check_permissions()
            if cap.state != "granted" or inp.state != "granted" or not self._hotkey_ok:
                QMessageBox.warning(
                    self,
                    "Permissions Required",
                    "Capture, input, and emergency stop must be ready before enabling Approve or Auto control.",
                )
                mode = "preview"
            else:
                self.controller.input_enabled = True
                self.permissions_tab.enable_input_cb.blockSignals(True)
                self.permissions_tab.enable_input_cb.setChecked(True)
                self.permissions_tab.enable_input_cb.blockSignals(False)
        elif mode in ("preview", "guide"):
            self._auto_loop_active = False
            self._auto_timer.stop()
            if mode == "preview":
                self.controller.input_enabled = False
                self.permissions_tab.enable_input_cb.blockSignals(True)
                self.permissions_tab.enable_input_cb.setChecked(False)
                self.permissions_tab.enable_input_cb.blockSignals(False)

        self._mode = mode
        self.controller.operating_mode = mode
        for key, btn in self._mode_buttons.items():
            btn.setProperty("active", key == mode)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        badge_map = {
            "preview": ("● PREVIEW MODE", "#fbbf24", "rgba(245,158,11,0.14)", "rgba(245,158,11,0.35)"),
            "guide": ("● GUIDE OVERLAY", "#22d3ee", "rgba(34,211,238,0.14)", "rgba(34,211,238,0.35)"),
            "approve": ("● APPROVE EACH", "#4ade80", "rgba(34,197,94,0.14)", "rgba(34,197,94,0.35)"),
            "auto": ("● AUTO CONTROL", "#a5b4fc", "rgba(99,102,241,0.20)", "rgba(99,102,241,0.50)"),
        }
        txt, fg, bg, bd = badge_map[mode]
        self.mode_pill.setText(txt)
        self.mode_pill.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {bd};"
            "padding: 4px 10px; border-radius: 6px; font-weight: 700; font-size: 11px;"
        )
        self.hud.set_state(txt.replace("● ", ""), f"Mode switched to {mode}", fg)
        if mode == "preview":
            self.overlay.clear_annotation()
        self._set_status(f"Operating mode: {mode.upper()}")

    def _on_key_saved(self) -> None:
        self._has_key_cached = self.credentials.has_key()
        self.gemini.select_model(None)
        self._auto_select_gemini_model()

    def _on_model_updated(self, model_id: str) -> None:
        self.model_chip.setText(f"Model: {model_id}")
        if model_id and "gemini" in model_id.lower():
            self.memory.set_preferred_gemini_model(model_id)
        live_info = self.live_bridge.inspect(model_id)
        self.live_cap_label.setText(
            "Gemini Live API ready (v1beta)" if live_info.supported else "Fast Gemini structured loop"
        )

    def _toggle_live_feed(self, enabled: bool) -> None:
        if enabled:
            self.live_btn.setText("Live Feed: On (1 FPS)")
            self._live_timer.start()
            self._poll_live_frame()
        else:
            self.live_btn.setText("Live Feed: Off")
            self._live_timer.stop()

    def _poll_live_frame(self) -> None:
        if self._selected_window is None or self._active_worker is not None:
            return
        try:
            frame = self.adapter.capture_window_client(self._selected_window.handle)
        except CaptureError:
            return
        self._last_frame = frame
        self.canvas.set_image(frame.image)
        self.canvas.set_overlays(masks=self._masks, crop=self._crop, click_marker=None)
        self.telemetry_label.setText(
            f"{frame.geometry.image_width_px}×{frame.geometry.image_height_px} px · "
            f"{frame.geometry.dpi_scale}× DPI · Live"
        )

    def _toggle_hud(self) -> None:
        if self.hud.isVisible():
            self.hud.hide()
        else:
            self.hud.show()
            self.hud.raise_()

    def _restore_from_hud(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_activate_hotkey(self) -> None:
        """Global Ctrl+Tab toggle: show capsule ON if hidden, hide it OFF if visible."""
        if self.hud.isVisible():
            if self._continuous_mic or self.voice_recorder.is_recording:
                self._continuous_mic = False
                self._voice_wav_queue.clear()
                self._command_queue.clear()
                self.voice_recorder.cancel()
                self.hud.set_recording(False)
            self.overlay.clear_annotation()
            self.hud.hide()
            return
        self.hud.show()
        self.hud.raise_()
        self.hud.position_top_center()

    def _on_mic_hotkey_toggle(self) -> None:
        """Global Ctrl+Shift tap: ensure capsule is visible and toggle continuous mic ON / OFF."""
        if not self.hud.isVisible():
            self.hud.show()
            self.hud.raise_()
            self.hud.position_top_center()
        self._on_hud_mic_toggle()

    def _start_worker(
        self,
        fn: Callable[[], object],
        on_ok: Callable[[object], None],
        on_err: Callable[[str], None],
    ) -> _TaskWorker:
        """Run blocking work in a QThread retained until `finished` (prevents Qt6Core 0xc0000409 crash)."""
        worker = _TaskWorker(fn)
        self._live_workers.add(worker)

        def _safe_ok(res: object) -> None:
            try:
                on_ok(res)
            except Exception as exc:
                self._append_history(f"⚠ UI error: {redact_secrets(str(exc))}")

        def _safe_err(err: str) -> None:
            try:
                on_err(err)
            except Exception as exc:
                self._append_history(f"⚠ Error handler issue: {redact_secrets(str(exc))}")

        def _cleanup(w: _TaskWorker = worker) -> None:
            self._live_workers.discard(w)
            w.deleteLater()

        worker.finished_ok.connect(_safe_ok)
        worker.failed.connect(_safe_err)
        worker.finished.connect(_cleanup)
        worker.start()
        return worker

    def _get_browser_permission_status(self) -> tuple[bool, str]:
        if self.session_trusted:
            return True, "Approved once (saved locally). Fast open/close/browser commands run without repeated popups. Click Test to revoke."
        if self._installed_browsers:
            bname = self._installed_browsers[0][0]
            return False, f"Not granted yet ({bname} detected). You will be asked once before any system/browser action."
        return False, "Not granted yet."

    def _prompt_browser_permission_toggle(self) -> None:
        if self.session_trusted or self.browser_control_granted:
            self.browser_control_granted = False
            self.session_trusted = False
            self.memory.data.session_trust_saved = False
            self.memory.save()
            self._awaiting_browser_permission = False
            self.hud.set_approval_labels("Approve", "Reject")
            self.hud.set_state("REVOKED", "One-time permission revoked. Will ask again.", "#f59e0b", show_drawer=True)
            self.permissions_tab.refresh_all()
            return
        self._request_browser_permission(pending_command=None)

    def _request_browser_permission(self, pending_command: str | None) -> None:
        bname = self._installed_browsers[0][0] if self._installed_browsers else "your apps & browser"
        self._pending_browser_command = pending_command
        self._awaiting_browser_permission = True
        self.hud.set_approval_labels("Allow Once (Auto)", "Deny")
        self.hud.set_state(
            "APPROVE ONCE",
            f"Allow FounderDesktop to open/close safe apps, folders & {bname} automatically? "
            "(Destructive/password/security actions still pause.)",
            "#f59e0b",
            show_drawer=True,
            show_approval=True,
            active_pulse=False,
        )
        self.voice_speaker.speak("Approve once to let me run safe apps, folders, and browser tasks automatically?")

    def _execute_local_action(self, action: PlannedAction, command: str) -> str:
        if action.action == "open_url" and action.url:
            msg = execute_open_url(action.url, new_window=bool(action.new_window))
            QTimer.singleShot(1200, self._select_open_browser_window)
        elif action.action == "browser_tab" and action.tab_action:
            msg = execute_browser_tab(action.tab_action)
        elif action.action == "open_app" and action.app_name:
            msg = execute_open_app(action.app_name)
            QTimer.singleShot(1200, self.refresh_windows)
        elif action.action == "close_app" and action.app_name:
            msg = execute_close_app(action.app_name)
            QTimer.singleShot(500, self.refresh_windows)
        elif action.action == "open_path" and action.path:
            msg = execute_open_path(action.path, new_window=bool(action.new_window))
        else:
            raise ValueError(f"Unsupported local fast action: {action.action}")
        self.memory.record_command(command, msg)
        self._append_history(f"⚡ {msg}")
        return msg

    def _handle_memory_command(self, cmd: str) -> str | None:
        m = re.match(r"^(?:remember(?:\s+that)?|save\s+note|learn)\s+(.+)$", cmd, re.I)
        if not m:
            return None
        body = m.group(1).strip()
        # Check alias syntax: "remember my folder is C:\..."
        m_alias = re.match(r"^(.+?)\s+(?:is|means|=|->)\s+(.+)$", body, re.I)
        if m_alias and (m_alias.group(2).strip().startswith(("http://", "https://")) or re.match(r"^[a-zA-Z]:\\", m_alias.group(2).strip())):
            phrase, target = m_alias.group(1).strip(), m_alias.group(2).strip()
            self.memory.set_alias(phrase, target)
            return f"Saved local shortcut: '{phrase}'."
        saved = self.memory.add_instruction(body)
        return f"Saved to local memory: {saved[:80]}"

    def _on_language_changed(self, code: str) -> None:
        self._language_pref = code
        label = {"auto": "Auto (EN + తెలుగు)", "en": "English", "te": "తెలుగు (Telugu)"}.get(code, code)
        self._set_status(f"Language set to: {label}")
        self.hud.set_state("LANGUAGE", f"Active language: {label}", "#22d3ee", show_drawer=True)

    def _is_screen_analysis_command(self, cmd: str) -> bool:
        return bool(
            re.search(
                r"\b(analyze|inspect|summarize|explain|what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|"
                r"read\s+(?:my\s+|the\s+)?screen|describe\s+(?:this\s+|the\s+)?window|"
                r"screen\s+lo\s+em|స్క్రీన్)\b",
                cmd,
                re.I,
            )
        )

    def _run_quick_screen_analysis(self, question: str = "") -> None:
        if not self.gemini.selected_model:
            self._queued_command = question or "analyze screen"
            self._auto_select_gemini_model()
            return
        self.refresh_windows()
        # Prefer the foreground window (excluding our own capsule/overlay/studio)
        target = None
        fg = self.adapter.get_foreground_handle()
        for w in self._windows:
            if w.handle == fg:
                target = w
                break
        if target is None:
            target = self._selected_window or (self._windows[0] if self._windows else None)
        if target is None:
            self.hud.set_state("NO WINDOW", "Open a window to analyze.", "#f59e0b", show_drawer=True)
            return
        try:
            frame = self.adapter.capture_window_client(target.handle)
        except CaptureError as exc:
            self.hud.set_state("CAPTURE BLOCKED", str(exc), "#f59e0b", show_drawer=True)
            return

        key = self.credentials.get_key()
        model_id = self.gemini.selected_model
        lang = self._language_pref
        mem_ctx = self.memory.format_prompt_context()
        t0 = time.perf_counter()
        self.hud.set_state("ANALYZING", f"Scanning {target.sanitized_label}...", "#22d3ee", show_drawer=True, active_pulse=True)

        def _work() -> object:
            return self.gemini.analyze_screen_quick(
                api_key=key,
                image=frame.image,
                question=question,
                language_pref=lang,
                memory_context=mem_ctx,
                model_id=model_id,
            )

        self._analyze_worker = self._start_worker(
            _work,
            lambda summary: self._on_screen_analyzed(str(summary), target.sanitized_label, time.perf_counter() - t0),
            self._on_gemini_step_failed,
        )

    def _on_screen_analyzed(self, summary: str, label: str, elapsed_s: float) -> None:
        if self.gemini.last_switch_note and self.gemini.selected_model:
            self._on_model_updated(self.gemini.selected_model)
        self._append_history(f"👁 [{label} · {elapsed_s:.1f}s] {summary}")
        self.hud.set_state(
            f"SCREEN · {elapsed_s:.1f}s",
            summary,
            "#22d3ee",
            show_drawer=True,
            active_pulse=False,
        )
        self.voice_speaker.speak(summary, language=self._language_pref)

    def _on_hud_command(self, cmd: str) -> None:
        clean = (cmd or "").strip()
        if not clean:
            return
        self.task_input.setPlainText(clean)

        # Security audit guard: immediately pause & warn on sensitive commands (zero tokens used)
        if re.search(
            r"\b(password|passcode|otp|2fa|cvv|pin\s*code|credit\s*card|debit\s*card|bank\s*transfer|pay\s*now|checkout|delete\s+all|format\s+disk|rm\s+-rf|powershell|cmd\.exe|regedit|uac)\b",
            clean,
            re.I,
        ):
            msg = "Paused for security. Please handle passwords, payments, deletion, or system prompts manually."
            self._append_history("🛡 Security pause: blocked sensitive command (redacted).")
            self.hud.set_state("SECURITY PAUSE", msg, "#f59e0b", show_drawer=True, active_pulse=False)
            self._speak_with_echo_guard("Paused for your security. Please complete that step manually.")
            return

        # 0) Local memory instruction saving (<10ms, zero cloud call!)
        mem_reply = self._handle_memory_command(clean)
        if mem_reply:
            self._append_history(f"🧠 {mem_reply}")
            self.hud.set_state("SAVED TO MEMORY", mem_reply, "#22c55e", show_drawer=True, active_pulse=False)
            self.voice_speaker.speak(mem_reply)
            return

        # 0.5) Quick active-window screen analysis (fast 1024px JPEG -> Gemini)
        if self._is_screen_analysis_command(clean):
            self._run_quick_screen_analysis(clean)
            return

        # 0.7) Multi-step YouTube search + direct auto-play (zero Gemini 503 dependency!)
        yt_intent = parse_youtube_search_play(clean)
        if yt_intent is not None:
            yt_query, wants_play = yt_intent
            if not self.session_trusted and not self.browser_control_granted:
                self._request_browser_permission(pending_command=clean)
                return
            from urllib.parse import quote_plus

            yt_search_url = f"https://www.youtube.com/results?search_query={quote_plus(yt_query)}"
            if wants_play and not self.memory.get_permission("media"):
                try:
                    execute_open_url(yt_search_url, new_window=False)
                except Exception as exc:
                    self.hud.set_state("BLOCKED", str(exc), "#ef4444", show_drawer=True)
                    return
                msg = (
                    f"Opened YouTube search for “{yt_query}”. "
                    "Enable 'Play Media & Videos' in Studio → Permissions & Gemini to auto-play songs."
                )
                self.hud.set_state("MEDIA PERMISSION", msg, "#f59e0b", show_drawer=True, active_pulse=False)
                self._speak_with_echo_guard("Please enable Play Media permission in Settings to auto-play videos.")
                return

            if wants_play:
                self.hud.set_state(
                    "PLAYING · YOUTUBE",
                    f"Finding & playing “{yt_query}” on YouTube...",
                    "#22d3ee",
                    show_drawer=True,
                    active_pulse=True,
                )

                def _resolve_and_open() -> object:
                    watch_url = resolve_youtube_top_video_url(yt_query, timeout=6.0)
                    return watch_url

                def _on_resolved(watch_url: object) -> None:
                    target_url = str(watch_url) if watch_url else yt_search_url
                    try:
                        msg = execute_open_url(target_url, new_window=False)
                        self.memory.record_command(clean, f"YouTube {'play' if watch_url else 'search'}: {yt_query}")
                        self._append_history(f"▶ YouTube '{yt_query}' — {msg}")
                    except Exception as exc:
                        self.hud.set_state("BLOCKED", str(exc), "#ef4444", show_drawer=True)
                        return
                    if watch_url:
                        self.hud.set_state("PLAYING", f"Playing “{yt_query}” on YouTube!", "#22c55e", show_drawer=True, active_pulse=False)
                        self._speak_with_echo_guard(f"Playing {yt_query} on YouTube.")
                    elif self.gemini.selected_model:
                        self.hud.set_state(
                            "STEP 2/2 · OPENING VIDEO",
                            f"Opened search for “{yt_query}”. Clicking top video...",
                            "#22d3ee",
                            show_drawer=True,
                            active_pulse=True,
                        )
                        QTimer.singleShot(2800, lambda q=yt_query: self._followup_play_youtube_top_result(q))
                    else:
                        self.hud.set_state("DONE", f"Opened YouTube search for “{yt_query}”.", "#22c55e", show_drawer=True)

                self._start_worker(
                    _resolve_and_open,
                    _on_resolved,
                    lambda err: self.hud.set_state("YOUTUBE ERROR", err[:120], "#ef4444", show_drawer=True),
                )
                return

            try:
                msg = execute_open_url(yt_search_url, new_window=False)
                self.memory.record_command(clean, f"YouTube search: {yt_query}")
                self._append_history(f"⚡ YouTube search '{yt_query}' — {msg}")
                self.hud.set_state("DONE", f"Opened YouTube search for “{yt_query}”.", "#22c55e", show_drawer=True, active_pulse=False)
                self._speak_with_echo_guard(f"Opened YouTube search for {yt_query}.")
            except Exception as exc:
                self.hud.set_state("BLOCKED", str(exc), "#ef4444", show_drawer=True)
            return

        # 1) Check learned local command cache (<1ms!) for single-step commands only
        compound = is_compound_command(clean)
        learned = None if compound else self.memory.lookup_learned_command(clean)
        fast_action: PlannedAction | None = None
        if learned is not None:
            try:
                learned_payload = {k: v for k, v in learned.items() if k != "count"}
                fast_action = PlannedAction.model_validate(learned_payload)
            except Exception:
                fast_action = None
        if fast_action is None and not compound:
            fast_action = try_local_fast_route(clean, aliases=self.memory.data.aliases)
        if fast_action is not None:
            if not self.session_trusted and not self.browser_control_granted:
                self._request_browser_permission(pending_command=clean)
                return
            try:
                msg = self._execute_local_action(fast_action, clean)
                self.memory.learn_command(clean, fast_action.model_dump(exclude_none=True))
                self.memory_tab.refresh()
                self.hud.set_state("DONE · <1ms", msg, "#22c55e", show_drawer=True, active_pulse=False)
                # Zero-token local voice confirmation ("Opening Google Chrome", "Closed Google Chrome", etc.)
                spoken = msg.replace("Opened ", "Opening ").replace("Closed ", "Closing ")
                self._speak_with_echo_guard(spoken, language=self._language_pref)
            except Exception as exc:
                self.hud.set_state("BLOCKED", str(exc), "#ef4444", show_drawer=True)
            return

        # 2) Needs Gemini reasoning — queue seamlessly if model still connecting
        if not self.gemini.selected_model:
            if self._has_key_cached or self.credentials.has_key():
                self._has_key_cached = True
                self._queued_command = clean
                self.hud.set_state("CONNECTING", "Connecting Gemini to run your command...", "#6366f1", show_drawer=True, active_pulse=True)
                self._auto_select_gemini_model()
            else:
                self.hud.set_state(
                    "API KEY NEEDED",
                    "Open menu (⋮) → Open Studio / API Key to add your Gemini key.",
                    "#f59e0b",
                    show_drawer=True,
                )
            return

        # Ask one-time approval before any system/browser control
        if not self.session_trusted and not self.browser_control_granted:
            self._request_browser_permission(pending_command=clean)
            return

        # Browser/app fast Gemini router (single call, handles open_app/close_app/open_path/open_url!)
        self._run_fast_browser_command(clean)

    def _select_open_browser_window(self) -> WindowInfo | None:
        self.refresh_windows()
        for w in self._windows:
            if w.process_name.lower() in ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe"):
                self._selected_window = w
                return w
        return None

    def _followup_play_youtube_top_result(self, query: str) -> None:
        """Step 2 of YouTube play commands: focus Chrome and let Gemini click the first matching video."""
        bwin = self._select_open_browser_window()
        if bwin is None:
            self.hud.set_state("READY", f"Opened YouTube search for “{query}”. Click a video to play.", "#f59e0b", show_drawer=True)
            return
        self.controller.input_enabled = True
        self._set_mode("auto")
        self.task_input.setPlainText(
            f"Click the first video result thumbnail or title matching '{query}' on YouTube so it opens and plays, then return done."
        )
        self._on_ask_gemini()

    def _run_fast_browser_command(self, command: str) -> None:
        bname = self._installed_browsers[0][0] if self._installed_browsers else "default browser"
        key = self.credentials.get_key()
        model_id = self.gemini.selected_model
        mem_ctx = self.memory.format_prompt_context()
        self.hud.set_state("WORKING", f"Executing: {command[:48]}", "#6366f1", show_drawer=True, active_pulse=True)

        def _work() -> object:
            return self.gemini.plan_fast_command(
                api_key=key,
                command=command,
                browser_name=bname,
                memory_context=mem_ctx,
                model_id=model_id,
            )

        self._fast_worker = self._start_worker(
            _work,
            lambda action: self._on_fast_browser_action(action, command, bname, None),
            self._on_gemini_step_failed,
        )

    def _on_fast_browser_action(self, action: PlannedAction, command: str, bname: str, _bexe: str | None) -> None:
        if self.gemini.last_switch_note and self.gemini.selected_model:
            self._on_model_updated(self.gemini.selected_model)
            self._append_history(f"⇄ {self.gemini.last_switch_note}")
        if action.action in ("open_url", "open_app", "close_app", "open_path", "browser_tab"):
            try:
                msg = self._execute_local_action(action, command)
                # Do NOT cache compound multi-step commands so they never get truncated on repeats
                if not is_compound_command(command):
                    self.memory.learn_command(command, action.model_dump(exclude_none=True))
                    self.memory_tab.refresh()
            except Exception as exc:
                self.hud.set_state("BLOCKED", str(exc), "#ef4444", show_drawer=True)
                return
            self.hud.set_state("DONE", msg, "#22c55e", show_drawer=True, active_pulse=False)
            self.voice_speaker.speak(msg)
            return

        # Not a direct local/browser action — fall through to visual UI control cleanly
        # (NO repeated Consent modal when session_trusted is True!)
        bwin = self._select_open_browser_window()
        if bwin is not None or self._selected_window is not None:
            if self.session_trusted:
                self._set_mode("auto")
            else:
                self._set_mode("approve")
            self.task_input.setPlainText(command)
            self._on_ask_gemini()
        else:
            msg = action.reason or "Open the target app or try a simpler command."
            self.hud.set_state("READY", msg, "#f59e0b", show_drawer=True)
            self.voice_speaker.speak(msg)

    def _on_hud_mic_toggle(self) -> None:
        if self.voice_recorder.is_recording or self._continuous_mic:
            # User explicitly turned the microphone OFF — instant visual reset first
            self._continuous_mic = False
            self._voice_wav_queue.clear()
            self.hud.set_recording(False)
            self.hud.set_state("MIC OFF", "Continuous listening stopped.", "#64748b", show_drawer=False, active_pulse=False)
            self.voice_recorder.stop_and_emit()
            return
        if not self._has_key_cached:
            self._has_key_cached = self.credentials.has_key()
        if not self._has_key_cached:
            self.hud.set_state(
                "API KEY NEEDED",
                "Open menu (⋮) → Open Studio / API Key to save your Gemini key.",
                "#f59e0b",
                show_drawer=True,
            )
            return
        # Flip indicator IMMEDIATELY so Ctrl+Shift feels zero-lag, then open audio device right after paint
        self._continuous_mic = True
        self.hud.set_recording(True)
        self.hud.repaint()

        def _deferred_start() -> None:
            if not self._continuous_mic:
                return
            if not self.voice_recorder.start():
                self._continuous_mic = False
                self.hud.set_recording(False)

        QTimer.singleShot(0, _deferred_start)

    def _on_hud_send_pressed(self) -> None:
        if self.voice_recorder.is_recording:
            # Submit buffered speech NOW without turning the continuous mic OFF!
            if self._continuous_mic:
                self.voice_recorder.flush_now()
            else:
                self.voice_recorder.stop_and_emit()
                self.hud.set_recording(False)

    def _on_voice_error(self, msg: str) -> None:
        self._continuous_mic = False
        self.hud.set_recording(False)
        self.hud.set_state("MIC ERROR", msg, "#ef4444", show_drawer=True)
        self._set_status(msg)

    def _on_tts_toggled(self, enabled: bool) -> None:
        self.voice_speaker.enabled = enabled
        self._set_status(f"Spoken voice reply {'enabled' if enabled else 'muted'}.")

    def _quit_app(self) -> None:
        from PySide6.QtWidgets import QApplication

        self.close()
        QApplication.quit()

    def _auto_select_gemini_model(self) -> None:
        key = self.credentials.get_key()
        self._has_key_cached = bool(key)
        if not key or self.gemini.verified_model:
            return
        preferred = (self.gemini.selected_model or self.memory.data.preferred_gemini_model or "").strip()
        if not preferred:
            self.hud.set_state("CONNECTING", "Picking the fastest Gemini model...", "#6366f1", active_pulse=True)

        def _probe() -> object:
            # Fast path: verify last known working Gemini model first before probing the whole list
            if preferred and "gemini" in preferred.lower():
                try:
                    self.gemini.verify_selected_model(key, preferred)
                    try:
                        opts = self.gemini.list_available_models(key)
                    except Exception:
                        opts = []
                    return (opts, preferred, None)
                except GeminiUnavailableError as exc:
                    if exc.category in ("auth", "missing_key", "missing_sdk", "runtime_file"):
                        raise
            opts = self.gemini.list_available_models(key)
            chosen = None
            last_err = None
            for opt in opts[:10]:
                try:
                    self.gemini.verify_selected_model(key, opt.model_id)
                    chosen = opt.model_id
                    break
                except GeminiUnavailableError as exc:
                    last_err = str(exc)
                    if exc.category in ("auth", "missing_key", "missing_sdk", "runtime_file"):
                        raise
                    continue
                except Exception as exc:
                    last_err = str(exc)
                    continue
            return (opts, chosen, last_err)

        self._auto_model_worker = self._start_worker(
            _probe,
            self._on_auto_model_ready,
            lambda err: self.hud.set_state("GEMINI PAUSED", err[:120], "#ef4444", show_drawer=True),
        )

    def _on_auto_model_ready(self, result: object) -> None:
        opts, chosen, last_err = result  # type: ignore[misc]
        if opts:
            self.permissions_tab.model_combo.blockSignals(True)
            self.permissions_tab.model_combo.clear()
            for opt in opts:
                self.permissions_tab.model_combo.addItem(f"{opt.model_id} — {opt.display_name}", opt.model_id)
            if chosen:
                idx = self.permissions_tab.model_combo.findData(chosen)
                if idx >= 0:
                    self.permissions_tab.model_combo.setCurrentIndex(idx)
            self.permissions_tab.model_combo.blockSignals(False)
        if chosen:
            fallback_ids = [o.model_id for o in opts] if opts else self.memory.data.cached_gemini_models
            self.memory.set_preferred_gemini_model(chosen, fallback_models=fallback_ids)
            if fallback_ids:
                self.gemini.set_fallback_models(fallback_ids)
            self._on_model_updated(chosen)
            self.permissions_tab.refresh_all()
            if not self._continuous_mic:
                self.hud.set_state(
                    "READY",
                    f"Connected to {chosen}. Tap the mic or press Ctrl+Shift!",
                    "#22c55e",
                    show_drawer=False,
                    active_pulse=False,
                )
            self._set_status(f"Gemini ready: {chosen}")
            if self._queued_command:
                queued = self._queued_command
                self._queued_command = None
                QTimer.singleShot(100, lambda c=queued: self._on_hud_command(c))
            if self._voice_wav_queue:
                QTimer.singleShot(120, self._drain_voice_queue)
        else:
            self.hud.set_state(
                "GEMINI PAUSED",
                last_err or "Could not verify an accessible Gemini model.",
                "#ef4444",
                show_drawer=True,
            )

    def _on_voice_utterance_ready(self, wav_bytes: bytes) -> None:
        """Queue a spoken command while keeping the microphone continuously ON."""
        if not wav_bytes:
            return
        self._voice_wav_queue.append(wav_bytes)
        self._drain_voice_queue()

    def _on_voice_recorded(self, wav_bytes: bytes) -> None:
        if not self._continuous_mic:
            self.hud.set_recording(False)
        if not wav_bytes:
            if not self._continuous_mic:
                self.hud.set_state("IDLE", "No audio captured.", "#64748b", show_drawer=False)
            return
        self._voice_wav_queue.append(wav_bytes)
        self._drain_voice_queue()

    def _drain_voice_queue(self) -> None:
        if self._voice_worker_busy or not self._voice_wav_queue:
            return
        if not self.gemini.selected_model:
            self.hud.set_state(
                "CONNECTING", "Selecting an accessible Gemini model first...", "#f59e0b", show_drawer=True, active_pulse=True
            )
            self._auto_select_gemini_model()
            return

        wav_bytes = self._voice_wav_queue.popleft()
        key = self.credentials.get_key()
        model_id = self.gemini.selected_model
        lang = self._language_pref
        self._voice_worker_busy = True
        self.hud.set_state(
            "UNDERSTANDING" if not self._continuous_mic else "LISTENING · PROCESSING",
            "Understanding command (mic stays ON)...",
            "#6366f1",
            show_drawer=True,
            active_pulse=True,
        )

        def _transcribe() -> object:
            return self.gemini.understand_voice_command(
                api_key=key, wav_bytes=wav_bytes, language_pref=lang, model_id=model_id
            )

        self._voice_worker = self._start_worker(
            _transcribe,
            self._on_voice_understood,
            self._on_voice_worker_failed,
        )

    def _on_voice_worker_failed(self, err: str) -> None:
        self._voice_worker_busy = False
        self._append_history(f"⚠ Voice error: {err}")
        if self._continuous_mic and self.voice_recorder.is_recording:
            self.hud.set_state("LISTENING · RETRY", f"{err[:90]} (mic still ON)", "#f59e0b", show_drawer=True, active_pulse=True)
            self._drain_voice_queue()
        else:
            self._on_gemini_step_failed(err)

    def _speak_with_echo_guard(self, text: str, *, language: str = "en") -> None:
        if not text or not self.voice_speaker.enabled:
            return
        # Briefly mute VAD pickup while local TTS speaks so mic doesn't transcribe its own reply
        est_seconds = min(5.0, max(1.0, len(text) / 14.0))
        if self._continuous_mic:
            self.voice_recorder.mute_for(est_seconds)
        self.voice_speaker.speak(text, language=language)

    def _on_voice_understood(self, result: object) -> None:
        self._voice_worker_busy = False
        if self.gemini.last_switch_note and self.gemini.selected_model:
            self._on_model_updated(self.gemini.selected_model)
            self._append_history(f"⇄ {self.gemini.last_switch_note}")
        transcript = (getattr(result, "transcript", "") or "").strip()
        english_cmd = (getattr(result, "english_command", "") or "").strip()
        detected_lang = (getattr(result, "language", "en") or "en").strip().lower()
        reply = (getattr(result, "reply", "") or "").strip()
        is_action = bool(getattr(result, "is_desktop_action", False))

        if transcript:
            routed_cmd = english_cmd if (english_cmd and is_action) else transcript
            self.task_input.setPlainText(transcript)
            tag = "తె" if detected_lang == "te" else ("EN/తె" if detected_lang == "mixed" else "EN")
            self._append_history(f"🎙 [{tag}] {transcript}")
            if reply:
                self._append_history(f"◈ Gemini: {reply}")
                self._speak_with_echo_guard(reply, language=detected_lang)

            # Explicit voice stop phrases turn off continuous listening cleanly
            low_en = (english_cmd or transcript).lower().strip()
            if low_en in ("stop listening", "turn off mic", "turn off microphone", "stop mic", "mute mic"):
                self._continuous_mic = False
                self._voice_wav_queue.clear()
                self._command_queue.clear()
                self.voice_recorder.cancel()
                self.hud.set_recording(False)
                self.hud.set_state("MIC OFF", reply or "Stopped listening.", "#64748b", show_drawer=True, active_pulse=False)
                return

            if is_action:
                self._command_queue.append(routed_cmd)
                self.hud.set_state(
                    f"RUNNING · {tag}" if not self._continuous_mic else f"LISTENING · QUEUED ({len(self._command_queue)})",
                    f"“{transcript}”\n{reply}",
                    "#22d3ee",
                    show_drawer=True,
                    active_pulse=True,
                )
                self._drain_command_queue()
            else:
                self.hud.set_state(
                    f"GEMINI · {tag}" if not self._continuous_mic else f"LISTENING · {tag}",
                    f"“{transcript}”\n{reply or 'Done.'}",
                    "#ef4444" if self._continuous_mic else "#22c55e",
                    show_drawer=True,
                    active_pulse=self._continuous_mic,
                )
        elif self._continuous_mic and self.voice_recorder.is_recording:
            self.hud.set_state("LISTENING · EN/తె", "Still listening — speak your next command.", "#ef4444", show_drawer=True, active_pulse=True)

        # Immediately process next queued spoken utterance while keeping mic ON!
        if self._voice_wav_queue:
            self._drain_voice_queue()

    def _drain_command_queue(self) -> None:
        if self._command_busy or not self._command_queue:
            return
        next_cmd = self._command_queue.popleft()
        self._command_busy = True
        try:
            self._on_hud_command(next_cmd)
        finally:
            self._command_busy = False
            if self._command_queue:
                QTimer.singleShot(150, self._drain_command_queue)

    # ------------------------------------------------------------------ Keyboard 2x Esc
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self.controller.record_escape_press():
                self._on_emergency_stop()
                return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ Status & Helpers
    def _set_status(self, message: str) -> None:
        self.status_bar.showMessage(redact_secrets(message))

    def _append_history(self, line: str) -> None:
        self.history_list.insertItem(0, redact_secrets(line))

    def _on_input_mode_changed(self, enabled: bool) -> None:
        self.controller.input_enabled = enabled
        if enabled:
            if self._mode == "preview":
                self._set_mode("approve")
            self._set_status("Input armed. Choose Approve (step-by-step) or Auto (rapid safe loop).")
        else:
            self._auto_loop_active = False
            self._auto_timer.stop()
            self._set_mode("preview")

    def _show_practice_window(self) -> None:
        self.practice_window.show()
        self.practice_window.raise_()
        self.adapter.register_practice_handle(self.practice_window.window_handle())
        self.refresh_windows()

    def _load_sample_preview(self) -> None:
        sample = create_sample_preview_image()
        self._last_frame = None
        self._crop = None
        self._masks = []
        self.canvas.set_image(sample)
        self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
        self._set_status("Loaded synthetic sample preview (no live capture uploaded).")

    def refresh_windows(self) -> None:
        self.adapter.register_excluded_handle(int(self.winId()))
        self.adapter.register_excluded_handle(self.overlay.window_handle())
        self.adapter.register_excluded_handle(self.hud.window_handle())
        self.adapter.register_practice_handle(self.practice_window.window_handle())
        self._windows = self.adapter.list_windows()
        self.window_combo.blockSignals(True)
        self.window_combo.clear()
        for w in self._windows:
            tag = " [ELEVATED - BLOCKED]" if w.is_elevated else ""
            self.window_combo.addItem(f"{w.sanitized_label}{tag}", w.handle)
        self.window_combo.blockSignals(False)
        self._selected_window = self._windows[0] if self._windows else None

    def _on_window_selected(self, idx: int) -> None:
        if 0 <= idx < len(self._windows):
            self._selected_window = self._windows[idx]
            self._crop = None
            self._masks = []
            self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
            self.overlay.clear_annotation()

    def _on_mask_added(self, rect: CropRect) -> None:
        self._masks.append(rect)
        self._set_status(f"Added privacy mask ({rect.width}×{rect.height}px). Applied before upload.")

    def _on_crop_changed(self, rect: CropRect) -> None:
        self._crop = rect
        self._set_status(f"Set local crop ({rect.width}×{rect.height}px).")

    def _clear_overlays(self) -> None:
        self._crop = None
        self._masks = []
        self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
        self.overlay.clear_annotation()
        self._set_status("Cleared local crop, masks, and screen annotation.")

    def _capture_selected(self) -> CapturedFrame | None:
        if self._selected_window is None:
            self._set_status("Select a target window first (or click Open Practice Lab).")
            return None
        try:
            frame = self.adapter.capture_window_client(self._selected_window.handle)
        except CaptureError as exc:
            self._set_status(f"Capture rejected: {exc}")
            QMessageBox.warning(self, "Capture Rejected", str(exc))
            return None
        self._last_frame = frame
        self.canvas.set_image(frame.image)
        self.canvas.set_overlays(masks=self._masks, crop=self._crop, click_marker=None)
        self.telemetry_label.setText(
            f"{frame.geometry.image_width_px}×{frame.geometry.image_height_px} px · "
            f"{frame.geometry.dpi_scale}× DPI · Client-only"
        )
        return frame

    # ------------------------------------------------------------------ Execution Flow
    def _on_ask_gemini(self) -> None:
        task = self.task_input.toPlainText().strip()
        if not task:
            QMessageBox.information(self, "Command Required", "Enter a desktop command first.")
            return
        if self._selected_window is None:
            QMessageBox.information(self, "Window Required", "Select an ordinary target window first.")
            return
        if not self.gemini.selected_model:
            QMessageBox.warning(
                self,
                "Gemini Not Selected",
                "No Gemini model is selected. Open 'Permissions & Gemini', add your Gemini API key, "
                "click 'List Available Models', and select a Gemini model.\n\n"
                "Automatic provider switching is disabled; AI work is paused.",
            )
            return

        frame = self._capture_selected()
        if frame is None:
            return
        outgoing_img, _ = apply_crop_and_masks(frame.image, crop=self._crop, masks=self._masks)

        # Skip repeated consent modal once user has granted one-time session approval
        if not self.session_trusted and (self._mode != "auto" or not self._auto_loop_active):
            consent = OutgoingConsentDialog(
                image=outgoing_img,
                task=task,
                model_id=self.gemini.selected_model,
                destination=GEMINI_API_DESTINATION,
                parent=self,
            )
            if consent.exec() != QDialog.DialogCode.Accepted:
                self._set_status("Upload cancelled; no image sent to Gemini.")
                return

        if (
            self.controller.active_run is None
            or self.controller.stopped
            or bool(self.controller.active_run.ended_at)
        ):
            try:
                run = self.controller.start_run(
                    task=task,
                    window=self._selected_window,
                    save_images_opted_in=self.save_images_cb.isChecked(),
                )
                self._append_history(f"▶ Started run {run.run_id} ({run.model_id} · {self._mode})")
            except (InputBlockedError, GeminiUnavailableError) as exc:
                QMessageBox.warning(self, "Cannot Start Run", str(exc))
                return

        if self._mode == "auto":
            self._auto_loop_active = True

        self.controller.paused = False
        gen = self.controller.generation
        win = self._selected_window
        crop_copy = self._crop
        masks_copy = list(self._masks)

        self.propose_btn.setEnabled(False)
        self.hud.set_state(
            "THINKING",
            f"Planning: {task}",
            "#6366f1",
            show_drawer=True,
            active_pulse=True,
        )
        self._set_status("Requesting next step from Gemini (off UI thread)...")

        def _work() -> object:
            return self.controller.prepare_step_with_gemini(
                expected_generation=gen,
                window=win,
                captured_frame=frame,
                crop=crop_copy,
                masks=masks_copy,
            )

        self._active_worker = self._start_worker(
            _work,
            self._on_gemini_step_ready,
            self._on_gemini_step_failed,
        )

    def _auto_next_step(self) -> None:
        if not self._auto_loop_active or self.controller.stopped or self.controller.paused:
            return
        if self.controller.detect_cursor_takeover():
            self.controller.pause("Human cursor takeover detected — paused.")
            self._auto_loop_active = False
            self.overlay.clear_annotation()
            self._append_history("✋ Human moved mouse — paused and returned control.")
            self.hud.set_state("PAUSED", "Human cursor takeover detected", "#f59e0b")
            self._set_status("Human cursor takeover detected — automation paused.")
            return
        self._on_ask_gemini()

    def _show_overlay_for_action(self, action: PlannedAction, token: ApprovalToken | None) -> None:
        if self._last_frame is None or action.x is None or action.y is None:
            return
        crop = token.crop if token is not None else (self._crop or CropRect(0, 0, self._last_frame.image.width, self._last_frame.image.height))
        sx, sy = crop_norm_to_screen_point(action.x, action.y, crop, self._last_frame.geometry)
        bw = int(action.box_w * self._last_frame.geometry.client_width_logical) if action.box_w else None
        bh = int(action.box_h * self._last_frame.geometry.client_height_logical) if action.box_h else None
        color = "#22d3ee" if (self._mode == "guide" or action.action == "highlight") else "#6366f1"
        self.overlay.show_annotation(
            geometry=self._last_frame.geometry,
            screen_x=sx,
            screen_y=sy,
            label=f"{action.action} · {action.target}",
            box_w_px=bw,
            box_h_px=bh,
            color=color,
        )

    def _on_gemini_step_ready(self, result: object) -> None:
        self.propose_btn.setEnabled(True)
        self._active_worker = None
        action, token, redacted_crop, msg = result  # type: ignore[misc]
        self._set_status(msg)
        self.artifacts_tab.refresh()

        if action is None:
            self._auto_loop_active = False
            self._append_history(f"■ {msg}")
            self._set_approval_buttons(False)
            self.hud.set_state("STOPPED", msg, "#ef4444")
            return

        self.proposal_json.setPlainText(json.dumps(action.model_dump(exclude_none=True), indent=2))

        if token is None:
            self._auto_loop_active = False
            self.overlay.clear_annotation()
            self.proposal_label.setText(f"<b>{action.action.upper()}</b>: {msg}")
            self._append_history(f"✓ {action.action}: {msg}")
            self._set_approval_buttons(False)
            self.hud.set_state("DONE" if action.action == "done" else "PAUSED", msg, "#22c55e", show_drawer=True)
            return

        self._show_overlay_for_action(action, token)

        # Guide mode or highlight action: show on-screen overlay ONLY, never send input!
        if self._mode == "guide" or action.action == "highlight":
            if self._selected_window is not None:
                step = self.controller.execute_guide_highlight(
                    action=action,
                    window=self._selected_window,
                    redacted_crop=redacted_crop,
                )
                self._append_history(f"◎ Guided #{step.step_index}: {action.target} (no input sent)")
            token.revoked = True
            self.proposal_label.setText(
                f"<b>GUIDE OVERLAY</b> on <b>{action.target}</b><br>{action.reason}<br>"
                "<span style='color:#22d3ee;'>No mouse or keyboard input was sent — follow the overlay manually.</span>"
            )
            self._set_approval_buttons(False)
            self.hud.set_state("GUIDING", f"Pointing at: {action.target} — {action.reason}", "#22d3ee", show_drawer=True, active_pulse=True)
            self.artifacts_tab.refresh()
            return

        # Autonomous safe mode: check cursor takeover, execute once, schedule next step!
        if self._mode == "auto" and self._auto_loop_active and self._selected_window is not None:
            if self.controller.detect_cursor_takeover():
                token.revoked = True
                self._auto_loop_active = False
                self.controller.pause("Human cursor takeover detected.")
                self._append_history("✋ Human moved mouse — auto loop paused.")
                self.hud.set_state("PAUSED", "Human cursor takeover", "#f59e0b")
                return
            self._pending_token = token
            self._pending_action = action
            self._on_approve_once()
            if not self.controller.paused and not self.controller.stopped and self._auto_loop_active:
                self._auto_timer.start(350)
            return

        # Standard Approve / Preview single-action binding UI
        self._pending_token = token
        self._pending_action = action
        marker = (action.x, action.y) if (action.x is not None and action.y is not None) else None
        self.canvas.set_overlays(
            masks=self._masks,
            crop=self._crop,
            click_marker=marker,
            marker_is_crop_relative=True,
        )

        extra = ""
        if action.text is not None:
            extra = f"<br><b>Exact text:</b> <code>{action.text}</code>"
        elif action.key is not None:
            extra = f"<br><b>Safe key:</b> <code>{action.key}</code>"
        elif action.scroll_delta is not None:
            extra = f"<br><b>Scroll delta:</b> <code>{action.scroll_delta}</code>"
        elif marker is not None:
            extra = f"<br><b>Target point:</b> x={marker[0]:.3f}, y={marker[1]:.3f}"

        self.proposal_label.setText(
            f"<b>Target:</b> {self._selected_window.sanitized_label if self._selected_window else 'n/a'} — {action.target}<br>"
            f"<b>Action:</b> <code>{action.action}</code> · <b>Expected:</b> {action.expected_change}"
            f"{extra}<br><b>Reason:</b> {action.reason}"
        )
        self.hud.set_state(
            "AWAITING APPROVAL",
            f"{action.action} on {action.target} — {action.reason}",
            "#f59e0b",
            show_drawer=True,
            show_approval=True,
            active_pulse=True,
        )
        self._set_approval_buttons(True)

    def _on_gemini_step_failed(self, err: str) -> None:
        self.propose_btn.setEnabled(True)
        self._active_worker = None
        self._auto_loop_active = False
        self._set_approval_buttons(False)
        self.overlay.clear_annotation()
        self.controller.pause(err)
        self._append_history(f"⚠ AI paused: {err}")
        self._set_status(f"AI paused: {err}")
        is_busy = any(k in err.lower() for k in ("503", "high demand", "overloaded", "temporarily busy", "unavailable"))
        label = "GEMINI BUSY · RETRY" if is_busy else "GEMINI PAUSED"
        color = "#f59e0b" if is_busy else "#ef4444"
        short_msg = (
            "Gemini servers are briefly busy (503). Wait a few seconds and try again — no substitute model used."
            if is_busy
            else err[:140]
        )
        # Non-blocking capsule drawer notice (no jarring modal OK popup interrupting voice workflow!)
        self.hud.set_state(label, short_msg, color, show_drawer=True, active_pulse=False)
        if self.isVisible() and self.isActiveWindow() and not is_busy:
            QMessageBox.warning(self, "Gemini Error — AI Paused", err)

    def _set_approval_buttons(self, enabled: bool) -> None:
        self.approve_btn.setEnabled(enabled)
        self.reject_btn.setEnabled(enabled)
        self.cancel_btn.setEnabled(enabled)

    def _on_approve_once(self) -> None:
        if self._awaiting_browser_permission:
            self._awaiting_browser_permission = False
            self.memory.set_all_permissions(True)
            self._sync_permissions_from_memory()
            self.hud.set_approval_labels("Approve", "Reject")
            self.permissions_tab.refresh_all()
            cmd = self._pending_browser_command
            self._pending_browser_command = None
            self._append_history("✓ One-time approval granted (saved locally).")
            if cmd:
                self._on_hud_command(cmd)
            else:
                self.hud.set_state("READY", "Approved once! Safe tasks now run automatically.", "#22c55e", show_drawer=True)
            return

        if self._pending_token is None or self._pending_action is None or self._selected_window is None:
            return
        if not self.controller.input_enabled:
            QMessageBox.information(
                self,
                "Preview Mode Active",
                "Input is currently disabled. Switch to Approve/Auto or enable input in Permissions & Gemini.",
            )
            return

        token = self._pending_token
        action = self._pending_action
        win = self._selected_window
        masks = list(self._masks)
        self._pending_token = None
        self._pending_action = None
        self._set_approval_buttons(False)

        try:
            step, after_crop = self.controller.execute_approved_once(
                token=token,
                action=action,
                window=win,
                masks=masks,
                allow_gemini_verify=(self._mode != "auto"),
            )
        except InputBlockedError as exc:
            self._auto_loop_active = False
            self.overlay.clear_annotation()
            self._append_history(f"⊘ Blocked: {exc}")
            self._set_status(str(exc))
            QMessageBox.warning(self, "Action Not Executed", str(exc))
            self.artifacts_tab.refresh()
            return

        if after_crop is not None:
            self.canvas.set_image(after_crop)
            self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
        self._append_history(
            f"✓ #{step.step_index} {step.action_type} → {step.verification_status} ({step.verification_evidence[:56]})"
        )
        self._set_status(f"Step #{step.step_index} verified: {step.verification_status}")
        self.hud.set_state("ACTIVE", f"#{step.step_index} {step.action_type}: {step.verification_status}", "#22c55e")
        self.artifacts_tab.refresh()

    def _on_reject(self, decision: str) -> None:
        if self._awaiting_browser_permission:
            self._awaiting_browser_permission = False
            self._pending_browser_command = None
            self.browser_control_granted = False
            self.hud.set_approval_labels("Approve", "Reject")
            self.permissions_tab.refresh_all()
            self._append_history("✕ Browser permission denied; no browser opened.")
            self.hud.set_state("DENIED", "Browser access denied.", "#f59e0b", show_drawer=True)
            return

        self._auto_loop_active = False
        self._pending_token = None
        self._pending_action = None
        self._set_approval_buttons(False)
        self.overlay.clear_annotation()
        self.canvas.set_overlays(masks=self._masks, crop=self._crop, click_marker=None)
        self.controller.reject_pending(decision)
        self._append_history(f"✕ Action {decision}; zero input dispatched.")
        self._set_status(f"Action {decision}; no input sent.")
        self.hud.set_state("PAUSED", f"Action {decision}", "#f59e0b")
        self.artifacts_tab.refresh()

    def _on_pause(self) -> None:
        self._auto_loop_active = False
        self._auto_timer.stop()
        self._set_approval_buttons(False)
        self.overlay.clear_annotation()
        self.controller.pause("Paused by user.")
        self._append_history("⏸ Paused.")
        self._set_status("Paused. Pending approvals revoked.")
        self.hud.set_state("PAUSED", "Paused by user", "#f59e0b")
        self.artifacts_tab.refresh()

    def _on_emergency_stop(self) -> None:
        self._auto_loop_active = False
        self._auto_timer.stop()
        self._live_timer.stop()
        self._continuous_mic = False
        self._voice_wav_queue.clear()
        self._command_queue.clear()
        self.voice_recorder.cancel()
        self.hud.set_recording(False)
        self.live_btn.setChecked(False)
        self._set_approval_buttons(False)
        self._pending_token = None
        self._pending_action = None
        self.overlay.clear_annotation()
        self.controller.emergency_stop("Emergency stop triggered.")
        self._append_history("■ EMERGENCY STOP — cancelled work & released inputs.")
        self._set_status("EMERGENCY STOP triggered. Held inputs released; late responses discarded.")
        self.hud.set_state("STOPPED", "Emergency stop triggered", "#ef4444", show_drawer=True)
        self.artifacts_tab.refresh()

    def _test_hotkey(self) -> None:
        if self._hotkey_ok:
            QMessageBox.information(
                self,
                "Emergency Stop Test",
                f"{self._hotkey_msg}\n\nPress {DEFAULT_HOTKEY_LABEL} or double-press Esc at any time to stop immediately.",
            )
        else:
            QMessageBox.warning(
                self,
                "Emergency Stop Warning",
                f"{self._hotkey_msg}\nInput remains disabled for safety.",
            )

    def _setup_tray(self, *, headless_smoke: bool = False) -> None:
        self._tray: QSystemTrayIcon | None = None
        if headless_smoke or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        from pathlib import Path
        import sys

        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        icon_path = base / "app" / "assets" / "founderdesktop.ico"
        icon = QIcon(str(icon_path)) if icon_path.exists() else self.windowIcon()
        if not icon.isNull():
            self.setWindowIcon(icon)
            self.hud.setWindowIcon(icon)
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(f"{APP_NAME} — Ctrl+Tab (panel) · Ctrl+Shift (mic)")
        menu = QMenu()
        menu.addAction("Show Voice Capsule  (Ctrl+Tab)", self._on_activate_hotkey)
        menu.addAction("Open Studio / Settings / Memory", self._restore_from_hud)
        menu.addSeparator()
        menu.addAction("Emergency Stop  (2× Esc)", self._on_emergency_stop)
        menu.addAction("Quit FounderDesktop", self._quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: self._on_activate_hotkey()
            if reason == QSystemTrayIcon.ActivationReason.Trigger
            else None
        )
        tray.show()
        self._tray = tray

    def closeEvent(self, event) -> None:  # type: ignore[override]
        try:
            self._auto_timer.stop()
            self._live_timer.stop()
            self.voice_recorder.cancel()
            if getattr(self, "_tray", None) is not None:
                self._tray.hide()
            self.controller.emergency_stop("Window closed.")
            self.adapter.unregister_emergency_hotkey()
            for w in list(getattr(self, "_live_workers", ())):
                try:
                    w.wait(1200)
                except Exception:
                    pass
            self.overlay.close()
            self.hud.close()
            self.practice_window.close()
        except Exception:
            pass
        super().closeEvent(event)
