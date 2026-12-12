# Contributing

Thanks for looking. This project is meant to be *replaceable*: the useful
contributions are usually a new adapter behind an existing interface, not a patch
deep inside the loop.

## Get running in one minute (no board, no GPU)

```bash
pip install -e ".[dev]"
python -m pytest -m "not board" -q      # 35 tests, no hardware needed
python -m rkaim doctor                  # what is missing on this machine
```

The closed-loop gates in `tests/test_sim.py` run against a synthetic camera and a
counting mouse. If a change alters a number there, the number belongs in the test.

## The five places that are designed to be replaced

| Want to | Touch | Contract |
| :--- | :--- | :--- |
| read frames from somewhere new (Wayland, PipeWire, capture card) | `rkaim/board/sources.py` | `start()` / `get_latest() -> (bgr, ts, flags)` / `stop()` |
| run a different inference backend (ONNX-Runtime on x86, another NPU) | `rkaim/board/npu.py` | `submit(rgb, ts)` / `get_latest_result() -> (cap_ts, done_ts, dets[M,6])` |
| change the control law (PID → MPC/LQR) | `rkaim/aim/controller.py` | `compute_counts(target, switched, cfg, cap_ts, now) -> (cx, cy, dist_obs, dist_now, pred)` |
| change what gets picked | `rkaim/aim/selector.py` | `select(dets, cfg, ref_xy, lock_roi, world_offset) -> SelectionResult` |
| change the HID sink (other board, other descriptor) | `rkaim/board/hid.py` | `move(dx, dy, buttons)` / `close()` |

A new `Grabber` or `Detector` needs a test in `tests/unit`-style form; a new
controller needs a gate in `tests/test_sim.py`.

## Four hard rules

1. **The aim layer stays pure.** `rkaim/aim/**` imports numpy only — no `cv2`, no
   `socket`, no `/dev/*`. CI greps for it.
2. **Gate thresholds are not negotiable downward.** If your change makes
   `test_sim.py` slower or looser, that is the discussion, not a one-line edit.
3. **State keys are a contract.** Adding a key is fine (add it to
   `NUMERIC`/`BOOLS`/`TEXT` in `rkaim/protocol.py`); renaming one breaks every
   stored profile and the web panel.
4. **No secrets, no machine-specific values.** IPs and paths live in
   `configs/machine.yaml` (git-ignored). `sudo` passwords never enter the repo, not
   even in examples.

## Before opening a PR

```bash
python -m pytest -m "not board" -q
python -m ruff check rkaim tests
python -m rkaim doctor           # should still report the same failures, if any
```

State what you measured, on what hardware, and paste the gate output. "It feels
better" is not reviewable; a p50/p90 table is.

## Commit messages

`area: what changed` — `aim: damp the near-segment gain`, `board: heal hidg inode
on replug`, `docs: explain the loop-out path`. Keep one logical change per commit.

## Release checklist (maintainers)

- [x] `LICENSE-AGPL` contains the verbatim GNU AGPL-3.0 text (`make license` refreshes it)
- [ ] `models/*/meta.json` sha256 matches the shipped `.rknn`
- [ ] every link in `README.md` and `docs/` resolves
- [ ] `connect/checks/*` still runs on a clean Windows install (PowerShell 5.1)
- [ ] no `configs/machine.yaml`, no `dist/**`, no `runs/**` in the tree
- [ ] `make stage` was run and `dist/releases/` uploaded as release assets
