# connect/ · 把一块新的 RK3588 板子接到电脑上

本目录是**给 agent 执行的**接线与开机联通手册。目标只有一个：

> 让一块全新的 RK3588 板子，在 **PC 上能用 `ssh <别名>` 直连**，并且把它的硬件事实采集完整，写进 `docs/02-hardware.md` 与 `configs/machine.yaml`。

人读 `README.md`（本文件）即可上手；agent 按 `agent-runbook.md` 逐阶段执行，遇到异常查 `troubleshooting.md`。

---

## 一、物料清单

| # | 物料 | 接哪 | 作用 | 无它会怎样 |
| :- | :--- | :--- | :--- | :--- |
| 1 | **MIPI 显示屏**（如 7″ 1024×600 触摸屏，DSI 排线） | 板子 DSI 座 | 应用主界面（Chromium kiosk `:8090`） | 应用没有显示面，只能靠 SSH 盲操作 |
| 2 | **HDMI 线** | 板子 HDMI OUT → 显示器 | **首次开机的唯一可信视觉**：有没有系统、IP 是多少、桌面起没起 | 首次开机等于盲盒 |
| 3 | **网线**（千兆） | 板子 **ETH1** ↔ PC 网口 | 主数据与控制通道（SSH / 推流 / 面板） | 只剩 USB 慢通道 |
| 4 | **USB 数据线**（能传数据的，不是只能充电的） | 板子 **OTG/Type-C** ↔ PC USB | 第二通道：RNDIS 网卡（`192.168.137.10`）或 HID 鼠标 | 网口配错时没有退路 |
| 5 | 可选：USB 键盘鼠标 | 板子 USB-A | 板子侧直接敲命令 | 改 IP 得靠 HDMI 桌面点虚拟键盘 |
| 6 | 可选：USB-TTL 串口（3 针 UART） | 板子调试口 ↔ PC | 最后的救命通道（115200 8N1） | 板子起不来时无从下手 |
| 7 | 可选：12 V 电源 | 板子 DC 口 | 供电（也可靠 Type-C 供电，取决于板型） | — |

> **ETH1 与 ETH0 必须分清**：多数 RK3588 板有两个千兆口。本项目约定 **ETH1 = 接 PC**（`192.168.138.10/24`），ETH0 空闲。插错口的现象是：PC 侧 link 1 Gbps 亮，但 **ARP 表里永远没有 `192.168.138.10`**。

---

## 二、接线图

```
                        ┌──────────────────────────────┐
   HDMI 显示器 ◄── HDMI ─┤                              ├─ DSI ──► MIPI 7″ 触摸屏
                        │      RK3588 板               │
   PC 网口  ◄── 网线 ───┤ ETH1 (192.168.138.10/24)     │
   PC USB   ◄── 数据线 ─┤ OTG/Type-C (RNDIS 或 HID)    │
                        │                              │
                        └──────────────────────────────┘
   PC 侧固定：静态 IP 192.168.138.1/24，无默认网关
```

**上电顺序（有讲究）**：先接 MIPI 排线 → 再接 HDMI → 再插网线 → 最后插 USB 与电源。
DSI 排线**带电插拔会烧屏**；USB 先插会让板子在网络没起来前就以 gadget 身份枚举。

---

## 三、agent 执行协议（8 条硬规则）

1. **先探测再动手**：第一步永远是 `checks/probe_pc.ps1`，拿到 JSON 再决定说什么。
2. **每阶段有判据**：`agent-runbook.md` 每节都有「通过判据」，判据不满足就停在该阶段，不越级。
3. **链路判定只信 ARP / TCP**：ICMP 在某些执行环境里被禁用（连 `ping 127.0.0.1` 都报错），会给出**假阴性**。判板子在不在线，看 `arp -a` 有没有那一行。
4. **改本机网卡前先试探**：`netsh interface ipv4 ...` 若返回 `Access is denied`，是沙箱策略拦截，**停止在本机改网卡**，改走板端配置或 USB 通道。
5. **仓库不放敏感物**：真实 IP 写 `configs/machine.yaml`；**sudo 密码向用户现场索取，任何情况下不写进仓库文件**；私钥不进仓库。
6. **板端禁碰 HID 目录**：`/sys/kernel/config/usb_gadget/*/functions/hid.*` 在 Linux 5.10 上 `rmdir` 会内核死锁，一律用 `usbdevice` 脚本切换。
7. **看不到画面先查线**：SSH 不通时，第一件事是确认 HDMI 与 MIPI 上有没有画面，而不是猜 IP。
8. **采集要落盘**：`probe_board.sh` 的 JSON 原样贴进 `docs/02-hardware.md` 对应表，并同步 `configs/machine.yaml`。
9. **PowerShell 脚本要带 `-ExecutionPolicy Bypass`**：默认策略会拦未签名脚本（`无法加载文件…未进行数字签名`）。统一用
   `powershell -NoProfile -ExecutionPolicy Bypass -File connect/checks/probe_pc.ps1`。
10. **`sudo -n` 先探再用**：板端若 `sudo -n true` 成功即可读 `dmesg` / `debugfs`（本机实测可用），失败则降级采集，**不要交互式要密码**。

---

## 四、最短路径（人读）

```
1. 接线（MIPI → HDMI → 网线 ETH1 → USB）→ 上电
2. HDMI 上看到桌面 / 登录界面          → 说明系统在，网络能配
3. PC：ipconfig 里「以太网」= 192.168.138.1/24
4. arp -a | findstr 192.168.138        → 出现 .10 即链路通
5. ssh cat@192.168.138.10              → 首次输密码
6. ssh-copy-id ~/.ssh/id_ed25519.pub   → 之后免密
7. bash connect/checks/probe_board.sh  → 采集事实，存档
```

---

## 五、文件索引

| 文件 | 谁看 | 内容 |
| :--- | :--- | :--- |
| [`agent-runbook.md`](agent-runbook.md) | **agent** | P0~P7 七阶段，每阶段：动作 / 命令 / 期望输出 / 判据 / 失败分支 |
| [`troubleshooting.md`](troubleshooting.md) | agent + 人 | 16 条症状 → 判据 → 动作 |
| [`checks/probe_pc.ps1`](checks/probe_pc.ps1) | agent | PC 侧一次性探测，输出 JSON（网卡/IP/路由/ARP/TCP22/USB 枚举） |
| [`checks/probe_board.sh`](checks/probe_board.sh) | agent | 板端事实采集，输出 JSON（型号/内存/NPU/DRM/hidg/Python/服务） |

---

## 六、与本框架其他部分的关系

```
connect/            把新板子接上网  ← 本目录
   ↓
docs/02-hardware.md  记录这块板子的事实（型号、内核、内存、NPU、hidg 报告长度）
   ↓
configs/machine.yaml 记录这块板子的地址（IP / ssh 别名 / 部署路径）
   ↓
rkaim board run      把引擎跑在这块板子上
```
