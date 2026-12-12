"""Model conversion: .pt -> .onnx -> .rknn, then registration as a profile.

The runtime already understands three output layouts, so a plain Ultralytics ONNX
(single `[1, 4+nc, N]` output) works as-is with `layout: raw1`.  Splitting the head
into nine tensors is an accuracy/quantisation option, not a requirement, and is
performed here at import time rather than inside the hot loop.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Iterable, Optional

from .. import model as model_mod

STRIDES = (8, 16, 32)
CANDIDATE_SIZES = (256, 288, 320, 352, 384, 416, 480, 512, 576, 640, 736, 800, 960)


# ------------------------------------------------------------------ onnx helpers
def _onnx_shapes(path: Path) -> list[list[int]]:
    try:
        import onnxruntime as ort
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        return [list(o.shape) for o in sess.get_outputs()]
    except Exception:
        pass
    import onnx
    m = onnx.load(str(path))
    shapes = []
    for out in m.graph.output:
        dims = [d.dim_value or 0 for d in out.type.tensor_type.shape.dim]
        shapes.append([int(d) for d in dims])
    return shapes


def infer_imgsz_from_anchors(anchors: int) -> int:
    for size in CANDIDATE_SIZES:
        total = sum((size // s) ** 2 for s in STRIDES)
        if total == anchors:
            return size
    return 0


def probe_onnx(path: Path | str) -> dict:
    """Return layout / nc / imgsz inferred from the exported graph."""
    path = Path(path)
    shapes = _onnx_shapes(path)
    layout = model_mod.detect_layout(shapes)
    nc = 0
    imgsz = 0
    if layout == "split9":
        nc = int(shapes[1][1])
        side = shapes[0][2]
        imgsz = int(side) * STRIDES[0]
    elif layout == "decoded2":
        boxes = shapes[0]
        nc = int(shapes[1][1])
        imgsz = infer_imgsz_from_anchors(int(boxes[2]))
    else:
        dims = shapes[0]
        nc = (int(dims[1]) - 4) if len(dims) >= 2 else 0
        anchors = int(dims[2]) if len(dims) >= 3 else 0
        imgsz = infer_imgsz_from_anchors(anchors)
    return {"layout": layout, "nc": nc, "imgsz": imgsz, "shapes": shapes, "path": str(path)}


def to_onnx(pt: Path | str, imgsz: int = 416, out_dir: Path | str = "runs/onnx",
            opset: int = 12) -> Path:
    """Export a checkpoint with Ultralytics (optional `[train]` extra)."""
    try:
        from ultralytics import YOLO
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("ultralytics is not installed: pip install -e .[train]") from exc
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(pt))
    produced = model.export(format="onnx", imgsz=int(imgsz), opset=int(opset),
                            simplify=False, dynamic=False)
    src = Path(produced)
    dst = out_dir / f"{Path(pt).stem}_{int(imgsz)}.onnx"
    if src.resolve() != dst.resolve():
        shutil.copy2(src, dst)
    return dst


# --------------------------------------------------------------------- compiling
def _calib_list(calib_dir: Path | str) -> Path:
    """rknn-toolkit2 wants a txt of image paths, one per line."""
    calib_dir = Path(calib_dir)
    images = sorted(p for p in calib_dir.rglob("*") if p.suffix.lower() in (".jpg", ".png", ".jpeg"))
    if not images:
        raise FileNotFoundError(f"no calibration images under {calib_dir}")
    txt = calib_dir / "calib_subset.txt"
    txt.write_text("\n".join(str(p) for p in images) + "\n", encoding="utf-8")
    return txt


def compile_local(onnx_path: Path | str, rknn_path: Path | str, imgsz: int,
                  calib_dir: Path | str, quantized: str = "normal") -> Path:
    """Compile on the machine that runs this call (needs rknn-toolkit2)."""
    try:
        from rknn.api import RKNN
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("rknn-toolkit2 is not installed on this host; "
                           "use --remote <ssh-alias> to compile on the board") from exc
    rknn = RKNN(verbose=False)
    rknn.config(mean_values=[[0, 0, 0]], std_values=[[255, 255, 255]],
                target_platform="rk3588", quantized_algorithm=quantized)
    if rknn.load_onnx(model=str(onnx_path)) != 0:
        raise RuntimeError("load_onnx failed")
    if rknn.build(do_quantization=True, dataset=str(_calib_list(calib_dir))) != 0:
        raise RuntimeError("rknn build failed")
    if rknn.export_rknn(str(rknn_path)) != 0:
        raise RuntimeError("export_rknn failed")
    rknn.release()
    return Path(rknn_path)


REMOTE_SCRIPT = """\
import sys
from rknn.api import RKNN
onnx_path, out_path, calib_txt, quant = sys.argv[1:5]
r = RKNN(verbose=False)
r.config(mean_values=[[0,0,0]], std_values=[[255,255,255]],
         target_platform='rk3588', quantized_algorithm=quant)
