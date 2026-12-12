# 04 · 换模型 / 换数据集

两件事各自只有一个约定：**一个模型一个目录**、**一个数据集一个目录**。
两者都可以整目录拷贝，不需要改代码。

```
models/<name>/             data/datasets/<name>/
├── model.rknn             ├── images/  labels/      （四种布局任选，见下）
├── meta.json              ├── train/ val/ test/
└── calib/  (可选)          └── data.yaml (可选)
```

---

## 一、`models/<name>/` 约定

`meta.json` 是唯一真值：

```json
{
  "name": "delta_416",
  "imgsz": 416,
  "nc": 7,
  "names": ["diren", "direntoubu", "duiyou", "xiaobing", "daodi", "bachan", "bachangtou"],
  "layout": "decoded2",
  "outputs": [[1, 4, 3549], [1, 7, 3549]],
  "roles": {"critical": [1, 6], "body": [0, 3, 5], "friendly": [2], "ignore": [4]},
  "sha256": "d16fa2d6…",
  "bytes": 9919527
}
```

| 字段 | 作用 | 谁来写 |
| :--- | :--- | :--- |
| `imgsz` / `nc` / `names` | 输入尺寸、类别数、类名 | `model import` 探测，或手填 |
| `layout` | 决定后处理分支（见第二节） | `model import` 探测 |
| `roles` | 选靶的战术语义 | 按类名自动推断初值，**手改即可** |
| `outputs` | 实测输出形状 | `model import` 记录，供回归测试 |
| `sha256` / `bytes` | 完整性校验 | 自动 |

`models/_default.txt` 里一行名字，就是不带 `--profile` 时的默认档案。

---

## 二、四种替换路径，同一个入口

| 你手里有 | 命令 | 中间做了什么 |
| :--- | :--- | :--- |
| 已编好的 `.rknn` | `rkaim model import my.rknn --name mygame --nc 5 --imgsz 320 --names a,b,c,d,e` | 拷贝 + 写 `meta.json`（RKNN 无法在 PC 侧内省时靠参数补齐） |
| 自己的 `.onnx` | `rkaim model import best.onnx --name mygame --remote <ssh别名>` | 探测布局 → 在板编译 INT8 → 写 `meta.json` |
| 自己的 `.pt` | `rkaim model import best.pt --name mygame --imgsz 416 --remote <ssh别名>` | 导出 ONNX → 同上 |
| 只有数据集 | `rkaim train fit --data data/datasets/mygame` → 再走 `.pt` 那一行 | 训练得到 `runs/.../best.pt` |

切换默认档：

```bash
rkaim model list                  # 列出所有档案与默认档
rkaim model inspect mygame        # 打印 nc/imgsz/layout/roles/sha256
rkaim model use mygame            # 写 _default.txt
```

板端热切换走面板或 `POST /api/switch_profile`；换档会强制 `enabled=false` 并释放左键。

---

## 三、三种输出布局（`layout`）

运行时按 `meta.layout` 分派，只有一处实现（`rkaim/model.py`）：

| 值 | 输出形状 | 谁会产生 | 后处理 |
| :--- | :--- | :--- | :--- |
| `split9` | 9 个张量：`[box_8, cls_8, sum_8, box_16, …]` | 9 头分离导出 | DFL 解码 ×3 尺度 + NMS |
| `decoded2` | `[1,4,N]` + `[1,nc,N]` | 本仓库两个 delta 模型 | xywh→xyxy + NMS（分数已 sigmoid） |
| `raw1` | `[1, 4+nc, N]` | Ultralytics 原生导出 | 运行时按 4+nc 拆分后再解码 |

`raw1` 能直接跑，所以**不需要为了跑通而改图**；只有在意 INT8 量化精度时才值得把
头拆成九个张量（量化时框坐标与分类概率不共用 scale）。

`model import` 会现场打印判定结果；判定规则就是形状本身，没有魔法。

---

## 四、`roles`：换个游戏不改代码的关键

