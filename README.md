# rkaim — RK3588 vision-servo + HID passthrough framework

A framework for running a YOLO detector on an RK3588 NPU and closing the loop through a **USB HID mouse** — screen capture on a PC, inference on the board, target selection, trajectory control, HID output. No game process is read, patched or injected: from the game's point of view it is an ordinary 1000 Hz mouse.

The point of this repository is **reproducibility and replaceability**: pre-built models ship with the repo, the dataset is published, a new board can be brought up by following one runbook, and every stage of the pipeline can be swapped without touching the others.

> **Status**: `v0.1.0`. The `rkaim` package (protocol, model profiles, aim layer, board
> runtime, PC streamer, training tools), the five documents, the bring-up runbook and
> 35 offline tests are in place. `pytest -m "not board"` passes without a board, a GPU
> or a game.

---

## Topology

```
PC (grab + stream)                                RK3588 board (infer + control)
┌────────────────────────────────┐                ┌──────────────────────────────────────┐
│ DXGI / GDI capture, centre ROI │  UDP :9999     │ drain queue, keep newest frame        │
│ → JPEG (<60 KB) → AROI packet  │ ─────────────► │ → decode → RGB → NHWC uint8           │
│ ← AACK (RTT)                   │ ◄───────────── │ → 3× RKNNLite on NPU core 0/1/2       │
│ HTTP GET /api/state every 400ms│  HTTP :8090    │ → DFL decode + NMS → dets[M,6]        │
│ POST /api/patch (single key)   │ ◄───────────── │ → target selector → controller        │
└────────────────────────────────┘                │ → counts → /dev/hidg0 @1000 Hz        │
                                                  │ → 7" MIPI panel (Chromium kiosk)      │
                                                  └──────────────────────────────────────┘
```

Measured on the reference hardware: UDP one-way **5.97 ms** @ 119.5 fps, JPEG decode **2.01 ms**, NPU 416 **20.9 ms** single core / **253 FPS** three-core throughput, end-to-end **109.9 fps @ 22–32 ms**, HID **0.996 ms/packet**. Details: [`docs/01-transport.md`](docs/01-transport.md), [`docs/02-hardware.md`](docs/02-hardware.md).

---

## Datasets

### Delta Force (三角洲行动) — complete detection dataset

The **full 7-class dataset** used to train the bundled models is published here:

| | |
| :--- | :--- |
| **Download** | <https://pan.baidu.com/s/1-xnQdN6ck94og0YhLzhLwg?pwd=zc5j> |
| **Extraction code (提取码)** | `zc5j` |
| **Archive** | `0119.zip` |
| **Size** | ≈ 24 GB uncompressed |
| **Images** | 75,297 |
| **Labels** | 75,299 files, of which **16,993 are empty** (22.6 % hard negatives — HUD/UI frames kept on purpose) |
| **Classes (7)** | `diren`(enemy body) `direntoubu`(enemy head) `duiyou`(friendly) `xiaobing`(bot) `daodi`(downed) `bachan`(range dummy) `bachangtou`(range dummy head) |

> 这是本项目使用的**完整三角洲行动数据集**，7 类、75,297 张图，含 22.6% 空标注（困难负样本）。下载后解压到 `data/datasets/delta/` 即可用于重新训练。

Typical layout after extraction:

```text
data/datasets/delta/
├── images/            # 75297 jpg
├── labels/            # matching *.txt (YOLO format, class cx cy w h)
└── train/
    ├── dataset.yaml   # nc: 7, names: [diren, direntoubu, duiyou, xiaobing, daodi, bachan, bachangtou]
    ├── train.txt
    ├── val.txt
    └── runs/          # reference training run (yolo26s, best.pt)
```

Intended use:

```bash
python -m rkaim dataset check data/datasets/delta          # sniff layout, count boxes, report gaps
python -m rkaim train fit  --data data/datasets/delta --imgsz 416 --epochs 80
python -m rkaim model import runs/delta/weights/best.pt --name delta_416
```

Reference training run shipped in the archive: `yolo26s`, trained at **640**, 200 epochs planned with `patience=30` (stopped at **epoch 41**), **P 0.941 / R 0.931 / mAP50 0.977 / mAP50-95 0.868** on the validation split. The 416 / 320 deployments are re-exports of that checkpoint.

> Dataset content is game footage; copyright in the imagery belongs to the game publisher. It is published here for model-training research only.

### Sample subset (ships with the repository)

`data/datasets/sample/` contains **212 frames** of the same acquisition (13.8 MB, 640 px long side, JPEG Q85) so the training pipeline can be exercised without downloading 24 GB:

```text
data/datasets/sample/
├── images/   212 jpg
├── labels/   212 txt, 50 of them empty (hard negatives, 23.6 %)
└── data.yaml nc: 7
```

```bash
python -m rkaim train prepare --data data/datasets/sample   # audit only, no training
```

---

## Models

Pre-built INT8 RKNN models ship with the repository, so `git clone` is enough to reproduce a run — no training, no board compiler required.

