#!/usr/bin/env bash
# probe_board.sh - collect board facts as one JSON object on stdout.
# Read-only. Uses `sudo -n` when passwordless sudo is available, degrades to
# unprivileged values otherwise (fields become "" / false).
# Usage:  bash probe_board.sh
#         ssh <alias> "bash -s" < probe_board.sh
set +e

j() { printf '%s' "$1" | tr -d '\r' | sed 's/\\/\\\\/g; s/"/\\"/g'; }
have() { command -v "$1" >/dev/null 2>&1 && echo true || echo false; }
json_arr() { printf '[%s]' "$(printf '%s' "$1" | sed 's/[^,][^,]*/"&"/g')"; }

# ---- privilege probe (never prompts) ----
if sudo -n true 2>/dev/null; then SUDO="sudo -n"; SUDO_OK=true; else SUDO=""; SUDO_OK=false; fi

HOSTNAME_V=$(hostname 2>/dev/null)
KERNEL_V=$(uname -r 2>/dev/null)
OS_V=$(grep -m1 '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"')
MODEL_V=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null)
CORES_V=$(nproc 2>/dev/null)
MEM_KB=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null)
UP_V=$(cut -d. -f1 /proc/uptime 2>/dev/null)

# ---- network ----
NET_JSON=""
while read -r dev state rest; do
  [ -z "$dev" ] && continue
  inet=$(printf '%s' "$rest" | awk '{print $1}')
  [ -z "$inet" ] && inet="-"
  NET_JSON="$NET_JSON{\"dev\":\"$(j "$dev")\",\"state\":\"$(j "$state")\",\"inet\":\"$(j "$inet")\"},"
done < <(ip -br a 2>/dev/null | grep -v ' lo ')
NET_JSON="[${NET_JSON%,}]"

# ---- npu ----
NPU_DEV_LIST=$(ls -d /sys/class/devfreq/*npu* 2>/dev/null | xargs -r -n1 basename | tr '\n' ',')
NPU_DEVS=$(json_arr "$(printf '%s' "$NPU_DEV_LIST" | sed 's/,$//')")
NPU_GOV=$(cat /sys/class/devfreq/fdab0000.npu/governor 2>/dev/null)
NPU_VER=$($SUDO cat /sys/kernel/debug/rknpu/version 2>/dev/null | head -1)
NPU_KO=$(grep -i rknpu /proc/modules 2>/dev/null | awk '{print $1}' | head -1)
[ -z "$NPU_KO" ] && [ -n "$NPU_VER" ] && NPU_KO="builtin"

# ---- display ----
# MIPI DSI panels often bind directly to a panel driver and expose no `cardN-DSI-x`
# connector node, so the dmesg lines are the only reliable MIPI evidence.
DRM_JSON=$(json_arr "$(ls /sys/class/drm/ 2>/dev/null | grep -E '^card[0-9]+-' | paste -sd, -)")
DSI_LOG=$($SUDO dmesg 2>/dev/null | grep -iE 'dsi|panel' | tail -4 | tr '\n' '|')
DSI_LOG=$(printf '%s' "$DSI_LOG" | sed 's/|$//')
HDMIRX_LOG=$($SUDO dmesg 2>/dev/null | grep -iE 'hdmirx' | tail -3 | tr '\n' '|')
HDMIRX_LOG=$(printf '%s' "$HDMIRX_LOG" | sed 's/|$//')

# ---- hid gadget ----
HIDG_PATH=""
[ -e /dev/hidg0 ] && HIDG_PATH="/dev/hidg0"
HIDG_MODE=$(stat -c '%a %U:%G' /dev/hidg0 2>/dev/null)
REPORT_LEN=$(cat /sys/kernel/config/usb_gadget/*/functions/hid.*/report_length 2>/dev/null | head -1)
GADGET_VID=$(cat /sys/kernel/config/usb_gadget/*/idVendor 2>/dev/null | head -1)
GADGET_PID=$(cat /sys/kernel/config/usb_gadget/*/idProduct 2>/dev/null | head -1)
GADGET_SERIAL=$(cat /sys/kernel/config/usb_gadget/*/strings/0x409/serialnumber 2>/dev/null | head -1)
GADGET_PROD=$(cat /sys/kernel/config/usb_gadget/*/strings/0x409/product 2>/dev/null | head -1)

