# Troubleshooting · 接线与联通

> 用法：先跑 `agent-runbook.md` 的对应阶段，卡的哪一步就查下表的同名编号。
> 每条结构：**症状 → 判据（怎么确认是它）→ 动作**。

---

<a id="t1"></a>
## T1 · HDMI 黑屏（板子有电但显示器无信号）

**判据**：板子电源灯亮、风扇转；显示器提示无信号；串口/网络都无响应。

**动作**
1. 换 HDMI 线、换显示器输入源（很多显示器有 HDMI1/HDMI2）。
2. 确认插的是 **HDMI OUT**（部分板子有 HDMI IN，别插错）。
3. 换 12 V 独立电源（Type-C 供电不足会导致反复重启）。
4. 仍黑屏 → 板子没有可启动系统，需要烧录镜像（厂商文档），**本框架不覆盖烧录**。

---

<a id="t2"></a>
## T2 · HDMI 有桌面，MIPI 黑屏

**判据**：`ls /sys/class/drm/` 里没有 `card*-DSI-*`，或 kiosk 服务没起。

**动作**
1. `ls /sys/class/drm/ | grep -i dsi` —— 没有 DSI 连接器说明排线没插好或设备树没开。
2. 断电重插 DSI 排线（**必须断电**，带电插拔烧屏）。
3. 应用侧：`systemctl status zeus-kiosk`，未启动则 `systemctl restart zeus-kiosk`。

---

<a id="t3"></a>
## T3 · PC 侧改网卡被拒（`Access is denied`）

**判据**：`New-NetIPAddress` / `netsh interface ipv4 add address` 返回 `Access is denied`，而 `net session` 正常。

**含义**：执行环境对网卡配置写入做了策略拦截。**不要尝试绕过**。

**动作（按顺序试）**
1. 让用户手动在「网络和 Internet → 以太网 → IP 设置」里填 `192.168.138.1 / 24`；
2. 或走板端配 IP + USB 通道（T4），从板子侧把网络修好。

---

<a id="t4"></a>
## T4 · PC 有 1 Gbps link，但 ARP 里没有 `192.168.138.10`

**判据**：`Get-NetAdapter` 显示 Up / 1 Gbps；`arp -a -N 192.168.138.1` 只有广播与组播条目。

**这是最高频的一条。** ARP 是二层，板子只要有 `138.x` 地址就必须应答，不应答说明它在这条线上没有该网段地址。

**动作（按概率排序）**
1. **插错网口**：网线从 ETH0 换到 **ETH1**。换完重新 `arp -a`，出现 `.10` 即通（本项目实测过两次）。
2. **板端 IP 被改/未激活**：从 HDMI 桌面终端进入，执行
   ```bash
   ip -br a                       # 看 eth1 有没有 192.168.138.10
   nmcli -t -f NAME,DEVICE con show
   sudo nmcli con up eth1-pc      # 激活原档案
   # 实在没有就补一个
   sudo ip addr add 192.168.138.10/24 dev eth1
   ```
3. **板子根本不在 Linux**：看 HDMI（T1）。

---

<a id="t5"></a>
## T5 · `ping` 全部失败，但网络其实是好的

**判据**：`ping 127.0.0.1` 都报 `transmit failed / Ping 请求期间发生异常`。

**含义**：执行环境禁用 ICMP。**所有 ping 结果无效**，包括对板子的。

**动作**：改用 `arp -a`（二层）与 `Test-NetConnection -Port 22`（三层 TCP）判定。本手册全部判据已按此设计。

---

<a id="t6"></a>
## T6 · 插了 USB 数据线，PC 上没有新网卡

**判据**：`Get-NetAdapter` 只有原有网卡；`Get-PnpDevice` 里也看不到 RNDIS。

**动作**
1. 板端当前很可能是 **HID 鼠标**身份（`Get-PnpDevice` 里会出现 `VID_046D&PID_C077` 或 `VID_2207&PID_0020` 的 HID 设备）—— 这是设计如此，一个 Type-C 同一时刻只能一种身份。
2. 切到网卡身份：板端执行 `sudo bash <board_root>/hardware/usb_switch.sh rndis`，PC 会出现 `192.168.137.x`。
3. 线材问题：只充电的 USB 线没有数据线芯，换线。

---

<a id="t7"></a>
## T7 · SSH 拒绝连接（`Connection refused`）

**判据**：TCP 连接被立刻拒绝，而不是超时。

**含义**：IP 通、端口没开。

**动作**：`systemctl status ssh`；未装则 `sudo apt install openssh-server`。或在板端 `ss -tlnp | grep :22` 确认监听地址。

---

<a id="t8"></a>
## T8 · SSH 超时（`Connection timed out`）

**判据**：SYN 发出去无回应（与 T7 的 refused 区分）。

**动作**：板端有 IP 但不回包 —— 查 T4；若板端开了防火墙，临时 `sudo iptables -F` 验证（验证完恢复）。

---

<a id="t9"></a>
## T9 · 首次登录密码不对

**判据**：`Permission denied (publickey,password)`。

**动作**：找用户要；出厂默认密码见板卡厂商文档（登录后第一件事就是改掉并装公钥）。**密码只用于当场登录，不写进仓库任何文件。** 装公钥见 runbook P3.4。

---

