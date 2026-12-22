"""Interactive preview canvas supporting local crop, private masking, and click marker overlay."""

from __future__ import annotations

from typing import Literal

from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.models import CropRect

DrawMode = Literal["none", "mask", "crop"]


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgb = img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


class ImagePreviewCanvas(QWidget):
    """Displays a captured window crop with interactive local mask/crop drawing and action markers."""

    mask_added = Signal(object)  # CropRect in source image pixels
    crop_changed = Signal(object)  # CropRect in source image pixels

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(460, 280)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._source_image: Image.Image | None = None
        self._pixmap: QPixmap | None = None
        self._draw_rect = QRect()
        self._mode: DrawMode = "none"
        self._drag_start: QPoint | None = None
        self._drag_current: QPoint | None = None
        self._masks: list[CropRect] = []
        self._crop: CropRect | None = None
        self._click_marker: tuple[float, float] | None = None
        self._marker_is_crop_relative: bool = True

    def set_mode(self, mode: DrawMode) -> None:
        self._mode = mode
        if mode in ("mask", "crop"):
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_image(self, image: Image.Image | None) -> None:
        self._source_image = image
        self._pixmap = pil_to_qpixmap(image) if image is not None else None
        self.update()

    def set_overlays(
        self,
        *,
        masks: list[CropRect] | None = None,
        crop: CropRect | None = None,
        click_marker: tuple[float, float] | None = None,
        marker_is_crop_relative: bool = True,
    ) -> None:
        if masks is not None:
            self._masks = list(masks)
        self._crop = crop
        self._click_marker = click_marker
        self._marker_is_crop_relative = marker_is_crop_relative
        self.update()

    def _compute_image_rect(self) -> QRect:
        if self._pixmap is None or self._pixmap.isNull():
            return QRect()
        pw, ph = self._pixmap.width(), self._pixmap.height()
        ww, wh = max(1, self.width() - 16), max(1, self.height() - 16)
        scale = min(ww / pw, wh / ph)
        dw, dh = max(1, int(pw * scale)), max(1, int(ph * scale))
        ox = (self.width() - dw) // 2
        oy = (self.height() - dh) // 2
        return QRect(ox, oy, dw, dh)

    def _widget_to_image_rect(self, wrect: QRect) -> CropRect | None:
        if self._source_image is None or self._draw_rect.isEmpty():
            return None
        clipped = wrect.normalized().intersected(self._draw_rect)
        if clipped.width() < 8 or clipped.height() < 8:
            return None
        iw, ih = self._source_image.width, self._source_image.height
        sx = iw / max(1, self._draw_rect.width())
        sy = ih / max(1, self._draw_rect.height())
        x = int((clipped.x() - self._draw_rect.x()) * sx)
        y = int((clipped.y() - self._draw_rect.y()) * sy)
        w = max(8, int(clipped.width() * sx))
        h = max(8, int(clipped.height() * sy))
        return CropRect(x=x, y=y, width=min(w, iw - x), height=min(h, ih - y))

    def _image_to_widget_rect(self, r: CropRect) -> QRect:
        if self._source_image is None or self._draw_rect.isEmpty():
            return QRect()
        iw, ih = self._source_image.width, self._source_image.height
        sx = self._draw_rect.width() / max(1, iw)
        sy = self._draw_rect.height() / max(1, ih)
        return QRect(
            int(self._draw_rect.x() + r.x * sx),
            int(self._draw_rect.y() + r.y * sy),
            max(1, int(r.width * sx)),
            max(1, int(r.height * sy)),
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._mode in ("mask", "crop") and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
            self._drag_current = self._drag_start
            self.update()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None:
            self._drag_current = event.position().toPoint()
            self.update()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None and event.button() == Qt.MouseButton.LeftButton:
            rect = QRect(self._drag_start, event.position().toPoint())
            img_rect = self._widget_to_image_rect(rect)
            self._drag_start = None
            self._drag_current = None
            if img_rect is not None:
                if self._mode == "mask":
                    self._masks.append(img_rect)
                    self.mask_added.emit(img_rect)
                elif self._mode == "crop":
                    self._crop = img_rect
                    self.crop_changed.emit(img_rect)
            self.update()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(238, 240, 244))

        if self._pixmap is None or self._pixmap.isNull():
            painter.setPen(QColor(110, 118, 130))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "No frame captured yet. Select a window and click Capture Preview.",
            )
            return

        self._draw_rect = self._compute_image_rect()
        painter.setPen(QPen(QColor(195, 200, 210), 1))
        painter.drawRect(self._draw_rect.adjusted(-1, -1, 0, 0))
        painter.drawPixmap(self._draw_rect, self._pixmap)

        # Draw redaction masks
        for m in self._masks:
            wr = self._image_to_widget_rect(m)
            painter.fillRect(wr, QColor(24, 24, 28, 220))
            painter.setPen(QPen(QColor(220, 90, 90), 1.5))
            painter.drawRect(wr)

        # Draw crop highlight
        if self._crop is not None:
            wr = self._image_to_widget_rect(self._crop)
            pen = QPen(QColor(37, 99, 235), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(wr)

        # Draw active drag selection
        if self._drag_start is not None and self._drag_current is not None:
            dr = QRect(self._drag_start, self._drag_current).normalized()
            color = QColor(220, 60, 60) if self._mode == "mask" else QColor(37, 99, 235)
            painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            painter.fillRect(dr, QColor(color.red(), color.green(), color.blue(), 40))
            painter.drawRect(dr)

        # Draw click marker overlay
        if self._click_marker is not None and self._source_image is not None:
            mx, my = self._click_marker
            if self._marker_is_crop_relative and self._crop is not None:
                px = self._crop.x + mx * max(1, self._crop.width - 1)
                py = self._crop.y + my * max(1, self._crop.height - 1)
                wx = self._draw_rect.x() + (px / max(1, self._source_image.width)) * self._draw_rect.width()
                wy = self._draw_rect.y() + (py / max(1, self._source_image.height)) * self._draw_rect.height()
            else:
                wx = self._draw_rect.x() + mx * self._draw_rect.width()
                wy = self._draw_rect.y() + my * self._draw_rect.height()

            center = QPoint(int(wx), int(wy))
            painter.setPen(QPen(QColor(220, 38, 38), 2.5))
            painter.setBrush(QColor(220, 38, 38, 70))
            painter.drawEllipse(center, 14, 14)
            painter.drawLine(center.x() - 20, center.y(), center.x() + 20, center.y())
            painter.drawLine(center.x(), center.y() - 20, center.x(), center.y() + 20)
