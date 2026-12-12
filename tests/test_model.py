"""Model contract: layouts, expected shapes, role inference, post-processing."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from rkaim import model as model_mod

REPO = Path(__file__).resolve().parents[1]
DELTA_NAMES = ["diren", "direntoubu", "duiyou", "xiaobing", "daodi", "bachan", "bachangtou"]


def test_expected_shapes_match_bundled_models():
    assert model_mod.expected_shapes(416, 7, "decoded2") == [[1, 4, 3549], [1, 7, 3549]]
    assert model_mod.expected_shapes(320, 7, "decoded2") == [[1, 4, 2100], [1, 7, 2100]]
    nine = model_mod.expected_shapes(416, 1, "split9")
    assert len(nine) == 9
    assert nine[0] == [1, 64, 52, 52] and nine[1] == [1, 1, 52, 52]


def test_layout_detection_roundtrip():
    for layout, imgsz, nc in (("decoded2", 416, 7), ("split9", 320, 3), ("raw1", 640, 5)):
        shapes = model_mod.expected_shapes(imgsz, nc, layout)
        assert model_mod.detect_layout(shapes) == layout


def test_anchor_counts_decompose_into_strides():
    assert sum((416 // s) ** 2 for s in (8, 16, 32)) == 3549
    assert sum((320 // s) ** 2 for s in (8, 16, 32)) == 2100


def test_infer_roles_matches_bundled_roles():
    roles = model_mod.infer_roles(DELTA_NAMES)
    assert roles["critical"] == [1, 6]
    assert roles["body"] == [0, 3, 5]
    assert roles["friendly"] == [2]
    assert roles["ignore"] == [4]


def test_meta_overrides_inference():
    directory = REPO / "models" / "delta_416"
    if not (directory / "meta.json").exists():
        pytest.skip("bundled model missing")
    info = model_mod.load_meta(directory)
    assert info.layout == "decoded2"
    assert info.nc == 7 and info.imgsz == 416
    assert info.roles["body"] == [0, 3, 5]
    assert info.role_of(1) == "critical"
    assert info.role_of(4) == "ignore"
    raw = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    assert raw["sha256"] and len(raw["sha256"]) == 64


def test_role_of_unmapped_class():
    info = model_mod.ModelInfo(name="x", directory=Path("."), imgsz=320, nc=2,
                               names=["a", "b"], layout="decoded2",
                               roles={"critical": [], "body": [0], "friendly": [], "ignore": []})
    assert info.role_of(0) == "body"
    assert info.role_of(7) == "unmapped"


def test_postprocess_decoded2_shapes_and_nms():
    # boxes are [1, 4, N]: cx,cy,w,h  (three candidates, two overlapping same class)
    boxes = np.array([[[100, 104, 300], [100, 102, 300], [40, 40, 20], [40, 40, 20]]],
                     dtype=np.float32)
    scores = np.zeros((1, 2, 3), dtype=np.float32)
    scores[0, 0, 0] = 0.9
    scores[0, 0, 1] = 0.7
    scores[0, 1, 2] = 0.8
    dets = model_mod.postprocess_decoded2(boxes, scores, conf=0.25, iou=0.45)
    assert dets.shape[1] == 6
    assert dets.shape[0] == 2                       # overlap suppressed
    first = dets[0]
    assert first[0] == pytest.approx(80.0) and first[2] == pytest.approx(120.0)
    assert first[4] == pytest.approx(0.9) and first[5] == pytest.approx(0.0)


def test_postprocess_split9_decodes_one_anchor():
    stride, side, nc = 8, 52, 1
    zeros = np.zeros((1, 64, side, side), dtype=np.float32)
    cls = np.zeros((1, nc, side, side), dtype=np.float32)
    sums = np.zeros((1, 1, side, side), dtype=np.float32)
    x, y = 2, 3
    for part in range(4):
        zeros[0, part * 16 + 2, y, x] = 8.0     # dominate bin #2 -> 2 * stride
    cls[0, 0, y, x] = 0.9
    outs = [zeros, cls, sums]
    outs += [np.zeros_like(zeros), np.zeros((1, nc, 26, 26), np.float32), np.zeros((1, 1, 26, 26), np.float32)]
    outs += [np.zeros_like(zeros), np.zeros((1, nc, 13, 13), np.float32), np.zeros((1, 1, 13, 13), np.float32)]
    dets = model_mod.postprocess_split9(outs, nc=nc, imgsz=416, conf=0.25, iou=0.45)
    assert dets.shape[0] == 1
    cx, cy = (x + 0.5) * stride, (y + 0.5) * stride
    x1, y1, x2, y2, conf, cid = dets[0]
    assert x1 == pytest.approx(cx - 2 * stride, abs=1.0)
    assert y1 == pytest.approx(cy - 2 * stride, abs=1.0)
    assert x2 == pytest.approx(cx + 2 * stride, abs=1.0)
    assert conf == pytest.approx(0.9, abs=0.01) and cid == 0


def test_scale_boxes_maps_model_space_to_roi():
    dets = np.array([[10, 10, 20, 20, 0.9, 1]], dtype=np.float32)
    out = model_mod.scale_boxes(dets, scale=480 / 416)
    assert out[0, 2] == pytest.approx(20 * 480 / 416, abs=1e-3)
    assert out[0, 4] == pytest.approx(0.9)
