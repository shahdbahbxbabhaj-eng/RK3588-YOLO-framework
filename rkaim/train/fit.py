"""Training: thin wrapper over Ultralytics.

This module is the AGPL boundary of the repository (see NOTICE).  It is an
optional extra (`pip install -e .[train]`) and never imported by the runtime.
"""
from __future__ import annotations

from pathlib import Path


def train(data: str | Path, imgsz: int = 416, epochs: int = 80, batch: int = 16,
          device: str | int = 0, model: str = "yolo11n.pt", project: str | Path = "runs",
          name: str = "train", workers: int = 8, patience: int = 30,
          resume: bool = False) -> Path:
    """Run one Ultralytics training job and return the best checkpoint path."""
    try:
        from ultralytics import YOLO
    except Exception as exc:  # pragma: no cover - optional dependency
        raise RuntimeError("ultralytics is not installed: pip install -e .[train]") from exc

    yolo = YOLO(str(model))
    yolo.train(data=str(data), imgsz=int(imgsz), epochs=int(epochs), batch=int(batch),
               device=device, project=str(project), name=str(name), workers=int(workers),
               patience=int(patience), resume=bool(resume), exist_ok=True)
    best = Path(project) / name / "weights" / "best.pt"
    if not best.exists():
        raise RuntimeError(f"training finished but {best} is missing")
    return best
