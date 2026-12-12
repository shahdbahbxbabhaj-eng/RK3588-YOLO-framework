# 02 · 硬件与运行环境

以下全部是本项目参考机器上 `connect/checks/probe_board.sh` 与 `probe_pc.ps1`
实采的结果，换板子时整张表都要重采一遍（`connect/agent-runbook.md` P4/P7）。

---

## 一、板端（部署侧）

| 项 | 实测值 | 备注 |
| :--- | :--- | :--- |
| 板卡 | **Embedfire LubanCat-5 V2**（RK3588） | `/proc/device-tree/model` |
| 系统 | **Debian GNU/Linux 11 (bullseye)** | |
| 内核 | **5.10.160** | 5.10 上 gadget 有已知坑，见 `docs/05-protocol.md` |
| CPU | 8 核（4×A76 + 4×A55） | 引擎 `taskset` 绑 4–7（A76 大核），`performance` 调频 |
| 内存 | **3.8 GiB**，swap 2.0 GiB | 4 GB 档；INT8 量化禁用 `mmse`，否则 OOM |
| 存储 | root 分区 29 G，已用约 10 G | |
| NPU | `fdab0000.npu`，三核 `NPU_CORE_0/1/2` | 驱动 **RKNPU v0.9.8**（编进内核，`builtin`） |
| NPU 调频 | `rknpu_ondemand`（空闲） | 跑引擎时锁 `performance`，退出必须还原 |
| 显示 | MIPI DSI 1024×600 + 电容触控 | **不注册 DRM connector**，见下 |
| 其他显示 | `card0-HDMI-A-1/2`、`card0-DP-1`、`card0-Writeback-1` | |
| HDMI 输入 | `rk_hdmirx` probe ok（`fdee0000.hdmirx-controller`） | 环出通路在这块板子上真实存在 |
| 网口 | **eth1** `192.168.138.10/24`（接 PC）；eth0 空闲 | 插错口是最高频故障，见 `connect/troubleshooting.md#t4` |
| USB OTG | `/dev/hidg0`，`666 root:root` | 当前即 HID 鼠标身份 |
| HID 报文 | **report_length = 8** | 自定义描述符；原厂是 5 |
| HID 身份 | `VID 0x046d` / `PID 0xc077` / `USB Optical Mouse` | 序列号由 gadget 生成 |
| sudo | **免密可用**（`sudo -n true` 成功） | 采集脚本据此读 `dmesg` / `debugfs` |

### 两套 Python 环境（不要混用）

| 用途 | 解释器 | 已装 |
| :--- | :--- | :--- |
| 推理 | `/home/cat/ai_env/bin/python` | Python **3.9.2**、numpy **1.26.4**、opencv-python-headless **4.11.0**、`rknn-toolkit-lite2` 2.3.0、onnxruntime、pillow |
| 编译 | `/home/cat/rknn_build_env/bin/python` | Python 3.9.2、`rknn-toolkit2` 2.3.0（aarch64）、onnx 1.14.1、setuptools |

RKNN 运行时自报：`librknnrt 2.3.0`、`driver 0.9.8`、`toolkit 2.3.0`、
`target RKNPU v2 / rk3588`、`framework ONNX`、`static_shape`。

### MIPI 屏为什么在 `drm_connectors` 里看不到

面板直接绑 panel 驱动，不暴露 `cardN-DSI-x` 节点。判断 MIPI 是否正常看 dmesg：

```bash
sudo dmesg | grep -iE 'dsi|panel'
# 期望：mipi_dsi0_power / mipi_dsi1_power 的 regulator 使能行
```

再配合 `systemctl is-active <面板服务>` 与屏上是否真出画面，三者一起判
（`connect/troubleshooting.md#t18`）。

---

## 二、PC 端（宿主侧）

| 项 | 实测值 |
| :--- | :--- |
| 显示器 | 2560×1440 @240 Hz，100% 缩放 |
| 显卡 | RTX 4060 Laptop（训练用，推理不需要） |
| 抓屏前置 | `SetProcessDpiAwareness(2)`，必须在 `import tkinter/dxcam` 之前 |
| 网口 | 千兆直连，静态 `192.168.138.1/24`，无默认网关 |
| 服务 | 板端 `:8090`（API + 面板）、`:9999/udp`（图传） |
| Python | 3.9+，`pip install -e ".[pc]"`（opencv / mss / dxcam） |

---

## 三、实测性能基线

| 指标 | 数值 | 条件 |
| :--- | :--- | :--- |
| UDP 单向 | **5.97 ms** @119.5 fps | 千兆直连，480×480 JPEG Q92 |
| JPEG 解码 | **2.01 ms** | 板端 `cv2.imdecode` |
| NPU 416（7 类，`decoded2`） | **20.9 ms** 单核 | `rknnlite` 单实例 |
| NPU 416（1 类，`split9`） | 10.7 ms 单核 / **253 FPS** 三核吞吐 | 同上 |
| NPU 320（7 类） | 约 12–14 ms 单核 | — |
| NPU 640 | 49.5 ms 单核 | 不建议实战 |
| 端到端 | **109.9 fps / 22–32 ms** | 416 + ROI 480 |
| HID | **0.996 ms/包**，1000 Hz | `/dev/hidg0` |
| AACK RTT | **11.75 ms** | — |
| HDMI RX 底噪 | **38.77 ms** | 环出通路，1920×1080@60 |

---

## 四、环境约束（踩过的坑，别重复）

1. **`numpy` 不能升到 2.0**：仓促升级会破坏 `rknn-toolkit-lite2` 的 C ABI，报
   `numpy.core.multiarray failed to import`。
2. **板端 OpenCV 是 headless**：`cv2.imshow` / `cv2.waitKey` 不存在，一切可视化走
   `:8090` 的 MJPEG。
3. **板端不装 Web 框架**：API 用标准库 `ThreadingHTTPServer`，别引入 Flask/FastAPI。
4. **INT8 量化固定 `normal`**：`mmse` 在 4 GB 板上会 OOM；编译必须用
   `/home/cat/rknn_build_env/bin/python`。
5. **三核推理要三个实例**：一个 `RKNNLite` 绑 `NPU_CORE_0_1_2` 对 batch=1 没有加速。
6. **gadget 不要手动 `rmdir`**：Linux 5.10 上删 `functions/hid.*` 会内核死锁，一律走
   `/usr/bin/usbdevice`（`hardware/usb_switch.sh` 已封装）。
7. **中文路径**：Windows 侧 `cv2.imread/imwrite` 对含中文的路径会失败，用
   `np.fromfile + imdecode` / `imencode + tofile`。
