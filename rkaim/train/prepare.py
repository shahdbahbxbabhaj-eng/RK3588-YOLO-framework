"""Dataset intake: sniff four common layouts, audit, clean and split.

The source directory is never modified.  Everything is written under the target
directory, and empty label files are kept on purpose: they are the hard negatives
that suppress HUD/UI false positives.
"""
from __future__ import annotations

import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
SPLIT_RATIO = (0.8, 0.1, 0.1)


@dataclass
class Audit:
    layout: str = "unknown"
    images: int = 0
    labels: int = 0
    empty_labels: int = 0
    missing_labels: int = 0
    classes: dict = field(default_factory=dict)
    box_widths: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    @property
    def hard_negative_ratio(self) -> float:
        return (self.empty_labels / self.labels) if self.labels else 0.0

    def summary(self) -> dict:
        widths = sorted(self.box_widths)
        median = widths[len(widths) // 2] if widths else 0.0
        return {
            "layout": self.layout,
            "images": self.images,
            "labels": self.labels,
            "empty_labels": self.empty_labels,
            "hard_negative_ratio": round(self.hard_negative_ratio, 4),
            "missing_labels": self.missing_labels,
            "classes": dict(sorted(self.classes.items())),
            "median_box_width": round(median, 4),   # normalised 0..1, as stored in the label
            "errors": self.errors[:10],
        }


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXT


def _find_label(img: Path, root: Path) -> Optional[Path]:
    """labels/ next to the image, labels/ under the dataset root, or the same folder."""
    for base in (img.parent, img.parent.parent / "labels", root / "labels", root / "train" / "labels"):
        cand = base / (img.stem + ".txt")
        if cand.exists():
            return cand
    return None


def sniff(root: Path | str) -> tuple[str, list[tuple[Path, Optional[Path]]]]:
    root = Path(root)
    images = sorted(p for p in root.rglob("*") if p.is_file() and _is_image(p))
    pairs = [(img, _find_label(img, root)) for img in images]
    if not images:
        return "empty", []
    names = {p.name for p in root.iterdir() if p.is_dir()}
    if {"train", "val"} & names:
        return "split", pairs
    if (root / "obj_train_data").is_dir():
        return "detect_labels", pairs
    if (root / "images").is_dir() and (root / "labels").is_dir():
        return "images_labels", pairs
    return "flat", pairs


def audit(root: Path | str, max_scan: int = 0) -> Audit:
    root = Path(root)
    layout, pairs = sniff(root)
    rep = Audit(layout=layout, images=len(pairs))
    for idx, (img, lbl) in enumerate(pairs):
        if max_scan and idx >= max_scan:
            break
        if lbl is None:
            rep.missing_labels += 1
            continue
        rep.labels += 1
        try:
            lines = [ln for ln in lbl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            rep.errors.append(f"unreadable label: {lbl}")
            continue
        if not lines:
            rep.empty_labels += 1
            continue
        for ln in lines:
            parts = ln.split()
            if len(parts) < 5:
                rep.errors.append(f"short line in {lbl.name}: {ln!r}")
                continue
            try:
                cls = int(float(parts[0]))
                w = float(parts[3])
            except ValueError:
                rep.errors.append(f"bad numbers in {lbl.name}: {ln!r}")
                continue
            if not (0.0 < w <= 1.0):
                rep.errors.append(f"width out of range in {lbl.name}: {w}")
                continue
            rep.classes[cls] = rep.classes.get(cls, 0) + 1
            rep.box_widths.append(w)
    return rep


def _split(items: list, ratio: tuple[float, float, float], seed: int = 0):
    rnd = random.Random(seed)
    items = list(items)
    rnd.shuffle(items)
    n = len(items)
    n_train = int(n * ratio[0])
    n_val = int(n * ratio[1])
    return items[:n_train], items[n_train:n_train + n_val], items[n_train + n_val:]


def _link_or_copy(src: Path, dst: Path) -> None:
    """Hard-link when the filesystem allows it, copy otherwise."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        import os
        os.link(src, dst)
        return
    except OSError:
        pass
    shutil.copy2(src, dst)


def prepare(root: Path | str, out: Path | str, names: Iterable[str] | None = None,
            ratio: tuple[float, float, float] = SPLIT_RATIO, seed: int = 0) -> dict:
    """Build a normalised dataset: images/ + labels/ + data.yaml, split 8:1:1."""
    root, out = Path(root), Path(out)
    layout, pairs = sniff(root)
    if not pairs:
        raise FileNotFoundError(f"no images under {root}")
    names = list(names or [])
    splits = dict(zip(("train", "val", "test"), _split(pairs, ratio, seed)))
    written = {"train": 0, "val": 0, "test": 0}
    for part, items in splits.items():
        for img, lbl in items:
            dst_img = out / "images" / part / img.name
            dst_img.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(img, dst_img)
            dst_lbl = out / "labels" / part / (img.stem + ".txt")
            dst_lbl.parent.mkdir(parents=True, exist_ok=True)
            if lbl is not None:
                shutil.copy2(lbl, dst_lbl)
            else:
                dst_lbl.write_text("", encoding="utf-8")
            written[part] += 1
    if not names:
        names = [f"class{i}" for i in range(1 + max((audit(root, 2000).classes or {0: 1}).keys()))]
    yaml_path = out / "data.yaml"
    lines = [f"path: {out.as_posix()}", "train: images/train", "val: images/val",
             f"nc: {len(names)}", "names:"]
    lines += [f"  - {n}" for n in names]
    yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"layout": layout, "out": str(out), "counts": written, "data_yaml": str(yaml_path)}
