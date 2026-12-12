# data/ — everything you download or record

Four directories, all git-ignored except the `.gitkeep` placeholders. `rkaim doctor`
and every train command accept these paths as-is.

```
data/
├── datasets/<name>/     labelled data for training (any of the four layouts)
├── captures/<name>/     raw screenshots from `rkaim pc capture`
├── calib/<name>/        100–300 unlabelled frames for INT8 quantisation
└── sessions/<name>/     recording for replay without hardware (frames + dets + trace)
```

## datasets/

Drop a dataset in and let the tooling figure out the layout:

| Layout | Shape on disk | Typical origin |
| :--- | :--- | :--- |
| `images_labels` | `images/` + `labels/` side by side | most exports |
| `split` | `train/ val/ test/` each with images and labels | Roboflow |
| `detect_labels` | `obj_train_data/` with `*.txt` next to every image | labelImg / DetectLabels |
| `flat` | images and `.txt` in one folder | hand-collected |

```bash
python -m rkaim train prepare --data data/datasets/delta        # audit only
python -m rkaim train prepare --data data/datasets/delta --out data/datasets/delta_norm
```

Empty `.txt` files are kept: they are hard negatives (HUD, sky, UI) and matter more
than they look — the reference dataset is 22.6 % empty labels.

## captures/

Output of `rkaim pc capture`. Screenshots are unlabelled; either label them or use
them as a calib set.

## calib/

100–300 frames from *your* game. Used only for INT8 quantisation during compilation.
No labels needed. The closer to the real scene distribution, the better.

## sessions/

A recording that lets the whole pipeline run without a board:

```
data/sessions/demo/
├── frames/*.jpg        replayed by --source replay
├── dets.npz            (optional) recorded detector output
└── trace.csv           recorded control trace, scored by `rkaim bench score`
```
