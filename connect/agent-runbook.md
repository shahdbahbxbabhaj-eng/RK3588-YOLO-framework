# Agent Runbook · 新 RK3588 板接入

> 执行者：agent。每一步都有「命令 → 期望输出 → 判据」。**判据不过不许进下一步**，先查 `troubleshooting.md`。
> 占位符约定：`<板IP>` 默认 `192.168.138.10`，`<别名>` 默认 `lubancat`，`<sudo密码>` 找用户现场要。

---

## P0 · 物料与上电前检查

**动作**：确认四件套到位、线插对口。

| 检查 | 命令 / 观察 | 期望 |
| :--- | :--- | :--- |
| MIPI 排线 | 目视：DSI 座卡扣压紧、金色触点朝下 | 插好 |
| HDMI | 一头板子 HDMI OUT，一头显示器 | 显示器有信号源 |
| 网线 | 板子 **ETH1**（不是 ETH0）↔ PC 网口 | 两端都插到底 |
| USB 数据线 | 板子 **OTG/Type-C** ↔ PC | PC 有"叮"声（枚举） |
| 上电 | 最后插电源 | 板子指示灯亮 |

**判据**：四件套都在位，且网线插在 ETH1。

---

## P1 · 视觉确认（系统在不在）

**动作**：看两块屏。

| 观察点 | 有画面 → | 黑屏 → |
| :--- | :--- | :--- |
| HDMI 显示器 | 系统已在，继续 P2 | 查 `troubleshooting.md#t1` |
| MIPI 7″ 屏 | 应用面板（Chromium kiosk）或桌面 | 查 `troubleshooting.md#t2` |

**判据**：HDMI 上有桌面或登录界面。**只有 HDMI 出画面，才有后续一切。**

---

## P2 · 网络链路（板子 ↔ PC）

### P2.1 PC 侧先自检

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File connect/checks/probe_pc.ps1
```

> 必须带 `-ExecutionPolicy Bypass`：默认策略会拦未签名脚本（`无法加载文件…未进行数字签名`），见 `troubleshooting.md#t17`。

期望关键字段：

```json
{
  "adapters": [{"name":"以太网","status":"Up","speed":"1 Gbps","ipv4":"192.168.138.1","prefix":24}],
  "arp_138": [{"ip":"192.168.138.10","mac":"32-ec-e0-c4-32-21"}],
  "tcp22": {"192.168.138.10": true}
}
```

### P2.2 三层判据（顺序不可跳）

| 层 | 命令 | 通过判据 |
| :--- | :--- | :--- |
| 物理 | `Get-NetAdapter -Name '以太网'` | `Status = Up`，`LinkSpeed = 1 Gbps` |
| 二层 | `arp -a -N 192.168.138.1` | **出现 `192.168.138.10` 一行** ← 决定性判据 |
| 三层 | `Test-NetConnection 192.168.138.10 -Port 22` | `TcpTestSucceeded = True` |

> ⚠️ 不要用 ICMP 判链路：部分执行环境禁用 ICMP，`ping` 会给出假阴性（连回环都失败）。

### P2.3 PC 侧没有 192.168.138.1 时

```powershell
New-NetIPAddress -InterfaceAlias '以太网' -IPAddress 192.168.138.1 -PrefixLength 24
```

若返回 `Access is denied`：**本机网卡配置被策略锁住，不要绕**。改走 `troubleshooting.md#t3`（板端配 IP + USB 通道进场）。

### P2.4 有 ARP 没 TCP22

板子有 IP 但 SSH 服务没起，或防火墙拦了。走 P3.2 的 RNDIS 通道进去查。

**判据**：`arp` 有 `.10` **且** TCP22 通。二者缺一都停在本阶段。

---

## P3 · 首次登录

### P3.1 直连 SSH（首选）

```powershell
ssh -o StrictHostKeyChecking=accept-new cat@192.168.138.10
# 首次输入板端密码（找用户要，不要写进任何文件）
```

登录后立刻确认身份：

```bash
hostname; uname -r; ip -br a | grep -v ' lo '
```

期望：`hostname` 是板名、内核 `5.10.x`、`eth1 UP 192.168.138.10/24`。

### P3.2 备选：USB RNDIS 通道

在板子上（HDMI 桌面终端，或已通过 P3.1 进去）执行：

```bash
echo <sudo密码> | sudo -S bash /opt/rkaim/hardware/usb_switch.sh rndis
```

PC 侧会出现 `192.168.137.x` 网卡，然后：

```powershell
ssh cat@192.168.137.10
```

### P3.3 备选：UART 串口

接线 3 针（GND / TX / RX 交叉），串口工具 `115200 8N1`，回车出登录提示。

### P3.4 装公钥（一次性）

```powershell
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh cat@192.168.138.10 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```

写别名（追加到 `%USERPROFILE%\.ssh\config`）：

```
Host <别名>
    HostName 192.168.138.10
    User cat
    Port 22
    IdentityFile ~/.ssh/id_ed25519
    StrictHostKeyChecking accept-new
```

**判据**：`ssh <别名> "echo OK"` 免密返回 `OK`。

---

## P4 · 板端事实采集

```powershell
scp -p connect/checks/probe_board.sh <别名>:/tmp/probe_board.sh
ssh <别名> "tr -d '\r' < /tmp/probe_board.sh > /tmp/pb.sh && bash /tmp/pb.sh"
```

> PowerShell 不支持 `< file` 重定向，所以走 `scp + 远端落盘`；`tr -d '\r'` 是必须的，Windows 写出的 CRLF 会让 bash 报 `$'\r': command not found`。

