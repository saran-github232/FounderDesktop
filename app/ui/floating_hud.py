"""Ultra-compact top-center Skydive-style Voice Capsule.

Collapsed capsule (~224x46 px) contains ONLY:
  1. Live animated 5-bar voice overlay / waveform indicator
  2. Small microphone toggle (switches to pulsing recording indicator while listening)
  3. Small send button (submits immediately while recording, or toggles inline text box)
  4. Subtle 3-dot context menu for Studio / API Key / Window / Mode / Stop / Quit
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class _VoiceWaveIndicator(QWidget):
    """Smooth 5-bar animated voice waveform reacting live to microphone amplitude."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(46, 26)
        self._color = QColor("#6366f1")
        self._mode = "idle"  # idle | recording | thinking | speaking | done | error | approval
        self._level = 0.0
        self._smooth_level = 0.0
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        # Start completely at rest (no motion when mic is off)

    def set_visual(self, color_hex: str, mode: str) -> None:
        self._color = QColor(color_hex)
        self._mode = mode
        if mode in ("recording", "thinking", "speaking"):
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._level = 0.0
            self._smooth_level = 0.0
            self._phase = 0.0
        self.update()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))
        if self._mode == "recording":
            self.update()

    def _tick(self) -> None:
        if self._mode not in ("recording", "thinking", "speaking"):
            self._timer.stop()
            self._smooth_level = 0.0
            self.update()
            return
        speed = 0.36 if self._mode in ("recording", "thinking", "speaking") else 0.0
        self._phase = (self._phase + speed) % (math.pi * 2)
        if self._level > self._smooth_level:
            self._smooth_level = self._smooth_level * 0.40 + self._level * 0.60
        else:
            self._smooth_level = self._smooth_level * 0.78 + self._level * 0.22
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        weights = (0.55, 0.85, 1.0, 0.85, 0.55)
        bar_w = 4.0
        gap = 4.5
        total_w = len(weights) * bar_w + (len(weights) - 1) * gap
        start_x = (self.width() - total_w) / 2.0
        mid_y = self.height() / 2.0
        max_h = self.height() - 4.0

        for i, w in enumerate(weights):
            if self._mode == "recording":
                wave = (math.sin(self._phase + i * 0.95) + 1.0) / 2.0
                amp = max(0.22, min(1.0, 0.24 + self._smooth_level * 0.90 * w + wave * 0.34 * w))
            elif self._mode in ("thinking", "speaking"):
                wave = (math.sin(self._phase + i * 0.95) + 1.0) / 2.0
                amp = 0.24 + wave * 0.62 * w
            else:
                # Mic off / idle: completely still, calm resting dots
                amp = 0.18
            bh = max(4.0, amp * max_h)
            x = start_x + i * (bar_w + gap)
            y = mid_y - bh / 2.0
            c = QColor(self._color)
            c.setAlpha(240 if self._mode in ("recording", "thinking", "speaking") else 135)
            painter.setBrush(c)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(x, y, bar_w, bh), 2.0, 2.0)


