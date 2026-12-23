"""Transparent, click-through on-screen annotation overlay (Skydive-style guide & reticle)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from app.models import CaptureGeometry


class ScreenAnnotationOverlay(QWidget):
    """Frameless, click-through overlay drawn directly on top of the selected target window.

    Highlights the target window border, click reticle, or guide box without stealing focus
    or intercepting mouse/keyboard input.
    """

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._accent = QColor("#6366f1")
        self._label = ""
        self._target_pt: tuple[int, int] | None = None
        self._highlight_box: QRect | None = None
        self._show_border = False
        self._pulse_phase = 0
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.clear_annotation)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(80)
        self._pulse_timer.timeout.connect(self._tick_pulse)

    def _apply_native_click_through(self) -> None:
        """Ensure OS-level click-through so events always pass straight to the target app."""
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(self.winId())
                GWL_EXSTYLE = -20
                WS_EX_LAYERED = 0x00080000
                WS_EX_TRANSPARENT = 0x00000020
                WS_EX_NOACTIVATE = 0x08000000
                user32 = ctypes.windll.user32
                style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongW(
                    hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
                )
            except Exception:
                pass

    def _tick_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 1) % 24
        self.update()

    def show_window_border(self, geometry: CaptureGeometry, *, mode_color: str = "#6366f1", label: str = "") -> None:
        dpr = self.devicePixelRatioF() or 1.0
        gx = int(geometry.client_origin_x / dpr)
        gy = int(geometry.client_origin_y / dpr)
        gw = max(40, int(geometry.client_width_logical / dpr))
        gh = max(40, int(geometry.client_height_logical / dpr))
        self.setGeometry(gx - 4, gy - 4, gw + 8, gh + 8)
        self._accent = QColor(mode_color)
        self._show_border = True
        self._label = label
        self.show()
        self._apply_native_click_through()
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()
        self.update()

    def show_annotation(
        self,
        *,
        geometry: CaptureGeometry,
        screen_x: int,
        screen_y: int,
        label: str,
        box_w_px: int | None = None,
        box_h_px: int | None = None,
        color: str = "#22d3ee",
        auto_hide_ms: int = 3500,
    ) -> None:
        self.show_window_border(geometry, mode_color=color, label=label)
        dpr = self.devicePixelRatioF() or 1.0
        lx = int(screen_x / dpr) - self.x()
        ly = int(screen_y / dpr) - self.y()
        self._target_pt = (lx, ly)
        if box_w_px and box_h_px:
            bw = max(24, int(box_w_px / dpr))
            bh = max(24, int(box_h_px / dpr))
            self._highlight_box = QRect(lx - bw // 2, ly - bh // 2, bw, bh)
        else:
            self._highlight_box = None
        if auto_hide_ms > 0:
            self._auto_hide_timer.start(auto_hide_ms)
        self.update()

    def clear_annotation(self) -> None:
        self._target_pt = None
        self._highlight_box = None
        self._label = ""
        self._show_border = False
        self._pulse_timer.stop()
        self._auto_hide_timer.stop()
        self.hide()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if not self._show_border and self._target_pt is None and self._highlight_box is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Glowing border around active target window
        if self._show_border:
            glow_alpha = 110 + abs(12 - self._pulse_phase) * 7
            outer = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), glow_alpha)
            painter.setPen(QPen(outer, 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 8, 8)

        # Optional highlight box (Skydive guide mode)
        if self._highlight_box is not None:
            fill = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 42)
            painter.setPen(QPen(self._accent, 2.5))
            painter.setBrush(fill)
            painter.drawRoundedRect(self._highlight_box, 8, 8)

        # Animated target reticle
        if self._target_pt is not None:
            cx, cy = self._target_pt
            radius = 12 + abs(12 - self._pulse_phase) * 0.5
            fill = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 60)
            painter.setPen(QPen(self._accent, 2.5))
            painter.setBrush(fill)
            painter.drawEllipse(QPoint(cx, cy), int(radius), int(radius))
            painter.setPen(QPen(QColor("#ffffff"), 1.5))
            painter.drawLine(cx - 18, cy, cx + 18, cy)
            painter.drawLine(cx, cy - 18, cx, cy + 18)

        # Callout pill
        if self._label:
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self._label)
            pw, ph = tw + 20, 26
            if self._target_pt is not None:
                px = max(8, min(self.width() - pw - 8, self._target_pt[0] - pw // 2))
                py = self._target_pt[1] - 48
                if py < 6:
                    py = self._target_pt[1] + 24
            else:
                px, py = 12, 10
            pill_rect = QRect(px, py, pw, ph)
            path = QPainterPath()
            path.addRoundedRect(pill_rect, 13, 13)
            painter.fillPath(path, QColor(15, 18, 26, 232))
            painter.setPen(QPen(self._accent, 1.5))
            painter.drawPath(path)
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._label)

    def window_handle(self) -> int:
        return int(self.winId())
