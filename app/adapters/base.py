"""Cross-platform adapter interface, coordinate conversion math, and sample preview image."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from PIL import Image, ImageDraw

from app.models import (
    CapturedFrame,
    CaptureGeometry,
    CropRect,
    PermissionStatus,
    WindowInfo,
)


class CaptureError(RuntimeError):
    """Raised when a target window cannot be safely captured."""


class InputBlockedError(RuntimeError):
    """Raised when input dispatch is refused for security, focus, or permission reasons."""


def crop_norm_to_screen_point(
    x_norm: float,
    y_norm: float,
    crop: CropRect,
    geometry: CaptureGeometry,
) -> tuple[int, int]:
    """Convert normalized crop-relative [0, 1] coordinates into native screen coordinates.

    Handles:
      - Crop offset relative to the captured client image
      - Image-pixel to logical client coordinate scaling (Retina 2x / Windows DPI 125%-200%)
      - Multi-monitor client origins (including negative coordinates on secondary displays)
    """
    if not (0.0 <= x_norm <= 1.0 and 0.0 <= y_norm <= 1.0):
        raise ValueError("Normalized coordinates must be in [0.0, 1.0].")
    if geometry.image_width_px <= 0 or geometry.image_height_px <= 0:
        raise ValueError("Invalid captured image dimensions.")
    if geometry.client_width_logical <= 0 or geometry.client_height_logical <= 0:
        raise ValueError("Invalid logical client dimensions.")

    # Pixel coordinates inside the cropped image
    crop_px_x = x_norm * max(1, crop.width - 1)
    crop_px_y = y_norm * max(1, crop.height - 1)

    # Pixel coordinates inside the full captured client image
    full_px_x = crop.x + crop_px_x
    full_px_y = crop.y + crop_px_y

    # Map image pixels -> native client coordinate units
    scale_x = geometry.client_width_logical / float(geometry.image_width_px)
    scale_y = geometry.client_height_logical / float(geometry.image_height_px)

    screen_x = round(geometry.client_origin_x + full_px_x * scale_x)
    screen_y = round(geometry.client_origin_y + full_px_y * scale_y)
    return screen_x, screen_y


def create_sample_preview_image() -> Image.Image:
    """Create a synthetic preview image when capture access is denied or unavailable."""
    img = Image.new("RGB", (640, 360), (244, 245, 247))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 620, 340], outline=(180, 188, 200), width=2, fill=(255, 255, 255))
    draw.rectangle([40, 48, 600, 96], fill=(235, 240, 248))
    draw.text((56, 66), "PREVIEW MODE — Sample Target Window (No Live Upload)", fill=(30, 45, 75))
    draw.rectangle([60, 140, 420, 184], outline=(120, 130, 145), width=2, fill=(252, 252, 255))
    draw.text((72, 156), "Practice field (blank)", fill=(125, 135, 150))
    draw.rectangle([440, 140, 560, 184], fill=(40, 100, 220))
    draw.text((482, 156), "Save", fill=(255, 255, 255))
    draw.text((60, 230), "Grant capture/input permissions or pick an allowed window to inspect live.", fill=(95, 105, 120))
    return img


class DesktopAdapter(ABC):
    """Abstract native desktop adapter implemented separately for Windows and macOS."""

    def __init__(self, exclude_handles: set[int] | None = None) -> None:
        self.exclude_handles: set[int] = set(exclude_handles or set())
        self.practice_handles: set[int] = set()

    def register_excluded_handle(self, handle: int) -> None:
        if handle:
            self.exclude_handles.add(int(handle))

    def register_practice_handle(self, handle: int) -> None:
        if handle:
            self.practice_handles.add(int(handle))

    @abstractmethod
    def platform_name(self) -> str: ...

    @abstractmethod
    def check_permissions(self) -> tuple[PermissionStatus, PermissionStatus]:
        """Return (capture_status, input_status)."""

    @abstractmethod
    def open_permission_settings(self, key: str) -> bool: ...

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]: ...

    @abstractmethod
    def is_protected_desktop(self) -> bool: ...

    @abstractmethod
    def is_window_elevated(self, handle: int) -> bool: ...

    @abstractmethod
    def get_foreground_handle(self) -> int: ...

    @abstractmethod
    def get_window_geometry(self, handle: int) -> CaptureGeometry: ...

    @abstractmethod
    def restore_and_focus_window(self, handle: int) -> bool: ...

    @abstractmethod
    def capture_window_client(self, handle: int) -> CapturedFrame: ...

    @abstractmethod
    def click_screen(self, x: int, y: int) -> None: ...

    def double_click_screen(self, x: int, y: int) -> None:
        self.click_screen(x, y)
        self.click_screen(x, y)

    @abstractmethod
    def type_unicode_text(self, text: str) -> None: ...

    def press_safe_key(self, key: str) -> None:
        raise InputBlockedError(f"Safe key '{key}' is not implemented on this adapter.")

    def get_cursor_position(self) -> tuple[int, int] | None:
        return None

    @abstractmethod
    def scroll_at(self, x: int | None, y: int | None, delta: int) -> None: ...

    @abstractmethod
    def release_held_inputs(self) -> None: ...

    @abstractmethod
    def register_emergency_hotkey(self, on_trigger: Callable[[], None]) -> tuple[bool, str]: ...

    @abstractmethod
    def unregister_emergency_hotkey(self) -> None: ...
