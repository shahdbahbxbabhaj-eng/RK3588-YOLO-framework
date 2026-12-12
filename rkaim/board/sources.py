"""Frame sources: UDP (default), V4L2 / HDMI-RX (loop-out), replay directory.

All of them expose the same three calls:

    start()                     spawn the worker
    get_latest() -> (bgr, ts, flags)   newest frame only; None when nothing new
    stop()

`flags` carries the AROI control bits (bit0 = ack requested, bit1 = human left
button held).  Non-network sources always report 0.
"""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .. import protocol

FRAME_EXT = (".jpg", ".jpeg", ".png", ".bmp")


class _BaseSource:
    flags = 0

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def get_latest(self): raise NotImplementedError


class UdpSource(_BaseSource):
    """Latest-frame UDP receiver; drains the socket buffer and keeps only the newest packet."""

    def __init__(self, port: int = protocol.DEFAULT_PORT, host: str = "0.0.0.0",
                 ack: bool = True, timeout: float = 0.005) -> None:
        self.port = int(port)
        self.host = host
        self.want_ack = bool(ack)
        self.timeout = float(timeout)
        self.sock: Optional[socket.socket] = None
        self._frame: Optional[np.ndarray] = None
        self._ts = 0.0
        self._seq = -1
        self._peer = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.received = 0
        self.dropped = 0
        self.decode_ms = 0.0

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        except OSError:
            pass
        sock.bind((self.host, self.port))
        sock.settimeout(self.timeout)
        self.sock = sock
        self._thread = threading.Thread(target=self._loop, daemon=True, name="udp-src")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    # ------------------------------------------------------------------ internals
    def _take(self, data: bytes, addr):
        parsed = protocol.parse_aroi(data)
        if parsed is None:
            return None
        seq, pc_ts, flags, roi_px, jpeg = parsed
        t0 = time.perf_counter()
        buf = np.frombuffer(jpeg, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            return None
        self.decode_ms = (time.perf_counter() - t0) * 1000.0
        return seq, pc_ts, flags, roi_px, img, addr

    def _loop(self) -> None:
        sock = self.sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(protocol.MAX_DATAGRAM)
            except socket.timeout:
                continue
            except OSError:
                break
            latest = self._take(data, addr)
            # drain whatever else is already queued: newest frame wins
            sock.setblocking(False)
            while True:
                try:
                    more, maddr = sock.recvfrom(protocol.MAX_DATAGRAM)
                except (BlockingIOError, OSError):
                    break
                cand = self._take(more, maddr)
                if cand is not None:
                    if latest is not None:
                        self.dropped += 1
                    latest = cand
            sock.settimeout(self.timeout)
            if latest is None:
                continue
            seq, pc_ts, flags, roi_px, img, addr = latest
            if seq == self._seq:
                continue
            self._seq = seq
            self._ts = time.perf_counter()
            self._frame = img
            self.flags = int(flags)
            self._peer = addr
            self.received += 1
            if self.want_ack and (flags & protocol.FLAG_ACK):
                try:
                    sock.sendto(protocol.pack_ack(seq, pc_ts, self.decode_ms), addr)
                except OSError:
                    pass

    def get_latest(self):
        ts = self._ts
        if self._frame is None or ts <= getattr(self, "_served", -1.0):
            return None, 0.0, self.flags
        self._served = ts
        return self._frame, ts, self.flags


class V4l2Source(_BaseSource):
    """HDMI-RX / capture-card input (`/dev/video0`, rk_hdmirx multi-planar BGR3)."""

    def __init__(self, device: str = "/dev/video0", roi_px: int = 640,
                 width: int = 0, height: int = 0, fps: int = 0) -> None:
        self.device = device
        self.roi_px = int(roi_px)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.cap: Optional[cv2.VideoCapture] = None
        self._frame: Optional[np.ndarray] = None
        self._ts = 0.0
        self._served = -1.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _open(self) -> Optional[cv2.VideoCapture]:
        cap = cv2.VideoCapture(self.device, cv2.CAP_V4L2)
        if not cap.isOpened():
            return None
        if self.width:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        if self.height:
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        if self.fps:
            cap.set(cv2.CAP_PROP_FPS, self.fps)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        return cap

    def start(self) -> None:
        self.cap = self._open()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="v4l2-src")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        if self.cap:
            self.cap.release()
            self.cap = None

    def _normalize(self, raw: np.ndarray) -> Optional[np.ndarray]:
        if raw is None:
            return None
        if raw.ndim == 3 and raw.shape[2] == 3:
            img = raw
        elif raw.ndim == 2 and raw.shape[0] == 1 and raw.size % 3 == 0:
            side = int(round((raw.size / 3) ** 0.5))
            img = raw.reshape(side, side, 3)
        else:
            return None
        h, w = img.shape[:2]
        side_px = min(self.roi_px, h, w)
        y0 = (h - side_px) // 2
        x0 = (w - side_px) // 2
        return np.ascontiguousarray(img[y0:y0 + side_px, x0:x0 + side_px])

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.cap is None or not self.cap.isOpened():
                time.sleep(0.2)
                self.cap = self._open()
                continue
            ok, raw = self.cap.read()
            if not ok:
                time.sleep(0.01)
                continue
            img = self._normalize(raw)
            if img is not None:
                self._frame = img
                self._ts = time.perf_counter()

    def get_latest(self):
        ts = self._ts
        if self._frame is None or ts <= self._served:
            return None, 0.0, 0
        self._served = ts
        return self._frame, ts, 0


class ReplaySource(_BaseSource):
    """Directory of stills, replayed at a fixed rate — the no-hardware path."""

    def __init__(self, directory: str | Path, fps: float = 30.0, loop: bool = True) -> None:
        self.dir = Path(directory)
        self.fps = float(fps)
        self.loop = bool(loop)
        self.files = sorted(p for p in self.dir.rglob("*") if p.suffix.lower() in FRAME_EXT)
        self.idx = 0
        self._served = -1.0
        self._ts = 0.0
        self._frame: Optional[np.ndarray] = None

    def start(self) -> None:
        if not self.files:
            raise FileNotFoundError(f"no frames under {self.dir}")

    def stop(self) -> None:
        pass

    def get_latest(self):
        now = time.perf_counter()
        if self._frame is not None and (now - self._served) < (1.0 / max(1e-3, self.fps)):
            return None, 0.0, 0
        path = self.files[self.idx % len(self.files)]
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        self.idx += 1
        if img is None:
            return None, 0.0, 0
        self._frame = img
        self._served = now
        self._ts = now
        return img, now, 0


def open_source(kind: str, **kwargs):
    kind = (kind or "net").lower()
    if kind in ("net", "udp"):
        return UdpSource(port=kwargs.get("port", protocol.DEFAULT_PORT))
    if kind in ("hdmirx", "v4l2", "hdmi"):
        return V4l2Source(device=kwargs.get("device", "/dev/video0"),
                          roi_px=kwargs.get("roi_px", 640),
                          width=kwargs.get("width", 0), height=kwargs.get("height", 0),
                          fps=kwargs.get("fps", 0))
    if kind in ("replay", "dir"):
        return ReplaySource(kwargs.get("dir", "data/sessions/demo"),
                            fps=kwargs.get("fps", 30.0))
    raise ValueError(f"unknown source kind: {kind}")
