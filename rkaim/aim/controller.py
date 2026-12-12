"""The one control chain: in-flight compensation -> gated Kalman -> segmented
damping -> sub-count accumulation, with optional human flicking and recoil feed-forward.

There is deliberately a single control law.  Every knob lives in the profile; no
mode switch, no alternate law.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Optional

import numpy as np

from . import geometry as geo
from .human import ENGAGE_PX, HumanAimPlanner

HISTORY_S = 0.6
MAX_STEP_COUNTS = 120


class MotionHistory:
    """Cumulative commanded displacement, so the future cursor position is known."""

    def __init__(self, horizon_s: float = HISTORY_S) -> None:
        self.horizon = float(horizon_s)
        self.cum_px = [0.0, 0.0]
        self.hist: deque[tuple[float, float, float]] = deque()

    def reset(self, now: float) -> None:
        self.cum_px = [0.0, 0.0]
        self.hist.clear()
        self.hist.append((float(now), 0.0, 0.0))

    def record_sent(self, cnt_x: float, cnt_y: float, px2cnt: float, now: float,
                    focal_px: float) -> tuple[float, float]:
        step_x = geo.counts_to_px(cnt_x, px2cnt, focal_px)
        step_y = geo.counts_to_px(cnt_y, px2cnt, focal_px)
        self.cum_px[0] += step_x
        self.cum_px[1] += step_y
        self.hist.append((float(now), self.cum_px[0], self.cum_px[1]))
        while len(self.hist) > 2 and (now - self.hist[0][0]) > self.horizon:
            self.hist.popleft()
        return step_x, step_y

    def pos_at(self, t: float) -> tuple[float, float]:
        """Zero-order hold: cumulative position commanded at time t."""
        px = py = 0.0
        for ts, cx, cy in self.hist:
            if ts <= t:
                px, py = cx, cy
            else:
                break
        return px, py

    def pos_at_capture(self, cap_ts: float, pre_delay_s: float) -> tuple[float, float]:
        return self.pos_at(float(cap_ts) - max(0.0, float(pre_delay_s)))


class WorldKalman2D:
    """Constant-velocity Kalman filter in world (screen) coordinates."""

    def __init__(self, process_noise: float = 2.0e5, meas_noise: float = 2.5,
                 jump_reset_px: float = 80.0, max_speed: float = 900.0) -> None:
        self.q = float(process_noise)
        self.r = float(meas_noise)
        self.jump_reset_px = float(jump_reset_px)
        self.max_speed = float(max_speed)
        self.reset()

    def reset(self) -> None:
        self.x = np.zeros(4, dtype=np.float64)      # px, py, vx, vy
        self.P = np.eye(4, dtype=np.float64) * 1e3
        self._ready = False

    def _F(self, dt: float) -> np.ndarray:
        F = np.eye(4, dtype=np.float64)
        F[0, 2] = F[1, 3] = dt
        return F

    def _Q(self, dt: float) -> np.ndarray:
        q = self.q
        dt2, dt3, dt4 = dt * dt, dt ** 3, dt ** 4
        Q = np.zeros((4, 4), dtype=np.float64)
        Q[0, 0] = Q[1, 1] = q * dt4 / 4.0 + 1e-3
        Q[0, 2] = Q[2, 0] = Q[1, 3] = Q[3, 1] = q * dt3 / 2.0
        Q[2, 2] = Q[3, 3] = q * dt2 + 1e-3
        return Q

    def update(self, z: tuple[float, float], dt: float) -> tuple[float, float, float, float]:
        dt = max(1e-3, float(dt))
        if not self._ready:
            self.x[:2] = z
            self._ready = True
            return self.x[0], self.x[1], 0.0, 0.0
        # motion gating: a jump far beyond plausible travel restarts the track
        pred = self.x[:2] + self.x[2:4] * dt
        if math.hypot(z[0] - pred[0], z[1] - pred[1]) > self.jump_reset_px:
            self.x[:2] = z
            self.x[2:4] = 0.0
            self.P = np.eye(4) * 1e3
            return self.x[0], self.x[1], 0.0, 0.0
        F, Q = self._F(dt), self._Q(dt)
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Q
        H = np.zeros((2, 4))
        H[0, 0] = H[1, 1] = 1.0
        R = np.eye(2) * self.r
        y = np.array(z) - H @ self.x
        S = H @ self.P @ H.T + R
        K = self.P @ H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.P = (np.eye(4) - K @ H) @ self.P
        speed = math.hypot(self.x[2], self.x[3])
        if speed > self.max_speed > 0:
            self.x[2:4] *= self.max_speed / speed
        return self.x[0], self.x[1], self.x[2], self.x[3]

    def predict_ahead(self, delay_s: float) -> tuple[float, float]:
        if not self._ready:
            return self.x[0], self.x[1]
        d = max(0.0, float(delay_s))
        return self.x[0] + self.x[2] * d, self.x[1] + self.x[3] * d

    def speed(self) -> float:
        return math.hypot(self.x[2], self.x[3])


class SegmentedDampingPlanner:
    """Two-segment proportional law with a dead zone and derivative damping."""

    def __init__(self, kp_far: float = 0.50, kp_near: float = 0.15, kd: float = 1e-4,
                 near_px: float = 20.0, deadzone: float = 1.5) -> None:
        self.kp_far = float(kp_far)
        self.kp_near = float(kp_near)
        self.kd = float(kd)
        self.near_px = float(near_px)
        self.deadzone = float(deadzone)
        self._prev: Optional[tuple[float, float]] = None

    def reset(self) -> None:
        self._prev = None

    def step(self, err_x: float, err_y: float, dt: float) -> tuple[float, float]:
        mag = math.hypot(err_x, err_y)
        if mag <= self.deadzone:
            self._prev = (err_x, err_y)
            return 0.0, 0.0
        kp = self.kp_far if mag > self.near_px else self.kp_near
        # normalised to a 10 ms control period so the same kp behaves at 60–240 fps
        gain = min(1.0, kp * max(dt, 1e-3) / 0.01)
        step_x, step_y = err_x * gain, err_y * gain
        if self._prev is not None and dt > 0:
            dvx = (err_x - self._prev[0]) / dt
            dvy = (err_y - self._prev[1]) / dt
            damp_x = self.kd * dvx * min(1.0, dt / 0.01)
            damp_y = self.kd * dvy * min(1.0, dt / 0.01)
            lim = 0.2 * math.hypot(step_x, step_y)
            damp_mag = math.hypot(damp_x, damp_y)
            if damp_mag > lim > 0:
                damp_x, damp_y = damp_x * lim / damp_mag, damp_y * lim / damp_mag
            step_x += damp_x
            step_y += damp_y
        self._prev = (err_x, err_y)
        return step_x, step_y


class RecoilCompensator:
    """Feed-forward kick compensation: a known disturbance applied on the shot frame.

    Each shot owns a progress cursor, so the emitted dose is the *increment* of the
    compensation curve since the last call.  That keeps the total per shot equal to
    `recoil_px * (1 - recover)` regardless of the caller's tick rate.
    """

    def __init__(self, keep_shots: int = 8) -> None:
        self._shots: deque[list] = deque()      # [t_shot, px, spread, last_age]
        self.keep = int(keep_shots)
        self.last_shot_t = -1e9
        self.n_shots = 0

    def reset(self) -> None:
        self._shots.clear()
        self.last_shot_t = -1e9

    def on_shot(self, now: float, cfg: dict) -> None:
        if float(cfg.get("recoil_on", 0.0)) <= 0.0:
            return
        px = float(cfg.get("recoil_px", 0.0))
        if px <= 0.0:
            return
        h = float(cfg.get("recoil_h_px", 0.0))
        spread = ((int(now * 1000) % 21) - 10) / 10.0 * h if h > 0 else 0.0
        self._shots.append([float(now), px, spread, 0.0])
        while len(self._shots) > self.keep:
            self._shots.popleft()
        self.n_shots += 1
        self.last_shot_t = float(now)

    def compensation(self, now: float, cfg: dict) -> tuple[float, float]:
        if not self._shots:
            return 0.0, 0.0
        win = max(0.02, float(cfg.get("recoil_ms", 70.0)) / 1000.0)
        gain = 1.0 - max(0.0, min(1.0, float(cfg.get("recoil_recover", 0.0))))
        dx = dy = 0.0
        keep: deque[list] = deque()
        for shot in self._shots:
            t0, px, spread, last_age = shot
            age = now - t0
            if age < 0:
                keep.append(shot)
                continue
            if age >= win:
                continue
            u = age / win
            prog = u ** 0.45
            prev = (max(0.0, min(1.0, last_age / win))) ** 0.45
            step = max(0.0, prog - prev)
            dy += px * gain * step
            dx += spread * gain * step
            shot[3] = age
            keep.append(shot)
        self._shots = keep
        return dx, dy

    def active(self, now: float, cfg: dict) -> bool:
        if not self._shots:
            return False
        return (now - self._shots[-1][0]) < max(0.02, float(cfg.get("recoil_ms", 70.0)) / 1000.0)


class TrajectoryController:
    """Assembles the chain and converts pixels to integer HID counts."""

    def __init__(self, center: float = 320.0) -> None:
        self.center = float(center)
        self.motion = MotionHistory()
        self.kalman = WorldKalman2D()
        self.planner = SegmentedDampingPlanner()
        self.human = HumanAimPlanner()
        self.recoil = RecoilCompensator()
        self.rem = [0.0, 0.0]
        self.last_t: Optional[float] = None
        self._prev_anchor = ""
        self._prev_aim: Optional[tuple[float, float]] = None
        self._ramp = 0
        self._prev_err: Optional[tuple[float, float]] = None
        self._prev_t: Optional[float] = None
        self.gain_est: Optional[float] = None

    # ------------------------------------------------------------------ memory
    def reset(self, now: float) -> None:
        self.motion.reset(now)
        self.clear_lock()
        self.last_t = float(now)

    def clear_lock(self) -> None:
        self.kalman.reset()
        self.planner.reset()
        self.human.cancel()
        self.rem = [0.0, 0.0]
        self._prev_anchor = ""
        self._prev_aim = None
        self._prev_err = None
        self._prev_t = None
        self._ramp = 0

    def record_sent(self, cnt_x: float, cnt_y: float, now: float, cfg: dict) -> tuple[float, float]:
        px2cnt = float(cfg.get("px2cnt", 0.8))
        focal = float(cfg.get("focal_px", geo.DEFAULT_FOCAL_PX))
        return self.motion.record_sent(cnt_x, cnt_y, px2cnt, now, focal)

    # -------------------------------------------------------------- selection aid
    def aim_context(self, cap_ts: float, cfg: dict) -> tuple[tuple[float, float], Optional[tuple[float, float]]]:
        """Where the cursor will be when this frame was captured (for lock continuity)."""
        pre = float(cfg.get("pre_delay_s", 0.014))
        px, py = self.motion.pos_at_capture(cap_ts, pre)
        in_flight_x = self.motion.cum_px[0] - px
        in_flight_y = self.motion.cum_px[1] - py
        return (self.center + in_flight_x, self.center + in_flight_y), None

    # ------------------------------------------------------------------- control
    def compute_counts(self, target, switched: bool, cfg: dict, cap_ts: float,
                       now: float) -> tuple[int, int, float, float, tuple[float, float]]:
        t = float(now)
        if self.last_t is None:
            dt = 0.01                      # nominal first cycle; no history to measure against
        else:
            dt = max(1e-3, t - self.last_t)
        self.last_t = t
        if not cfg.get("enabled", True):
            self.clear_lock()
            return 0, 0, 0.0, 0.0, (0.0, 0.0)
        if target is None:
            self.clear_lock()
            return 0, 0, 0.0, 0.0, (0.0, 0.0)

        px2cnt = max(1e-3, float(cfg.get("px2cnt", 0.8)))
        focal = float(cfg.get("focal_px", geo.DEFAULT_FOCAL_PX))
        pre = float(cfg.get("pre_delay_s", 0.014))
        if float(cfg.get("adaptive_predelay", 1.0)) > 0:
            lat = max(0.0, t - float(cap_ts))
            pre = min(max(pre, lat * 0.6), lat + 0.02)

        if switched:
            self.kalman.reset()
            self.planner.reset()
            self.human.cancel()
            self.rem = [0.0, 0.0]
            self._ramp = 5
            self._prev_err = None
        self._ramp = max(0, self._ramp - 1)

        self.planner.kp_far = float(cfg.get("kp_far", 0.50))
        self.planner.kp_near = float(cfg.get("kp_near", 0.15))
        self.planner.deadzone = float(cfg.get("deadzone_px", 1.5))
        self.kalman.max_speed = float(cfg.get("kf_max_speed", 2200.0))
        self.human.set_intensity(float(cfg.get("humanize", 0.0)))

        # measured error, minus whatever the cursor is still doing
        ex = float(target.aim_x) - self.center
        ey = float(target.aim_y) - self.center
        rx = float(cfg.get("reticle_gain", 0.0)) * float(cfg.get("aim_ref_dx", 0.0) or 0.0)
        ry = float(cfg.get("reticle_gain", 0.0)) * float(cfg.get("aim_ref_dy", 0.0) or 0.0)
        ex -= rx
        ey -= ry

        # blend anchor changes so a head<->chest hop does not look like target motion
        if self._prev_anchor and target.anchor_kind != self._prev_anchor and self._prev_aim and not switched:
            ex = 0.4 * ex + 0.6 * (self._prev_aim[0] - self.center)
            ey = 0.4 * ey + 0.6 * (self._prev_aim[1] - self.center)
        self._prev_anchor = target.anchor_kind
        self._prev_aim = (self.center + ex, self.center + ey)

        dist_obs = math.hypot(ex, ey)

        # Kalman in world coordinates, gated by motion
        wx, wy, vx, vy = self.kalman.update((target.aim_x, target.aim_y), dt)
        speed = math.hypot(vx, vy)
        lead_s = float(cfg.get("lead_extra_s", 0.0)) + pre
        if speed >= float(cfg.get("lead_min_speed", 150.0)):
            lead_s = min(lead_s, float(cfg.get("lead_max_s", 0.15)))
            px_x, px_y = self.kalman.predict_ahead(lead_s)
            ex = px_x - self.center - float(self.motion.cum_px[0] - self.motion.pos_at(t)[0])
            ey = px_y - self.center - float(self.motion.cum_px[1] - self.motion.pos_at(t)[1])
            cap = float(cfg.get("max_lead_px", 120.0))
            mag = math.hypot(ex, ey)
            if mag > cap > 0:
                ex, ey = ex * cap / mag, ey * cap / mag
        else:
            # in-flight compensation only
            pos_x, pos_y = self.motion.pos_at_capture(cap_ts, pre)
            ex -= (self.motion.cum_px[0] - pos_x) - (target.aim_x - self.center) * 0.0
            ey -= (self.motion.cum_px[1] - pos_y)

        dist_now = math.hypot(ex, ey)

        # human flick takes over large moves; the servo finishes
        step_x = step_y = 0.0
        if self.human.active(t):
            hx, hy = self.human.step(t)
            self._human_prev = getattr(self, "_human_prev", (0.0, 0.0))
            step_x = hx - self._human_prev[0]
            step_y = hy - self._human_prev[1]
            self._human_prev = (hx, hy)
        elif dist_now >= ENGAGE_PX and self.human.begin(ex, ey, t):
            self._human_prev = (0.0, 0.0)
            step_x = step_y = 0.0
        else:
            self._human_prev = (0.0, 0.0)
            step_x, step_y = self.planner.step(ex, ey, dt)
            if self._ramp > 0:
                step_x *= (5 - self._ramp) / 5.0
                step_y *= (5 - self._ramp) / 5.0

        raw_x = geo.px_to_counts(step_x, px2cnt, focal) + self.rem[0]
        raw_y = geo.px_to_counts(step_y, px2cnt, focal) + self.rem[1]
        cnt_x = int(round(max(-MAX_STEP_COUNTS, min(MAX_STEP_COUNTS, raw_x))))
        cnt_y = int(round(max(-MAX_STEP_COUNTS, min(MAX_STEP_COUNTS, raw_y))))
        self.rem[0] = raw_x - cnt_x
        self.rem[1] = raw_y - cnt_y
        if abs(self.rem[0]) > 4 or abs(self.rem[1]) > 4:
            self.rem = [0.0, 0.0]

        # online gain estimate: px of error removed per count issued
        if float(cfg.get("auto_gain", 0.0)) > 0 and (cnt_x or cnt_y):
            self._update_gain(dist_now, cnt_x, cnt_y, cfg)

        prev = self._prev_err
        self._prev_err = (ex, ey)
        self._prev_t = t
        if prev is not None and dist_obs > 3.0:
            pass
        return cnt_x, cnt_y, dist_obs, dist_now, (wx, wy)

    # --------------------------------------------------------------------- gain
    def _update_gain(self, dist_now: float, cnt_x: int, cnt_y: int, cfg: dict) -> None:
        moved = math.hypot(cnt_x, cnt_y)
        if moved < 2 or dist_now < 4.0:
            return
        sample = dist_now / moved
        if self.gain_est is None:
            self.gain_est = sample
        else:
            self.gain_est = 0.9 * self.gain_est + 0.1 * sample
        cfg["gain_est"] = round(float(self.gain_est), 4)

    def seek_center(self) -> tuple[float, float]:
        return self.center, self.center
