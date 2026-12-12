"""Board-side control surface: HTTP JSON API + MJPEG preview + 7" panel.

Standard library only (`ThreadingHTTPServer`); the board image has no Flask and
must not grow one.  This server is the single authority for runtime state: every
write goes through `apply_patch` and is persisted by the engine.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import cv2
import numpy as np

from .. import protocol

STATIC_DIR = Path(__file__).resolve().parents[2] / "ui"
ROLE_COLORS = {
    "critical": (0, 215, 255),
    "body": (0, 230, 60),
    "friendly": (0, 95, 255),
    "ignore": (135, 135, 135),
    "unmapped": (200, 200, 200),
}


class UiServer:
    """Serves `/`, `/panel.css`, `/panel.js`, `/stream.mjpg` and the JSON API."""

    def __init__(self, state: dict, lock: threading.RLock, port: int = protocol.DEFAULT_HTTP_PORT,
                 on_patch: Optional[Callable[[dict], None]] = None,
                 on_calibrate: Optional[Callable[[], None]] = None,
                 on_switch: Optional[Callable[[str], None]] = None,
                 on_shutdown: Optional[Callable[[], None]] = None,
                 statics: Optional[Path] = None) -> None:
        self.state = state
        self.lock = lock
        self.port = int(port)
        self.on_patch = on_patch
        self.on_calibrate = on_calibrate
        self.on_switch = on_switch
        self.on_shutdown = on_shutdown
        self.statics = Path(statics) if statics else STATIC_DIR
        self._frame: Optional[bytes] = None
        self._frame_t = 0.0
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        handler = self._make_handler()
        self._httpd = ThreadingHTTPServer(("0.0.0.0", self.port), handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="ui")
        self._thread.start()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    # -------------------------------------------------------------------- drawing
    def draw(self, frame_bgr: np.ndarray, boxes: list, fps: float) -> None:
        """Annotate a copy of the frame and keep it as the latest MJPEG frame."""
        img = frame_bgr.copy()
        h, w = img.shape[:2]
        cx, cy = w // 2, h // 2
        cv2.drawMarker(img, (cx, cy), (255, 255, 255), cv2.MARKER_CROSS, 18, 1)
        for i, box in enumerate(boxes or []):
            try:
                x1, y1, x2, y2, conf, role = box[:6]
            except (TypeError, ValueError):
                continue
            color = ROLE_COLORS.get(str(role), ROLE_COLORS["unmapped"])
            cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), color, 1)
            cv2.putText(img, f"{str(role)[:1].upper()} {float(conf):.2f}", (int(x1), int(y1) - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1, cv2.LINE_AA)
        with self.lock:
            enabled = bool(self.state.get("enabled", False))
            veto = bool(self.state.get("friendly_veto_active", False))
            text = f"{fps:5.1f} fps  {'LOCK' if enabled else 'IDLE'}{'  VETO' if veto else ''}"
        cv2.putText(img, text, (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (0, 220, 0) if enabled and not veto else (200, 200, 200), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            self._frame = buf.tobytes()
            self._frame_t = time.perf_counter()

    # ---------------------------------------------------------------------- state
    def snapshot(self) -> dict:
        with self.lock:
            snap = {}
            for key, val in self.state.items():
                if isinstance(val, np.ndarray):
                    snap[key] = val.tolist()
                elif isinstance(val, (np.floating, np.integer)):
                    snap[key] = float(val)
                else:
                    snap[key] = val
            snap["frame_age_ms"] = round((time.perf_counter() - self._frame_t) * 1000.0, 1)
            return snap

    def apply_patch(self, payload: dict) -> dict:
        clean = protocol.normalize_patch(payload or {})
        if not clean:
            return {"ok": False, "error": "empty or unknown keys"}
        with self.lock:
            self.state.update(clean)
        if self.on_patch:
            self.on_patch(clean)
        return {"ok": True, "applied": clean}

    # --------------------------------------------------------------------- server
    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):   # keep the board console quiet
                pass

            # ---- helpers
            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, payload: dict, code: int = 200):
                self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

            def _file(self, name: str, ctype: str):
                path = server.statics / name
                if not path.exists():
                    self._send(404, b"not found", "text/plain; charset=utf-8")
                    return
                self._send(200, path.read_bytes(), ctype)

            # ---- GET
            def do_GET(self):  # noqa: N802
                path = urlparse(self.path).path
                if path in ("/", "/index.html"):
                    self._file("panel.html", "text/html; charset=utf-8")
                elif path == "/panel.css":
                    self._file("panel.css", "text/css; charset=utf-8")
                elif path == "/panel.js":
                    self._file("panel.js", "application/javascript; charset=utf-8")
                elif path == "/api/state":
                    self._json(server.snapshot())
                elif path == "/stream.mjpg":
                    self._stream()
                else:
                    self._send(404, b"not found", "text/plain; charset=utf-8")

            def _stream(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                try:
                    while True:
                        frame = server._frame
                        if frame is None:
                            time.sleep(0.1)
                            continue
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                        self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode())
                        self.wfile.write(frame)
                        self.wfile.write(b"\r\n")
                        time.sleep(1.0 / 15.0)
                except (BrokenPipeError, ConnectionResetError):
                    return

            # ---- POST
            def do_POST(self):  # noqa: N802
                path = urlparse(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    payload = {}
                if path == "/api/patch":
                    result = server.apply_patch(payload)
                    state = server.snapshot()
                    result["state"] = state
                    self._json(result)
                elif path == "/api/calibrate":
                    if server.on_calibrate:
                        server.on_calibrate()
                    self._json({"ok": True})
                elif path == "/api/switch_profile":
                    name = str(payload.get("profile_name") or "")
                    if server.on_switch and name:
                        server.on_switch(name)
                        self._json({"ok": True, "profile_name": name})
                    else:
                        self._json({"ok": False, "error": "missing profile_name"}, 400)
                elif path == "/api/shutdown_cool":
                    if server.on_shutdown:
                        server.on_shutdown()
                    self._json({"ok": True})
                else:
                    self._send(404, b"not found", "text/plain; charset=utf-8")

        return Handler
