"""Closed-loop gates. No hardware, no game: a synthetic camera and a counting mouse.

Each gate encodes one documented acceptance figure.  If a change moves a number,
it has to move here too — that is the whole point of the file.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from rkaim.aim import TacticalSelector, TrajectoryController
from rkaim.aim import geometry as geo
from rkaim.aim.controller import RecoilCompensator
from rkaim.board.hid import FireController


def det(cx, cy, w, h, cls, conf=0.9):
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, conf, float(cls)]


class Rig:
    """Cursor + world target + selector + controller, one control cycle per step."""

    def __init__(self, cfg, target_world, center=240.0, hz=100.0):
        self.cfg = cfg
        self.center = float(center)
        self.target = [float(target_world[0]), float(target_world[1])]
        self.cursor = [0.0, 0.0]
        self.selector = TacticalSelector(center=self.center, lock_gate_px=cfg["lock_gate_px"])
        self.controller = TrajectoryController(center=self.center)
        self.hz = float(hz)
        self.t = 0.0

    def aim_roi(self):
        return (self.center + self.target[0] - self.cursor[0],
                self.center + self.target[1] - self.cursor[1])

    def dets(self, with_head=True, body_only_offset=0.0):
        ax, ay = self.aim_roi()
        ax += body_only_offset
        rows = [det(ax + 1.0, ay + 60.0, 80.0, 160.0, 0)]
        if with_head:
            rows.append(det(ax, ay, 24.0, 26.0, 1))
        return np.asarray(rows, dtype=np.float32)

    def step(self, with_head=True, move_world=None):
        self.t += 1.0 / self.hz
        if move_world is not None:
            self.target[0] += float(move_world) / self.hz
        ref, lock = self.controller.aim_context(self.t, self.cfg)
        sel = self.selector.select(self.dets(with_head), self.cfg, ref_xy=ref, lock_roi=lock,
                                   world_offset=tuple(self.controller.motion.cum_px))
        cx, cy, obs, now_err, _ = self.controller.compute_counts(sel.target, sel.switched,
                                                                self.cfg, self.t, self.t)
        self.cursor[0] += geo.counts_to_px(cx, self.cfg["px2cnt"], self.cfg["focal_px"])
        self.cursor[1] += geo.counts_to_px(cy, self.cfg["px2cnt"], self.cfg["focal_px"])
        self.controller.record_sent(cx, cy, self.t, self.cfg)
        return abs(self.target[0] - self.cursor[0]), abs(self.target[1] - self.cursor[1]), sel

    def error(self):
        return math.hypot(self.target[0] - self.cursor[0], self.target[1] - self.cursor[1])


@pytest.fixture
def cfg():
    return {
        "enabled": True, "auto_fire": False,
        "roi_px": 480.0, "fov_radius": 400.0, "conf_thres": 0.4,
        "px2cnt": 0.8, "focal_px": 1280.0,
        "kp_far": 0.5, "kp_near": 0.2, "deadzone_px": 1.5,
        "pre_delay_s": 0.0, "adaptive_predelay": 0.0,
        "lead_extra_s": 0.0, "lead_min_speed": 150.0, "lead_max_s": 0.055,
        "max_lead_px": 200.0, "kf_max_speed": 2200.0,
        "humanize": 0.0, "recoil_on": 0.0, "auto_gain": 0.0,
        "lock_gate_px": 90.0, "miss_frames": 30.0, "acquire_confirm_frames": 0.0,
        "switch_same_px": 25.0, "switch_margin_px": 0.0,
        "aim_part": "head", "head_fallback": "prior", "aim_y_bias": 0.0,
        "head_anchor_ratio": 0.13, "chest_anchor_ratio": 0.30,
        "enable_body": True, "enable_friendly_veto": True, "enable_ignore_down": True,
        "prone_guard": 0.0, "prone_hw": 0.8, "min_box_px": 8.0,
        "far_chest_h": 0.0, "miss_ratio": 0.0, "reticle_gain": 0.0,
        "fire_cd_s": 0.105, "fire_hold_s": 0.020,
        "class_roles": {"critical": [1], "body": [0], "friendly": [2], "ignore": [3]},
    }


# ---------------------------------------------------------------------- gate 1
def test_gate1_step_response(cfg):
    """200 px step: overshoot < 3 %, settle < 110 ms, steady error < 1.5 px."""
    rig = Rig(cfg, (200.0, 0.0))
    errors = []
    peak = 0.0
    settle_ms = None
    for i in range(60):
        ex, _, _ = rig.step()
        errors.append(rig.error())
        peak = max(peak, rig.cursor[0])
        if settle_ms is None and abs(rig.target[0] - rig.cursor[0]) < 1.5:
            settle_ms = (i + 1) * 10.0
    overshoot = max(0.0, (peak - 200.0) / 200.0)
    steady = sum(errors[-5:]) / 5.0
    assert overshoot < 0.03, f"overshoot {overshoot:.3%}"
    assert settle_ms is not None and settle_ms < 110.0, f"settle {settle_ms} ms"
    assert steady < 1.5, f"steady {steady:.2f} px"


# ---------------------------------------------------------------------- gate 2
def test_gate2_tracking_moving_target(cfg):
    """±280 px/s sinusoid: mean tracking error stays inside a few pixels."""
    amp, omega = 280.0 / math.pi, math.pi          # peak speed = amp*omega = 280 px/s
    rig = Rig(cfg, (0.0, 0.0))
    errs = []
    for i in range(300):
        t = i / rig.hz
        rig.target[0] = amp * math.sin(omega * t)
        rig.target[1] = 0.0
        rig.step()
        if i > 50:
            errs.append(rig.error())
    mean_err = sum(errs) / len(errs)
    assert mean_err < 8.0, f"mean tracking error {mean_err:.2f} px"


# ---------------------------------------------------------------------- gate 3
def test_gate3_head_dropout_holds_prior(cfg):
    """Losing the head for a few frames must not slam the aim down to the chest."""
    rig = Rig(cfg, (0.0, 0.0))
    for _ in range(5):
        rig.step()
    ys = []
    for _ in range(3):
        _, _, sel = rig.step(with_head=False)
        assert sel.target is not None
        ys.append(sel.target.aim_y)
    body_top = rig.aim_roi()[1] + 60.0 - 80.0
    prior = body_top + 0.13 * 160.0
    chest = body_top + 0.30 * 160.0
    for y in ys:
        assert abs(y - prior) < abs(y - chest), f"aim drifted towards chest: {ys}"


# ---------------------------------------------------------------------- gate 4
def test_gate4_friendly_veto_blocks_fire(cfg):
    """A friendly box over the crosshair blocks fire on that frame, 100 % of the time."""
    rig = Rig(cfg, (0.0, 0.0))
    fire = FireController()
    fired = 0
    frames = 20
    for i in range(frames):
        dets = [det(240, 320, 80, 160, 0), det(240, 240, 60, 80, 2)]
        sel = rig.selector.select(np.asarray(dets, np.float32), rig.cfg,
                                  ref_xy=(240.0, 240.0))
        want = fire.wants_fire(2.0, 2.0, 40.0, i * 0.01,
                               veto=sel.friendly_veto_active, cfg=dict(cfg, auto_fire=True))
        if want:
            fired += 1
            fire.press(i * 0.01, cfg)
    assert fired == 0


def test_gate4b_downed_switches_in_one_frame(cfg):
    """A locked body reported as downed releases the lock immediately."""
    rig = Rig(cfg, (0.0, 0.0))
    rig.step()
    assert rig.selector.has_lock
    ax, ay = rig.aim_roi()
    dets = [det(ax + 1.0, ay + 60.0, 80.0, 160.0, 3),
            det(ax + 200.0, ay + 60.0, 70.0, 150.0, 0)]
    sel = rig.selector.select(np.asarray(dets, np.float32), rig.cfg, ref_xy=(240.0, 240.0))
    assert sel.target is not None
    assert sel.target.aim_x > 240.0 + 80.0


# ---------------------------------------------------------------------- gate 5
def test_gate5_recoil_total_dose(cfg):
    """One shot delivers recoil_px*(1-recover) of downward compensation, then stops."""
    rec = RecoilCompensator()
    c = dict(cfg, recoil_on=1.0, recoil_px=18.0, recoil_h_px=0.0, recoil_ms=70.0,
             recoil_recover=0.1)
    rec.on_shot(0.0, c)
    total = 0.0
    for t_ms in range(0, 140, 1):
        total += rec.compensation(t_ms / 1000.0, c)[1]
    assert total == pytest.approx(18.0 * 0.9, rel=0.05)
    assert rec.compensation(0.5, c) == (0.0, 0.0)


def test_gate5b_recoil_shapes_follow_shot_count(cfg):
    """Two shots inside the window compensate roughly twice one shot."""
    def dose(n):
        rec = RecoilCompensator()
        c = dict(cfg, recoil_on=1.0, recoil_px=10.0, recoil_h_px=0.0, recoil_ms=120.0,
                 recoil_recover=0.0)
        for i in range(n):
            rec.on_shot(i * 0.02, c)
        return sum(rec.compensation(t / 1000.0, c)[1] for t in range(0, 200, 1))
    one, two = dose(1), dose(2)
    assert two > one * 1.7


# ---------------------------------------------------------------------- gate 6
def test_gate6_calibration_recovers_px2cnt(cfg):
    """The calibration probe must report the px/count the plant actually uses."""
    from rkaim.board.hid import Calibrator

    true_px2cnt = 0.8
    probe = 180
    calib = Calibrator(probe_counts=probe)
    calib.request()

    class Mouse:
        def __init__(self):
            self.moves = []

        def move(self, dx, dy, buttons=0):
            self.moves.append((dx, dy))

    mouse = Mouse()
    aim = [240.0, 240.0]
    now = 0.0
    result = None
    # wait stage -> out stage issues +probe; the world slides left by probe*px2cnt
    for _ in range(200):
        now += 0.01
        value = calib.observe(tuple(aim), now, mouse)
        if calib.stage == "out":
            aim[0] = 240.0 - probe * true_px2cnt
        if value is not None:
            result = value
            break
    assert result is not None
    assert result == pytest.approx(true_px2cnt, rel=0.02)
    assert mouse.moves[0][0] == probe and mouse.moves[1][0] == -probe