class _MicButton(QPushButton):
    """Compact circular mic icon that morphs into a crisp recording symbol when active."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._recording = False
        self._pulse = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def set_recording(self, active: bool) -> None:
        self._recording = active
        if active:
            self._timer.start()
            self.setToolTip("Listening... click to stop & send (auto-sends on pause)")
        else:
            self._timer.stop()
            self._pulse = 0.0
            self.setToolTip("Click to speak a voice command")
        self.update()

    def _tick(self) -> None:
        self._pulse = (self._pulse + 0.3) % (math.pi * 2)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0

        if self._recording:
            p = (math.sin(self._pulse) + 1.0) / 2.0
            halo = QColor(239, 68, 68, int(55 + p * 75))
            painter.setBrush(halo)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPoint(int(cx), int(cy)), 15, 15)

            painter.setBrush(QColor("#ef4444"))
            painter.drawEllipse(QPoint(int(cx), int(cy)), 12, 12)
            # Crisp white recording stop square
            painter.setBrush(QColor("#ffffff"))
            painter.drawRoundedRect(QRectF(cx - 4.0, cy - 4.0, 8.0, 8.0), 2.0, 2.0)
        else:
            bg = QColor("#252d42") if self.underMouse() else QColor("#1b2131")
            painter.setBrush(bg)
            painter.setPen(QPen(QColor("#334155"), 1.0))
            painter.drawEllipse(QPoint(int(cx), int(cy)), 14, 14)

            # Minimal vector microphone icon
            pen = QPen(QColor("#f1f5f9"), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(cx - 2.8, cy - 6.8, 5.6, 8.2), 2.8, 2.8)
            painter.drawArc(QRectF(cx - 5.2, cy - 3.5, 10.4, 7.6), 0, -180 * 16)
            painter.drawLine(QPoint(int(cx), int(cy + 4)), QPoint(int(cx), int(cy + 7)))
            painter.drawLine(QPoint(int(cx - 3), int(cy + 7)), QPoint(int(cx + 3), int(cy + 7)))


class _MenuDotsButton(QPushButton):
    """Crisp, easy-to-see and easy-to-click 3-dot vertical menu button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(28, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Options, Studio, Shortcuts & API Key")

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self.underMouse():
            painter.setBrush(QColor("#252d42"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPoint(int(cx), int(cy)), 13, 13)
        dot_color = QColor("#f8fafc") if self.underMouse() else QColor("#cbd5e1")
        painter.setBrush(dot_color)
        painter.setPen(Qt.PenStyle.NoPen)
        for dy in (-6.5, 0.0, 6.5):
            painter.drawEllipse(QRectF(cx - 2.0, cy + dy - 2.0, 4.0, 4.0))


class FloatingCommandHUD(QWidget):
    """Tiny always-on-top Skydive voice capsule anchored at the top center of the screen."""

    command_submitted = Signal(str)
    mic_toggled = Signal()
    send_clicked = Signal()
    approve_clicked = Signal()
    reject_clicked = Signal()
    pause_clicked = Signal()
    stop_clicked = Signal()
    expand_clicked = Signal()
    mode_requested = Signal(str)
    practice_requested = Signal()
    browser_perm_requested = Signal()
    analyze_screen_requested = Signal()
    language_changed = Signal(str)
    tts_toggled = Signal(bool)
    quit_requested = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._drag_offset = None
        self._tts_enabled = True
        self._recording = False
        self._language_pref = "auto"  # auto | en | te
        self.setMinimumWidth(226)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 22)
        root.setSpacing(8)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        # ---- Ultra-compact Premium Capsule Bar ----
        self.pill = QFrame()
        self.pill.setFixedHeight(46)
        self.pill.setFixedWidth(218)
        self.pill.setStyleSheet(
            "QFrame { background: rgba(12, 15, 24, 246); border: 1px solid #35415e; border-radius: 23px; }"
        )
        # Lightweight translucent border (no software blur effect on animated pill -> crisp 60fps toggle!)
        prow = QHBoxLayout(self.pill)
        prow.setContentsMargins(12, 5, 8, 5)
        prow.setSpacing(8)

        self.wave = _VoiceWaveIndicator()
        prow.addWidget(self.wave)

        self.mic_btn = _MicButton()
        self.mic_btn.set_recording(False)
        self.mic_btn.setToolTip("Toggle continuous mic (global shortcut: Ctrl+Shift tap)")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        prow.addWidget(self.mic_btn)

        self.send_btn = QPushButton("↑")
        self.send_btn.setFixedSize(30, 30)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setToolTip("Send voice/command (or type)")
        self.send_btn.setStyleSheet(
            "QPushButton { background: #6366f1; color: #ffffff; border: none; border-radius: 15px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: #4f46e5; }"
        )
        self.send_btn.clicked.connect(self._on_send_pressed)
        prow.addWidget(self.send_btn)

        self.menu_btn = _MenuDotsButton()
        self.menu_btn.clicked.connect(self._open_menu)
        prow.addWidget(self.menu_btn)

        root.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignHCenter)

        # ---- Tiny Optional Type-Command Row (shown when clicking ↑ while idle) ----
        self.input_drawer = QFrame()
        self.input_drawer.setFixedWidth(320)
        self.input_drawer.setStyleSheet(
            "QFrame { background: rgba(15, 18, 27, 246); border: 1px solid #303a52; border-radius: 16px; }"
        )
        il = QHBoxLayout(self.input_drawer)
        il.setContentsMargins(12, 6, 8, 6)
        il.setSpacing(6)
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Type command & press Enter...")
        self.cmd_input.setStyleSheet(
            "QLineEdit { background: transparent; color: #f8fafc; border: none; font-size: 12px; }"
            "QLineEdit::placeholder { color: #64748b; }"
        )
        self.cmd_input.returnPressed.connect(self._submit_text)
        il.addWidget(self.cmd_input, 1)

        close_in = QPushButton("×")
        close_in.setFixedSize(20, 20)
        close_in.setStyleSheet("QPushButton { background: transparent; color: #64748b; border: none; font-size: 14px; }")
        close_in.clicked.connect(self.hide_drawer)
        il.addWidget(close_in)
        self.input_drawer.hide()
        root.addWidget(self.input_drawer, 0, Qt.AlignmentFlag.AlignHCenter)

        # ---- Compact Response / Transcript / Approval Bubble ----
        self.drawer = QFrame()
        self.drawer.setFixedWidth(332)
        self.drawer.setStyleSheet(
            "QFrame { background: rgba(14, 17, 27, 248); border: 1px solid #303c58; border-radius: 18px; }"
        )
        dlayout = QVBoxLayout(self.drawer)
        dlayout.setContentsMargins(14, 10, 12, 10)
        dlayout.setSpacing(6)

        dtop = QHBoxLayout()
        self.status_label = QLabel("READY")
        self.status_label.setStyleSheet(
            "color: #818cf8; font-weight: 700; font-size: 10px; border: none; background: transparent;"
        )
        dtop.addWidget(self.status_label)
        dtop.addStretch(1)
        self.dismiss_btn = QPushButton("×")
        self.dismiss_btn.setFixedSize(18, 18)
        self.dismiss_btn.setStyleSheet("QPushButton { background: transparent; color: #64748b; border: none; font-size: 13px; }")
        self.dismiss_btn.clicked.connect(self.hide_drawer)
        dtop.addWidget(self.dismiss_btn)
        dlayout.addLayout(dtop)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet("color: #e2e8f0; font-size: 12px; border: none; background: transparent;")
        dlayout.addWidget(self.detail_label)

        self.approval_row = QWidget()
        self.approval_row.setStyleSheet("background: transparent; border: none;")
        arow = QHBoxLayout(self.approval_row)
        arow.setContentsMargins(0, 2, 0, 0)
        arow.setSpacing(6)
        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setStyleSheet(
            "QPushButton { background: #16a34a; color: #fff; border: none; border-radius: 7px; padding: 4px 12px; font-size: 11px; font-weight: 600; }"
        )
        self.approve_btn.clicked.connect(self.approve_clicked.emit)
        arow.addWidget(self.approve_btn)

        self.reject_btn = QPushButton("Reject")
        self.reject_btn.setStyleSheet(
            "QPushButton { background: #1c2231; color: #e2e8f0; border: 1px solid #303a52; border-radius: 7px; padding: 4px 12px; font-size: 11px; }"
        )
        self.reject_btn.clicked.connect(self.reject_clicked.emit)
        arow.addWidget(self.reject_btn)

        self.pause_btn = QPushButton("Stop")
        self.pause_btn.setStyleSheet(
            "QPushButton { background: rgba(239,68,68,0.18); color: #fca5a5; border: 1px solid rgba(239,68,68,0.40); border-radius: 7px; padding: 4px 10px; font-size: 11px; }"
        )
        self.pause_btn.clicked.connect(self.stop_clicked.emit)
        arow.addWidget(self.pause_btn)
        arow.addStretch(1)
        self.approval_row.hide()
        dlayout.addWidget(self.approval_row)

        self.drawer.hide()
        root.addWidget(self.drawer, 0, Qt.AlignmentFlag.AlignHCenter)

        self.adjustSize()
        self.position_top_center()

    def position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.x() + (geo.width() - self.width()) // 2, geo.y() + 12)

    def _on_send_pressed(self) -> None:
        if self._recording:
            self.send_clicked.emit()
            return
        if self.input_drawer.isVisible():
            self._submit_text()
        else:
            self.input_drawer.show()
            self.cmd_input.setFocus()
            self.adjustSize()
            self.position_top_center()

    def _submit_text(self) -> None:
        text = self.cmd_input.text().strip()
        if text:
            self.cmd_input.clear()
            self.input_drawer.hide()
            self.adjustSize()
            self.command_submitted.emit(text)

    def _open_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #151924; color: #f1f5f9; border: 1px solid #303a52; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 5px; font-size: 12px; }"
            "QMenu::item:selected { background: #6366f1; color: #ffffff; }"
        )
        menu.addAction("Open Studio / API Key", self.expand_clicked.emit)
        menu.addAction("Analyze Active Screen", self.analyze_screen_requested.emit)
        menu.addAction("Type Command  (Ctrl+Tab: Panel)", lambda: self._on_send_pressed())
        menu.addAction("Toggle Mic  (Ctrl+Shift tap)", self.mic_toggled.emit)
        menu.addAction("Session / Browser Permission...", self.browser_perm_requested.emit)
        menu.addSeparator()
        lang_menu = menu.addMenu("Language (EN / తెలుగు)")
        for code, lbl in (("auto", "Auto (English + తెలుగు)"), ("en", "English"), ("te", "తెలుగు (Telugu)")):
            la = lang_menu.addAction(lbl)
            la.setCheckable(True)
            la.setChecked(self._language_pref == code)
            la.triggered.connect(lambda _c=False, c=code: self._set_lang(c))
        menu.addSeparator()
        menu.addAction("Mode: Guide (Overlay)", lambda: self.mode_requested.emit("guide"))
        menu.addAction("Mode: Approve Each", lambda: self.mode_requested.emit("approve"))
        menu.addAction("Mode: Auto Control", lambda: self.mode_requested.emit("auto"))
        menu.addSeparator()
        tts_act = menu.addAction("Voice Reply (Speak)")
        tts_act.setCheckable(True)
        tts_act.setChecked(self._tts_enabled)
        tts_act.triggered.connect(self._toggle_tts)
        menu.addAction("Open Practice Lab", self.practice_requested.emit)
        menu.addSeparator()
        menu.addAction("Emergency Stop (2× Esc)", self.stop_clicked.emit)
        menu.addAction("Quit", self.quit_requested.emit)
        menu.exec(self.menu_btn.mapToGlobal(self.menu_btn.rect().bottomRight()))

    def _set_lang(self, code: str) -> None:
        self._language_pref = code
        self.language_changed.emit(code)

    def _toggle_tts(self, checked: bool) -> None:
        self._tts_enabled = checked
        self.tts_toggled.emit(checked)

    def set_recording(self, active: bool) -> None:
        self._recording = active
        self.mic_btn.set_recording(active)
        if active:
            self.pill.setStyleSheet(
                "QFrame { background: rgba(15, 18, 28, 248); border: 1.5px solid #22d3ee; border-radius: 22px; }"
            )
            self.wave.set_visual("#ef4444", "recording")
            self.set_state("LISTENING · EN/తె", "Continuous mode ON — speak line by line until you turn mic OFF.", "#ef4444", show_drawer=True, active_pulse=True)
        else:
            self.pill.setStyleSheet(
                "QFrame { background: rgba(13, 16, 24, 242); border: 1px solid #303a52; border-radius: 22px; }"
            )
            self.wave.set_level(0.0)
            self.wave.set_visual("#6366f1", "idle")

    def set_audio_level(self, level: float) -> None:
        self.wave.set_level(level)

    def set_approval_labels(self, approve_text: str = "Approve", reject_text: str = "Reject") -> None:
        self.approve_btn.setText(approve_text)
        self.reject_btn.setText(reject_text)

    def set_state(
        self,
        title: str,
        detail: str,
        dot_color: str = "#6366f1",
        *,
        show_drawer: bool = False,
        show_approval: bool = False,
        active_pulse: bool = False,
    ) -> None:
        self.status_label.setText(title.upper())
        self.status_label.setStyleSheet(
            f"color: {dot_color}; font-weight: 700; font-size: 10px; border: none; background: transparent;"
        )
        self.detail_label.setText(detail)
        t_low = title.lower()
        if "listen" in t_low or "record" in t_low:
            wmode = "recording"
        elif "think" in t_low or "speak" in t_low or active_pulse:
            wmode = "thinking"
        elif "approv" in t_low:
            wmode = "approval"
        else:
            wmode = "idle"
        self.wave.set_visual(dot_color, wmode)
        self.approval_row.setVisible(show_approval)
        if show_drawer or show_approval:
            self.drawer.show()
        self.adjustSize()
        self.position_top_center()

    def hide_drawer(self) -> None:
        self.input_drawer.hide()
        self.approval_row.hide()
        self.drawer.hide()
        self.adjustSize()
        self.position_top_center()

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        self._open_menu()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def window_handle(self) -> int:
        return int(self.winId())
