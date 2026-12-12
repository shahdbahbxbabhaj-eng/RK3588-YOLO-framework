"""USB HID mouse output: device, 1 kHz splitter, non-blocking fire and calibration.

Board side notes that matter:

* the gadget can be re-enumerated at any time (USB replug, `usbdevice` switch).
  The old inode keeps accepting writes and silently swallows them, so the device
  handle is re-validated every second and re-opened when `st_ino` changes.
* report length is read from configfs, never hard-coded: 5-byte is the stock
  descriptor, 8-byte is the custom one.
"""
from __future__ import annotations

import os
import queue
import struct
import threading
import time
from pathlib import Path
from typing import Optional

HID_PATH = "/dev/hidg0"
DEFAULT_REPORT_LEN = 5
CONFIGFS = Path("/sys/kernel/config/usb_gadget")
SPLIT_MAX_COUNTS = 3
FIRE_HOLD_S = 0.020


def detect_report_len(default: int = DEFAULT_REPORT_LEN) -> int:
    """Read the descriptor length the gadget currently uses."""
    try:
        for gadget in CONFIGFS.iterdir():
            for func in list(gadget.glob("functions/hid.*")):
                length = func / "report_length"
                if length.exists():
                    return int(length.read_text(encoding="utf-8").strip() or default)
    except (OSError, ValueError):
        pass
    return default


def encode_report(report_len: int, dx: int, dy: int, buttons: int) -> bytes:
    """5-byte stock descriptor or 8-byte custom descriptor."""
    dx = max(-32767, min(32767, int(dx)))
    dy = max(-32767, min(32767, int(dy)))
    if int(report_len) >= 8:
        return struct.pack("<BBhhbb", 1, int(buttons) & 0xFF, dx, dy, 0, 0)
    return struct.pack("<Bhh", int(buttons) & 0xFF, dx, dy)


