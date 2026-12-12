"""Aim layer: geometry, human planner, target selection, control primitives."""
from __future__ import annotations

import math

import numpy as np
import pytest

from rkaim.aim import TacticalSelector, TrajectoryController
from rkaim.aim import geometry as geo
from rkaim.aim.controller import RecoilCompensator
from rkaim.aim.human import ENGAGE_PX, HumanAimPlanner, simulate


def det(cx, cy, w, h, cls, conf=0.9):
    """[x1,y1,x2,y2,conf,cls] as produced by the detector."""
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, conf, float(cls)]



# --------------------------------------------------------------------- geometry
def test_eff_px_is_symmetric_and_linear_near_axis():
    assert geo.eff_px(0.0) == 0.0
    assert geo.eff_px(10.0) == pytest.approx(-geo.eff_px(-10.0))
    assert geo.eff_px(10.0) == pytest.approx(10.0, rel=2e-3)


def test_px_counts_roundtrip():
    px2cnt = 0.8
    for px in (1.0, 20.0, 120.0, 400.0):
        counts = geo.px_to_counts(px, px2cnt)
        assert geo.counts_to_px(counts, px2cnt) == pytest.approx(px, abs=1e-6)


def test_roi_region_is_centred():
    region = geo.roi_region(2560, 1440, 480)
    assert region["width"] == region["height"] == 480
    assert region["left"] + region["width"] / 2 == 2560 / 2
    assert region["top"] + region["height"] / 2 == 1440 / 2


def test_physical_radius_in_pixels():
    # 27" 16:9 at 2560 px wide -> 3 cm is ~128 px
    px = geo.radius_px(3.0, 27.0, (16, 9), 2560)
    assert 110 < px < 145


# ----------------------------------------------------------------------- human
def test_human_flick_duration_and_endpoint():
    planner = HumanAimPlanner(intensity=0.25)
    assert planner.begin(180.0, -120.0, now=0.0)
    path = [planner.step(t / 200.0) for t in range(1, 60)]
    end = path[-1]
    assert end[0] == pytest.approx(180.0, abs=1e-6)
    assert end[1] == pytest.approx(-120.0, abs=1e-6)
    # duration inside the documented 55-95 ms band (scaled by intensity)
    assert 0.03 <= planner.stats()["dur_ms"] / 1000.0 <= 0.11


def test_human_ignores_small_moves():
    planner = HumanAimPlanner(intensity=0.6)
    assert not planner.begin(ENGAGE_PX * 0.5, 0.0, now=0.0)


def test_human_simulate_is_monotone_in_x():
    path = simulate(200.0, 0.0, intensity=0.6, steps=40)
    xs = [p[0] for p in path]
    assert xs[-1] == pytest.approx(200.0, abs=1e-6)
    assert all(b >= a - 2.0 for a, b in zip(xs, xs[1:]))


# -------------------------------------------------------------------- selector
def select(selector, cfg, dets, ref=(240.0, 240.0), lock=None):
    return selector.select(np.asarray(dets, dtype=np.float32), cfg, ref_xy=ref, lock_roi=lock)


def test_selector_pairs_head_to_body_and_aims_at_head(cfg):
    sel = TacticalSelector(center=240.0)
    dets = [det(240, 300, 80, 160, 0), det(240, 225, 24, 26, 1)]
    res = select(sel, dict(cfg, acquire_confirm_frames=0.0), dets)
    assert res.target is not None and res.target.anchor_kind == "head"
    assert res.target.aim_y == pytest.approx(225.0, abs=1.0)


def test_selector_drops_head_down_to_prior_not_chest(cfg):
    sel = TacticalSelector(center=240.0)
    cfg0 = dict(cfg, acquire_confirm_frames=0.0)
    select(sel, cfg0, [det(240, 300, 80, 160, 0), det(240, 225, 24, 26, 1)])
    res = select(sel, cfg0, [det(240, 300, 80, 160, 0)])
    assert res.target is not None
    assert res.target.anchor_kind == "head_prior"
    chest_y = 300 - 80 + 0.30 * 160          # y1 + chest_ratio*h
    prior_y = 300 - 80 + 0.13 * 160
    assert abs(res.target.aim_y - prior_y) < abs(res.target.aim_y - chest_y)


def test_selector_friendly_veto(cfg):
    sel = TacticalSelector(center=240.0, friendly_margin_px=12.0)
    dets = [det(240, 300, 80, 160, 0), det(244, 238, 40, 60, 2)]
    res = select(sel, dict(cfg, acquire_confirm_frames=0.0), dets)
    assert res.friendly_veto_active is True