类名 → 四种角色的推断规则（`model.ROLE_RULES`，按顺序匹配，先命中先用）：

| 角色 | 关键词（节选） |
| :--- | :--- |
| `critical` | `head` `tou` `头` `hs` `critical` |
| `friendly` | `friendly` `team` `ally` `friend` `dui` `友` `npc` `hostage` `civil` |
| `ignore` | `down` `dead` `corpse` `dao` `倒` `ragdoll` `drop` |
| `body` | `enemy` `diren` `player` `person` `human` `敌` `bot` `soldier` `body` `bing` `chan` `dummy` `range` `target` |

未命中任何规则的类不参与选靶（会在 `annotated_boxes` 里标成 `unmapped`）。
推断结果写进 `meta.json`，**改这一行比重训便宜得多**：

```json
"roles": {"critical": [1, 6], "body": [0, 3, 5], "friendly": [2], "ignore": [4]}
```

同一类 ID 只能出现在一个角色里；`protocol._clean_roles()` 会去掉重复。

---

## 五、数据集：四种布局自动嗅探

| 布局 | 磁盘形态 | 常见来源 |
| :--- | :--- | :--- |
| `images_labels` | `images/` + `labels/` 平级 | 大多数导出工具 |
| `split` | `train/ val/ test/` 各自带图与标签 | Roboflow |
| `detect_labels` | `obj_train_data/`，`*.txt` 与图同目录 | labelImg / DetectLabels |
| `flat` | 图和 `.txt` 混在一个目录 | 手工采集 |

```bash
rkaim train prepare --data data/datasets/mygame                    # 只体检，不动数据
rkaim train prepare --data data/datasets/mygame --out data/datasets/mygame_norm
```

体检报告包含：布局类型、图片数、标签数、**空标签数与占比**、类别框数、缺标签数、
中位框宽、以及前 10 条错误（越界宽高、短行、坏数字）。

**空 `.txt` 必须保留**：它们是困难负样本（HUD、天空、UI），参考数据集里占 22.6 %，
删掉会明显抬高误检。

---

## 六、重训四步

```bash
# 1. 体检
rkaim train prepare --data data/datasets/delta
# 2. 训练（AGPL 段；需要 pip install -e ".[train]"）
rkaim train fit --data data/datasets/delta --imgsz 416 --epochs 80 --batch 16
# 3. 导入（导出 ONNX + 在板编译 INT8 + 写 meta.json）
rkaim model import runs/train/weights/best.pt --name mygame --imgsz 416 --remote lubancat
# 4. 切档
rkaim model use mygame
```

**只有校准图也能做**（别人训好的 pt、你不想重训）：把 100–300 张截图丢进
`data/calib/<name>/`，导入时加 `--calib data/calib/mygame`，量化就用它，不需要标签。

---

## 七、示例数据集（随仓库）

`data/datasets/sample/` 是同一批采集的 **212 帧**子集（13.8 MB，长边 640、JPG Q85），
用来让训练链在没有完整数据集时也能跑通：

```
data/datasets/sample/
├── images/   212 张 jpg
├── labels/   212 个 txt，其中 50 个为空（困难负样本，23.6 %）
└── data.yaml nc: 7
```

```bash
rkaim train prepare --data data/datasets/sample     # 体检，不训练
```

它由 `scripts/stage_releases.py` 之外的采样脚本生成（按 7 类各 30 个框命中 + 50 张空标注），
类别框数分布不均匀属正常现象：远景靶场假人（`bachan`）在原始数据里本来就最多。

体积更大的完整数据集与训练权重不进 git，见下节与根 `README.md`。

---

## 八、体积与版本

- `.rknn` 单文件 4–10 MB，主仓只放两个，其余走 Releases。
- 数据集不进仓库（`data/**` 已 gitignore），完整数据集见根 `README.md`。
- 每次导出/编译都会把 `sha256` 写进 `meta.json`，换模型后 `rkaim model inspect`
  一眼能对上是哪一份。
