# models/ — one directory per profile

A model directory is self-contained and copy-pasteable between machines:

```
models/delta_416/
├── model.rknn      compiled INT8 model (or model.onnx when not compiled yet)
└── meta.json       nc / names / imgsz / layout / roles / sha256
```

`meta.json` is the only source of truth for anything format-related. Downstream
code reads `layout` to pick a post-processor and `roles` to decide what is a head,
a body, a friendly or a downed target.

| field | meaning |
| :--- | :--- |
| `imgsz` | square input side the model was built for |
| `nc`, `names` | class count and names, in output order |
| `layout` | `split9` (nine tensors) · `decoded2` (boxes+scores) · `raw1` (`[1,4+nc,N]`) |
| `roles` | `critical` / `body` / `friendly` / `ignore` class-id lists |
| `outputs` | observed output shapes, kept for regression tests |
| `sha256`, `bytes` | integrity check, verified by `rkaim model inspect` |

`_default.txt` holds the profile name used when none is given on the command line.

## Adding your own

```bash
python -m rkaim model import my_weights.pt  --name mygame --imgsz 416
python -m rkaim model import exported.onnx  --name mygame --remote <ssh-alias>
python -m rkaim model import compiled.rknn  --name mygame --nc 5 --imgsz 320
python -m rkaim model use mygame
```

`.pt` and `.onnx` are converted (and compiled on the board when `--remote` is
given); `.rknn` is used as-is. Class names are passed with `--names a,b,c` when the
source does not carry them; otherwise roles are inferred from `names` and can be
edited by hand in `meta.json`.

Check what a profile actually is:

```bash
python -m rkaim model list
python -m rkaim model inspect mygame
```

## Shipped profiles

| profile | input | classes | layout | size |
| :--- | ---: | ---: | :--- | ---: |
| `delta_416` | 416 | 7 | `decoded2` | 9.46 MB |
| `delta_320` | 320 | 7 | `decoded2` | 9.32 MB |

Both were trained on the published Delta Force dataset (see the root README) and
compiled with RKNN-Toolkit2 2.3.0 for rk3588.
