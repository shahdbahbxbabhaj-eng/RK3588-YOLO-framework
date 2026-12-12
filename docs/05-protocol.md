# 05 · 接口与数据契约

写死的东西都在这里。改之前先看一遍，尤其是状态键与输出顺序。

---

## 一、UDP：PC → 板端（AROI）

```
偏移  0 : magic  "AROI"        4 字节
      4 : seq    uint32         大端
      8 : pc_ts  float64        大端，PC 侧 time.time()
     16 : flags  uint16         大端
     18 : roi_px uint16         大端（本帧 ROI 边长）
     20 : JPEG  payload
```

- 头固定 16 字节：`struct "<!4sIdHH"` → `protocol.HEADER_FMT`
- `flags`：`bit0 = 请求 AACK`，`bit1 = 人手物理左键按下`（板端据此触发前馈压枪）
- 单包上限 `65507` 字节（UDP datagram 天花板）；JPEG 超过 **60 KB** 时自动降质量到 Q65
- 接收端**非阻塞排空**缓冲区，只保留最新一帧；旧帧静默丢弃

## 二、UDP：板端 → PC（AACK）

```
偏移 0 : magic "AACK"
     4 : seq       uint32      回显
     8 : pc_ts     float64     回显
    16 : decode_ms float32     板端解码耗时
```

仅当 `flags & 1` 时回包。PC 侧据此算 RTT（实测 11.75 ms）。

---

## 三、HTTP API（板端 `:8090`）

| 方法 | 路径 | 作用 |
| :--- | :--- | :--- |
| GET | `/` | 面板（`ui/panel.html`） |
| GET | `/panel.css` `/panel.js` | 面板静态资源 |
| GET | `/api/state` | 完整运行态快照（JSON） |
| GET | `/stream.mjpg` | 约 15 Hz 画框 MJPEG |
| POST | `/api/patch` | **单键**增量更新并立即持久化 |
| POST | `/api/calibrate` | 触发一次 px/count 标定 |
| POST | `/api/switch_profile` | `{"profile_name": "..."}` 热切档（先强制关瞄准） |
| POST | `/api/shutdown_cool` | 释放左键并请求退出，便于 systemd 还原调频 |

**`/api/patch` 的规则**（踩过坑）：一次只接受一个键。批量下发会被拒，
`pc/streamer.py::http_patch()` 也只发一个键。原因：整包覆盖会互相踩掉对方刚改的值，
并且在网络半通时会把安全开关（`enabled`）写回旧值。

`/api/patch` 的返回值：

```json
{"ok": true, "applied": {"enabled": true}, "state": { …完整快照… }}
```

---

## 四、运行态（`/api/state` 与 `profiles/<name>.json`）

键的**唯一真值**是 `rkaim/protocol.py`：`NUMERIC`（含默认值与上下限）、`BOOLS`、
`TEXT`、`TELEMETRY`。写新键只改那个文件。

按用途分组：

| 组 | 键 |
| :--- | :--- |
| 档案 | `profile_name` `display_name` `model_file` `imgsz` `nc` `class_roles` |
| 总开关 | `enabled` `auto_fire` |
| 几何 | `roi_px` `fov_radius` `radius_cm` |
| 选靶 | `conf_thres` `aim_part` `head_fallback` `aim_mode` `aim_y_bias` `head_anchor_ratio` `chest_anchor_ratio` `enable_body` `enable_friendly_veto` `enable_ignore_down` `prone_guard` `prone_hw` `far_chest_h` `miss_ratio` `min_box_px` |
| 锁靶 | `lock_gate_px` `miss_frames` `acquire_confirm_frames` `switch_same_px` `switch_margin_px` `switch_frames` |
| 控制 | `px2cnt` `focal_px` `kp_far` `kp_near` `deadzone_px` `pre_delay_s` `soft_follow` `auto_gain` `aim_smooth` |
| 预测 | `lead_extra_s` `lead_max_s` `max_lead_px` `lead_min_speed` `lead_speed_cap` `lead_cut_px` `kf_always` `kf_max_speed` `track_kp` `track_boost` |
| 人手化 | `humanize` `react_min_s` `react_max_s` |
| 压枪 | `recoil_on` `recoil_px` `recoil_h_px` `recoil_ms` `recoil_recover` |
| 弹道 | `ballistic_on` `muzzle_mps` `zero_m` `target_h_m` `aim_dx` `aim_dy` `reticle_on` `reticle_gain` |
| HID / 击发 | `hid_jitter` `fire_cd_s` `fire_hold_s` |
| 遥测（只读，不落盘） | `fps` `lat_ms` `pipe_ms` `n_det` `shots` `boxes` `lock` `pred_xy` `primary_idx` `anchor_kind` `friendly_veto_active` `calib_msg` `recoil_active` `recoil_cnt_out` `frame_px` `stage_ms` `available_profiles` |

规则：

- 数值键**钳位而不是拒绝**——越界值被夹到边界，安全写入永远成功；
- `enabled` / `auto_fire` 是运行期开关，**永不写入出厂 JSON**，重启不会自己抢鼠标；
- 遥测键不接受 PATCH、不持久化。

---

## 五、张量契约

```python
pool.get_latest_result() -> (cap_ts, done_ts, dets) | None
# dets: float32 [M, 6] = (x1, y1, x2, y2, conf, class_id)，坐标在 ROI 像素系
```

- 结果按 `cap_ts` 单调递增过滤，慢 worker 不会用旧帧覆盖新帧；
- 模型坐标为模型输入系（如 416），`engine` 负责乘 `roi_px/imgsz` 回投 ROI；
- `crop_mode=1` 时不平移缩放，直接加 `crop_off`。

九输出模型的张量顺序（`split9`）：

```
[box_8, cls_8, sum_8, box_16, cls_16, sum_16, box_32, cls_32, sum_32]
box_*: [1, 64, H, W]  = 4 边 × 16 个 DFL bin
cls_*: [1, nc, H, W]
sum_*: [1, 1, H, W]   = 全 1 权重 1×1 Conv(nc→1)，不是 ReduceSum
```

---

## 六、trace CSV（19 列，顺序冻结）

```
t, aim_x, aim_y, cnt_x, cnt_y, px2cnt, switched, n_det, anchor,
dist_obs, dist_now, pipe_ms, dt, has_lock, miss, pending, shots, recoil_active, recoil_cnt
```

列含义见 `docs/03-limitations.md` 第三节。`protocol.trace_row()` 是唯一写入口，
`bench score` 是唯一读入口；两者必须同时改。

---

## 七、板端环境红线（写进契约，不是建议）

1. `numpy < 2.0`：破坏 `rknn-toolkit-lite2` C ABI；
2. OpenCV 是 headless：`cv2.imshow` 不存在；
3. Web 用标准库 `ThreadingHTTPServer`，不引入 Flask/FastAPI；
4. INT8 量化 `normal`，编译用 `/home/cat/rknn_build_env/bin/python`；
5. 三核 = 三个 `RKNNLite` 实例 + `NPU_CORE_0/1/2`，`data_format="nhwc"`；
6. **不要 `rmdir /sys/kernel/config/usb_gadget/*/functions/hid.*`**（Linux 5.10 内核死锁），
   一律走 `/usr/bin/usbdevice` 与 `/etc/usbdevice.d/` hook；
7. 主循环每一轮与 `finally` 都必须 `release_fire_if_due(..., force_on_exit=True)`，
   绝不卡左键。