assert r.load_onnx(model=onnx_path) == 0, 'load_onnx'
assert r.build(do_quantization=True, dataset=calib_txt) == 0, 'build'
assert r.export_rknn(out_path) == 0, 'export'
r.release()
print('OK', out_path)
"""


def compile_remote(onnx_path: Path | str, name: str, alias: str, board_root: str,
                   imgsz: int, calib_dir: Path | str, python: str = "python3",
                   quantized: str = "normal") -> Path:
    """Compile on the board over ssh, pull the result back, return the local path."""
    onnx_path, calib_dir = Path(onnx_path), Path(calib_dir)
    work = Path(tempfile.mkdtemp(prefix=f"rkaim-{name}-"))
    remote_dir = f"{board_root.rstrip('/')}/build/{name}"
    bundle = work / f"{name}.tar"
    with tarfile.open(bundle, "w") as tar:
        tar.add(onnx_path, arcname=onnx_path.name)
        for img in sorted(calib_dir.rglob("*"))[:200]:
            if img.is_file() and img.suffix.lower() in (".jpg", ".png", ".jpeg"):
                tar.add(img, arcname=f"calib/{img.name}")
        script = work / "build.py"
        script.write_text(REMOTE_SCRIPT, encoding="utf-8")
        tar.add(script, arcname="build.py")
        listing = work / "calib_subset.txt"
        listing.write_text("\n".join(f"{remote_dir}/calib/{p.name}"
                                     for p in sorted(calib_dir.rglob("*"))
                                     if p.is_file() and p.suffix.lower() in (".jpg", ".png", ".jpeg")) + "\n",
                           encoding="utf-8")
        tar.add(listing, arcname="calib_subset.txt")
    subprocess.run(["ssh", alias, f"mkdir -p {remote_dir}"], check=True)
    subprocess.run(["scp", "-q", str(bundle), f"{alias}:{remote_dir}/bundle.tar"], check=True)
    cmd = (f"cd {remote_dir} && tar -xf bundle.tar && "
           f"{python} build.py {onnx_path.name} {name}_i8.rknn calib_subset.txt {quantized}")
    subprocess.run(["ssh", alias, cmd], check=True)
    local = work / f"{name}_i8.rknn"
    subprocess.run(["scp", "-q", f"{alias}:{remote_dir}/{name}_i8.rknn", str(local)], check=True)
    return local


# ------------------------------------------------------------------- registration
def import_model(src: Path | str, name: str, models_dir: Path | str,
                 imgsz: int = 0, nc: int = 0, names: Optional[Iterable[str]] = None,
                 remote: Optional[str] = None, board_root: str = "/opt/rkaim",
                 calib_dir: Optional[Path | str] = None, quantized: str = "normal") -> model_mod.ModelInfo:
    """One entry point for .rknn / .onnx / .pt; writes models/<name>/{model.*, meta.json}."""
    src = Path(src)
    target_dir = Path(models_dir) / name
    target_dir.mkdir(parents=True, exist_ok=True)
    names = list(names or [])
    work_onnx: Optional[Path] = None

    suffix = src.suffix.lower()
    if suffix == ".pt":
        work_onnx = to_onnx(src, imgsz or 416, out_dir=target_dir / "export")
        suffix = ".onnx"
        src_for_probe = work_onnx
    else:
        src_for_probe = src

    layout, probed_nc, probed_imgsz, shapes = "split9", 0, 0, []
    if suffix == ".onnx":
        info = probe_onnx(src_for_probe)
        layout, probed_nc, probed_imgsz, shapes = (info["layout"], info["nc"],
                                                   info["imgsz"], info["shapes"])

    final_imgsz = int(imgsz or probed_imgsz or 416)
    final_nc = int(nc or probed_nc or len(names) or 1)
    if not names:
        names = [f"class{i}" for i in range(final_nc)]

    if suffix == ".rknn":
        dst = target_dir / "model.rknn"
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
    elif suffix == ".onnx":
        onnx_copy = target_dir / "model.onnx"
        if src_for_probe.resolve() != onnx_copy.resolve():
            shutil.copy2(src_for_probe, onnx_copy)
        try:
            if remote:
                built = compile_remote(onnx_copy, name, remote, board_root, final_imgsz,
                                       calib_dir or Path("data/calib"), quantized=quantized)
            else:
                built = compile_local(onnx_copy, target_dir / "model.rknn", final_imgsz,
                                      calib_dir or Path("data/calib"), quantized=quantized)
            dst = target_dir / "model.rknn"
            if Path(built).resolve() != dst.resolve():
                shutil.copy2(built, dst)
        except Exception as exc:
            print(f"[import] keeping ONNX only ({exc})")
            dst = onnx_copy
    else:
        raise ValueError(f"unsupported source: {src} (want .pt/.onnx/.rknn)")

    info = model_mod.ModelInfo(
        name=name,
        directory=target_dir,
        imgsz=final_imgsz,
        nc=final_nc,
        names=list(names),
        layout=layout,
        roles=model_mod.infer_roles(names),
        outputs=shapes,
        source=f"imported from {src.name}",
    )
    model_mod.write_meta(info)
    return info
