"""Compact always-on-top Floating Command HUD bar (Skydive-style desktop companion)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class FloatingCommandHUD(QWidget):
    """Draggable floating pill bar showing live agent state with instant command, Pause, and Stop."""

    command_submitted = Signal(str)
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
        self.resize(560, 74)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: rgba(16, 19, 27, 244); border: 1px solid #313b54; border-radius: 14px; }"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 10, 12, 10)
        row.setSpacing(10)

        self.dot = QLabel("●")
        self.dot.setStyleSheet("color: #f59e0b; font-size: 14px; border: none; background: transparent;")
        row.addWidget(self.dot)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        self.status_label = QLabel("PREVIEW MODE")
        self.status_label.setStyleSheet(
            "color: #f1f5f9; font-weight: 700; font-size: 11px; border: none; background: transparent;"
        )
        self.detail_label = QLabel("Enter a command or press 2x Esc to stop")
        self.detail_label.setStyleSheet(
            "color: #94a3b8; font-size: 11px; border: none; background: transparent;"
        )
        text_col.addWidget(self.status_label)
        text_col.addWidget(self.detail_label)
        row.addLayout(text_col, 1)

        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Quick command...")
        self.cmd_input.setFixedWidth(185)
        self.cmd_input.setStyleSheet(
            "QLineEdit { background: #0f121a; color: #f1f5f9; border: 1px solid #313b54; border-radius: 8px; padding: 5px 8px; font-size: 12px; }"
        )
        self.cmd_input.returnPressed.connect(self._submit)
        row.addWidget(self.cmd_input)

        pause_btn = QPushButton("Pause")
        pause_btn.setStyleSheet(
            "QPushButton { background: #1c2231; color: #e2e8f0; border: 1px solid #313b54; border-radius: 7px; padding: 5px 10px; font-size: 11px; font-weight: 600; }"
        )
        pause_btn.clicked.connect(self.pause_clicked.emit)
        row.addWidget(pause_btn)

        stop_btn = QPushButton("STOP")
        stop_btn.setStyleSheet(
            "QPushButton { background: #ef4444; color: #ffffff; border: none; border-radius: 7px; padding: 5px 12px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #dc2626; }"
        )
        stop_btn.clicked.connect(self.stop_clicked.emit)
        row.addWidget(stop_btn)

        expand_btn = QPushButton("Open")
        expand_btn.setStyleSheet(
            "QPushButton { background: #6366f1; color: #ffffff; border: none; border-radius: 7px; padding: 5px 10px; font-size: 11px; font-weight: 600; }"
        )
        expand_btn.clicked.connect(self.expand_clicked.emit)
        row.addWidget(expand_btn)

        root.addWidget(card)

    def _submit(self) -> None:
        text = self.cmd_input.text().strip()
        if text:
            self.cmd_input.clear()
            self.command_submitted.emit(text)

    def set_state(self, title: str, detail: str, dot_color: str = "#6366f1") -> None:
        self.status_label.setText(title)
        self.detail_label.setText(detail[:68])
        self.dot.setStyleSheet(
            f"color: {dot_color}; font-size: 14px; border: none; background: transparent;"
        )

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
