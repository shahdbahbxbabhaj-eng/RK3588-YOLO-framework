"""Global hotkeys without a GUI, driven by `GetAsyncKeyState` polling.

`press` edges only, so a held key fires once.  The streamer polls this in its
main loop; no window, no message pump, no Tk.
"""
from __future__ import annotations

import ctypes
import sys
from typing import Iterable

VK = {
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "END": 0x23, "HOME": 0x24, "INSERT": 0x2D, "DELETE": 0x2E, "PAUSE": 0x13,
    "ESC": 0x1B, "SPACE": 0x20, "TAB": 0x09,
    "MOUSE3": 0x04, "MOUSE4": 0x05, "MOUSE5": 0x06,
}

DEFAULT_BINDINGS = {
    "F8": "track",
    "F6": "fire",
    "F5": "calibrate",
    "F7": "aim_part",
    "F9": "stream",
    "END": "panic",
}


def key_to_vk(name: str) -> int:
    key = (name or "").upper()
    if key in VK:
        return VK[key]
    if len(key) == 1 and key.isalnum():
        return ord(key)
    return 0


def is_down(vk: int) -> bool:
    if sys.platform != "win32" or not vk:
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return False


class Hotkeys:
    """Edge-detecting poller over a name->action mapping."""

    def __init__(self, bindings: dict | None = None) -> None:
        self.bindings = {k.upper(): v for k, v in (bindings or DEFAULT_BINDINGS).items() if k}
        self._prev = {vk: False for vk in (key_to_vk(k) for k in self.bindings)}

    def poll(self) -> list[str]:
        fired: list[str] = []
        for name, action in self.bindings.items():
            vk = key_to_vk(name)
            if not vk:
                continue
            down = is_down(vk)
            if down and not self._prev.get(vk, False):
                fired.append(action)
            self._prev[vk] = down
        return fired

    def describe(self) -> list[tuple[str, str]]:
        return sorted((name, action) for name, action in self.bindings.items())

    @staticmethod
    def conflicts(keys: Iterable[str]) -> list[str]:
        seen: dict[str, int] = {}
        for key in keys:
            seen[key.upper()] = seen.get(key.upper(), 0) + 1
        return [k for k, n in seen.items() if n > 1]