| Profile | Input | Classes | Output layout | Size | sha256 (16) |
| :--- | ---: | ---: | :--- | ---: | :--- |
| [`models/delta_416`](models/delta_416/) | 416 | 7 | `decoded2` — `(1,4,3549)` + `(1,7,3549)` | 9.46 MB | `d16fa2d6dd64e4e6` |
| [`models/delta_320`](models/delta_320/) | 320 | 7 | `decoded2` — `(1,4,2100)` + `(1,7,2100)` | 9.32 MB | `fae2c1347789b440` |

Default profile: [`models/_default.txt`](models/_default.txt) → `delta_416`.

Each model directory is self-contained — `model.rknn` plus a `meta.json` that pins everything downstream needs:

```json
{
  "name": "delta_416", "imgsz": 416, "nc": 7,
  "names": ["diren", "direntoubu", "duiyou", "xiaobing", "daodi", "bachan", "bachangtou"],
  "layout": "decoded2",
  "outputs": [[1, 4, 3549], [1, 7, 3549]],
  "roles": {"critical": [1, 6], "body": [0, 3, 5], "friendly": [2], "ignore": [4]},
  "sha256": "d16fa2d6…", "bytes": 9919527
}
```

### Bring your own model

One entry point handles every format — no code change:

| You have | Command |
| :--- | :--- |
| a `.rknn` (yours or someone else's) | `python -m rkaim model import my.rknn --name mygame` |
| an `.onnx` (Ultralytics export, single or split output) | `python -m rkaim model import best.onnx --name mygame --remote <board>` |
| a `.pt` (Ultralytics checkpoint) | `python -m rkaim model import best.pt --name mygame --imgsz 416` |
| only a dataset | `python -m rkaim train fit --data data/datasets/<name>` → then the `.pt` row |

The importer probes the output layout, rewrites the head if needed, compiles INT8 on the board (or locally), and writes `meta.json` — including an initial `roles` guess from the class names (`head/头` → critical, `friendly/友` → friendly, `down/dao` → ignore, rest → body) which you can override by editing one line.

Full walkthrough: [`docs/04-models-and-data.md`](docs/04-models-and-data.md).

---

## Bring a new board up

[`connect/`](connect/README.md) is an **agent-executable runbook** for wiring a fresh RK3588 board to a PC — MIPI display, HDMI, Ethernet to **ETH1**, USB data cable — and getting to password-free SSH with the hardware facts recorded.

```text
connect/README.md          materials, wiring, power order, 10 hard rules for the agent
connect/agent-runbook.md   P0–P7, each stage with commands / expected output / pass criteria
connect/troubleshooting.md  T1–T18 symptom → criterion → action
connect/checks/probe_pc.ps1     PC-side probe, prints JSON
connect/checks/probe_board.sh   board-side probe, prints JSON
```

The two probes are read-only and dependency-free. They are what turns "SSH doesn't work" into a three-layer verdict: link up → ARP neighbour present → TCP/22 open.

---

## Repository layout

```text
rkaim/            source package (aim / board / pc / train + CLI)   [porting in progress]
models/           pre-built RKNN + meta.json, one directory per profile
configs/          default.yaml, machine.example.yaml, profiles/
data/             datasets / captures / calib / sessions   (empty, git-ignored)
connect/          new-board bring-up runbook (this is where you start)
docs/             01-transport · 02-hardware · 03-limitations · 04-models-and-data · 05-protocol
hardware/         hid descriptor, USB role switch, systemd units
ui/               board-side 7" panel (HTML/CSS/JS)
tests/            unit + closed-loop simulation gates
```

### Known limitation

Continuous fire is where this system underperforms: the crosshair drifts and the aim does not settle while firing. Observed numbers, reproduction conditions and how to record your own data are in [`docs/03-limitations.md`](docs/03-limitations.md). The repository states the symptoms only — no root cause is claimed.

---

## Requirements

- **Board**: RK3588 (reference: LubanCat-5, Debian 11, kernel 5.10, 4 GB RAM, `rknn-toolkit-lite2` 2.3.0, numpy 1.26.4, headless OpenCV 4.11)
- **PC**: Windows 10/11, a discrete GPU for training, gigabit Ethernet to the board
- **Python**: 3.9 on the board; 3.10+ on the PC

Details and measured baselines: [`docs/02-hardware.md`](docs/02-hardware.md).

---

## License

- Framework code (`rkaim/{protocol,config,model,aim,board,pc}`, `connect/`, `ui/`, `tests/`, `hardware/`): **Apache-2.0** — see [`LICENSE`](LICENSE)
- Training pipeline (`rkaim/train/`) and derived weights (`models/**/*.rknn`): **AGPL-3.0** — see [`LICENSE-AGPL`](LICENSE-AGPL); the training stack depends on Ultralytics
- RKNN-Toolkit2 / RKNN-Toolkit-Lite2 are proprietary Rockchip SDKs and are **not** redistributed here