# ---- python environments ----
AI_PY="${AI_PY:-/home/cat/ai_env/bin/python}"
BLD_PY="${BLD_PY:-/home/cat/rknn_build_env/bin/python}"
AI_VER=$("$AI_PY" -c 'import sys;print(sys.version.split()[0])' 2>/dev/null)
AI_NUMPY=$("$AI_PY" -c 'import numpy;print(numpy.__version__)' 2>/dev/null)
AI_CV2=$("$AI_PY" -c 'import cv2;print(cv2.__version__)' 2>/dev/null)
AI_RKNN=$("$AI_PY" -c 'import rknnlite;print("ok")' 2>/dev/null)
BLD_VER=$("$BLD_PY" -c 'import sys;print(sys.version.split()[0])' 2>/dev/null)
BLD_TOOLKIT=$("$BLD_PY" -c 'import rknn;print(getattr(rknn,"__version__","?"))' 2>/dev/null)
BLD_ONNX=$("$BLD_PY" -c 'import onnx;print(onnx.__version__)' 2>/dev/null)

# ---- services ----
svc() { systemctl is-active "$1" 2>/dev/null | head -1; }
S_ENGINE=$(svc zeus-engine); S_KIOSK=$(svc zeus-kiosk); S_SSH=$(svc ssh)

# ---- disk ----
DISK=$(df -h / 2>/dev/null | awk 'NR==2{print $2" used "$3" avail "$4}')

cat <<EOF
{
  "hostname": "$(j "$HOSTNAME_V")",
  "kernel": "$(j "$KERNEL_V")",
  "os": "$(j "$OS_V")",
  "model": "$(j "$MODEL_V")",
  "uptime_s": ${UP_V:-0},
  "cpu_cores": ${CORES_V:-0},
  "mem_total_kb": ${MEM_KB:-0},
  "disk_root": "$(j "$DISK")",
  "sudo_nopasswd": ${SUDO_OK},
  "net": $NET_JSON,
  "npu": {
    "devfreq": $NPU_DEVS,
    "governor": "$(j "$NPU_GOV")",
    "driver_version": "$(j "$NPU_VER")",
    "module": "$(j "$NPU_KO")"
  },
  "display": {
    "drm_connectors": $DRM_JSON,
    "dmesg_dsi_panel": "$(j "$DSI_LOG")",
    "dmesg_hdmirx": "$(j "$HDMIRX_LOG")"
  },
  "hidg": {
    "path": "$(j "$HIDG_PATH")",
    "mode": "$(j "$HIDG_MODE")",
    "report_length": "$(j "$REPORT_LEN")",
    "vid": "$(j "$GADGET_VID")",
    "pid": "$(j "$GADGET_PID")",
    "serial": "$(j "$GADGET_SERIAL")",
    "product": "$(j "$GADGET_PROD")"
  },
  "py_ai": {
    "interpreter": "$(j "$AI_PY")",
    "version": "$(j "$AI_VER")",
    "numpy": "$(j "$AI_NUMPY")",
    "cv2": "$(j "$AI_CV2")",
    "rknnlite": "$(j "$AI_RKNN")"
  },
  "py_build": {
    "interpreter": "$(j "$BLD_PY")",
    "version": "$(j "$BLD_VER")",
    "rknn_toolkit2": "$(j "$BLD_TOOLKIT")",
    "onnx": "$(j "$BLD_ONNX")"
  },
  "services": {
    "zeus-engine": "$(j "$S_ENGINE")",
    "zeus-kiosk": "$(j "$S_KIOSK")",
    "ssh": "$(j "$S_SSH")"
  },
  "tools": {
    "ip": $(have ip),
    "nmcli": $(have nmcli),
    "v4l2-ctl": $(have v4l2-ctl),
    "systemctl": $(have systemctl)
  }
}
EOF
