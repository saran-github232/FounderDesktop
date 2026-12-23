"""Application entry point for FounderDesktop.

By default, launches a single sleek top-center Skydive-style Floating Command Pill.
Click 'Studio' on the pill (or pass --studio) to open the full dashboard, Permissions,
Artifacts, and optional Practice Lab.
"""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.config import APP_NAME
from app.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} local Gemini-only desktop assistant")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Launch the UI briefly, verify initialization, and exit cleanly.",
    )
    parser.add_argument(
        "--studio",
        action="store_true",
        help="Open the full Studio dashboard instead of starting in the compact top-center pill.",
    )
    parser.add_argument(
        "--with-practice",
        action="store_true",
        help="Also open the optional local Practice Lab window.",
    )
    args = parser.parse_args(argv)

    qt_app = QApplication(sys.argv[:1])
    qt_app.setApplicationName(APP_NAME)
    qt_app.setOrganizationName("FounderLabs")

    win = MainWindow(headless_smoke=args.smoke_test)
    if args.studio or args.smoke_test:
        win.show()
    else:
        win.hud.position_top_center()
        win.hud.show()
        win.hud.raise_()
        win.hud.set_state(
            "READY · PREVIEW",
            "Click 'Studio' to add your Gemini API key & pick a target window.",
            "#6366f1",
            show_drawer=False,
            active_pulse=False,
        )

    if args.with_practice:
        win._show_practice_window()

    if args.smoke_test:
        QTimer.singleShot(400, win.close)

    return qt_app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
