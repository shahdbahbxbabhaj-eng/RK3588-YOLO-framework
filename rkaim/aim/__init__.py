"""Aim layer: pure numpy, no IO, no device access.

Import surface:

    from rkaim.aim import TacticalSelector, TrajectoryController, geometry

Everything here can be unit-tested without a board, a screen or a mouse.
"""
from .controller import TrajectoryController, RecoilCompensator, WorldKalman2D
from .human import HumanAimPlanner
from .selector import SelectionResult, TacticalSelector

__all__ = [
    "TacticalSelector", "SelectionResult",
    "TrajectoryController", "RecoilCompensator", "WorldKalman2D",
    "HumanAimPlanner",
]