<a id="t10"></a>
## T10 · `report_length` 是 5 还是 8

**判据**：`cat /sys/kernel/config/usb_gadget/*/functions/hid.*/report_length`

| 值 | 含义 | 打包格式 |
| :- | :--- | :--- |
| `5` | 原厂描述符（VID 2207 / PID 0020） | `<Bhh>` 5 字节 |
| `8` | 自定义描述符（如 VID 046D / PID C077） | `<BBhhbb>` 8 字节 |

**动作**：把值记进 `docs/02-hardware.md`。`hid.py` 启动时会读这个值自动选格式，**不要硬编码**。

---

<a id="t11"></a>
## T11 · 切 gadget 后内核报错 / 板子卡死

**判据**：`dmesg` 里 usb gadget 相关 oops；`/dev/hidg0` 消失后不回来。

**含义**：在 Linux 5.10 上对 configfs 的 `hid.*` 目录执行 `rmdir` 会触发内核死锁。

**动作**：重启板子，改用 `/usr/bin/usbdevice` + `/etc/usbdevice.d/` hook 切换（本框架的 `hardware/usb_switch.sh` 已按此实现）。**永远不要手写 `rmdir`。**

---

<a id="t12"></a>
## T12 · NPU 不可用（`init_runtime` 返回非 0）

**判据**：`ls /sys/class/devfreq/ | grep npu` 为空，或 `rknpu` 驱动未加载。

**动作**
1. `cat /sys/class/devfreq/fdab0000.npu/governor` —— 应有 `rknpu_ondemand` 或 `performance`。
2. `dmesg | grep -i rknpu` 看驱动版本。
3. 权限：板端用户需在 `video`/`render` 组，或直接 `sudo` 跑一次验证。

---

<a id="t13"></a>
## T13 · `ImportError: numpy.core.multiarray failed to import`

**判据**：导入了 `rknnlite` 之后崩。

**含义**：`numpy >= 2.0` 破坏了 `rknn-toolkit-lite2` 的 C ABI。

**动作**：`pip install "numpy==1.26.4"`（本项目实测可用版本）。板端环境**不要**随手 `pip install -U numpy`。

---

<a id="t14"></a>
## T14 · `cv2.imshow` 报 `The function is not implemented`

**判据**：板端调用 GUI 函数时报错。

**含义**：板端装的是 `opencv-python-headless`，没有 GUI 后端。

**动作**：板端不要做任何窗口显示，一切可视化走 `:8090` 的 MJPEG 与面板（Chromium kiosk）。

---

<a id="t15"></a>
## T15 · 面板 `:8090` 打不开

**判据**：TCP22 通，但 `curl http://<板IP>:8090/api/state` 无响应。

**动作**
1. `systemctl status zeus-engine`，未起则 `systemctl restart zeus-engine`。
2. `ss -tlnp | grep 8090` 确认监听在 `0.0.0.0` 而不是 `127.0.0.1`。
3. 板端 `curl -s http://127.0.0.1:8090/api/state` 本地通、远端不通 → 绑定了回环地址。

---

<a id="t16"></a>
## T16 · scp 中文路径失败

**判据**：PC 侧路径含中文，`scp` 报 `No such file`。

**动作**：先 `cd` 到目标目录再用相对路径；或用 `scp -T`；Windows 侧文件名尽量 ASCII（`data/` 目录结构本身全英文，正常使用不会踩到）。

---

<a id="t17"></a>
## T17 · PowerShell 拒绝运行探测脚本

**判据**：`无法加载文件 …\probe_pc.ps1。未对文件进行数字签名。`

**动作**：不要改系统执行策略，直接在调用处绕过：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File connect/checks/probe_pc.ps1
```

`-ExecutionPolicy Bypass` 只对这一次进程生效，不改注册表。

---

<a id="t18"></a>
## T18 · MIPI 屏有画面，但 `drm_connectors` 里没有 DSI

**判据**：`display.drm_connectors` 只有 `card0-HDMI-A-*` / `card0-DP-1`，没有 `cardN-DSI-*`。

**含义**：这是 RK3588 的正常现象 —— MIPI 面板直接绑 panel 驱动，**不注册成标准 DRM connector 节点**。所以不能用 connector 列表判断 MIPI 是否正常。

**动作**：改看 dmesg 证据：

```bash
sudo dmesg | grep -iE 'dsi|panel' | tail -10
```

期望出现 `mipi_dsi0_power` / `mipi_dsi1_power` 的 regulator 使能行（本项目实测板即如此）。再配合 `systemctl is-active zeus-kiosk` = `active` 与屏上是否真出画面，三者一起判。

---

## 附：三分钟速查

| 现象 | 先查 |
| :--- | :--- |
| 什么都没反应 | HDMI 有没有画面（T1） |
| 有画面但 SSH 不进来 | ARP 有没有 `.10`（T4） |
| 有 ARP 但连不上 | 端口有没有开（T7/T8/T15） |
| USB 插了没反应 | 是不是 HID 身份（T6） |
| 板子卡死 | 是不是动过 gadget 目录（T11） |
| 推理报错 | numpy 版本（T13）/ NPU 驱动（T12） |
| 脚本跑不起来 | 执行策略（T17） |
| MIPI 判不出来 | connector 列表本来就看不到（T18） |
