"""Modern dark-precision design system for FounderDesktop (Skydive-inspired studio UI)."""

from __future__ import annotations

# Palette tokens — deep obsidian surfaces, subtle slate hairlines, crisp indigo accent
BG_ROOT = "#0c0e14"
BG_RAIL = "#10131b"
BG_SURFACE = "#151924"
BG_ELEVATED = "#1c2231"
BG_INPUT = "#0f121a"
BORDER_SUBTLE = "#232a3b"
BORDER_STRONG = "#313b54"

TEXT_PRIMARY = "#f1f5f9"
TEXT_SECONDARY = "#94a3b8"
TEXT_MUTED = "#64748b"

ACCENT = "#6366f1"
ACCENT_HOVER = "#4f46e5"
ACCENT_SOFT = "rgba(99, 102, 241, 0.16)"

SUCCESS = "#22c55e"
SUCCESS_BG = "rgba(34, 197, 94, 0.14)"
SUCCESS_BORDER = "rgba(34, 197, 94, 0.35)"

WARNING = "#f59e0b"
WARNING_BG = "rgba(245, 158, 11, 0.14)"
WARNING_BORDER = "rgba(245, 158, 11, 0.35)"

DANGER = "#ef4444"
DANGER_HOVER = "#dc2626"
DANGER_BG = "rgba(239, 68, 68, 0.16)"
DANGER_BORDER = "rgba(239, 68, 68, 0.40)"

CYAN = "#22d3ee"
CYAN_BG = "rgba(34, 211, 238, 0.14)"

FONT_FAMILY = '"Segoe UI", "Inter", "SF Pro Text", system-ui, sans-serif'
MONO_FAMILY = '"Cascadia Code", "Consolas", "SF Mono", Menlo, monospace'

GLOBAL_STYLESHEET = f"""
QMainWindow, QDialog {{
    background: {BG_ROOT};
    color: {TEXT_PRIMARY};
    font-family: {FONT_FAMILY};
    font-size: 13px;
}}
QWidget {{
    color: {TEXT_PRIMARY};
    font-family: {FONT_FAMILY};
}}
QLabel {{
    background: transparent;
}}
QFrame#NavRail {{
    background: {BG_RAIL};
    border-right: 1px solid {BORDER_SUBTLE};
}}
QFrame#TopBar {{
    background: {BG_RAIL};
    border-bottom: 1px solid {BORDER_SUBTLE};
}}
QFrame#Card {{
    background: {BG_SURFACE};
    border: 1px solid {BORDER_SUBTLE};
    border-radius: 12px;
}}
QFrame#SubCard {{
    background: {BG_ELEVATED};
    border: 1px solid {BORDER_SUBTLE};
    border-radius: 10px;
}}
QPushButton#NavBtn {{
    text-align: left;
    padding: 10px 14px;
    border: 1px solid transparent;
    border-radius: 8px;
    color: {TEXT_SECONDARY};
    font-weight: 500;
    font-size: 13px;
    background: transparent;
}}
QPushButton#NavBtn:hover {{
    background: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
}}
QPushButton#NavBtn[active="true"] {{
    background: {ACCENT_SOFT};
    color: #c7d2fe;
    border: 1px solid rgba(99, 102, 241, 0.40);
    font-weight: 600;
}}
QPushButton#ModeBtn {{
    padding: 5px 12px;
    border-radius: 6px;
    border: 1px solid transparent;
    background: transparent;
    color: {TEXT_SECONDARY};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#ModeBtn:hover {{
    color: {TEXT_PRIMARY};
    background: rgba(255, 255, 255, 0.05);
}}
QPushButton#ModeBtn[active="true"] {{
    background: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_STRONG};
    font-weight: 600;
}}
QPushButton {{
    padding: 7px 14px;
    border-radius: 8px;
    border: 1px solid {BORDER_STRONG};
    background: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    font-weight: 500;
}}
QPushButton:hover {{
    background: #252d42;
    border-color: #3f4c6b;
}}
QPushButton:disabled {{
    color: {TEXT_MUTED};
    background: {BG_SURFACE};
    border-color: {BORDER_SUBTLE};
}}
QPushButton#PrimaryBtn {{
    background: {ACCENT};
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#PrimaryBtn:hover {{
    background: {ACCENT_HOVER};
}}
QPushButton#PrimaryBtn:disabled {{
    background: #272d44;
    color: {TEXT_MUTED};
    border-color: {BORDER_SUBTLE};
}}
QPushButton#SuccessBtn {{
    background: #16a34a;
    border: 1px solid rgba(255, 255, 255, 0.12);
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#SuccessBtn:hover {{
    background: #15803d;
}}
QPushButton#SuccessBtn:disabled {{
    background: {BG_ELEVATED};
    color: {TEXT_MUTED};
    border-color: {BORDER_SUBTLE};
}}
QPushButton#StopBtn {{
    background: {DANGER};
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: #ffffff;
    font-weight: 700;
    padding: 6px 16px;
    border-radius: 8px;
}}
QPushButton#StopBtn:hover {{
    background: {DANGER_HOVER};
}}
QPushButton#ChipBtn {{
    padding: 4px 10px;
    border-radius: 12px;
    border: 1px solid {BORDER_SUBTLE};
    background: {BG_ELEVATED};
    color: {TEXT_SECONDARY};
    font-size: 11px;
}}
QPushButton#ChipBtn:hover {{
    color: {TEXT_PRIMARY};
    border-color: {ACCENT};
    background: {ACCENT_SOFT};
}}
QLineEdit, QPlainTextEdit, QComboBox {{
    background: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 7px 10px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{
    border-color: {ACCENT};
}}
QComboBox::drop-down {{
    border: none;
    padding-right: 8px;
}}
QComboBox QAbstractItemView {{
    background: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_STRONG};
    selection-background-color: {ACCENT};
}}
QListWidget {{
    background: {BG_INPUT};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_SUBTLE};
    border-radius: 8px;
    padding: 4px;
    outline: none;
}}
QListWidget::item {{
    padding: 8px 10px;
    border-radius: 6px;
    margin-bottom: 2px;
}}
QListWidget::item:selected {{
    background: {ACCENT_SOFT};
    border: 1px solid rgba(99, 102, 241, 0.45);
    color: {TEXT_PRIMARY};
}}
QListWidget::item:hover {{
    background: {BG_ELEVATED};
}}
QGroupBox {{
    background: {BG_SURFACE};
    border: 1px solid {BORDER_SUBTLE};
    border-radius: 12px;
    margin-top: 10px;
    padding: 14px 12px 12px 12px;
    font-weight: 600;
    color: {TEXT_PRIMARY};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 6px;
    color: {TEXT_SECONDARY};
    font-size: 11px;
    text-transform: uppercase;
}}
QCheckBox {{
    color: {TEXT_SECONDARY};
    spacing: 8px;
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER_STRONG};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QSplitter::handle {{
    background: {BORDER_SUBTLE};
    width: 1px;
    height: 1px;
}}
QStatusBar {{
    background: {BG_RAIL};
    color: {TEXT_SECONDARY};
    border-top: 1px solid {BORDER_SUBTLE};
    font-size: 12px;
    padding: 2px 8px;
}}
QTabWidget::pane {{
    border: 1px solid {BORDER_SUBTLE};
    border-radius: 8px;
    background: {BG_SURFACE};
}}
"""
