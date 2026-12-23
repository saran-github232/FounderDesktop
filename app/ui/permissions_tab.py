"""Permissions, Gemini model selection, credential storage, and emergency stop check tab."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.adapters.base import DesktopAdapter
from app.artifacts import ArtifactStore
from app.config import DEFAULT_HOTKEY_LABEL, format_safe_storage_label
from app.credentials import CredentialStore
from app.gemini_client import GeminiAssistantClient, GeminiUnavailableError, ModelOption
from app.models import PermissionStatus

_BADGE_COLORS = {
    "granted": ("rgba(34, 197, 94, 0.16)", "#4ade80", "READY"),
    "denied": ("rgba(239, 68, 68, 0.18)", "#f87171", "DENIED"),
    "unavailable": ("rgba(245, 158, 11, 0.16)", "#fbbf24", "UNAVAILABLE"),
    "preview_only": ("rgba(245, 158, 11, 0.16)", "#fbbf24", "PREVIEW ONLY"),
    "error": ("rgba(239, 68, 68, 0.18)", "#f87171", "ERROR"),
}


class _PermissionCard(QFrame):
    def __init__(
        self,
        status: PermissionStatus,
        *,
        on_test,
        on_open_settings,
        on_recheck,
    ) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "_PermissionCard { background: #151924; border: 1px solid #232a3b; border-radius: 10px; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        top = QHBoxLayout()
        title = QLabel(status.name)
        title.setStyleSheet("font-weight: 600; font-size: 13px; color: #f1f5f9;")
        top.addWidget(title, 1)

        bg, fg, label = _BADGE_COLORS.get(status.state, ("#232a3b", "#cbd5e1", status.state.upper()))
        self.badge = QLabel(label)
        self.badge.setStyleSheet(
            f"background: {bg}; color: {fg}; padding: 3px 9px; border-radius: 5px; font-size: 10px; font-weight: 700;"
        )
        top.addWidget(self.badge)
        layout.addLayout(top)

        self.detail = QLabel(status.detail)
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        layout.addWidget(self.detail)

        why = QLabel(f"Why needed: {status.why_needed}")
        why.setWordWrap(True)
        why.setStyleSheet("color: #64748b; font-size: 11px;")
        layout.addWidget(why)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        test_btn = QPushButton("Test")
        test_btn.clicked.connect(lambda: on_test(status.key))
        btn_row.addWidget(test_btn)

        if status.can_open_settings:
            settings_btn = QPushButton("Open Settings")
            settings_btn.clicked.connect(lambda: on_open_settings(status.key))
            btn_row.addWidget(settings_btn)

        recheck_btn = QPushButton("Recheck")
        recheck_btn.clicked.connect(lambda: on_recheck(status.key))
        btn_row.addWidget(recheck_btn)
        layout.addLayout(btn_row)


class PermissionsTab(QWidget):
    """Shows individual statuses for capture, input, Gemini, storage, and emergency stop."""

    input_mode_changed = Signal(bool)
    gemini_model_changed = Signal(str)
    key_saved = Signal()
    permissions_changed = Signal()
    request_hotkey_test = Signal()
    request_sample_preview = Signal()
    status_message = Signal(str)

    def __init__(
        self,
        *,
        adapter: DesktopAdapter,
        credentials: CredentialStore,
        gemini: GeminiAssistantClient,
        artifacts: ArtifactStore,
        get_hotkey_status,
        memory=None,
        get_browser_status=None,
        on_toggle_browser_perm=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._adapter = adapter
        self._credentials = credentials
        self._gemini = gemini
        self._artifacts = artifacts
        self._memory = memory
        self._get_hotkey_status = get_hotkey_status
        self._get_browser_status = get_browser_status
        self._on_toggle_browser_perm = on_toggle_browser_perm
        self._perm_checkboxes: dict[str, QCheckBox] = {}
        self._models_cache: list[ModelOption] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        # Header banner
        banner = QFrame()
        banner.setStyleSheet("background: #151924; border: 1px solid #232a3b; border-radius: 10px;")
        bl = QHBoxLayout(banner)
        bl.setContentsMargins(14, 10, 14, 10)
        self.mode_label = QLabel("Mode: PREVIEW ONLY (input disabled by default)")
        self.mode_label.setStyleSheet("font-weight: 600; color: #fbbf24;")
        bl.addWidget(self.mode_label, 1)

        self.enable_input_cb = QCheckBox("Enable single-action approved input")
        self.enable_input_cb.setChecked(False)
        self.enable_input_cb.toggled.connect(self._on_toggle_input)
        bl.addWidget(self.enable_input_cb)

        sample_btn = QPushButton("Load Sample Preview")
        sample_btn.clicked.connect(self.request_sample_preview.emit)
        bl.addWidget(sample_btn)
        outer.addWidget(banner)

        # Gemini Configuration Box (exclusive provider — no switching)
        gbox = QGroupBox("Gemini Access (Exclusive Provider — No Auto-Switching)")
        gl = QVBoxLayout(gbox)
        gl.setSpacing(8)

        key_row = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._update_key_placeholder()
        key_row.addWidget(self.key_input, 1)

        self.memory_only_cb = QCheckBox("Memory only")
        key_row.addWidget(self.memory_only_cb)

        save_key_btn = QPushButton("Save Key")
        save_key_btn.clicked.connect(self._save_key)
        key_row.addWidget(save_key_btn)

        clear_key_btn = QPushButton("Clear Key")
        clear_key_btn.clicked.connect(self._clear_key)
        key_row.addWidget(clear_key_btn)
        gl.addLayout(key_row)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(260)
        self.model_combo.currentIndexChanged.connect(self._on_model_combo_changed)
        model_row.addWidget(QLabel("Selected Gemini model:"))
        model_row.addWidget(self.model_combo, 1)

        list_btn = QPushButton("List Available Models")
        list_btn.clicked.connect(self._list_models)
        model_row.addWidget(list_btn)

        verify_btn = QPushButton("Verify Model (Synthetic Probe)")
        verify_btn.clicked.connect(self._verify_model)
        model_row.addWidget(verify_btn)
        gl.addLayout(model_row)

        info = self._credentials.inspect_backend()
        self.vault_info_label = QLabel(f"Credential backend: {info.backend_name} — {info.detail}")
        self.vault_info_label.setWordWrap(True)
        self.vault_info_label.setStyleSheet("color: #94a3b8; font-size: 11px;")
        gl.addWidget(self.vault_info_label)
        outer.addWidget(gbox)

        # Premium Keyboard Shortcuts Reference Card + Windows Startup Toggle
        sbox = QGroupBox("Keyboard Shortcuts & Background Startup")
        sl = QVBoxLayout(sbox)
        sl.setSpacing(8)
        from PySide6.QtWidgets import QGridLayout

        sgrid = QGridLayout()
        sgrid.setHorizontalSpacing(14)
        sgrid.setVerticalSpacing(6)
        shortcuts = [
            ("Ctrl + Tab", "Toggle Voice Capsule ON / OFF instantaneously from any app"),
            ("Ctrl + Shift", "Tap alone to toggle Continuous Microphone ON / OFF"),
            ("Ctrl + Shift + F12", "Emergency Stop (cancels tasks, clears queue, stops mic)"),
            ("Esc × 2", "Quick Emergency Stop (double-tap within 0.65s)"),
            ("↑  (Send Button)", "Submit current speech immediately or open text box"),
            ("⋮  (Menu Button)", "Studio, Language (EN/తెలుగు), Analyze Screen, Memory, Quit"),
        ]
        for row_i, (combo, desc) in enumerate(shortcuts):
            cap = QLabel(combo)
            cap.setStyleSheet(
                "background: #1c2231; color: #a5b4fc; border: 1px solid #313b54; "
                "border-radius: 6px; padding: 3px 9px; font-family: Consolas, Menlo, monospace; "
                "font-size: 11px; font-weight: 700;"
            )
            dl = QLabel(desc)
            dl.setStyleSheet("color: #cbd5e1; font-size: 12px;")
            sgrid.addWidget(cap, row_i, 0)
            sgrid.addWidget(dl, row_i, 1, 1, 2)
        sgrid.setColumnStretch(1, 1)
        sl.addLayout(sgrid)

        if self._adapter.platform_name() == "Windows":
            self.startup_cb = QCheckBox(
                "Start FounderDesktop quietly in System Tray when Windows starts (so Ctrl+Tab & Ctrl+Shift always respond instantly)"
            )
            self.startup_cb.setChecked(self._is_startup_enabled())
            self.startup_cb.toggled.connect(self._on_toggle_startup)
            sl.addWidget(self.startup_cb)
        outer.addWidget(sbox)

        # Persisted One-Time Desktop Permissions Toggle Center
        if self._memory is not None:
            pbox = QGroupBox("One-Time Desktop Permissions (Saved Locally — Toggle On Once)")
            pl = QVBoxLayout(pbox)
            pl.setSpacing(6)
            perm_defs = [
                ("capture", "Screen & Window Capture (client area + GPU browser fallback)"),
                ("input", "Mouse & Keyboard Input (clicks, typing, scroll, safe nav keys)"),
                ("browser", "Browser Control (open URLs, tabs, Chrome / Edge / Brave / Firefox)"),
                ("media", "Play Media & Videos (YouTube search & direct auto-play in browser)"),
                ("apps", "Launch & Close Ordinary Apps (Chrome, Explorer, Notepad, Calc, VS Code, Settings)"),
                ("files", "File Explorer & Safe Folders (verified non-executable folders/files)"),
                ("voice", "Microphone & Local Voice Reply (in-memory mic VAD + SAPI TTS)"),
                ("auto_run", "Auto-Run Without Repeated Consent Popups (one-time session approval)"),
                ("memory", "Local Memory & Command Learning (instant <1ms repeat cache)"),
            ]
            from PySide6.QtWidgets import QGridLayout

            grid = QGridLayout()
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(6)
            for idx, (pkey, plabel) in enumerate(perm_defs):
                cb = QCheckBox(plabel)
                cb.setChecked(self._memory.get_permission(pkey))
                cb.toggled.connect(lambda checked, k=pkey: self._on_perm_toggle(k, checked))
                self._perm_checkboxes[pkey] = cb
                grid.addWidget(cb, idx // 2, idx % 2)
            pl.addLayout(grid)

            act_row = QHBoxLayout()
            en_all = QPushButton("Enable All Safe Permissions")
            en_all.setObjectName("SuccessBtn")
            en_all.clicked.connect(lambda: self._set_all_perms(True))
            act_row.addWidget(en_all)
            rev_all = QPushButton("Revoke All")
            rev_all.clicked.connect(lambda: self._set_all_perms(False))
            act_row.addWidget(rev_all)
            note = QLabel("UAC/elevation, shells, passwords, payments, sending & deletion stay protected.")
            note.setStyleSheet("color: #64748b; font-size: 11px;")
            act_row.addWidget(note, 1)
            pl.addLayout(act_row)
            outer.addWidget(pbox)

        # Scrollable cards list
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cards_container = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_container)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(8)
        scroll.setWidget(self._cards_container)
        outer.addWidget(scroll, 1)

        self.refresh_all()

    @staticmethod
    def _startup_shortcut_path():
        import os
        from pathlib import Path

        appdata = os.environ.get("APPDATA", "")
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "FounderDesktop.lnk"

    def _is_startup_enabled(self) -> bool:
        try:
            return self._startup_shortcut_path().exists()
        except Exception:
            return False

    def _on_toggle_startup(self, checked: bool) -> None:
        try:
            import sys
            from pathlib import Path

            lnk = self._startup_shortcut_path()
            if not checked:
                if lnk.exists():
                    lnk.unlink()
                self.status_message.emit("Removed FounderDesktop from Windows Startup.")
                return
            exe = Path(sys.executable) if getattr(sys, "frozen", False) else Path("dist/FounderDesktop/FounderDesktop.exe").resolve()
            if not exe.exists():
                self.status_message.emit("Build dist\\FounderDesktop\\FounderDesktop.exe first to enable Startup.")
                self.startup_cb.blockSignals(True)
                self.startup_cb.setChecked(False)
                self.startup_cb.blockSignals(False)
                return
            import win32com.client

            wsh = win32com.client.Dispatch("WScript.Shell")
            sc = wsh.CreateShortcut(str(lnk))
            sc.TargetPath = str(exe)
            sc.Arguments = "--background"
            sc.WorkingDirectory = str(exe.parent)
            ico = exe.parent / "_internal" / "app" / "assets" / "founderdesktop.ico"
            if not ico.exists():
                ico = Path("app/assets/founderdesktop.ico").resolve()
            if ico.exists():
                sc.IconLocation = str(ico)
            sc.Description = "FounderDesktop background tray listener (Ctrl+Tab / Ctrl+Shift)"
            sc.Save()
            self.status_message.emit("Enabled Windows Startup (--background tray mode). Ctrl+Tab & Ctrl+Shift are always ready!")
        except Exception as exc:
            self.status_message.emit(f"Could not update Startup shortcut: {exc}")

    def _on_perm_toggle(self, key: str, checked: bool) -> None:
        if self._memory is None:
            return
        self._memory.set_permission(key, checked)
        if key == "input":
            self.enable_input_cb.blockSignals(True)
            self.enable_input_cb.setChecked(checked)
            self.enable_input_cb.blockSignals(False)
            self.input_mode_changed.emit(checked)
        self.permissions_changed.emit()
        self.refresh_all()

    def _set_all_perms(self, enabled: bool) -> None:
        if self._memory is None:
            return
        self._memory.set_all_permissions(enabled)
        for cb in self._perm_checkboxes.values():
            cb.blockSignals(True)
            cb.setChecked(enabled)
            cb.blockSignals(False)
        self.enable_input_cb.blockSignals(True)
        self.enable_input_cb.setChecked(enabled)
        self.enable_input_cb.blockSignals(False)
        self.input_mode_changed.emit(enabled)
        self.permissions_changed.emit()
        self.status_message.emit(
            "All safe desktop permissions enabled and saved locally."
            if enabled
            else "All desktop permissions revoked."
        )
        self.refresh_all()

    def sync_permission_checkboxes(self) -> None:
        if self._memory is None:
            return
        for k, cb in self._perm_checkboxes.items():
            cb.blockSignals(True)
            cb.setChecked(self._memory.get_permission(k))
            cb.blockSignals(False)

    def _on_toggle_input(self, checked: bool) -> None:
        if checked:
            cap_status, inp_status = self._adapter.check_permissions()
            hk_ok, hk_msg = self._get_hotkey_status()
            if cap_status.state != "granted" or inp_status.state != "granted":
                self.enable_input_cb.blockSignals(True)
                self.enable_input_cb.setChecked(False)
                self.enable_input_cb.blockSignals(False)
                QMessageBox.warning(
                    self,
                    "Permissions Required",
                    "Capture and Input permissions must be granted before enabling input. Staying in preview mode.",
                )
                self.input_mode_changed.emit(False)
                return
            if not hk_ok:
                reply = QMessageBox.warning(
                    self,
                    "Emergency Hotkey Warning",
                    f"{hk_msg}\n\nSafety rule: input stays disabled if the emergency stop mechanism fails.",
                    QMessageBox.StandardButton.Ok,
                )
                self.enable_input_cb.blockSignals(True)
                self.enable_input_cb.setChecked(False)
                self.enable_input_cb.blockSignals(False)
                self.input_mode_changed.emit(False)
                return
            self.mode_label.setText("Mode: ARMED (single-action approval or Autonomous safe loop)")
            self.mode_label.setStyleSheet("font-weight: 600; color: #4ade80;")
        else:
            self.mode_label.setText("Mode: PREVIEW ONLY (input disabled)")
            self.mode_label.setStyleSheet("font-weight: 600; color: #fbbf24;")
        self.input_mode_changed.emit(checked)

    def _update_key_placeholder(self) -> None:
        if self._credentials.has_key():
            self.key_input.setPlaceholderText("Key saved in OS vault — paste a new key here to replace")
        else:
            self.key_input.setPlaceholderText("Paste Gemini API key (never logged or committed)")

    def _effective_key(self) -> str | None:
        typed = self.key_input.text().strip()
        if typed:
            self._credentials.set_key(typed, memory_only=self.memory_only_cb.isChecked())
            self.key_input.clear()
            self._update_key_placeholder()
            return self._credentials.get_key()
        return self._credentials.get_key()

    def _save_key(self) -> None:
        raw = self.key_input.text().strip()
        if not raw:
            if self._credentials.has_key():
                self.status_message.emit("Existing saved Gemini API key kept — checking models...")
                self.key_saved.emit()
                return
            QMessageBox.information(self, "Gemini API Key", "Paste a Gemini API key before saving.")
            return
        try:
            mode = self._credentials.set_key(raw, memory_only=self.memory_only_cb.isChecked())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Input", str(exc))
            return
        self.key_input.clear()
        self._update_key_placeholder()
        self.status_message.emit(f"Gemini API key saved via {mode} — connecting...")
        self.refresh_all()
        self.key_saved.emit()

    def _clear_key(self) -> None:
        self._credentials.clear_key()
        self._gemini.select_model(None)
        if self._memory is not None:
            self._memory.set_preferred_gemini_model("", fallback_models=[])
        self.model_combo.clear()
        self._update_key_placeholder()
        self.status_message.emit("Gemini API key cleared from memory and OS vault.")
        self.refresh_all()
        self.key_saved.emit()

    def _list_models(self) -> None:
        key = self._effective_key()
        try:
            options = self._gemini.list_available_models(key)
        except GeminiUnavailableError as exc:
            QMessageBox.warning(self, "Gemini Unavailable", str(exc))
            self.status_message.emit("AI work paused: Gemini model listing failed.")
            return
        self._models_cache = options
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for opt in options:
            self.model_combo.addItem(f"{opt.model_id} — {opt.display_name}", opt.model_id)
        self.model_combo.blockSignals(False)
        if options:
            chosen = options[0].model_id
            self._gemini.select_model(chosen)
            self.gemini_model_changed.emit(chosen)
        self.status_message.emit(f"Found {len(options)} accessible Gemini models.")
        self.refresh_all()

    def _on_model_combo_changed(self, idx: int) -> None:
        if idx < 0:
            return
        model_id = self.model_combo.itemData(idx)
        if model_id:
            self._gemini.select_model(str(model_id))
            self.gemini_model_changed.emit(str(model_id))
            self.refresh_all()

    def _verify_model(self) -> None:
        key = self._effective_key()
        model_id = self.model_combo.currentData() or self._gemini.selected_model
        try:
            probe = self._gemini.verify_selected_model(key, str(model_id) if model_id else None)
        except GeminiUnavailableError as exc:
            QMessageBox.warning(self, "Gemini Verification Failed", str(exc))
            self.status_message.emit("Gemini verification failed; AI work paused.")
            return
        QMessageBox.information(
            self,
            "Gemini Model Verified",
            f"Model '{self._gemini.verified_model}' passed the synthetic image + JSON schema probe.\n\n"
            f"Response: dominant_color={probe.dominant_color!r}, has_shape={probe.has_shape}",
        )
        self.status_message.emit(f"Verified Gemini model: {self._gemini.verified_model}")
        self.refresh_all()

    def _handle_test(self, key: str) -> None:
        if key == "capture":
            cap, _ = self._adapter.check_permissions()
            wins = self._adapter.list_windows()
            QMessageBox.information(
                self,
                "Capture Test",
                f"State: {cap.state}\nEligible visible windows: {len(wins)}\n{cap.detail}",
            )
        elif key == "input":
            _, inp = self._adapter.check_permissions()
            QMessageBox.information(self, "Input Test", f"State: {inp.state}\n{inp.detail}")
        elif key == "gemini":
            self._verify_model()
        elif key == "storage":
            ok, msg = self._artifacts.check_storage_writable()
            QMessageBox.information(self, "Artifact Storage Test", f"Writable: {ok}\nPath: {format_safe_storage_label()}\n{msg}")
        elif key == "stop":
            self.request_hotkey_test.emit()
        elif key == "browser":
            if self._on_toggle_browser_perm is not None:
                self._on_toggle_browser_perm()
        self.refresh_all()

    def _handle_open_settings(self, key: str) -> None:
        ok = self._adapter.open_permission_settings(key)
        if not ok:
            QMessageBox.information(
                self,
                "Open Settings",
                "Could not open OS settings automatically. Navigate manually via System Settings / Privacy & Security.",
            )

    def _build_statuses(self) -> list[PermissionStatus]:
        cap, inp = self._adapter.check_permissions()

        has_key = self._credentials.has_key()
        sel_model = self._gemini.selected_model
        ver_model = self._gemini.verified_model
        if ver_model:
            gem = PermissionStatus(
                name="Gemini Access (Exclusive AI Provider)",
                key="gemini",
                state="granted",
                detail=f"API key present; model '{ver_model}' verified with synthetic image + schema probe.",
                why_needed="Plans one structured step and verifies non-deterministic visual changes using Gemini only.",
            )
        elif has_key and sel_model:
            gem = PermissionStatus(
                name="Gemini Access (Exclusive AI Provider)",
                key="gemini",
                state="preview_only",
                detail=f"API key present; model '{sel_model}' selected but not yet verified.",
                why_needed="Plans one structured step and verifies visual changes. Click 'Verify Model' to test.",
            )
        elif has_key:
            gem = PermissionStatus(
                name="Gemini Access (Exclusive AI Provider)",
                key="gemini",
                state="preview_only",
                detail="API key present. Click 'List Available Models' and select a Gemini model.",
                why_needed="Required because automatic provider switching is disabled.",
            )
        else:
            gem = PermissionStatus(
                name="Gemini Access (Exclusive AI Provider)",
                key="gemini",
                state="denied",
                detail="No Gemini API key configured. Enter your key above; AI work is paused until configured.",
                why_needed="Exclusive provider for screen understanding, planning, and verification.",
            )

        ok_store, store_msg = self._artifacts.check_storage_writable()
        storage = PermissionStatus(
            name="Artifact Storage (Local Sanitized History)",
            key="storage",
            state="granted" if ok_store else "error",
            detail=f"{format_safe_storage_label()} — {store_msg}",
            why_needed="Stores sanitized timelines (no keys, raw typed text, or private titles) with 7-day cleanup.",
        )

        hk_ok, hk_msg = self._get_hotkey_status()
        stop = PermissionStatus(
            name=f"Emergency Stop ({DEFAULT_HOTKEY_LABEL} + Stop button)",
            key="stop",
            state="granted" if hk_ok else "error",
            detail=hk_msg,
            why_needed="Cancels pending requests, releases held inputs, and discards late responses immediately.",
        )
        items = [cap, inp, gem, storage, stop]
        if self._get_browser_status is not None:
            b_ok, b_msg = self._get_browser_status()
            items.insert(
                2,
                PermissionStatus(
                    name="Browser Control (Open & Navigate)",
                    key="browser",
                    state="granted" if b_ok else "denied",
                    detail=b_msg,
                    why_needed="Required before FounderDesktop can open URLs or control your browser window. Click Test to toggle.",
                ),
            )
        return items

    def refresh_all(self) -> None:
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for status in self._build_statuses():
            card = _PermissionCard(
                status,
                on_test=self._handle_test,
                on_open_settings=self._handle_open_settings,
                on_recheck=lambda _k: self.refresh_all(),
            )
            self._cards_layout.addWidget(card)
        self._cards_layout.addStretch(1)