def test_selector_veto_can_be_disabled(cfg):
    sel = TacticalSelector(center=240.0)
    dets = [det(240, 300, 80, 160, 0), det(244, 238, 40, 60, 2)]
    res = select(sel, dict(cfg, enable_friendly_veto=False, acquire_confirm_frames=0.0), dets)
    assert res.friendly_veto_active is False


def test_selector_downed_unlocks_in_one_frame(cfg):
    sel = TacticalSelector(center=240.0)
    cfg0 = dict(cfg, acquire_confirm_frames=0.0)
    first = select(sel, cfg0, [det(240, 300, 80, 160, 0)])
    assert first.has_lock
    # same body box now reported as `ignore` (class 3): lock must drop and re-acquire elsewhere
    res = select(sel, cfg0, [det(240, 300, 80, 160, 3), det(400, 300, 60, 140, 0)])
    assert res.target is not None
    assert res.target.aim_x > 300


def test_selector_keeps_lock_between_two_equidistant_targets(cfg):
    sel = TacticalSelector(center=240.0)
    cfg0 = dict(cfg, acquire_confirm_frames=0.0, lock_gate_px=60.0)
    left = det(180, 300, 60, 140, 0)
    right = det(300, 300, 60, 140, 0)
    first = select(sel, cfg0, [left, right])
    assert first.target is not None
    first_x = first.target.aim_x
    for _ in range(12):
        res = select(sel, cfg0, [left, right], ref=(240.0, 240.0))
        assert res.target is not None
        assert res.target.aim_x == pytest.approx(first_x, abs=2.0)


def test_selector_prone_guard_filters_flat_bodies(cfg):
    sel = TacticalSelector(center=240.0)
    flat = det(240, 300, 160, 40, 0)          # h/w = 0.25 -> prone
    res = select(sel, dict(cfg, prone_guard=1.0, acquire_confirm_frames=0.0), [flat])
    assert res.target is None


def test_selector_ignores_low_confidence_and_tiny_boxes(cfg):
    sel = TacticalSelector(center=240.0)
    dets = [det(240, 300, 80, 160, 0, conf=0.2), det(240, 300, 4, 4, 0, conf=0.9)]
    res = select(sel, dict(cfg, acquire_confirm_frames=0.0), dets)
    assert res.target is None


# ------------------------------------------------------------------ controller
def test_controller_deadzone_produces_no_output(cfg):
    ctrl = TrajectoryController(center=240.0)
    target = type("T", (), {"aim_x": 241.0, "aim_y": 240.0, "anchor_kind": "head",
                            "box_w": 40.0, "box_h": 40.0})()
    cx, cy, obs, now, _ = ctrl.compute_counts(target, False, dict(cfg, humanize=0.0), 0.0, 0.01)
    assert (cx, cy) == (0, 0)


def test_controller_reduces_error_and_respects_step_cap(cfg):
    from rkaim.aim.controller import MAX_STEP_COUNTS
    ctrl = TrajectoryController(center=240.0)
    target = type("T", (), {"aim_x": 440.0, "aim_y": 240.0, "anchor_kind": "head",
                            "box_w": 40.0, "box_h": 40.0})()
    cx, cy, obs, now, _ = ctrl.compute_counts(target, False, dict(cfg, humanize=0.0), 0.0, 0.01)
    assert 0 < cx <= MAX_STEP_COUNTS
    assert cy == 0
    # an absurd error must be clipped, not turned into one giant report
    far = type("T", (), {"aim_x": 4000.0, "aim_y": 240.0, "anchor_kind": "head",
                         "box_w": 40.0, "box_h": 40.0})()
    ctrl2 = TrajectoryController(center=240.0)
    cx2, _, _, _, _ = ctrl2.compute_counts(far, False, dict(cfg, humanize=0.0), 0.0, 0.01)
    assert cx2 == MAX_STEP_COUNTS


def test_recoil_feedforward_shoots_down_and_decays(cfg):
    rec = RecoilCompensator()
    c = dict(cfg, recoil_on=1.0, recoil_px=18.0, recoil_h_px=0.0, recoil_ms=70.0,
             recoil_recover=0.1)
    assert rec.compensation(0.0, c) == (0.0, 0.0)
    rec.on_shot(0.0, c)
    dx, dy = rec.compensation(0.010, c)
    assert dy > 0 and dx == 0.0
    assert rec.active(0.010, c)
    total = sum(rec.compensation(t / 1000.0, c)[1] for t in range(0, 70, 5))
    assert total == pytest.approx(18.0 * 0.9, rel=0.15)
    assert rec.compensation(0.200, c) == (0.0, 0.0)