class HidMouse:
    """Thin writer with inode self-healing."""

    def __init__(self, path: str = HID_PATH, report_len: int = 0, heal_interval: float = 1.0) -> None:
        self.path = path
        self.report_len = int(report_len) or detect_report_len()
        self.heal_interval = float(heal_interval)
        self.fd: Optional[int] = None
        self.healed = 0
        self.writes = 0
        self._ident: Optional[tuple[int, int]] = None
        self._last_check = 0.0
        self.open()

    # ------------------------------------------------------------------ device io
    def open(self) -> None:
        self.close()
        self.fd = os.open(self.path, os.O_WRONLY)
        self._ident = self._identity()

    def _identity(self) -> Optional[tuple[int, int]]:
        try:
            st = os.stat(self.path)
            return st.st_dev, st.st_ino
        except OSError:
            return None

    def _heal(self) -> None:
        now = time.perf_counter()
        if (now - self._last_check) < self.heal_interval:
            return
        self._last_check = now
        current = self._identity()
        if current is not None and current != self._ident:
            self.open()
            self.healed += 1

    def is_alive(self) -> bool:
        return self.fd is not None

    def move(self, dx: float, dy: float, buttons: int = 0) -> None:
        self._heal()
        if self.fd is None:
            return
        try:
            os.write(self.fd, encode_report(self.report_len, round(dx), round(dy), buttons))
            self.writes += 1
        except OSError:
            self.open()

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class StreamingMouse:
    """Splits a big count into <=3-count reports at ~1 kHz.

    Windows pointer acceleration is non-linear in report size; small reports keep
    the mapping close to the calibrated slope.  Button changes bypass the queue so
    a release is never delayed behind pending motion.
    """

    def __init__(self, inner, hz: float = 1000.0, max_per_report: int = SPLIT_MAX_COUNTS,
                 queue_limit: int = 96, jitter: float = 0.0) -> None:
        self.inner = inner
        self.hz = max(100.0, float(hz))
        self.max_per_report = max(1, int(max_per_report))
        self.jitter = max(0.0, float(jitter))
        self._q: queue.Queue = queue.Queue(maxsize=max(8, int(queue_limit)))
        self._stop = threading.Event()
        self._buttons = 0
        self._lock = threading.Lock()
        self.sent_reports = 0
        self._thread = threading.Thread(target=self._loop, daemon=True, name="hid-stream")
        self._thread.start()

    # ------------------------------------------------------------------ producer
    def move(self, dx: float, dy: float, buttons: int = 0) -> None:
        dx, dy = int(round(dx)), int(round(dy))
        with self._lock:
            changed = int(buttons) != self._buttons
            self._buttons = int(buttons)
        if changed:
            self._drain()
            self.inner.move(0, 0, self._buttons)
            self.sent_reports += 1
            if not dx and not dy:
                return
        for cx, cy in self._split(dx, dy):
            try:
                self._q.put_nowait((cx, cy, self._buttons))
            except queue.Full:
                break

    def _split(self, dx: int, dy: int):
        chunks = []
        remain_x, remain_y = dx, dy
        while remain_x or remain_y:
            step_x = max(-self.max_per_report, min(self.max_per_report, remain_x))
            step_y = max(-self.max_per_report, min(self.max_per_report, remain_y))
            chunks.append((step_x, step_y))
            remain_x -= step_x
            remain_y -= step_y
        return chunks

    def _drain(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return

    # -------------------------------------------------------------------- worker
    def _loop(self) -> None:
        period = 1.0 / self.hz
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                cx, cy, btns = self._q.get(timeout=0.05)
            except queue.Empty:
                continue
            self.inner.move(cx, cy, btns)
            self.sent_reports += 1
            wait = period - (time.perf_counter() - t0)
            if wait > 0:
                time.sleep(wait)
            if self.jitter > 0:
                time.sleep(self.jitter * 0.001 * ((self.sent_reports % 7) / 6.0))

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        try:
            self.inner.close()
        except Exception:
            pass


class DryRunMouse:
    """Records what would have been sent; used by tests and `--dry-run-hid`."""

    def __init__(self, report_len: int = DEFAULT_REPORT_LEN) -> None:
        self.report_len = int(report_len)
        self.total = [0, 0]
        self.buttons = 0
        self.reports = 0
        self.log: list[tuple[int, int, int]] = []

    def move(self, dx: float, dy: float, buttons: int = 0) -> None:
        dx, dy = int(round(dx)), int(round(dy))
        self.total[0] += dx
        self.total[1] += dy
        self.buttons = int(buttons)
        self.reports += 1
        if len(self.log) < 4096:
            self.log.append((dx, dy, int(buttons)))

    def close(self) -> None:
        pass


def make_mouse(dry_run: bool = False, path: str = HID_PATH, hz: float = 1000.0,
               jitter: float = 0.0, streaming: bool = True):
    device = DryRunMouse() if dry_run else HidMouse(path)
    if not streaming:
        return device
    return StreamingMouse(device, hz=hz, jitter=jitter)


class FireController:
    """20 ms non-blocking press; a release is guaranteed on every path, including exit."""

    def __init__(self, hold_s: float = FIRE_HOLD_S, cooldown_s: float = 0.105) -> None:
        self.hold_s = float(hold_s)
        self.cooldown_s = float(cooldown_s)
        self.down = False
        self.release_at = 0.0
        self.last_fire_t = -1e9
        self.shots = 0

    def reset(self) -> None:
        self.down = False
        self.release_at = 0.0

    def wants_fire(self, dist_obs: float, dist_now: float, hit_radius: float,
                   now: float, veto: bool, cfg: dict) -> bool:
        if veto or self.down:
            return False
        if not (bool(cfg.get("auto_fire", False)) and bool(cfg.get("enabled", False))):
            return False
        if dist_obs > hit_radius or dist_now > hit_radius:
            return False
        return (now - self.last_fire_t) >= float(cfg.get("fire_cd_s", self.cooldown_s))

    def press(self, now: float, cfg: dict) -> None:
        self.down = True
        self.release_at = now + float(cfg.get("fire_hold_s", self.hold_s))
        self.last_fire_t = now
        self.shots += 1

    def release_if_due(self, now: float, force: bool = False) -> bool:
        if self.down and (force or now >= self.release_at):
            self.down = False
            return True
        return False

    @property
    def buttons(self) -> int:
        return 1 if self.down else 0


class Calibrator:
    """Measure px/count by pushing the crosshair out and returning it.

    Moving the mouse right by N counts makes the world slide left in the ROI by
    N*px2cnt pixels, so the ratio can be read directly off the aim point:

        px2cnt = -(aim_after.x - aim_before.x) / N

    The probe is symmetric (out, settle, back) so the crosshair ends where it began.
    """

    OUT_S = 0.15
    BACK_S = 0.20
    MIN_DELTA_PX = 2.0

    def __init__(self, probe_counts: int = 180) -> None:
        self.probe_counts = int(probe_counts)
        self.reset()

    def reset(self) -> None:
        self.stage = "idle"
        self.message = "ready"
        self._a0: Optional[tuple[float, float]] = None
        self._a1: Optional[tuple[float, float]] = None
        self._t0 = 0.0
        self._t1 = 0.0
        self.last_result: Optional[float] = None

    def request(self) -> None:
        self.stage = "wait"
        self.message = "waiting for a target"
        self._a0 = self._a1 = None

    @property
    def busy(self) -> bool:
        return self.stage != "idle"

    def observe(self, aim_xy: Optional[tuple[float, float]], now: float, mouse):
        """Advance one tick. Returns a new px2cnt once, else None."""
        if self.stage == "idle":
            return None
        if self.stage == "wait":
            if aim_xy is None:
                return None
            self._a0 = (float(aim_xy[0]), float(aim_xy[1]))
            self._t0 = float(now)
            self.stage = "out"
            self.message = "probing"
            mouse.move(self.probe_counts, 0, 0)
            return None
        if self.stage == "out":
            if (now - self._t0) < self.OUT_S:
                return None
            if aim_xy is not None:
                self._a1 = (float(aim_xy[0]), float(aim_xy[1]))
            mouse.move(-self.probe_counts, 0, 0)
            self._t1 = float(now)
            self.stage = "back"
            self.message = "returning"
            return None
        if self.stage == "back":
            if (now - self._t1) < self.BACK_S:
                return None
            self.stage = "idle"
            self.message = "done"
            if self._a0 is None or self._a1 is None:
                self.message = "no measurement"
                return None
            delta = self._a1[0] - self._a0[0]
            if delta > -self.MIN_DELTA_PX:
                self.message = "probe too small"
                return None
            value = -delta / max(1, self.probe_counts)
            self.last_result = value
            return value
        return None
