"""Sleek top-center Skydive-style Floating Command Pill with animated orb and response drawer."""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QMouseEvent, QPainter, QRadialGradient
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class _ReactiveOrb(QWidget):
    """Animated glowing status orb that visibly reacts to assistant state."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self._color = QColor("#6366f1")
        self._active = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_orb(self, color_hex: str, *, active: bool = False) -> None:
        self._color = QColor(color_hex)
        self._active = active
        self.update()

    def _tick(self) -> None:
        speed = 0.24 if self._active else 0.07
        self._phase = (self._phase + speed) % (math.pi * 2)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        pulse = (math.sin(self._phase) + 1.0) / 2.0
        glow_r = 10.5 + pulse * (4.0 if self._active else 1.8)

        grad = QRadialGradient(cx, cy, glow_r)
        outer = QColor(self._color)
        outer.setAlpha(int(110 + pulse * 80))
        edge = QColor(self._color)
        edge.setAlpha(0)
        grad.setColorAt(0.0, outer)
        grad.setColorAt(1.0, edge)
        painter.setBrush(grad)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(int(cx - glow_r), int(cy - glow_r), int(glow_r * 2), int(glow_r * 2))

        core_r = 5.8 + pulse * (1.2 if self._active else 0.4)
        painter.setBrush(self._color)
        painter.drawEllipse(int(cx - core_r), int(cy - core_r), int(core_r * 2), int(core_r * 2))

        # Subtle white specular highlight
        hi = QColor(255, 255, 255, 190)
        painter.setBrush(hi)
        painter.drawEllipse(int(cx - core_r * 0.45), int(cy - core_r * 0.5), 3, 3)


class FloatingCommandHUD(QWidget):
    """Single compact Skydive-style pill anchored at the top-center of the screen.

    Shows a sleek command bar collapsed by default and smoothly reveals a response
    drawer underneath when Gemini replies or asks for single-action approval.
    """

    command_submitted = Signal(str)
    approve_clicked = Signal()
    reject_clicked = Signal()
    pause_clicked = Signal()
    stop_clicked = Signal()
    expand_clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._drag_offset = None
        self.setFixedWidth(600)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # ---- Top Pill Bar (always sleek & compact) ----
        self.pill = QFrame()
        self.pill.setFixedHeight(56)
        self.pill.setStyleSheet(
            "QFrame { background: rgba(13, 16, 24, 244); border: 1px solid #303a52; border-radius: 28px; }"
        )
        prow = QHBoxLayout(self.pill)
        prow.setContentsMargins(14, 8, 10, 8)
        prow.setSpacing(10)

        self.orb = _ReactiveOrb()
        prow.addWidget(self.orb)

        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Ask FounderDesktop to act on your screen...")
        self.cmd_input.setStyleSheet(
            "QLineEdit { background: transparent; color: #f8fafc; border: none; font-size: 13px; padding: 4px 2px; }"
            "QLineEdit::placeholder { color: #64748b; }"
        )
        self.cmd_input.returnPressed.connect(self._submit)
        prow.addWidget(self.cmd_input, 1)

        self.send_btn = QPushButton("↑")
        self.send_btn.setFixedSize(34, 34)
        self.send_btn.setToolTip("Send command to Gemini")
        self.send_btn.setStyleSheet(
            "QPushButton { background: #6366f1; color: #ffffff; border: none; border-radius: 17px; font-size: 15px; font-weight: 700; }"
            "QPushButton:hover { background: #4f46e5; }"
        )
        self.send_btn.clicked.connect(self._submit)
        prow.addWidget(self.send_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setFixedHeight(32)
        self.stop_btn.setToolTip("Emergency stop (also 2× Esc or Ctrl+Shift+F12)")
        self.stop_btn.setStyleSheet(
            "QPushButton { background: rgba(239,68,68,0.18); color: #fca5a5; border: 1px solid rgba(239,68,68,0.40);"
            " border-radius: 16px; padding: 0 12px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #ef4444; color: #ffffff; }"
        )
        self.stop_btn.clicked.connect(self.stop_clicked.emit)
        prow.addWidget(self.stop_btn)

        self.studio_btn = QPushButton("Studio")
        self.studio_btn.setFixedHeight(32)
        self.studio_btn.setToolTip("Open full Studio (API key, Permissions, Artifacts, Practice Lab)")
        self.studio_btn.setStyleSheet(
            "QPushButton { background: #1c2231; color: #cbd5e1; border: 1px solid #303a52;"
            " border-radius: 16px; padding: 0 12px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #262f45; color: #ffffff; }"
        )
        self.studio_btn.clicked.connect(self.expand_clicked.emit)
        prow.addWidget(self.studio_btn)

        root.addWidget(self.pill)

        # ---- Expandable Response Drawer (hidden until needed) ----
        self.drawer = QFrame()
        self.drawer.setStyleSheet(
            "QFrame { background: rgba(16, 19, 28, 246); border: 1px solid #2b344a; border-radius: 18px; }"
        )
        dlayout = QVBoxLayout(self.drawer)
        dlayout.setContentsMargins(16, 12, 16, 12)
        dlayout.setSpacing(8)

        dtop = QHBoxLayout()
        self.status_label = QLabel("PREVIEW")
        self.status_label.setStyleSheet(
            "color: #fbbf24; font-weight: 700; font-size: 10px; border: none; background: transparent;"
        )
        dtop.addWidget(self.status_label)
        dtop.addStretch(1)

        self.dismiss_btn = QPushButton("×")
        self.dismiss_btn.setFixedSize(22, 22)
        self.dismiss_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #64748b; border: none; font-size: 15px; font-weight: 600; }"
            "QPushButton:hover { color: #f8fafc; }"
        )
        self.dismiss_btn.clicked.connect(self.hide_drawer)
        dtop.addWidget(self.dismiss_btn)
        dlayout.addLayout(dtop)

        self.detail_label = QLabel("Ready — configure your Gemini key in Studio to start.")
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(
            "color: #e2e8f0; font-size: 12px; border: none; background: transparent;"
        )
        dlayout.addWidget(self.detail_label)

        self.approval_row = QWidget()
        self.approval_row.setStyleSheet("background: transparent; border: none;")
        arow = QHBoxLayout(self.approval_row)
        arow.setContentsMargins(0, 2, 0, 0)
        arow.setSpacing(8)
        self.approve_btn = QPushButton("Approve Once")
        self.approve_btn.setStyleSheet(
            "QPushButton { background: #16a34a; color: #ffffff; border: none; border-radius: 8px; padding: 6px 14px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: #15803d; }"
        )
        self.approve_btn.clicked.connect(self.approve_clicked.emit)
        arow.addWidget(self.approve_btn)

        self.reject_btn = QPushButton("Reject")
        self.reject_btn.setStyleSheet(
            "QPushButton { background: #1c2231; color: #e2e8f0; border: 1px solid #303a52; border-radius: 8px; padding: 6px 14px; font-size: 12px; }"
            "QPushButton:hover { background: #262f45; }"
        )
        self.reject_btn.clicked.connect(self.reject_clicked.emit)
        arow.addWidget(self.reject_btn)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94a3b8; border: 1px solid #2b344a; border-radius: 8px; padding: 6px 12px; font-size: 12px; }"
        )
        self.pause_btn.clicked.connect(self.pause_clicked.emit)
        arow.addWidget(self.pause_btn)
        arow.addStretch(1)

        self.approval_row.hide()
        dlayout.addWidget(self.approval_row)

        self.drawer.hide()
        root.addWidget(self.drawer)
        self.adjustSize()
        self.position_top_center()

    def position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + 14
            self.move(x, y)

    def _submit(self) -> None:
        text = self.cmd_input.text().strip()
        if text:
            self.cmd_input.clear()
            self.command_submitted.emit(text)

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
        self.orb.set_orb(dot_color, active=active_pulse)
        self.approval_row.setVisible(show_approval)
        if show_drawer or show_approval:
            self.drawer.show()
        self.adjustSize()

    def hide_drawer(self) -> None:
        self.approval_row.hide()
        self.drawer.hide()
        self.adjustSize()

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
