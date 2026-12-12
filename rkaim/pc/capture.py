"""Screen capture on Windows: DXGI Desktop Duplication first, GDI (mss) as fallback.

The capture region is always the square at the centre of the desktop, so the
crosshair sits at the ROI centre regardless of game resolution.
"""
from __future__ import annotations

import ctypes
import sys
from typing import Optional

import numpy as np


def enable_dpi_awareness() -> None:
    """Must run before any windowing/toolkit import, or 2560x1440 reports as 1707x960."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class DxgiGrabber:
    """Desktop Duplication through `dxcam` (same path OBS uses)."""

    name = "dxgi"

    def __init__(self, output_idx: int = 0) -> None:
        import dxcam  # lazy: only needed on the PC
        self.cam = dxcam.create(output_idx=output_idx)
        if self.cam is None:
            raise RuntimeError("dxcam create failed")

    def grab(self, region: dict) -> Optional[np.ndarray]:
        frame = self.cam.grab(region=(region["left"], region["top"],
                                      region["left"] + region["width"],
                                      region["top"] + region["height"]))
        if frame is None:
            return None
        return frame[:, :, ::-1].copy()      # RGB -> BGR

    def close(self) -> None:
        try:
            self.cam.release()
        except Exception:
            pass


class MssGrabber:
    """GDI BitBlt through `mss`; works everywhere, black frames on exclusive fullscreen."""

    name = "gdi"

    def __init__(self) -> None:
        import mss
        self.sct = mss.mss()

    def grab(self, region: dict) -> Optional[np.ndarray]:
        shot = self.sct.grab(region)
        arr = np.asarray(shot, dtype=np.uint8)[:, :, :3]
        return np.ascontiguousarray(arr[:, :, ::-1])

    def close(self) -> None:
        try:
            self.sct.close()
        except Exception:
            pass


class StubGrabber:
    """Synthetic frames: lets the streamer be exercised without a desktop session."""

    name = "stub"

    def __init__(self, size: int = 480) -> None:
        self.size = int(size)
        self.t = 0

    def grab(self, region: dict) -> np.ndarray:
        self.t += 1
        img = np.zeros((region["height"], region["width"], 3), dtype=np.uint8)
        img[:] = (30, 30, 30)
        x = int(region["width"] * (0.5 + 0.35 * np.sin(self.t / 20.0)))
        y = int(region["height"] * 0.45)
        img[max(0, y - 40):y + 40, max(0, x - 20):x + 20] = (60, 180, 240)
        return img

    def close(self) -> None:
        pass


def open_grabber(kind: str = "auto", output_idx: int = 0):
    """Returns (grabber, name). Falls back to GDI, then to a stub."""
    enable_dpi_awareness()
    kind = (kind or "auto").lower()
    if kind in ("auto", "dxgi"):
        try:
            return DxgiGrabber(output_idx), "dxgi"
        except Exception:
            if kind == "dxgi":
                pass
    if kind in ("auto", "gdi", "mss", "dxgi"):
        try:
            return MssGrabber(), "gdi"
        except Exception:
            pass
    return StubGrabber(), "stub"
