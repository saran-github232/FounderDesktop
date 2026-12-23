"""Application entry point for FounderDesktop.

Supports:
  - default       : Launch sleek top-center Skydive-style Voice Capsule + System Tray.
  - --background  : Start quietly in the System Tray (press Ctrl+Shift+Space to show capsule).
  - --studio      : Open the full Studio dashboard immediately.
  - --with-practice: Also open the optional local Practice Lab window.
  - --smoke-test  : Verify UI initialization briefly and exit cleanly.
"""

from __future__ import annotations

import argparse
import faulthandler
import sys
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from app.config import APP_NAME, get_app_data_dir
from app.redaction import redact_secrets
from app.ui.main_window import MainWindow

_IPC_SERVER_NAME = "FounderDesktop-SingleInstance-v1"
_CRASH_LOG_HANDLE = None


def _install_crash_logging() -> None:
    """Record sanitized unexpected tracebacks locally so silent exits can be diagnosed."""
    global _CRASH_LOG_HANDLE
    try:
        log_path = get_app_data_dir() / "error.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _CRASH_LOG_HANDLE = open(log_path, "a", encoding="utf-8")
        faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)

        def _hook(exc_type, exc_value, exc_tb) -> None:
            try:
                tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                _CRASH_LOG_HANDLE.write("\n--- UNHANDLED EXCEPTION ---\n")
                _CRASH_LOG_HANDLE.write(redact_secrets(tb_text))
                _CRASH_LOG_HANDLE.flush()
            except Exception:
                pass

        sys.excepthook = _hook
    except Exception:
        pass


def _notify_existing_instance() -> bool:
    """If another FounderDesktop instance is already running, ask it to show the capsule."""
    sock = QLocalSocket()
    sock.connectToServer(_IPC_SERVER_NAME)
    if sock.waitForConnected(250):
        sock.write(b"TOGGLE")
        sock.flush()
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} local Gemini-only desktop assistant")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Launch the UI briefly, verify initialization, and exit cleanly.",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Start quietly in the System Tray (Ctrl+Shift+Space pops up the capsule).",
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
    if not args.smoke_test:
        _install_crash_logging()

    qt_app = QApplication(sys.argv[:1])
    qt_app.setApplicationName(APP_NAME)
    qt_app.setOrganizationName("FounderLabs")
    qt_app.setQuitOnLastWindowClosed(False)

    # Prevent duplicate background processes — wake the existing instance instead!
    if not args.smoke_test and _notify_existing_instance():
        return 0

    win = MainWindow(headless_smoke=args.smoke_test)

    # Single-instance IPC server so double-clicking shortcut / pressing hotkey wakes this instance
    ipc_server: QLocalServer | None = None
    if not args.smoke_test:
        QLocalServer.removeServer(_IPC_SERVER_NAME)
        ipc_server = QLocalServer(qt_app)
        if ipc_server.listen(_IPC_SERVER_NAME):

            def _on_ipc() -> None:
                conn = ipc_server.nextPendingConnection()
                if conn is None:
                    return
                conn.waitForReadyRead(100)
                conn.close()
                win._on_activate_hotkey()

            ipc_server.newConnection.connect(_on_ipc)

    if args.studio or args.smoke_test:
        win.show()
    elif args.background:
        # Quiet tray start — instant Ctrl+Shift+Space ready!
        win.hud.hide()
    else:
        win.hud.position_top_center()
        win.hud.show()
        win.hud.raise_()
        win.hud.set_state(
            "READY",
            "Tap the mic to speak, or click ⋮ for Studio & settings.",
            "#6366f1",
            show_drawer=False,
            active_pulse=False,
        )

    if args.with_practice:
        win._show_practice_window()

    if args.smoke_test:
        QTimer.singleShot(400, qt_app.quit)

    return qt_app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
