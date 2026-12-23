"""Separate local Practice Window with a blank text field and local Save button."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.verifier import PracticeSnapshot


class PracticeWindow(QWidget):
    """Safe, isolated target window for practicing and deterministically verifying actions."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("FounderDesktop — Practice Window")
        self.resize(520, 260)
        self.setStyleSheet("PracticeWindow { background: #121622; }")
        self._saved_text: str = ""
        self._save_count: int = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        header = QLabel("Local Practice Lab")
        header.setStyleSheet("font-size: 16px; font-weight: 700; color: #f1f5f9;")
        layout.addWidget(header)

        subtitle = QLabel(
            "Enter text in the blank field below and click Save. All data stays strictly local in memory."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #94a3b8; font-size: 12px;")
        layout.addWidget(subtitle)

        field_label = QLabel("Practice field")
        field_label.setStyleSheet("font-weight: 600; color: #cbd5e1;")
        layout.addWidget(field_label)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.text_field = QLineEdit()
        self.text_field.setPlaceholderText("Type greeting here...")
        self.text_field.setMinimumHeight(38)
        self.text_field.setStyleSheet(
            "QLineEdit { border: 1.5px solid #313b54; border-radius: 8px; padding: 6px 10px; font-size: 13px; background: #0f121a; color: #f1f5f9; }"
            "QLineEdit:focus { border-color: #6366f1; }"
        )
        row.addWidget(self.text_field, 1)

        self.save_button = QPushButton("Save")
        self.save_button.setMinimumSize(96, 38)
        self.save_button.setStyleSheet(
            "QPushButton { background: #6366f1; color: #ffffff; border: none; border-radius: 8px; font-weight: 600; }"
            "QPushButton:hover { background: #4f46e5; }"
        )
        self.save_button.clicked.connect(self._on_save)
        row.addWidget(self.save_button)
        layout.addLayout(row)

        self.status_label = QLabel("Status: Not saved yet.")
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 12px; padding-top: 4px;")
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.reset_button = QPushButton("Reset Practice Window")
        self.reset_button.setStyleSheet(
            "QPushButton { background: #1c2231; color: #e2e8f0; border: 1px solid #313b54; border-radius: 7px; padding: 6px 12px; font-weight: 500; }"
            "QPushButton:hover { background: #262f45; color: #ffffff; }"
        )
        self.reset_button.clicked.connect(self.reset)
        btn_row.addWidget(self.reset_button)
        layout.addLayout(btn_row)
        layout.addStretch(1)

    def _on_save(self) -> None:
        self._saved_text = self.text_field.text()
        self._save_count += 1
        preview = self._saved_text if self._saved_text else "(empty)"
        self.status_label.setText(f"Status: Saved #{self._save_count} — {preview}")
        self.status_label.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: 600; padding-top: 4px;")

    def reset(self) -> None:
        self.text_field.clear()
        self._saved_text = ""
        self._save_count = 0
        self.status_label.setText("Status: Not saved yet.")
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 12px; padding-top: 4px;")

    def snapshot(self) -> PracticeSnapshot:
        return PracticeSnapshot(
            field_text=self.text_field.text(),
            saved_text=self._saved_text,
            save_count=self._save_count,
            field_focused=bool(self.text_field.hasFocus()),
        )

    def window_handle(self) -> int:
        return int(self.winId())
