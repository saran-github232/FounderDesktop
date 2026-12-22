"""Main controller window: visible task, window picker, preview/mask/crop, consent, approval, Pause/Stop."""

from __future__ import annotations

import json
import threading
from typing import Callable

from PIL import Image
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.adapters import create_platform_adapter
from app.adapters.base import CaptureError, DesktopAdapter, InputBlockedError, create_sample_preview_image
from app.approvals import ApprovalToken
from app.artifacts import ArtifactStore
from app.config import APP_NAME, DEFAULT_HOTKEY_LABEL, GEMINI_API_DESTINATION
from app.controller import RunController
from app.credentials import CredentialStore
from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError
from app.models import CapturedFrame, CropRect, PlannedAction, StepRecord, WindowInfo
from app.redaction import apply_crop_and_masks, redact_secrets
from app.ui.artifacts_tab import ArtifactsTab
from app.ui.image_canvas import ImagePreviewCanvas, pil_to_qpixmap
from app.ui.permissions_tab import PermissionsTab
from app.ui.practice_window import PracticeWindow


class _TaskWorker(QThread):
    """Runs blocking Gemini/capture calls off the UI thread."""

    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], object]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            self.finished_ok.emit(res)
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
        self.resize(620, 500)
        layout = QVBoxLayout(self)

        info = QLabel(
            f"<b>Destination:</b> {destination}<br>"
            f"<b>Gemini Model:</b> <code>{model_id}</code><br>"
            f"<b>Task:</b> {task}<br>"
            "<i>Only this locally cropped &amp; masked image will be sent. "
            "No raw desktop image is ever uploaded.</i>"
        )
        info.setWordWrap(True)
        info.setStyleSheet("background: #f4f4f5; border: 1px solid #e4e4e7; border-radius: 6px; padding: 10px;")
        layout.addWidget(info)

        img_label = QLabel()
        img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = pil_to_qpixmap(image).scaled(560, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        img_label.setPixmap(pix)
        layout.addWidget(img_label, 1)

        buttons = QDialogButtonBox()
        send_btn = buttons.addButton("Send This Image to Gemini", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        send_btn.setStyleSheet("background: #1d4ed8; color: white; padding: 6px 14px; border-radius: 5px;")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class MainWindow(QMainWindow):
    """Primary visible control window for FounderDesktop."""

    _hotkey_triggered_signal = Signal()

    def __init__(self, *, adapter: DesktopAdapter | None = None, headless_smoke: bool = False) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Gemini-Only Computer-Use Assistant")
        self.resize(1180, 780)
        self._apply_theme()

        self.practice_window = PracticeWindow()
        self.adapter: DesktopAdapter = adapter or create_platform_adapter()
        self.credentials = CredentialStore()
        self.gemini = GeminiAssistantClient()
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
        self._pending_token: ApprovalToken | None = None
        self._pending_action: PlannedAction | None = None
        self._hotkey_ok = False
        self._hotkey_msg = "Not registered yet."

        self._hotkey_triggered_signal.connect(self._on_emergency_stop)

        # Register own window handle as excluded; practice window as allowed target
        self.adapter.register_excluded_handle(int(self.winId()))
        self.adapter.register_practice_handle(self.practice_window.window_handle())

        if not headless_smoke:
            ok, msg = self.adapter.register_emergency_hotkey(lambda: self._hotkey_triggered_signal.emit())
            self._hotkey_ok = ok
            self._hotkey_msg = msg
        else:
            self._hotkey_ok = True
            self._hotkey_msg = "Smoke test mode."

        self._build_ui()
        self.refresh_windows()
        self._load_sample_preview()

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f8f9fb; }
            QGroupBox {
                font-weight: 600;
                border: 1px solid #e4e4e7;
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 10px;
                background: #ffffff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 4px;
                color: #27272a;
            }
            QPushButton {
                padding: 6px 12px;
                border-radius: 6px;
                border: 1px solid #d4d4d8;
                background: #ffffff;
                color: #18181b;
            }
            QPushButton:hover { background: #f4f4f5; }
            QPushButton:disabled { color: #a1a1aa; background: #fafafa; }
            """
        )

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Top safety bar (always visible across tabs)
        topbar = QFrame()
        topbar.setStyleSheet("background: #ffffff; border: 1px solid #e4e4e7; border-radius: 8px;")
        tbl = QHBoxLayout(topbar)
        tbl.setContentsMargins(12, 8, 12, 8)
        title = QLabel(f"<b>{APP_NAME}</b>  <span style='color:#71717a;'>| Gemini-only ({self.adapter.platform_name()})</span>")
        tbl.addWidget(title)

        self.mode_pill = QLabel("PREVIEW MODE")
        self.mode_pill.setStyleSheet(
            "background: #fef3c7; color: #92400e; padding: 3px 10px; border-radius: 4px; font-weight: 600; font-size: 11px;"
        )
        tbl.addWidget(self.mode_pill)
        tbl.addStretch(1)

        practice_btn = QPushButton("Open Practice Window")
        practice_btn.clicked.connect(self._show_practice_window)
        tbl.addWidget(practice_btn)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self._on_pause)
        tbl.addWidget(self.pause_btn)

        self.stop_btn = QPushButton(f"STOP ({DEFAULT_HOTKEY_LABEL})")
        self.stop_btn.setStyleSheet(
            "QPushButton { background: #dc2626; color: #ffffff; border: none; font-weight: 700; padding: 6px 14px; }"
            "QPushButton:hover { background: #b91c1c; }"
        )
        self.stop_btn.clicked.connect(self._on_emergency_stop)
        tbl.addWidget(self.stop_btn)
        root.addWidget(topbar)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_control_tab(), "Control")

        self.permissions_tab = PermissionsTab(
            adapter=self.adapter,
            credentials=self.credentials,
            gemini=self.gemini,
            artifacts=self.artifacts,
            get_hotkey_status=lambda: (self._hotkey_ok, self._hotkey_msg),
        )
        self.permissions_tab.input_mode_changed.connect(self._on_input_mode_changed)
        self.permissions_tab.request_hotkey_test.connect(self._test_hotkey)
        self.permissions_tab.request_sample_preview.connect(self._load_sample_preview)
        self.permissions_tab.status_message.connect(self._set_status)
        self.tabs.addTab(self.permissions_tab, "Permissions & Gemini")

        self.artifacts_tab = ArtifactsTab(self.artifacts)
        self.tabs.addTab(self.artifacts_tab, "Artifacts")
        root.addWidget(self.tabs, 1)

        self.setCentralWidget(central)
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self._set_status("Started in preview mode. Input is disabled until you enable it in Permissions & Gemini.")

    def _build_control_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 6, 6, 6)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left column: Preview + Crop/Mask controls
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)

        picker_row = QHBoxLayout()
        picker_row.addWidget(QLabel("Target window:"))
        self.window_combo = QComboBox()
        self.window_combo.currentIndexChanged.connect(self._on_window_selected)
        picker_row.addWidget(self.window_combo, 1)

        refresh_win_btn = QPushButton("Refresh")
        refresh_win_btn.clicked.connect(self.refresh_windows)
        picker_row.addWidget(refresh_win_btn)

        capture_btn = QPushButton("Capture Preview")
        capture_btn.clicked.connect(self._capture_selected)
        picker_row.addWidget(capture_btn)
        ll.addLayout(picker_row)

        self.canvas = ImagePreviewCanvas()
        self.canvas.mask_added.connect(self._on_mask_added)
        self.canvas.crop_changed.connect(self._on_crop_changed)
        ll.addWidget(self.canvas, 1)

        overlay_row = QHBoxLayout()
        self.mode_none_btn = QPushButton("View")
        self.mode_mask_btn = QPushButton("Draw Privacy Mask")
        self.mode_crop_btn = QPushButton("Draw Crop")
        clear_overlays_btn = QPushButton("Clear Crop/Masks")
        self.mode_none_btn.clicked.connect(lambda: self.canvas.set_mode("none"))
        self.mode_mask_btn.clicked.connect(lambda: self.canvas.set_mode("mask"))
        self.mode_crop_btn.clicked.connect(lambda: self.canvas.set_mode("crop"))
        clear_overlays_btn.clicked.connect(self._clear_overlays)
        overlay_row.addWidget(self.mode_none_btn)
        overlay_row.addWidget(self.mode_mask_btn)
        overlay_row.addWidget(self.mode_crop_btn)
        overlay_row.addWidget(clear_overlays_btn)
        overlay_row.addStretch(1)
        self.save_images_cb = QCheckBox("Opt in: save redacted images locally")
        self.save_images_cb.setChecked(False)
        overlay_row.addWidget(self.save_images_cb)
        ll.addLayout(overlay_row)

        splitter.addWidget(left)

        # Right column: Task, Proposed Action, Approval Controls, Run History
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)

        task_box = QGroupBox("Task")
        tl = QVBoxLayout(task_box)
        self.task_input = QPlainTextEdit()
        self.task_input.setPlaceholderText("Example: Type 'Hello, Founder Labs' into the Practice field and click Save")
        self.task_input.setMaximumHeight(82)
        tl.addWidget(self.task_input)

        task_btn_row = QHBoxLayout()
        self.propose_btn = QPushButton("Ask Gemini for Next Step")
        self.propose_btn.setStyleSheet(
            "QPushButton { background: #1d4ed8; color: #ffffff; border: none; font-weight: 600; }"
            "QPushButton:hover { background: #1e40af; }"
        )
        self.propose_btn.clicked.connect(self._on_ask_gemini)
        task_btn_row.addWidget(self.propose_btn, 1)
        tl.addLayout(task_btn_row)
        rl.addWidget(task_box)

        prop_box = QGroupBox("Proposed Single Action & Approval")
        pl = QVBoxLayout(prop_box)
        self.proposal_label = QLabel("No proposed action yet.")
        self.proposal_label.setWordWrap(True)
        self.proposal_label.setStyleSheet("color: #3f3f46; font-size: 12px;")
        pl.addWidget(self.proposal_label)

        self.proposal_json = QPlainTextEdit()
        self.proposal_json.setReadOnly(True)
        self.proposal_json.setMaximumHeight(110)
        self.proposal_json.setStyleSheet("font-family: Consolas, Menlo, monospace; font-size: 11px;")
        pl.addWidget(self.proposal_json)

        approve_row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve Once")
        self.approve_btn.setEnabled(False)
        self.approve_btn.setStyleSheet(
            "QPushButton { background: #15803d; color: white; border: none; font-weight: 600; }"
            "QPushButton:disabled { background: #e4e4e7; color: #a1a1aa; }"
        )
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
        rl.addWidget(prop_box)

        hist_box = QGroupBox("Run History (Current Session)")
        hl = QVBoxLayout(hist_box)
        self.history_list = QListWidget()
        hl.addWidget(self.history_list, 1)
        rl.addWidget(hist_box, 1)

        splitter.addWidget(right)
        splitter.setSizes([660, 470])
        layout.addWidget(splitter, 1)
        return tab

    def _set_status(self, message: str) -> None:
        self.status_bar.showMessage(redact_secrets(message))

    def _append_history(self, line: str) -> None:
        self.history_list.insertItem(0, redact_secrets(line))

    def _on_input_mode_changed(self, enabled: bool) -> None:
        self.controller.input_enabled = enabled
        if enabled:
            self.mode_pill.setText("ARMED (APPROVAL REQUIRED)")
            self.mode_pill.setStyleSheet(
                "background: #dcfce7; color: #166534; padding: 3px 10px; border-radius: 4px; font-weight: 600; font-size: 11px;"
            )
            self._set_status("Input armed: every action still requires explicit single-use approval.")
        else:
            self.mode_pill.setText("PREVIEW MODE")
            self.mode_pill.setStyleSheet(
                "background: #fef3c7; color: #92400e; padding: 3px 10px; border-radius: 4px; font-weight: 600; font-size: 11px;"
            )
            self._set_status("Preview mode active: input disabled.")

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
        self.adapter.register_practice_handle(self.practice_window.window_handle())
        self._windows = self.adapter.list_windows()
        self.window_combo.blockSignals(True)
        self.window_combo.clear()
        for w in self._windows:
            tag = " [ELEVATED - BLOCKED]" if w.is_elevated else ""
            self.window_combo.addItem(f"{w.sanitized_label}{tag}", w.handle)
        self.window_combo.blockSignals(False)
        if self._windows:
            self._selected_window = self._windows[0]
        else:
            self._selected_window = None

    def _on_window_selected(self, idx: int) -> None:
        if 0 <= idx < len(self._windows):
            self._selected_window = self._windows[idx]
            self._crop = None
            self._masks = []
            self.canvas.set_overlays(masks=[], crop=None, click_marker=None)

    def _on_mask_added(self, rect: CropRect) -> None:
        self._masks.append(rect)
        self._set_status(f"Added local privacy mask ({rect.width}x{rect.height}px). Applied before upload.")

    def _on_crop_changed(self, rect: CropRect) -> None:
        self._crop = rect
        self._set_status(f"Set local crop ({rect.width}x{rect.height}px).")

    def _clear_overlays(self) -> None:
        self._crop = None
        self._masks = []
        self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
        self._set_status("Cleared local crop and privacy masks.")

    def _capture_selected(self) -> CapturedFrame | None:
        if self._selected_window is None:
            self._set_status("Select a target window first (or click Open Practice Window).")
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
        self._set_status(
            f"Captured {frame.geometry.image_width_px}x{frame.geometry.image_height_px} client frame "
            f"(DPI scale {frame.geometry.dpi_scale}x)."
        )
        return frame

    def _on_ask_gemini(self) -> None:
        task = self.task_input.toPlainText().strip()
        if not task:
            QMessageBox.information(self, "Task Required", "Enter a short task description first.")
            return
        if self._selected_window is None:
            QMessageBox.information(self, "Window Required", "Select an ordinary target window first.")
            return
        if not self.gemini.selected_model:
            QMessageBox.warning(
                self,
                "Gemini Not Selected",
                "No Gemini model is selected. Open the 'Permissions & Gemini' tab, add your Gemini API key, "
                "click 'List Available Models', and select a Gemini model.\n\n"
                "Automatic provider switching is disabled; AI work is paused.",
            )
            return

        # Fresh client-only capture
        frame = self._capture_selected()
        if frame is None:
            return

        outgoing_img, _ = apply_crop_and_masks(frame.image, crop=self._crop, masks=self._masks)

        # Explicit outgoing consent dialog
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

        if self.controller.active_run is None or self.controller.stopped or bool(self.controller.active_run.ended_at):
            try:
                run = self.controller.start_run(
                    task=task,
                    window=self._selected_window,
                    save_images_opted_in=self.save_images_cb.isChecked(),
                )
                self._append_history(f"Started run {run.run_id} ({run.model_id})")
            except (InputBlockedError, GeminiUnavailableError) as exc:
                QMessageBox.warning(self, "Cannot Start Run", str(exc))
                return

        self.controller.paused = False
        gen = self.controller.generation
        win = self._selected_window
        crop_copy = self._crop
        masks_copy = list(self._masks)

        self.propose_btn.setEnabled(False)
        self._set_status("Requesting one step from Gemini (off UI thread)...")

        def _work() -> object:
            return self.controller.prepare_step_with_gemini(
                expected_generation=gen,
                window=win,
                captured_frame=frame,
                crop=crop_copy,
                masks=masks_copy,
            )

        worker = _TaskWorker(_work)
        self._active_worker = worker
        worker.finished_ok.connect(self._on_gemini_step_ready)
        worker.failed.connect(self._on_gemini_step_failed)
        worker.start()

    def _on_gemini_step_ready(self, result: object) -> None:
        self.propose_btn.setEnabled(True)
        action, token, _redacted_crop, msg = result  # type: ignore[misc]
        self._set_status(msg)
        self.artifacts_tab.refresh()

        if action is None:
            self._append_history(msg)
            self._set_approval_buttons(False)
            return

        self.proposal_json.setPlainText(json.dumps(action.model_dump(exclude_none=True), indent=2))

        if token is None:
            self.proposal_label.setText(f"<b>{action.action.upper()}</b>: {msg}")
            self._append_history(f"{action.action}: {msg}")
            self._set_approval_buttons(False)
            return

        self._pending_token = token
        self._pending_action = action

        marker = (action.x, action.y) if (action.x is not None and action.y is not None) else None
        self.canvas.set_overlays(
            masks=self._masks,
            crop=self._crop,
            click_marker=marker,
            marker_is_crop_relative=True,
        )

        effect = action.expected_change
        extra = ""
        if action.text is not None:
            extra = f"<br><b>Exact text to type:</b> <code>{action.text}</code>"
        elif action.scroll_delta is not None:
            extra = f"<br><b>Scroll delta:</b> <code>{action.scroll_delta}</code>"
        elif marker is not None:
            extra = f"<br><b>Click marker:</b> x={marker[0]:.3f}, y={marker[1]:.3f} (red crosshair)"

        self.proposal_label.setText(
            f"<b>Target:</b> {self._selected_window.sanitized_label if self._selected_window else 'n/a'} "
            f"— {action.target}<br>"
            f"<b>Action:</b> <code>{action.action}</code> | <b>Expected change:</b> {effect}"
            f"{extra}<br>"
            f"<b>Reason:</b> {action.reason}"
        )
        self._set_approval_buttons(True)

    def _on_gemini_step_failed(self, err: str) -> None:
        self.propose_btn.setEnabled(True)
        self._set_approval_buttons(False)
        self.controller.pause(err)
        self._append_history(f"AI paused: {err}")
        self._set_status(f"AI paused: {err}")
        QMessageBox.warning(self, "Gemini Error — AI Paused", err)

    def _set_approval_buttons(self, enabled: bool) -> None:
        self.approve_btn.setEnabled(enabled)
        self.reject_btn.setEnabled(enabled)
        self.cancel_btn.setEnabled(enabled)

    def _on_approve_once(self) -> None:
        if self._pending_token is None or self._pending_action is None or self._selected_window is None:
            return
        if not self.controller.input_enabled:
            QMessageBox.information(
                self,
                "Preview Mode Active",
                "Input is currently disabled. Enable 'Enable single-action approved input' in Permissions & Gemini to execute.",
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
                allow_gemini_verify=True,
            )
        except InputBlockedError as exc:
            self._append_history(f"Blocked/invalidated: {exc}")
            self._set_status(str(exc))
            QMessageBox.warning(self, "Action Not Executed", str(exc))
            self.artifacts_tab.refresh()
            return

        if after_crop is not None:
            self.canvas.set_image(after_crop)
            self.canvas.set_overlays(masks=[], crop=None, click_marker=None)
        self._append_history(
            f"Step {step.step_index}: {step.action_type} -> {step.verification_status} ({step.verification_evidence[:60]})"
        )
        self._set_status(f"Step {step.step_index} verified: {step.verification_status}")
        self.artifacts_tab.refresh()

    def _on_reject(self, decision: str) -> None:
        self._pending_token = None
        self._pending_action = None
        self._set_approval_buttons(False)
        self.canvas.set_overlays(masks=self._masks, crop=self._crop, click_marker=None)
        self.controller.reject_pending(decision)
        self._append_history(f"Action {decision}; zero input dispatched.")
        self._set_status(f"Action {decision}; no input sent.")
        self.artifacts_tab.refresh()

    def _on_pause(self) -> None:
        self._set_approval_buttons(False)
        self.controller.pause("Paused by user.")
        self._append_history("Paused.")
        self._set_status("Paused. Pending approvals revoked.")
        self.artifacts_tab.refresh()

    def _on_emergency_stop(self) -> None:
        self._set_approval_buttons(False)
        self._pending_token = None
        self._pending_action = None
        self.controller.emergency_stop("Emergency stop triggered.")
        self._append_history("EMERGENCY STOP — pending work cancelled & held inputs released.")
        self._set_status("EMERGENCY STOP triggered. Held inputs released; late responses discarded.")
        self.artifacts_tab.refresh()

    def _test_hotkey(self) -> None:
        if self._hotkey_ok:
            QMessageBox.information(
                self,
                "Emergency Stop Test",
                f"{self._hotkey_msg}\n\nPress {DEFAULT_HOTKEY_LABEL} at any time to immediately stop pending actions and release held inputs.",
            )
        else:
            QMessageBox.warning(
                self,
                "Emergency Stop Warning",
                f"{self._hotkey_msg}\nInput remains disabled for safety.",
            )

    def closeEvent(self, event) -> None:  # type: ignore[override]
        try:
            self.controller.emergency_stop("Window closed.")
            self.adapter.unregister_emergency_hotkey()
            self.practice_window.close()
        except Exception:
            pass
        super().closeEvent(event)
