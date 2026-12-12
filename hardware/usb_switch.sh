#!/usr/bin/env bash
# USB role switch for the board's OTG port.
#
#   usb_switch.sh hid      HID mouse (default identity, 8-byte report)  -> /dev/hidg0
#   usb_switch.sh stock    HID mouse, vendor identity (0x2207:0x0020, 5-byte)
#   usb_switch.sh rndis    remove the hook, restore usb0 (192.168.137.x)
#   usb_switch.sh status   what the port currently is
#
# One Type-C port can only be one of these at a time. The switch always goes
# through /usr/bin/usbdevice: on Linux 5.10 a manual rmdir of the configfs
# functions/hid.* directory deadlocks the kernel.
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
SUDO="${SUDO:-sudo}"
export SUDO

case "${1:-status}" in
  hid)
    exec "$HERE/hid_descriptor.sh" apply --vid 0x046d --pid 0xc077 --report 8 \
         --product "USB Optical Mouse" --manufacturer "Logitech"
    ;;
  stock)
    exec "$HERE/hid_descriptor.sh" apply --vid 0x2207 --pid 0x0020 --report 5 \
         --product "RK3588 Servo Mouse" --manufacturer "Rockchip"
    ;;
  rndis)
    $SUDO /usr/bin/usbdevice stop >/dev/null 2>&1 || true
    $SUDO rm -f /etc/usbdevice.d/rkaim_hid.sh
    $SUDO rmdir /etc/usbdevice.d 2>/dev/null || true
    sleep 1
    $SUDO setsid /usr/bin/usbdevice start >/dev/null 2>&1 || $SUDO /usr/bin/usbdevice start
    sleep 2
    ip -br addr show usb0 2>/dev/null || echo "usb0 not present yet"
    ;;
  status)
    exec "$HERE/hid_descriptor.sh" status
    ;;
  *)
    echo "usage: $0 {hid|stock|rndis|status}" >&2
    exit 2
    ;;
esac