期望 JSON 关键字段（以实测板 LubanCat-5 V2 为例）：

```json
{
  "hostname": "lubancat",
  "kernel": "5.10.160",
  "os": "Debian GNU/Linux 11 (bullseye)",
  "model": "Embedfire LubanCat-5 V2",
  "cpu_cores": 8,
  "mem_total_kb": 3995448,
  "sudo_nopasswd": true,
  "net": [{"dev": "eth1", "state": "UP", "inet": "192.168.138.10/24"}],
  "npu": {"devfreq": ["fdab0000.npu"], "governor": "rknpu_ondemand",
          "driver_version": "RKNPU driver: v0.9.8", "module": "builtin"},
  "display": {"drm_connectors": ["card0-HDMI-A-1", "card0-HDMI-A-2", "card0-DP-1"],
              "dmesg_dsi_panel": "...mipi_dsi0_power...",
              "dmesg_hdmirx": "...hdmirx-controller driver probe ok..."},
  "hidg": {"path": "/dev/hidg0", "mode": "666 root:root", "report_length": "8",
           "vid": "0x046d", "pid": "0xc077", "product": "USB Optical Mouse"},
  "py_ai": {"version": "3.9.2", "numpy": "1.26.4", "cv2": "4.11.0", "rknnlite": "ok"},
  "py_build": {"version": "3.9.2", "onnx": "1.14.1"},
  "services": {"zeus-engine": "active", "zeus-kiosk": "active", "ssh": "active"}
}
```

**判据**：JSON 字段齐全；`npu.devfreq` 非空且 `driver_version` 有值；`hidg.path` 存在且 `report_length` 非空；`py_ai.version` 是 3.9.x；`display.dmesg_dsi_panel` 里出现 `mipi_dsi` 即证明 MIPI 通道已上电。

---

## P5 · OTG 双身份校验

板子 Type-C 同一时刻只能是 **HID 鼠标** 或 **RNDIS 网卡**。

| 身份 | 板端命令 | PC 侧观察 | 用途 |
| :--- | :--- | :--- | :--- |
| HID | `sudo bash hardware/usb_switch.sh hid` | 出现 `VID_046D&PID_C077` 的 HID 鼠标 | 伺服输出 |
| RNDIS | `sudo bash hardware/usb_switch.sh rndis` | 出现 `192.168.137.x` 网卡 | 备用网络 |

> 板端若 `sudo -n true` 成功（`probe_board.sh` 的 `sudo_nopasswd` 为 `true`），把 `sudo` 换成 `sudo -n`，全程不弹密码。

```bash
cat /sys/kernel/config/usb_gadget/*/functions/hid.*/report_length
```

期望：`8`（描述符伪装后的 8 字节报告）或 `5`（原厂 5 字节）。记下这个值 —— 它决定 `hid.py` 走哪条打包分支。

**判据**：切换后 PC 侧设备枚举符合预期；`report_length` 已记录。

---

## P6 · 冒烟（证明这条链路真能用）

```powershell
# 1) 往返传文件
"probe" | Out-File -Encoding ascii $env:TEMP\smoke.txt
scp $env:TEMP\smoke.txt <别名>:/tmp/smoke.txt
ssh <别名> "cat /tmp/smoke.txt"

# 2) 面板 HTTP
curl.exe -s -o NUL -w "%{http_code}" http://192.168.138.10:8090/api/state

# 3) NPU 空跑（确认能加载模型）
ssh <别名> "/home/cat/ai_env/bin/python -c \"import numpy as np;from rknnlite.api import RKNNLite;r=RKNNLite(verbose=False);print(r.load_rknn('/opt/rkaim/models/model.rknn'), r.init_runtime())\""
```

| 检查 | 通过判据 |
| :--- | :--- |
| scp 往返 | 两边内容一致 |
| `:8090` | HTTP `200` |
| NPU | `load_rknn` 与 `init_runtime` 返回 `0` |

---

## P7 · 存档（这一步不做等于没接）

1. 把 P4 的 JSON 填进 `docs/02-hardware.md` 的对应表：型号 / 内核 / 内存 / NPU / DRM / hidg 报告长度 / Python 版本 / 服务。
2. 把地址与路径写进 `configs/machine.yaml`：

```yaml
board:
  host: 192.168.138.10
  ssh_alias: <别名>
  board_root: /opt/rkaim
```

3. 若做过系统级改动（服务、udev、gadget、桌面自启），在 `docs/02-hardware.md` 的「系统级改动」小节追加一行：日期 + 改了什么 + 怎么回退。

**判据**：`docs/02-hardware.md` 的表格无空行，`configs/machine.yaml` 存在且 `rkaim doctor` 能读到。

---

## 附：阶段判据总表（agent 自检用）

| 阶段 | 一句话判据 |
| :--- | :--- |
| P0 | 四件套在位，网线在 ETH1 |
| P1 | HDMI 出画面 |
| P2 | `arp` 有 `.10` **且** TCP22 通 |
| P3 | `ssh <别名> "echo OK"` 免密通 |
| P4 | probe JSON 字段齐全，`npu`/`hidg` 非空 |
| P5 | 切 HID/RNDIS 后 PC 侧枚举符合预期，`report_length` 已记录 |
| P6 | scp 往返一致 + `:8090` 返回 200 + NPU 返回 0 |
| P7 | `docs/02-hardware.md` 与 `configs/machine.yaml` 已填 |
