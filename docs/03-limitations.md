# 03 · 已知短板：观测到的现象

> **本文件只记录现象与数字。成因未定位，仓库不对任何成因下结论。**
> 每条都附了复现条件与记录方法，欢迎自行研究并在 issue 里贴数据。

---

## 一、现象清单

| # | 现象 | 观测条件 | 记录到的数字 |
| :- | :--- | :--- | :--- |
| 1 | 静止或低速目标能稳定跟住 | 30 m 静止假人，吸附圈 3 cm | 仿真门禁稳态误差 0.52 px，超调 2.85 % |
| 2 | **连发时准星跟不上，越打越飘** | 自动点射 + 目标静止 | 开火后准星上跳 **25–33 px**，回不到原位 |
| 3 | 断锁与重锁偏多 | 71 s 连续游戏采集 | 断锁间隙占比 **29.1 %**，切靶 **1.55 次/10s** |
| 4 | 贴合率低 | 同上 | 残差 p50 **16.3 px**、p90 **38.3 px**，贴合率 **20.8 %** |
| 5 | 帧率低于链路能力 | 同上 | fps p50 **74.1**（链路可到 109.9） |
| 6 | 换机器/换灵敏度要重标 | 更换 USB 描述符、改游戏灵敏度 | 标定值实测落在 **0.80 – 1.75** 区间 |
| 7 | 快速横移目标跟不上 | 离线仿真，目标 120 px/s 折返，参数已扫优 | p90 约 **13 px** |
| 8 | 高倍镜下瞄点偏移 | 开镜后准星不在画面正中 | 偏移量随枪型变化，未系统测量 |

其中 3、4、5 是同一份采集用本仓 `rkaim bench score` 复算出来的（3432 行 / 71 s）；
1、7 来自 `tests/test_sim.py` 的闭环仿真；2 来自实机观察；6 来自跨会话的标定记录。

> 复算口径说明：同一份 trace 用早期自研报分器跑出来是 `err_p50 21.6 / p90 48.5`、
> 贴合率 `6.3 %`、`fps_p50 74.6`，与本表有差异（分位数取法不同、fps 从 dt 取还是从行数取不同）。
> 本表统一用仓库内工具的结果，命令见下节。`tests/fixtures/trace_sample.csv` 是同一份采集的
> 前 800 行，用于让 `bench score` 在无硬件时也能跑通。

---

## 二、怎么自己录一份

板端 `trace` 开关打开后，主循环会在**选中目标的每一帧**追加一行 CSV 到
`/tmp/trace.csv`。

```bash
python -m rkaim bench record --seconds 60 --out data/sessions/mysession.csv
python -m rkaim bench score  data/sessions/mysession.csv
```

`bench score` 输出的指标口径：

| 指标 | 定义 |
| :--- | :--- |
| `fps_p50` | 帧率中位数 |
| `lat_p50` / `lat_p95` | **抓帧→算出 counts** 的管道延迟分位（不是推理耗时） |
| `lost_ratio` | 断锁间隙合计 / 总时长 = `Σmax(0, dt−0.15) / dur` |
| `switch_per_10s` | 换靶频率 |
| `err_p50` / `err_p90` | 瞄点与目标锚点的像素偏差分位（`dist_obs`） |
| `settled_ratio` | 扣除在途位移后残差 ≤5 px 的时间占比（`dist_now`） |

口径提醒：**只在选中目标的帧落行**，所以"锁头率"不能数行数，要用断锁间隙占比估。

---

## 三、`trace.csv` 的 19 列

```
t, aim_x, aim_y, cnt_x, cnt_y, px2cnt, switched, n_det, anchor,
dist_obs, dist_now, pipe_ms, dt, has_lock, miss, pending, shots, recoil_active, recoil_cnt
```

| 列 | 含义 |
| :--- | :--- |
| `t` | 控制时刻（板端 `perf_counter`） |
| `aim_x/aim_y` | 本帧选中的瞄点（ROI 像素） |
| `cnt_x/cnt_y` | 本帧下发的 HID counts |
| `px2cnt` | 当帧使用的像素/计数比 |
| `switched` | 本帧是否换靶 |
| `n_det` | 当帧检出框数 |
| `anchor` | 瞄点来源：`head` / `head_prior` / `chest` / `head_miss` |
| `dist_obs` | 目标锚点与准星的原始像素距离 |
| `dist_now` | 扣除在途位移后的残差 |
| `pipe_ms` | 抓帧到本帧控制的真实间隔 |
| `dt` | 距上一行的间隔 |
| `has_lock` / `miss` / `pending` | 选靶状态机内部状态 |
| `shots` | 累计击发数 |
| `recoil_active` / `recoil_cnt` | 当帧是否在压枪、压枪量（counts） |

---

## 四、复现条件（尽量一致才有对比价值）

1. 同一块板、同一台 PC、同一个模型档案（`delta_416`）；
2. 游戏设**无边框窗口**、固定分辨率与灵敏度；
3. 三段场景各 2 分钟以上：30 m 静止靶 / 5–10 m 横移 / 40 m 远景带遮挡；
4. 采集期间不改参数、不切窗口；
5. 记录当时的 `rkaim model inspect` 输出与 `configs/profiles/<name>.yaml`。

---

## 五、这些数字的边界

- 只代表"当时那台机器上的表现"；换硬件、换游戏、换参数都会变。
- `lat_p50` 是管道延迟，和推理耗时（`docs/02-hardware.md` 表里的 NPU 数字）不是一个量。
- 仿真门禁（1、7）在**理想检测**下运行，没有遮挡、没有跳帧，比实机乐观。
