"""Local Memory & Learned Habits tab (strictly on-device, never uploaded to git or external DBs)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.memory import LocalMemoryStore


class MemoryTab(QWidget):
    """View, add, and manage local standing instructions, shortcut aliases, and learned commands."""

    def __init__(self, memory: LocalMemoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._memory = memory

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Header stats bar
        hdr = QFrame()
        hdr.setStyleSheet("background: #151924; border: 1px solid #232a3b; border-radius: 10px;")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(14, 10, 14, 10)
        self.stats_label = QLabel("Local Memory")
        self.stats_label.setStyleSheet("font-weight: 600; color: #e2e8f0; font-size: 12px;")
        hl.addWidget(self.stats_label, 1)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        hl.addWidget(refresh_btn)

        clear_btn = QPushButton("Clear Memory")
        clear_btn.clicked.connect(self._clear_memory)
        hl.addWidget(clear_btn)
        root.addWidget(hdr)

        note = QLabel(
            "Stored strictly locally in %LOCALAPPDATA%\\FounderDesktop\\memory.json with automatic key redaction. "
            "Frequent commands are cached locally for instant (<1ms) execution. "
            "(Note: stores local instructions & habits read by Gemini; does not retrain neural weights.)"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #94a3b8; font-size: 11px;")
        root.addWidget(note)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: Standing Instructions
        inst_box = QGroupBox("Standing Instructions")
        il = QVBoxLayout(inst_box)
        self.inst_list = QListWidget()
        il.addWidget(self.inst_list, 1)
        irow = QHBoxLayout()
        self.inst_input = QLineEdit()
        self.inst_input.setPlaceholderText("e.g., Always keep replies short and friendly")
        self.inst_input.returnPressed.connect(self._add_instruction)
        irow.addWidget(self.inst_input, 1)
        add_i = QPushButton("Add")
        add_i.clicked.connect(self._add_instruction)
        irow.addWidget(add_i)
        del_i = QPushButton("Remove")
        del_i.clicked.connect(self._remove_instruction)
        irow.addWidget(del_i)
        il.addLayout(irow)
        splitter.addWidget(inst_box)

        # Right: Shortcuts + Learned Fast Commands
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(10)

        alias_box = QGroupBox("Shortcut Aliases (Instant Open)")
        al = QVBoxLayout(alias_box)
        self.alias_list = QListWidget()
        al.addWidget(self.alias_list, 1)
        arow = QHBoxLayout()
        self.alias_key = QLineEdit()
        self.alias_key.setPlaceholderText("Phrase (e.g., work folder)")
        arow.addWidget(self.alias_key, 1)
        self.alias_val = QLineEdit()
        self.alias_val.setPlaceholderText("Folder path or https:// URL")
        arow.addWidget(self.alias_val, 2)
        add_a = QPushButton("Save")
        add_a.clicked.connect(self._add_alias)
        arow.addWidget(add_a)
        del_a = QPushButton("Remove")
        del_a.clicked.connect(self._remove_alias)
        arow.addWidget(del_a)
        al.addLayout(arow)
        rl.addWidget(alias_box, 1)

        learn_box = QGroupBox("Learned Fast Commands (<1ms Cache)")
        ll = QVBoxLayout(learn_box)
        self.learned_list = QListWidget()
        ll.addWidget(self.learned_list, 1)
        rl.addWidget(learn_box, 1)

        splitter.addWidget(right)
        splitter.setSizes([420, 560])
        root.addWidget(splitter, 1)
        self.refresh()

    def refresh(self) -> None:
        self.inst_list.clear()
        for item in self._memory.data.instructions:
            self.inst_list.addItem(item)

        self.alias_list.clear()
        for k, v in self._memory.data.aliases.items():
            self.alias_list.addItem(f"{k}  →  {v}")

        self.learned_list.clear()
        sorted_learned = sorted(
            self._memory.data.learned_commands.items(),
            key=lambda kv: int(kv[1].get("count", 0)),
            reverse=True,
        )
        for cmd, info in sorted_learned:
            cnt = info.get("count", 1)
            act = info.get("action", "")
            tgt = info.get("target", "")
            self.learned_list.addItem(f"[{cnt}×] “{cmd}”  →  {act} ({tgt})")

        self.stats_label.setText(
            f"Local Memory  ·  {len(self._memory.data.instructions)} instructions  ·  "
            f"{len(self._memory.data.aliases)} shortcuts  ·  "
            f"{len(self._memory.data.learned_commands)} learned commands"
        )

    def _add_instruction(self) -> None:
        txt = self.inst_input.text().strip()
        if not txt:
            return
        self._memory.add_instruction(txt)
        self.inst_input.clear()
        self.refresh()

    def _remove_instruction(self) -> None:
        row = self.inst_list.currentRow()
        if row >= 0:
            self._memory.remove_instruction(row)
            self.refresh()

    def _add_alias(self) -> None:
        k = self.alias_key.text().strip()
        v = self.alias_val.text().strip()
        if not k or not v:
            return
        self._memory.set_alias(k, v)
        self.alias_key.clear()
        self.alias_val.clear()
        self.refresh()

    def _remove_alias(self) -> None:
        it = self.alias_list.currentItem()
        if it is None:
            return
        phrase = it.text().split("  →  ", 1)[0]
        self._memory.remove_alias(phrase)
        self.refresh()

    def _clear_memory(self) -> None:
        reply = QMessageBox.question(
            self,
            "Clear Local Memory",
            "Delete all saved instructions, shortcut aliases, and learned commands?\n"
            "(Your permission toggles will stay untouched.)",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._memory.clear_memory_only()
            self.refresh()
