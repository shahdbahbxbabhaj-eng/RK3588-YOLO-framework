"""Streamer: centre-ROI capture -> JPEG -> AROI datagram, with hotkey control.

Headless by design.  Tuning happens in the board's web panel (`http://<board>:8090/`)
or through `rkaim patch`; this process only captures, sends and reports.
"""
from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request
from typing import Optional

import cv2
import numpy as np

from .. import protocol
from ..aim import geometry as geo

JPEG_QUALITY = 92
JPEG_FALLBACK_QUALITY = 65


def encode_jpeg(bgr: np.ndarray, quality: int = JPEG_QUALITY) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    payload = buf.tobytes()
    if len(payload) > protocol.JPEG_MAX_BYTES:
        ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, JPEG_FALLBACK_QUALITY])
        if ok:
            payload = buf.tobytes()
    return payload


def http_state(host: str, port: int, timeout: float = 0.6) -> dict:
    with urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=timeout) as resp:
        import json
        return json.loads(resp.read().decode("utf-8"))


def http_patch(host: str, port: int, patch: dict, timeout: float = 0.6) -> dict:
    """One key per call: the board refuses bulk writes on purpose."""
    import json
    body = json.dumps(patch).encode("utf-8")
    req = urllib.request.Request(f"http://{host}:{port}/api/patch", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_action(host: str, port: int, path: str, payload: Optional[dict] = None,
                timeout: float = 0.8) -> dict:
    import json
    body = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(f"http://{host}:{port}/{path.lstrip('/')}", data=body,
                                 method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class Streamer:
    def __init__(self, host: str, grabber, roi_px: int = 480, fps: float = 120.0,
                 port: int = protocol.DEFAULT_PORT, screen: tuple[int, int] = (2560, 1440),
                 ack: bool = True) -> None:
        self.host = host
        self.grabber = grabber
        self.roi_px = int(roi_px)
        self.period = 1.0 / max(1.0, float(fps))
        self.port = int(port)
        self.region = geo.roi_region(screen[0], screen[1], self.roi_px)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.ack = bool(ack)
        self.seq = 0
        self.sent = 0
        self.dropped = 0
        self.last_rtt_ms = 0.0
        self.streaming = True
        self.user_fire = False

    def send_once(self) -> bool:
        frame = self.grabber.grab(self.region)
        if frame is None:
            return False
        if not self.streaming:
            return False
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        payload = encode_jpeg(frame)
        packet = protocol.pack_aroi(payload, self.seq, time.time(), self.roi_px,
                                    ack=self.ack, user_fire=self.user_fire)
        try:
            self.sock.sendto(packet, (self.host, self.port))
            self.sent += 1
        except OSError:
            self.dropped += 1
            return False
        self._drain_ack()
        return True

    def _drain_ack(self) -> None:
        try:
            while True:
                data, _ = self.sock.recvfrom(64)
                parsed = protocol.parse_ack(data)
                if parsed is None:
                    continue
                _seq, pc_ts, dec_ms = parsed
                self.last_rtt_ms = max(0.0, (time.time() - float(pc_ts)) * 1000.0)
        except (BlockingIOError, OSError):
            return

    def run(self, seconds: float = 0.0, status_every: float = 1.0,
            on_hotkey=None, status=None) -> None:
        t0 = time.perf_counter()
        next_status = t0
        next_tick = t0
        try:
            while True:
                now = time.perf_counter()
                if seconds and (now - t0) >= seconds:
                    break
                if on_hotkey is not None:
                    for action in on_hotkey():
                        self._handle(action)
                if now >= next_tick:
                    self.send_once()
                    next_tick = now + self.period
                if now >= next_status:
                    next_status = now + status_every
                    if status is not None:
                        status(self)
                time.sleep(0.001)
        finally:
            self.close()

    def _handle(self, action: str) -> None:
        if action == "stream":
            self.streaming = not self.streaming
        elif action == "panic":
            self.streaming = False

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            self.grabber.close()
        except Exception:
            pass
