"""Stage the artefacts that belong in a GitHub Release, not in git.

    mkdir -p dist/incoming && cp <your files> dist/incoming/
    python scripts/stage_releases.py

Reads three files by name from `dist/incoming/` (override with
`RKAIM_RELEASE_SOURCE`), verifies them, and writes:

    dist/releases/            the files themselves
    dist/releases/SHA256SUMS  digest of every asset
    dist/releases/RELEASE_NOTES.md

Publishing is then: create the release, drag the folder contents in, paste the notes.

Why these files stay out of git: GitHub hard-limits a single file to 100 MB (warns
above 50 MB) and every clone pays for the bytes.  The two ONNX exports are ~34 MB
each and the training checkpoint is ~58 MB; together they would triple the
repository while being useful to a small minority of readers.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INCOMING = Path(os.environ.get("RKAIM_RELEASE_SOURCE", ROOT / "dist" / "incoming"))
OUT = ROOT / "dist" / "releases"

# (file name in incoming/, description shown in the release notes)
SOURCES = [
    ("delta_416_split2.onnx",
     "2-output export (boxes + scores) of delta_416, 416 px, 7 classes — the RKNN was compiled from this"),
    ("delta_320_split2.onnx",
     "2-output export of delta_320, 320 px, 7 classes"),
    ("delta_yolo26s_best.pt",
     "training checkpoint behind both models (yolo26s, trained at 640, stopped at epoch 41)"),
]


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    notes: list[str] = []
    missing: list[str] = []

    for name, why in SOURCES:
        src = INCOMING / name
        if not src.exists():
            missing.append(name)
            continue
        dst = OUT / name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        digest = sha256(dst)
        size_mb = dst.stat().st_size / (1024 * 1024)
        lines.append(f"{digest}  {name}")
        notes.append(f"- `{name}` — {why} ({size_mb:.1f} MB, sha256 `{digest[:16]}…`)")
        print(f"[stage] {name:28s} {size_mb:6.1f} MB  {digest[:16]}…")

    sample = ROOT / "data" / "datasets" / "sample"
    if sample.is_dir() and any(sample.rglob("*.jpg")):
        archive = Path(shutil.make_archive(str(OUT / "sample_dataset"), "zip", root_dir=sample))
        digest = sha256(archive)
        lines.append(f"{digest}  {archive.name}")
        notes.append(f"- `{archive.name}` — 212-frame sample of the dataset with labels "
                     f"({archive.stat().st_size / (1024 * 1024):.1f} MB)")
        print(f"[stage] {archive.name:28s} {archive.stat().st_size / (1024 * 1024):6.1f} MB  "
              f"{digest[:16]}…")

    if not lines:
        print(f"[stage] nothing to stage; put the artefacts in {INCOMING}")
        return 1

    (OUT / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    header = [
        "# Release artefacts",
        "",
        "Upload the files in this folder as assets of the release. `SHA256SUMS` lists every "
        "digest; this file can be pasted as the release body.",
        "",
        "Verify after download:",
        "",
        "```bash",
        "sha256sum -c SHA256SUMS",
        "```",
        "",
        "## Assets",
        "",
    ]
    (OUT / "RELEASE_NOTES.md").write_text("\n".join(header + notes) + "\n", encoding="utf-8")

    for name in missing:
        print(f"[stage] not found in {INCOMING}: {name}")
    print(f"[stage] done -> {OUT} ({len(lines)} assets)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
