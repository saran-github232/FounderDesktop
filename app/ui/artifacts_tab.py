"""In-app Artifacts tab: timeline, redacted before/after viewer, export preview, delete/clear."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.artifacts import ArtifactStore
from app.models import RunRecord, StepRecord
from app.ui.image_canvas import pil_to_qpixmap


class ExportPreviewDialog(QDialog):
    """Shows exact contents and image list included in an export before writing to disk."""

    def __init__(self, payload: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Export Preview — {payload['filename']}")
        self.resize(680, 520)
        layout = QVBoxLayout(self)

        img_list = payload["images"]
        img_note = f"Images included ({len(img_list)}): {', '.join(img_list)}" if img_list else "Images included: none"
        layout.addWidget(QLabel(f"File: {payload['filename']}\n{img_note}"))

        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(payload["content"])
        text.setStyleSheet("font-family: Consolas, Menlo, monospace; font-size: 11px;")
        layout.addWidget(text, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ArtifactsTab(QWidget):
    """Run history timeline, redacted before/after step comparison, and sanitized export."""

    def __init__(self, artifacts: ArtifactStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._artifacts = artifacts
        self._selected_run: RunRecord | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        toolbar = QHBoxLayout()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(refresh_btn)

        self.include_images_cb = QCheckBox("Include redacted images in export")
        toolbar.addWidget(self.include_images_cb)

        export_md_btn = QPushButton("Export Markdown...")
        export_md_btn.clicked.connect(lambda: self._export("md"))
        toolbar.addWidget(export_md_btn)

        export_json_btn = QPushButton("Export JSON...")
        export_json_btn.clicked.connect(lambda: self._export("json"))
        toolbar.addWidget(export_json_btn)

        toolbar.addStretch(1)
        del_btn = QPushButton("Delete Run")
        del_btn.clicked.connect(self._delete_selected_run)
        toolbar.addWidget(del_btn)

        clear_btn = QPushButton("Clear History")
        clear_btn.clicked.connect(self._clear_history)
        toolbar.addWidget(clear_btn)
        outer.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: Runs list
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("Runs (7-day retention)"))
        self.run_list = QListWidget()
        self.run_list.currentItemChanged.connect(self._on_run_selected)
        ll.addWidget(self.run_list, 1)
        splitter.addWidget(left)

        # Middle: Run summary + Steps timeline
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        self.run_summary = QLabel("Select a run to inspect its sanitized timeline.")
        self.run_summary.setWordWrap(True)
        self.run_summary.setStyleSheet(
            "background: #151924; border: 1px solid #232a3b; border-radius: 8px; padding: 10px; font-size: 12px; color: #e2e8f0;"
        )
        ml.addWidget(self.run_summary)

        self.step_list = QListWidget()
        self.step_list.currentItemChanged.connect(self._on_step_selected)
        ml.addWidget(self.step_list, 1)

        self.step_detail = QPlainTextEdit()
        self.step_detail.setReadOnly(True)
        self.step_detail.setMaximumHeight(130)
        self.step_detail.setStyleSheet("font-family: Consolas, Menlo, monospace; font-size: 11px;")
        ml.addWidget(self.step_detail)
        splitter.addWidget(mid)

        # Right: Redacted before/after images
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("Redacted Before / After"))
        self.before_img_label = QLabel("Before: none saved")
        self.before_img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.before_img_label.setMinimumSize(240, 150)
        self.before_img_label.setStyleSheet("border: 1px solid #232a3b; border-radius: 8px; background: #0f121a; color: #64748b;")
        rl.addWidget(self.before_img_label, 1)

        self.after_img_label = QLabel("After: none saved")
        self.after_img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.after_img_label.setMinimumSize(240, 150)
        self.after_img_label.setStyleSheet("border: 1px solid #232a3b; border-radius: 8px; background: #0f121a; color: #64748b;")
        rl.addWidget(self.after_img_label, 1)
        splitter.addWidget(right)

        splitter.setSizes([210, 390, 310])
        outer.addWidget(splitter, 1)
        self.refresh()

    def refresh(self) -> None:
        self.run_list.clear()
        self.step_list.clear()
        self.step_detail.clear()
        self.before_img_label.clear()
        self.before_img_label.setText("Before: none saved")
        self.after_img_label.clear()
        self.after_img_label.setText("After: none saved")
        runs = self._artifacts.list_runs()
        for r in runs:
            item = QListWidgetItem(f"{r.run_id} | {r.task[:36]} ({len(r.steps)} steps)")
            item.setData(Qt.ItemDataRole.UserRole, r.run_id)
            self.run_list.addItem(item)
        if runs:
            self.run_list.setCurrentRow(0)
        else:
            self._selected_run = None
            self.run_summary.setText("No runs recorded yet.")

    def _on_run_selected(self, current: QListWidgetItem | None) -> None:
        self.step_list.clear()
        self.step_detail.clear()
        if current is None:
            self._selected_run = None
            return
        run_id = current.data(Qt.ItemDataRole.UserRole)
        run = self._artifacts.get_run(str(run_id))
        self._selected_run = run
        if run is None:
            return
        self.run_summary.setText(
            f"Run: {run.run_id}  |  Model: {run.model_id}  |  Target: {run.target_label}\n"
            f"Task: {run.task}\n"
            f"Started: {run.started_at}  |  Stop: {run.stop_reason or 'active'}"
        )
        for s in run.steps:
            it = QListWidgetItem(
                f"#{s.step_index} {s.action_type} — {s.approval_decision} / {s.verification_status}"
            )
            it.setData(Qt.ItemDataRole.UserRole, s)
            self.step_list.addItem(it)
        if run.steps:
            self.step_list.setCurrentRow(0)

    def _on_step_selected(self, current: QListWidgetItem | None) -> None:
        if current is None or self._selected_run is None:
            return
        step: StepRecord = current.data(Qt.ItemDataRole.UserRole)
        info = {
            "step": step.step_index,
            "timestamp": step.timestamp,
            "action": step.action_type,
            "target": step.target,
            "expected_change": step.expected_change,
            "reason": step.reason,
            "sanitized_payload": step.sanitized_payload,
            "approval": step.approval_decision,
            "verification": step.verification_status,
            "evidence": step.verification_evidence,
        }
        self.step_detail.setPlainText(json.dumps(info, indent=2))

        b_img = self._artifacts.load_step_image(self._selected_run.run_id, step.before_image_rel)
        if b_img is not None:
            pix = pil_to_qpixmap(b_img).scaled(
                self.before_img_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.before_img_label.setPixmap(pix)
        else:
            self.before_img_label.clear()
            self.before_img_label.setText("Before: not saved (images are memory-only unless opted in)")

        a_img = self._artifacts.load_step_image(self._selected_run.run_id, step.after_image_rel)
        if a_img is not None:
            pix = pil_to_qpixmap(a_img).scaled(
                self.after_img_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.after_img_label.setPixmap(pix)
        else:
            self.after_img_label.clear()
            self.after_img_label.setText("After: not saved")

    def _export(self, fmt: str) -> None:
        if self._selected_run is None:
            QMessageBox.information(self, "Export", "Select a run first.")
            return
        include_imgs = self.include_images_cb.isChecked()
        payload = self._artifacts.build_export_payload(
            self._selected_run, fmt=fmt, include_images=include_imgs
        )
        dlg = ExportPreviewDialog(payload, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        dest = QFileDialog.getExistingDirectory(self, "Choose Export Folder")
        if not dest:
            return
        written = self._artifacts.export_run(
            self._selected_run, Path(dest), fmt=fmt, include_images=include_imgs
        )
        QMessageBox.information(
            self,
            "Export Complete",
            f"Exported {len(written)} file(s) to selected folder.",
        )

    def _delete_selected_run(self) -> None:
        if self._selected_run is None:
            return
        reply = QMessageBox.question(
            self,
            "Delete Run",
            f"Delete sanitized artifact record for run '{self._selected_run.run_id}'?",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._artifacts.delete_run(self._selected_run.run_id)
            self.refresh()

    def _clear_history(self) -> None:
        reply = QMessageBox.question(
            self,
            "Clear History",
            "Delete all stored run records and saved images?",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._artifacts.clear_history()
            self.refresh()
