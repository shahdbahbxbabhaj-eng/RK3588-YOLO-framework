# Changelog

## 0.1.0 — first public layout

Initial release of the framework form of the project. The behaviour comes from a
working two-machine setup (PC capture + RK3588 inference + HID output); this
release reorganises it so the pieces can be replaced and tested separately.

### Added

- `rkaim/` package: `protocol`, `model`, `config`, `cli`, plus `aim/`, `board/`,
  `pc/`, `train/` sub-packages.
- `models/delta_416` and `models/delta_320` — INT8 RKNN, 7 classes, shipped with
  `meta.json` (layout, roles, sha256) so a clone runs without training.
- `connect/` — agent-executable runbook for wiring a new RK3588 board to a PC,
  with two read-only probe scripts (`probe_pc.ps1`, `probe_board.sh`).
- `tests/` — 35 tests, no hardware: model layout/role inference, the four-level
  selector, the control chain, and six closed-loop gates.
- `hardware/` — USB gadget descriptor and role switch (HID ⇄ RNDIS), systemd unit
  template.
- `data/datasets/sample/` — 212-frame subset of the published dataset (13.8 MB,
  23.6 % hard negatives) so the training path runs without the 24 GB download.
- `LICENSE-AGPL` carries the verbatim GNU AGPL-3.0 text; `scripts/fetch_license.py`
  refreshes it, `make license` wraps that.
- `scripts/stage_releases.py` + `make stage` — builds `dist/releases/` with the two
  ONNX exports, the training checkpoint and a zipped sample set, plus `SHA256SUMS`
  and release notes, ready to drag into a GitHub Release.

### Changed

- One control law, one entry point. The TKinter console is gone: tuning happens in
  the board's `:8090` panel, single keys are written with `rkaim patch`.
- `CENTER` is no longer a module-level global: ROI size and screen centre are
  injected into each component.
- Identity tracking in the selector moved to world coordinates
  (`aim - center + cursor offset`), so a fast approach no longer looks like a
  target switch.
- Recoil compensation integrates per shot instead of per call, so its total dose is
  independent of the tick rate.

### Removed

- The five one-click `.bat` launchers and the 37 ad-hoc diagnostic scripts.
- The bundled 24 GB dataset and 248 MB workspace from the repository tree; the
  dataset is published externally (see README) and `data/` ships empty.
- `reticle_tracker` and `ballistic` compensation from the default path (both were
  disabled in the reference configuration).
