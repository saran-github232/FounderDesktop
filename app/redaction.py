"""Redaction, sanitization, local cropping, and masking utilities."""

from __future__ import annotations

import hashlib
import io
import re
from typing import Iterable

from PIL import Image, ImageChops, ImageDraw, ImageStat

from app.models import CropRect, PlannedAction

# Patterns that look like API keys, bearer tokens, or sensitive credentials
_KEY_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"ya29\.[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[0-9A-Za-z\-_]{16,}"),
    re.compile(r"(?i)(bearer)\s+['\"]?([^\s'\";,]{6,})"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?([^\s'\";,]{6,})"),
]


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub API keys, tokens, and any explicitly provided secret strings."""
    if not text:
        return text
    out = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[REDACTED_KEY]")
    for pat in _KEY_PATTERNS:
        if pat.groups >= 2:
            out = pat.sub(lambda m: f"{m.group(1)}=[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED_KEY]", out)
    return out


def sanitize_window_label(process_name: str, handle: int, is_practice: bool = False) -> str:
    """Build a privacy-safe window identifier without storing private window titles."""
    if is_practice:
        return "Practice Window (local)"
    safe_proc = re.sub(r"[^A-Za-z0-9_.\-]", "", process_name or "unknown-app")[:40]
    short_id = hashlib.sha256(f"{safe_proc}:{handle}".encode("utf-8")).hexdigest()[:6]
    return f"{safe_proc} [win-{short_id}]"


def sanitize_action_payload(action: PlannedAction) -> dict[str, object]:
    """Return a sanitized dict safe for logs and artifacts (never logs raw typed values)."""
    payload: dict[str, object] = {"action": action.action}
    if action.x is not None and action.y is not None:
        payload["x"] = round(action.x, 4)
        payload["y"] = round(action.y, 4)
    if action.text is not None:
        payload["text"] = f"[REDACTED text, {len(action.text)} chars]"
    if action.key is not None:
        payload["key"] = action.key
    if action.url is not None:
        from urllib.parse import urlparse

        parsed = urlparse(action.url)
        payload["url"] = f"{parsed.scheme}://{parsed.netloc}/[path-redacted]" if parsed.path not in ("", "/") else action.url
    if action.app_name is not None:
        payload["app_name"] = action.app_name
    if action.path is not None:
        from pathlib import Path

        payload["path"] = f"[folder/file: {Path(action.path).name}]"
    if action.tab_action is not None:
        payload["tab_action"] = action.tab_action
    if action.new_window is not None:
        payload["new_window"] = action.new_window
    if action.box_w is not None and action.box_h is not None:
        payload["box_w"] = round(action.box_w, 4)
        payload["box_h"] = round(action.box_h, 4)
    if action.scroll_delta is not None:
        payload["scroll_delta"] = action.scroll_delta
    return payload


def apply_crop_and_masks(
    image: Image.Image,
    crop: CropRect | None = None,
    masks: Iterable[CropRect] = (),
    mask_color: tuple[int, int, int] = (24, 24, 28),
) -> tuple[Image.Image, CropRect]:
    """Apply local redaction masks first (or crop-relative), returning redacted image and effective crop.

    Masks are defined in source image pixel coordinates so private content is always obscured
    before cropping and before any network transmission.
    """
    rgb = image.convert("RGB").copy()
    img_w, img_h = rgb.size

    draw = ImageDraw.Draw(rgb)
    for m in masks:
        x0 = max(0, min(img_w, m.x))
        y0 = max(0, min(img_h, m.y))
        x1 = max(0, min(img_w, m.x + m.width))
        y1 = max(0, min(img_h, m.y + m.height))
        if x1 > x0 and y1 > y0:
            draw.rectangle([x0, y0, x1, y1], fill=mask_color)

    if crop is None:
        eff = CropRect(0, 0, img_w, img_h)
        return rgb, eff

    cx0 = max(0, min(img_w - 1, crop.x))
    cy0 = max(0, min(img_h - 1, crop.y))
    cx1 = max(cx0 + 1, min(img_w, crop.x + crop.width))
    cy1 = max(cy0 + 1, min(img_h, crop.y + crop.height))
    eff = CropRect(cx0, cy0, cx1 - cx0, cy1 - cy0)
    return rgb.crop((cx0, cy0, cx1, cy1)), eff


def compute_image_hash(image: Image.Image) -> str:
    """Compute a deterministic SHA-256 hash of downscaled RGB bytes for frame change detection."""
    small = image.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    return hashlib.sha256(small.tobytes()).hexdigest()


def is_blank_or_uniform_image(image: Image.Image, stddev_threshold: float = 1.5) -> bool:
    """Reject blank, black, white, or completely uniform captures."""
    if image.width < 16 or image.height < 16:
        return True
    stat = ImageStat.Stat(image.convert("RGB"))
    max_std = max(stat.stddev) if stat.stddev else 0.0
    return max_std < stddev_threshold


def images_are_unchanged(
    img_a: Image.Image,
    img_b: Image.Image,
    mean_diff_threshold: float = 0.15,
    pixel_diff_threshold: int = 10,
    changed_ratio_threshold: float = 0.0005,
) -> bool:
    """Return True if two frames are visually identical within a tight tolerance.

    Uses full-resolution channel differences so localized text entry or focus borders
    inside a larger window are reliably detected as changes.
    """
    if img_a.size != img_b.size:
        return False
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    diff = ImageChops.difference(a, b)
    stat = ImageStat.Stat(diff)
    mean_diff = sum(stat.mean) / max(1, len(stat.mean))
    if mean_diff > mean_diff_threshold:
        return False
    max_diff = max(ext[1] for ext in stat.extrema) if stat.extrema else 0
    if max_diff <= pixel_diff_threshold:
        return True
    raw = diff.tobytes()
    total_px = max(1, a.width * a.height)
    changed_px = 0
    for i in range(0, len(raw), 3):
        if raw[i] > pixel_diff_threshold or raw[i + 1] > pixel_diff_threshold or raw[i + 2] > pixel_diff_threshold:
            changed_px += 1
            if (changed_px / total_px) >= changed_ratio_threshold:
                return False
    return True


def image_to_png_bytes(image: Image.Image) -> bytes:
    """Encode a PIL Image to PNG bytes in memory."""
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()
