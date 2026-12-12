"""Human-like aim trajectory: minimum-jerk path with arc, overshoot and tremor.

Used when `humanize > 0` and the remaining error is large enough to be a "flick"
rather than a tracking correction.  The planner emits an absolute offset from the
start point; the controller converts successive offsets into HID counts.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

ENGAGE_PX = 26.0          # below this the servo does the work, the planner stays idle
DURATION_S = (0.055, 0.095)
TREMOR_HZ = (8.0, 12.0)
TREMOR_PX = (0.25, 0.9)
OVERSHOOT_MAX = 0.01      # of the travelled distance


def min_jerk(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (10.0 - 15.0 * u + 6.0 * u * u)


@dataclass
class _Plan:
    t0: float
    dur: float
    dx: float
    dy: float
    arc: float
    overshoot: float
    tremor_hz: float
    tremor_amp: float
    phase: float
    done: bool = False


class HumanAimPlanner:
    """Minimum-jerk flick with lateral arc, small overshoot and 8-12 Hz tremor."""

    def __init__(self, intensity: float = 0.0, rng: random.Random | None = None) -> None:
        self.intensity = max(0.0, min(1.0, float(intensity)))
        self._rng = rng or random.Random(0xC0FFEE)
        self._plan: _Plan | None = None

    # ------------------------------------------------------------------ control
    def set_intensity(self, value: float) -> None:
        self.intensity = max(0.0, min(1.0, float(value)))

    def active(self, now: float) -> bool:
        return self._plan is not None and not self._plan.done and now >= self._plan.t0

    def cancel(self) -> None:
        self._plan = None

    def reset(self) -> None:
        self._plan = None

    # ---------------------------------------------------------------- planning
    def begin(self, ex: float, ey: float, now: float, intensity: float | None = None) -> bool:
        """Start a flick towards (ex, ey). Returns False when the move is too small."""
        k = self.intensity if intensity is None else max(0.0, min(1.0, float(intensity)))
        dist = math.hypot(ex, ey)
        if k <= 0.0 or dist < ENGAGE_PX:
            return False
        lo, hi = DURATION_S
        dur = (lo + (hi - lo) * self._rng.random()) * (0.85 + 0.3 * k)
        # lateral arc: perpendicular offset, proportional to distance and intensity
        arc = dist * (0.03 + 0.05 * k) * (1.0 if self._rng.random() < 0.5 else -1.0)
        overshoot = dist * OVERSHOOT_MAX * k * self._rng.random()
        t_lo, t_hi = TREMOR_HZ
        self._plan = _Plan(
            t0=float(now), dur=max(0.02, dur), dx=float(ex), dy=float(ey),
            arc=arc, overshoot=overshoot,
            tremor_hz=t_lo + (t_hi - t_lo) * self._rng.random(),
            tremor_amp=(TREMOR_PX[0] + (TREMOR_PX[1] - TREMOR_PX[0]) * self._rng.random()) * k,
            phase=self._rng.random() * math.tau,
        )
        return True

    def _point(self, plan: _Plan, u: float) -> tuple[float, float]:
        s = min_jerk(u)
        # overshoot blends in near the end and settles back to the target
        over = plan.overshoot * math.sin(math.pi * min(1.0, u * 1.15)) if u < 0.99 else 0.0
        scale = (s + over / max(1e-6, math.hypot(plan.dx, plan.dy))) if u < 1.0 else 1.0
        x = plan.dx * scale
        y = plan.dy * scale
        # arc: peak at u=0.5, zero at both ends
        norm = math.hypot(plan.dx, plan.dy)
        if norm > 1e-6:
            nx, ny = -plan.dy / norm, plan.dx / norm
            bend = plan.arc * math.sin(math.pi * u)
            x += nx * bend
            y += ny * bend
        return x, y

    # --------------------------------------------------------------- execution
    def step(self, now: float) -> tuple[float, float]:
        """Absolute offset from the start point, in pixels (y down)."""
        plan = self._plan
        if plan is None:
            return 0.0, 0.0
        if now < plan.t0:
            return 0.0, 0.0
        u = (now - plan.t0) / plan.dur
        if u >= 1.0:
            plan.done = True
            return plan.dx, plan.dy
        x, y = self._point(plan, u)
        trem = plan.tremor_amp * math.sin(math.tau * plan.tremor_hz * (now - plan.t0) + plan.phase)
        norm = math.hypot(plan.dx, plan.dy)
        if norm > 1e-6:
            x += -plan.dy / norm * trem
            y += plan.dx / norm * trem
        return x, y

    def remaining(self) -> tuple[float, float]:
        plan = self._plan
        if plan is None or plan.done:
            return 0.0, 0.0
        return plan.dx, plan.dy

    def stats(self) -> dict:
        plan = self._plan
        if plan is None:
            return {"active": False}
        return {
            "active": not plan.done,
            "dur_ms": round(plan.dur * 1000.0, 1),
            "dist_px": round(math.hypot(plan.dx, plan.dy), 1),
            "arc_px": round(plan.arc, 2),
            "overshoot_px": round(plan.overshoot, 2),
        }


def simulate(dx: float, dy: float, hz: float = 100.0, intensity: float = 0.6,
             steps: int | None = None) -> list[tuple[float, float]]:
    """Open-loop trace of one flick, for tests and tuning curves."""
    planner = HumanAimPlanner(intensity=intensity, rng=random.Random(7))
    planner.begin(dx, dy, 0.0)
    out: list[tuple[float, float]] = []
    n = steps if steps is not None else int(0.2 * hz)
    for i in range(n):
        out.append(planner.step(i / hz))
    return out
