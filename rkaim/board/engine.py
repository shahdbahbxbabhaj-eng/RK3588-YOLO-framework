"""Board runtime: grab -> infer -> select -> control -> HID, plus the web surface.

Everything is wired here and nowhere else.  The loop owns exactly one of each
component, so the module-level globals of the original implementation are gone:
ROI size, screen centre and model profile are constructor arguments.
"""
from __future__ import annotations

import signal
import threading
import time
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .. import config as config_mod
from .. import model as model_mod
from .. import protocol
from ..aim import TacticalSelector, TrajectoryController
from ..aim import geometry as geo
from . import hid as hid_mod
from . import npu as npu_mod
from . import sources as sources_mod
from .ui import UiServer

TRACE_PATH = "/tmp/trace.csv"


class Engine:
    def __init__(self, cfg: dict, info: model_mod.ModelInfo, source: str = "net",
                 dry_run: bool = False, udp_port: int = protocol.DEFAULT_PORT,
                 http_port: int = protocol.DEFAULT_HTTP_PORT, device: str = "/dev/video0",
                 replay_dir: Optional[str] = None, hid_path: str = hid_mod.HID_PATH,
                 statics: Optional[Path] = None) -> None:
        self.cfg = cfg
        self.info = info
        self.lock = threading.RLock()
        self.roi = int(cfg.get("roi_px", protocol.DEFAULT_ROI))
        self.center = geo.roi_center(self.roi)

        self.selector = TacticalSelector(center=self.center,
                                         lock_gate_px=float(cfg.get("lock_gate_px", 50.0)))
        self.controller = TrajectoryController(center=self.center)
        self.fire = hid_mod.FireController()
        self.calibrator = hid_mod.Calibrator()
        self.mouse = hid_mod.make_mouse(dry_run=dry_run, path=hid_path, streaming=True,
                                        jitter=float(cfg.get("hid_jitter", 0.0)))
        self.pool = npu_mod.AsyncNPUPool(info, conf=float(cfg.get("conf_thres", 0.45)))
        self.source = (sources_mod.ReplaySource(replay_dir) if replay_dir
                       else sources_mod.open_source(source, port=udp_port, device=device,
                                                    roi_px=self.roi))
        self.ui = UiServer(cfg, self.lock, port=http_port, on_patch=self.on_patch,
                           on_calibrate=self.request_calibration,
                           on_switch=self.on_switch_profile,
                           on_shutdown=self.request_shutdown, statics=statics)
        self._shutdown = threading.Event()
        self.frames = 0
        self.fps = 0.0

    # ------------------------------------------------------------------ callbacks
    def on_patch(self, applied: dict) -> None:
        if "fov_radius" in applied:
            self.selector.lock_gate_px = float(applied.get("lock_gate_px", self.selector.lock_gate_px))

    def on_switch_profile(self, name: str) -> None:
        with self.lock:
            self.cfg["enabled"] = False
            self.cfg["auto_fire"] = False
        self.fire.release_if_due(time.perf_counter(), force=True)
        self.mouse.move(0, 0, 0)
        self.cfg["calib_msg"] = f"switch to {name} requires a restart of the engine"

    def request_calibration(self) -> None:
        self.calibrator.request()

    def request_shutdown(self) -> None:
        self._shutdown.set()

    # ---------------------------------------------------------------------- loop
    def run(self) -> int:
        self.pool.start()
        self.source.start()
        self.ui.start()
        signal.signal(signal.SIGINT, lambda *_: self.request_shutdown())
        signal.signal(signal.SIGTERM, lambda *_: self.request_shutdown())

        t_fps, n_fps = time.perf_counter(), 0
        last_cap = -1.0
        last_draw = 0.0
        last_frame = None
        try:
            while not self._shutdown.is_set():
                with self.lock:
                    self.fire.release_if_due(time.perf_counter())
                frame, cap_ts, flags = self.source.get_latest()
                if frame is not None:
                    last_frame = frame
                    if frame.shape[0] != self.roi:
                        frame = cv2.resize(frame, (self.roi, self.roi))
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    self.pool.submit(rgb, cap_ts)
                    n_fps += 1
                    self.frames += 1

                res = self.pool.get_latest_result()
                if res is not None:
                    cap_ts, _done, dets = res
                    if cap_ts > last_cap:
                        last_cap = cap_ts
                        self._tick(dets, cap_ts, flags)

                now = time.perf_counter()
                if now - t_fps >= 0.8:
                    self.fps = n_fps / max(1e-6, now - t_fps)
                    t_fps, n_fps = now, 0
                    with self.lock:
                        self.cfg["fps"] = round(self.fps, 1)
                if last_frame is not None and (now - last_draw) >= (1.0 / 15.0):
                    with self.lock:
                        boxes = list(self.cfg.get("boxes") or [])
                    self.ui.draw(last_frame, boxes, self.fps)
                    last_draw = now
        finally:
            with self.lock:
                self.cfg["enabled"] = False
                self.cfg["auto_fire"] = False
                self.fire.release_if_due(time.perf_counter() + 1.0, force=True)
                self.mouse.move(0, 0, 0)
            self.source.stop()
            self.pool.stop()
            self.ui.stop()
            self.mouse.close()
        return 0

    # ---------------------------------------------------------------------- tick
    def _tick(self, dets: np.ndarray, cap_ts: float, flags: int) -> None:
        cfg = self.cfg
        now = time.perf_counter()
        with self.lock:
            if flags & protocol.FLAG_USER_FIRE and not getattr(self, "_prev_user_fire", False):
                self.controller.recoil.on_shot(now, cfg)
            self._prev_user_fire = bool(flags & protocol.FLAG_USER_FIRE)
            self.cfg["n_det"] = int(len(dets)) if dets is not None else 0

            ref_xy, lock_roi = self.controller.aim_context(cap_ts, cfg)
            sel = self.selector.select(dets, cfg, ref_xy=ref_xy, lock_roi=lock_roi,
                                       world_offset=tuple(self.controller.motion.cum_px))
            cfg["friendly_veto_active"] = sel.friendly_veto_active
            cfg["boxes"] = sel.annotated_boxes[:32]
            cfg["primary_idx"] = sel.primary_idx
            cfg["anchor_kind"] = sel.target.anchor_kind if sel.target else ""

            aim_xy = (sel.target.aim_x, sel.target.aim_y) if sel.target else None
            calib = self.calibrator.observe(aim_xy, now, self.mouse)
            if calib is not None:
                cfg["px2cnt"] = round(float(calib), 3)
                cfg["px2cnt_calib"] = cfg["px2cnt"]
            cfg["calib_msg"] = self.calibrator.message

            if calib is not None or self.calibrator.busy:
                self.controller.reset(now)
                return

            cnt_x, cnt_y, dist_obs, dist_now, pred = self.controller.compute_counts(
                sel.target, sel.switched, cfg, cap_ts, now)

            rc_x, rc_y = self.controller.recoil.compensation(now, cfg)
            cfg["recoil_active"] = 1 if (rc_x or rc_y) else 0
            rc_cnt_x = int(round(geo.px_to_counts(rc_x, float(cfg.get("px2cnt", 0.8)),
                                                  float(cfg.get("focal_px", geo.DEFAULT_FOCAL_PX)))))
            rc_cnt_y = int(round(geo.px_to_counts(rc_y, float(cfg.get("px2cnt", 0.8)),
                                                  float(cfg.get("focal_px", geo.DEFAULT_FOCAL_PX)))))
            cfg["recoil_cnt_out"] = rc_cnt_y

            enabled = bool(cfg.get("enabled", False))
            if sel.target is not None and enabled:
                box_w = max(1.0, float(sel.target.box_w))
                box_h = max(1.0, float(sel.target.box_h))
                hit_radius = max(8.0, 0.35 * min(box_w, box_h))
                if self.fire.wants_fire(dist_obs, dist_now, hit_radius, now,
                                        sel.friendly_veto_active, cfg):
                    self.fire.press(now, cfg)
                    self.controller.recoil.on_shot(now, cfg)
                    cnt_x = int(max(-8, min(8, cnt_x)))
                    cnt_y = int(max(-8, min(8, cnt_y)))
                self.mouse.move(cnt_x + rc_cnt_x, cnt_y + rc_cnt_y, self.fire.buttons)
                self.controller.record_sent(cnt_x + rc_cnt_x, cnt_y + rc_cnt_y, now, cfg)
                cfg["shots"] = self.fire.shots
            else:
                self.fire.release_if_due(now, force=True)
                self.mouse.move(0, 0, self.fire.buttons)

            if float(cfg.get("trace", 0.0)) > 0 and sel.target is not None:
                self._trace(now, cap_ts, sel, cnt_x, cnt_y, dist_obs, dist_now)

    def _trace(self, now: float, cap_ts: float, sel, cnt_x: int, cnt_y: int,
               dist_obs: float, dist_now: float) -> None:
        try:
            dt = now - getattr(self, "_trace_t", now)
            self._trace_t = now
            line = protocol.trace_row(
                now, (sel.target.aim_x, sel.target.aim_y), (cnt_x, cnt_y),
                float(self.cfg.get("px2cnt", 0.0)), sel.switched,
                len(self.cfg.get("boxes") or []), sel.target.anchor_kind,
                dist_obs, dist_now, float(self.cfg.get("pipe_ms", 0.0) or 0.0), dt,
                1 if sel.has_lock else 0, sel.miss_frames, 0,
                int(self.cfg.get("shots", 0)), int(self.cfg.get("recoil_active", 0)),
                int(self.cfg.get("recoil_cnt_out", 0)),
            )
            with open(TRACE_PATH, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


def build(profile: str | None = None, source: str = "net", dry_run: bool = False,
          machine: str | None = None, replay_dir: Optional[str] = None,
          udp_port: int = protocol.DEFAULT_PORT,
          http_port: int = protocol.DEFAULT_HTTP_PORT) -> Engine:
    conf = config_mod.load(machine=machine, profile=profile)
    state = conf.state()
    name = profile or model_mod.read_default_name(config_mod.MODELS_DIR)
    info = model_mod.resolve_model(config_mod.MODELS_DIR, name)
    state["profile_name"] = info.name
    state["model_file"] = info.model_path.name
    state["imgsz"] = info.imgsz
    state["nc"] = info.nc
    state["class_roles"] = info.roles or state["class_roles"]
    state["available_profiles"] = [p.name for p in model_mod.list_models(config_mod.MODELS_DIR)]
    return Engine(state, info, source=source, dry_run=dry_run, udp_port=udp_port,
                  http_port=http_port, replay_dir=replay_dir)
