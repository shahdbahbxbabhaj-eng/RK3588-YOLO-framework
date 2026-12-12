"""Shared fixtures: synthetic detections and a closed-loop plant.

The plant is the part that makes the control chain testable without hardware:
a target fixed in world coordinates, a cursor that accumulates HID counts, and a
camera that reports the target's position inside the ROI.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from rkaim import model as model_mod
from rkaim.aim import TacticalSelector, TrajectoryController
from rkaim.aim import geometry as geo

REPO = Path(__file__).resolve().parents[1]
MODELS = REPO / "models"


def det(cx: float, cy: float, w: float, h: float, cls: int, conf: float = 0.9) -> list[float]:
    """One detection row in the documented [x1,y1,x2,y2,conf,cls] format."""
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, conf, float(cls)]


@pytest.fixture
def cfg() -> dict:
    state = {
        "enabled": True, "auto_fire": False,
        "roi_px": 480.0, "fov_radius": 400.0, "conf_thres": 0.4,
        "px2cnt": 0.8, "focal_px": 1280.0,
        "kp_far": 0.5, "kp_near": 0.15, "deadzone_px": 1.5,
        "pre_delay_s": 0.0, "adaptive_predelay": 1.0,
        "lead_extra_s": 0.0, "lead_min_speed": 150.0, "lead_max_s": 0.055,
        "max_lead_px": 120.0, "kf_max_speed": 2200.0,
        "humanize": 0.0, "recoil_on": 0.0, "auto_gain": 0.0,
        "lock_gate_px": 50.0, "miss_frames": 30.0, "acquire_confirm_frames": 2.0,
        "switch_same_px": 25.0, "switch_margin_px": 0.0,
        "aim_part": "head", "head_fallback": "prior", "aim_y_bias": 0.0,
        "head_anchor_ratio": 0.13, "chest_anchor_ratio": 0.30,
        "enable_body": True, "enable_friendly_veto": True, "enable_ignore_down": True,
        "prone_guard": 0.0, "prone_hw": 0.8, "min_box_px": 8.0,
        "far_chest_h": 0.0, "miss_ratio": 0.0,
        "reticle_gain": 0.0, "reticle_on": 0.0,
        "class_roles": {"critical": [1], "body": [0], "friendly": [2], "ignore": [3]},
    }
    return state


@dataclass
class Plant:
    """Cursor + fixed world target, exposed as ROI-space detections."""

    center: float
    target_world: tuple[float, float]
    px2cnt: float = 0.8
    focal: float = 1280.0
    cursor: list = None

    def __post_init__(self):
        self.cursor = [0.0, 0.0]

    def aim_roi(self) -> tuple[float, float]:
        return (self.center + self.target_world[0] - self.cursor[0],
                self.center + self.target_world[1] - self.cursor[1])

    def detections(self, box=40.0) -> np.ndarray:
        ax, ay = self.aim_roi()
        return np.asarray([det(ax, ay, box, box, 0)], dtype=np.float32)

    def apply(self, cnt_x: int, cnt_y: int) -> None:
        self.cursor[0] += geo.counts_to_px(cnt_x, self.px2cnt, self.focal)
        self.cursor[1] += geo.counts_to_px(cnt_y, self.px2cnt, self.focal)

    def error(self) -> float:
        return abs(self.target_world[0] - self.cursor[0]) + abs(self.target_world[1] - self.cursor[1])


@pytest.fixture
def plant() -> Plant:
    return Plant(center=240.0, target_world=(200.0, 0.0))


@pytest.fixture
def rig(cfg):
    """Selector + controller wired to a 480 px ROI."""
    center = float(cfg["roi_px"]) / 2.0
    return TacticalSelector(center=center, lock_gate_px=cfg["lock_gate_px"]), TrajectoryController(center=center)


@pytest.fixture(scope="session")
def delta_info():
    directory = MODELS / "delta_416"
    if not (directory / "meta.json").exists():
        pytest.skip("bundled model missing")
    return model_mod.load_meta(directory)


def run_loop(selector, controller, cfg, plant: Plant, frames: int, hz: float = 100.0):
    """Drive N control cycles; returns the error trajectory in pixels."""
    errors = []
    t = 0.0
    for _ in range(frames):
        t += 1.0 / hz
        dets = plant.detections()
        ref, lock = controller.aim_context(0.0, cfg)
        sel = selector.select(dets, cfg, ref_xy=ref, lock_roi=lock)
        cx, cy, obs, now_err, _ = controller.compute_counts(sel.target, sel.switched, cfg, 0.0, t)
        plant.apply(cx, cy)
        controller.record_sent(cx, cy, t, cfg)
        errors.append(plant.error())
    return errors
