"""Model directory convention, output-layout detection and post-processing.

Everything about *model formats* lives here; everything about *devices* lives in
`board/npu.py`.  A model directory is self-contained:

    models/<name>/model.rknn     (or model.onnx when not compiled yet)
    models/<name>/meta.json      (nc / names / imgsz / layout / roles / sha256)

`meta.layout` is the single switch that decides how raw tensors become boxes:

    split9   nine tensors: [box_8, cls_8, sum_8, box_16, cls_16, sum_16, box_32, cls_32, sum_32]
    decoded2 two tensors : boxes[1,4,N] (cx,cy,w,h in pixels) + scores[1,nc,N] (sigmoided)
    raw1     one tensor  : [1, 4+nc, N]  -- rewritten to split9 at import time, never at runtime
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

LAYOUTS = ("split9", "decoded2", "raw1")
MODEL_FILES = ("model.rknn", "model.onnx", "model.pt")
DEFAULT_NAME_FILE = "_default.txt"
MIN_BOX_PX = 8.0

# Class-name keywords, checked in order.  First hit wins; unmatched -> body.
ROLE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("critical", ("head", "tou", "头", "hs", "critical")),
    ("friendly", ("friendly", "team", "ally", "friend", "dui", "友", "npc", "hostage", "civil")),
    ("ignore", ("down", "dead", "corpse", "dao", "tui", "倒", "ragdoll", "drop")),
    ("body", ("enemy", "diren", "player", "person", "human", "敌", "bot", "soldier",
              "body", "bing", "chan", "dummy", "range", "target")),
)


# --------------------------------------------------------------------- meta io
@dataclass
class ModelInfo:
    name: str
    directory: Path
    imgsz: int
    nc: int
    names: list[str]
    layout: str
    roles: dict[str, list[int]] = field(default_factory=dict)
    outputs: list[Any] = field(default_factory=list)
    sha256: str = ""
    bytes: int = 0
    source: str = ""

    @property
    def model_path(self) -> Path:
        for fname in MODEL_FILES:
            candidate = self.directory / fname
            if candidate.exists():
                return candidate
        return self.directory / MODEL_FILES[0]

    @property
    def needs_compile(self) -> bool:
        return self.model_path.suffix.lower() != ".rknn"

    def role_of(self, class_id: int) -> str:
        for role, ids in self.roles.items():
            if int(class_id) in ids:
                return role
        return "unmapped"


def load_meta(model_dir: Path | str) -> ModelInfo:
    directory = Path(model_dir)
    meta_path = directory / "meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"missing {meta_path} (run `rkaim model import`)")
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    roles = raw.get("roles") or infer_roles(raw.get("names") or [])
    info = ModelInfo(
        name=raw.get("name") or directory.name,
        directory=directory,
        imgsz=int(raw.get("imgsz", 416)),
        nc=int(raw.get("nc", len(raw.get("names") or [1]))),
        names=list(raw.get("names") or [f"c{i}" for i in range(int(raw.get("nc", 1)))]),
        layout=str(raw.get("layout", "split9")),
        roles={k: list(v) for k, v in roles.items()},
        outputs=raw.get("outputs") or [],
        sha256=raw.get("sha256", ""),
        bytes=int(raw.get("bytes", 0)),
        source=raw.get("source", ""),
    )
    if info.layout not in LAYOUTS:
        raise ValueError(f"{meta_path}: unknown layout {info.layout!r}")
    return info


def write_meta(info: ModelInfo) -> Path:
    payload = {
        "name": info.name,
        "imgsz": info.imgsz,
        "nc": info.nc,
        "names": info.names,
        "layout": info.layout,
        "outputs": info.outputs,
        "roles": info.roles,
        "sha256": info.sha256 or (sha256_of(info.model_path) if info.model_path.exists() else ""),
        "bytes": info.bytes or (info.model_path.stat().st_size if info.model_path.exists() else 0),
        "source": info.source,
    }
    path = info.directory / "meta.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


# ------------------------------------------------------------------ discovery
def list_models(models_root: Path | str) -> list[ModelInfo]:
    root = Path(models_root)
    if not root.is_dir():
        return []
    out = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "meta.json").exists():
            try:
                out.append(load_meta(child))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
    return out


def read_default_name(models_root: Path | str) -> str:
    root = Path(models_root)
    pointer = root / DEFAULT_NAME_FILE
    if pointer.exists():
        name = pointer.read_text(encoding="utf-8").strip()
        if name:
            return name
    profiles = list_models(root)
    return profiles[0].name if profiles else ""


def write_default_name(models_root: Path | str, name: str) -> None:
    (Path(models_root) / DEFAULT_NAME_FILE).write_text(f"{name}\n", encoding="utf-8")


def resolve_model(models_root: Path | str, name: str | None = None) -> ModelInfo:
    root = Path(models_root)
    target = (name or read_default_name(root)).strip()
    if not target:
        raise FileNotFoundError(f"no model selected and no profiles under {root}")
    directory = root / target
    if not directory.is_dir():
        raise FileNotFoundError(f"no such profile: {target} (looked in {root})")
    return load_meta(directory)


# ------------------------------------------------------------------- patterns
def infer_roles(names: Sequence[str]) -> dict[str, list[int]]:
    """Guess the four tactical roles from class names; hand-editable afterwards."""
    roles: dict[str, list[int]] = {"critical": [], "body": [], "friendly": [], "ignore": []}
    for idx, raw in enumerate(names):
        key = str(raw).lower()
        for role, words in ROLE_RULES:
            if any(word in key for word in words):
                roles[role].append(idx)
                break
    if not roles["body"]:
        roles["body"] = [0]
    return roles


def detect_layout(shapes: Iterable[Sequence[int]]) -> str:
    """Map observed output shapes onto one of LAYOUTS."""
    dims = [tuple(int(d) for d in s) for s in shapes]
    if len(dims) == 9:
        return "split9"
    if len(dims) == 2:
        return "decoded2"
    if len(dims) == 1 and len(dims[0]) >= 2:
        return "raw1"
    raise ValueError(f"unsupported output arity: {dims}")


def expected_shapes(imgsz: int, nc: int, layout: str) -> list[Any]:
    """Shapes a model of this profile should produce (used by tests and `model inspect`)."""
    strides = (8, 16, 32)
    anchors = [math.ceil(imgsz / s) for s in strides]
    if layout == "split9":
        flat = []
        for a in anchors:
            flat += [[1, 64, a, a], [1, nc, a, a], [1, 1, a, a]]
        return flat
    total = sum(a * a for a in anchors)
    if layout == "decoded2":
        return [[1, 4, total], [1, nc, total]]
    return [[1, 4 + nc, total]]


# --------------------------------------------------------------- postprocess
def _softmax_dfl(box: np.ndarray) -> np.ndarray:
    """box: [4*16, H, W] -> distances [4, H, W] in stride units."""
    bins = box.shape[0] // 4
    b = box.reshape(4, bins, *box.shape[1:])
    b = b - b.max(axis=1, keepdims=True)
    e = np.exp(b)
    prob = e / np.maximum(e.sum(axis=1, keepdims=True), 1e-9)
    idx = np.arange(bins, dtype=np.float32).reshape(1, bins, 1, 1)
    return (prob * idx).sum(axis=1)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    if boxes.size == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = inter / np.maximum(union, 1e-9)
        order = rest[iou <= iou_thr]
    return keep


def postprocess_decoded2(boxes: np.ndarray, scores: np.ndarray, conf: float = 0.25,
                         iou: float = 0.45, min_box: float = MIN_BOX_PX) -> np.ndarray:
    """boxes [1,4,N] cx,cy,w,h in pixels + scores [1,nc,N] already sigmoided."""
    b = np.asarray(boxes, dtype=np.float32).reshape(4, -1).T
    s = np.asarray(scores, dtype=np.float32)
    if s.ndim == 3:
        s = s[0]
    class_id = s.argmax(axis=0)
    best = s.max(axis=0)
    keep = best >= conf
    if not keep.any():
        return np.zeros((0, 6), dtype=np.float32)
    b, best, class_id = b[keep], best[keep], class_id[keep]
    cx, cy, w, h = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    xyxy = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
    valid = (w >= min_box) & (h >= min_box)
    xyxy, best, class_id = xyxy[valid], best[valid], class_id[valid]
    if xyxy.shape[0] == 0:
        return np.zeros((0, 6), dtype=np.float32)
    keep_idx = _nms(_class_offset(xyxy, class_id), best, iou)
    xyxy, best, class_id = xyxy[keep_idx], best[keep_idx], class_id[keep_idx]
    return np.concatenate([xyxy, best[:, None], class_id[:, None].astype(np.float32)], axis=1)


def postprocess_split9(outputs: Sequence[np.ndarray], nc: int, imgsz: int,
                       conf: float = 0.25, iou: float = 0.45,
                       min_box: float = MIN_BOX_PX) -> np.ndarray:
    """Nine tensors per the documented order: [box, cls, sum] x stride{8,16,32}."""
    strides = (8, 16, 32)
    boxes_all, scores_all, cls_all = [], [], []
    for level, stride in enumerate(strides):
        try:
            box = np.asarray(outputs[level * 3], dtype=np.float32)[0]
            cls = np.asarray(outputs[level * 3 + 1], dtype=np.float32)[0]
        except (IndexError, ValueError):
            continue
        if box.size == 0 or cls.size == 0:
            continue
        dist = _softmax_dfl(box) * float(stride)
        gh, gw = dist.shape[1], dist.shape[2]
        yy, xx = np.meshgrid(np.arange(gh), np.arange(gw), indexing="ij")
        cx = (xx + 0.5) * stride
        cy = (yy + 0.5) * stride
        x1 = (cx - dist[0]).reshape(-1)
        y1 = (cy - dist[1]).reshape(-1)
        x2 = (cx + dist[2]).reshape(-1)
        y2 = (cy + dist[3]).reshape(-1)
        cls_flat = cls.reshape(cls.shape[0], -1)
        if cls_flat.shape[0] != nc and cls_flat.shape[0] < nc:
            continue
        best = cls_flat.max(axis=0)
        cid = cls_flat.argmax(axis=0)
        mask = best >= conf
        if not mask.any():
            continue
        boxes_all.append(np.stack([x1[mask], y1[mask], x2[mask], y2[mask]], axis=1))
        scores_all.append(best[mask])
        cls_all.append(cid[mask].astype(np.float32))
    if not boxes_all:
        return np.zeros((0, 6), dtype=np.float32)
    xyxy = np.concatenate(boxes_all, axis=0)
    scores = np.concatenate(scores_all, axis=0)
    ids = np.concatenate(cls_all, axis=0)
    wh = xyxy[:, 2:4] - xyxy[:, 0:2]
    valid = (wh[:, 0] >= min_box) & (wh[:, 1] >= min_box)
    xyxy, scores, ids = xyxy[valid], scores[valid], ids[valid]
    if xyxy.shape[0] == 0:
        return np.zeros((0, 6), dtype=np.float32)
    keep = _nms(_class_offset(xyxy, ids), scores, iou)
    xyxy, scores, ids = xyxy[keep], scores[keep], ids[keep]
    np.clip(xyxy, 0.0, float(imgsz), out=xyxy)
    return np.concatenate([xyxy, scores[:, None], ids[:, None]], axis=1)


def _class_offset(xyxy: np.ndarray, class_id: np.ndarray, span: float = 7680.0) -> np.ndarray:
    """Shift boxes by class so one NMS pass stays class-aware."""
    out = xyxy.copy()
    shift = class_id.reshape(-1, 1).astype(np.float32) * span
    out[:, 0:2] += shift
    out[:, 2:4] += shift
    return out


def postprocess(outputs: Sequence[np.ndarray], info: ModelInfo, conf: float = 0.25,
                iou: float = 0.45) -> np.ndarray:
    """Dispatch on info.layout. Always returns float32 [M,6] = x1,y1,x2,y2,conf,cls."""
    outs = [np.asarray(o) for o in outputs]
    if info.layout == "decoded2" and len(outs) >= 2:
        return postprocess_decoded2(outs[0], outs[1], conf, iou)
    if info.layout == "split9":
        return postprocess_split9(outs, info.nc, info.imgsz, conf, iou)
    if info.layout == "raw1" and outs:
        return _raw1_to_decoded(outs[0], info, conf, iou)
    raise ValueError(f"layout {info.layout} does not match {len(outs)} outputs")


def _raw1_to_decoded(out: np.ndarray, info: ModelInfo, conf: float, iou: float) -> np.ndarray:
    """Runtime fallback for un-rewritten single-output models: [1, 4+nc, N]."""
    arr = np.asarray(out, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.shape[0] != 4 + info.nc and arr.shape[1] == 4 + info.nc:
        arr = arr.T
    boxes = arr[:4][None, ...]
    scores = arr[4:4 + info.nc][None, ...]
    return postprocess_decoded2(boxes, scores, conf, iou)


def scale_boxes(dets: np.ndarray, scale: float, offset: float = 0.0) -> np.ndarray:
    """Map model-space boxes back to ROI pixels."""
    if dets.size == 0:
        return dets
    out = dets.copy()
    out[:, :4] = out[:, :4] * float(scale) + float(offset)
    return out
