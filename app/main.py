"""Application entry point for FounderDesktop."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.config import APP_NAME
from app.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} local Gemini-only computer-use assistant")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Launch the UI briefly, verify initialization, and exit cleanly.",
    )
    parser.add_argument(
        "--with-practice",
        action="store_true",
        help="Open the local Practice Window alongside the main controller window.",
    )
    args = parser.parse_args(argv)

    qt_app = QApplication(sys.argv[:1])
    qt_app.setApplicationName(APP_NAME)
    qt_app.setOrganizationName("FounderLabs")

    win = MainWindow(headless_smoke=args.smoke_test)
    win.show()
    if args.with_practice:
        win._show_practice_window()

    if args.smoke_test:
        QTimer.singleShot(400, win.close)

    return qt_app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
