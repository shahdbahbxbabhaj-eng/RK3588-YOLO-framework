"""Screen geometry: tangent-corrected pixel mapping, ROI crop, physical radius.

The aim loop works in screen pixels, but the relation between a mouse count and a
pixel displacement is not linear away from the optical axis.  `eff_px` applies the
tangent correction so a single `px2cnt` constant behaves over the whole ROI.
"""
from __future__ import annotations

import math
from typing import Iterable

DEFAULT_FOCAL_PX = 1280.0
MAX_DELTA_PX = 2000.0


def eff_px(delta_px: float, focal_px: float = DEFAULT_FOCAL_PX) -> float:
    """Effective displacement at the optical axis for a raw pixel delta."""
    f = max(1.0, float(focal_px))
    d = max(-MAX_DELTA_PX, min(MAX_DELTA_PX, float(delta_px)))
    return f * math.atan(d / f)


def px_to_counts(px: float, px2cnt: float, focal_px: float = DEFAULT_FOCAL_PX) -> float:
    """Screen pixels -> HID counts."""
    return eff_px(px, focal_px) * max(1e-3, float(px2cnt))


def counts_to_px(counts: float, px2cnt: float, focal_px: float = DEFAULT_FOCAL_PX) -> float:
    """Inverse of `px_to_counts` (used by calibration and gain estimation)."""
    f = max(1.0, float(focal_px))
    eff = float(counts) / max(1e-3, float(px2cnt))
    return f * math.tan(max(-1.2, min(1.2, eff / f)))


def roi_region(screen_w: int, screen_h: int, roi_px: int) -> dict:
    """Square region at the centre of the screen, in desktop pixels."""
    size = int(max(16, min(int(roi_px), int(screen_w), int(screen_h))))
    left = (int(screen_w) - size) // 2
    top = (int(screen_h) - size) // 2
    return {"left": left, "top": top, "width": size, "height": size}


def roi_center(roi_px: int) -> float:
    return float(roi_px) / 2.0


def px_per_cm(diagonal_inch: float, aspect: tuple[int, int], width_px: int) -> float:
    """Desktop pixels per physical centimetre, from the panel diagonal and aspect."""
    a, b = (float(aspect[0]), float(aspect[1])) if aspect else (16.0, 9.0)
    diag_cm = max(1.0, float(diagonal_inch)) * 2.54
    width_cm = diag_cm * a / math.hypot(a, b)
    return float(width_px) / max(1e-6, width_cm)


def radius_px(radius_cm: float, diagonal_inch: float, aspect: tuple[int, int],
              width_px: int) -> float:
    """Physical aim radius (cm) expressed in ROI pixels."""
    return max(4.0, float(radius_cm) * px_per_cm(diagonal_inch, aspect, width_px))


def parse_resolution(text: str, default: tuple[int, int] = (2560, 1440)) -> tuple[int, int]:
    try:
        w, h = str(text).lower().replace("*", "x").split("x")
        return int(w), int(h)
    except (ValueError, AttributeError):
        return default


def parse_aspect(text: str, default: tuple[int, int] = (16, 9)) -> tuple[int, int]:
    try:
        a, b = str(text).split(":")
        return int(a), int(b)
    except (ValueError, AttributeError):
        return default


def iou(a: Iterable[float], b: Iterable[float]) -> float:
    box_a, box_b = list(a), list(b)
    ax1, ay1, ax2, ay2 = box_a[0], box_a[1], box_a[2], box_a[3]
    bx1, by1, bx2, by2 = box_b[0], box_b[1], box_b[2], box_b[3]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def center(box: Iterable[float]) -> tuple[float, float]:
    b = list(box)
    x1, y1, x2, y2 = b[0], b[1], b[2], b[3]
    return 0.5 * (x1 + x2), 0.5 * (y1 + y2)


def distance(p: tuple[float, float], q: tuple[float, float]) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])
