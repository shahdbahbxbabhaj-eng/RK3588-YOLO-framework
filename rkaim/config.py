"""Configuration: repository defaults, machine facts, per-profile tuning.

Three layers, later overrides earlier:

    configs/default.yaml            factory defaults, aim disabled
    configs/machine.yaml            this PC/board pair (git-ignored; see machine.example.yaml)
    configs/profiles/<name>.yaml    tuning that ships with a model profile

The board remains the runtime source of truth for `profiles/<name>.json`; this
module only reads it back (`load_board_profile`) and writes it out
(`export_board_profile`).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import protocol

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "configs"
MODELS_DIR = REPO_ROOT / "models"
DATA_DIR = REPO_ROOT / "data"


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, val in (extra or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


@dataclass
class Config:
    machine: dict = field(default_factory=dict)
    defaults: dict = field(default_factory=dict)
    profile: dict = field(default_factory=dict)

    # ---- addresses ----
    @property
    def board_host(self) -> str:
        return str((self.machine.get("board") or {}).get("host", "192.168.138.10"))

    @property
    def ssh_alias(self) -> str:
        return str((self.machine.get("board") or {}).get("ssh_alias", "lubancat"))

    @property
    def board_root(self) -> str:
        return str((self.machine.get("board") or {}).get("board_root", "/opt/rkaim"))

    @property
    def udp_port(self) -> int:
        return int((self.machine.get("net") or {}).get("udp_port", protocol.DEFAULT_PORT))

    @property
    def http_port(self) -> int:
        return int((self.machine.get("net") or {}).get("http_port", protocol.DEFAULT_HTTP_PORT))

    # ---- runtime state ----
    def state(self) -> dict:
        """Merged runtime state: defaults <- profile <- machine overrides."""
        state = protocol.default_state()
        for layer in (self.defaults.get("state") or {}, self.profile.get("state") or {}):
            for key, val in layer.items():
                if key in protocol.NUMERIC:
                    state[key] = protocol.clamp(key, val)
                elif key in protocol.BOOLS:
                    state[key] = bool(val)
                elif key in protocol.TEXT:
                    state[key] = str(val)
                elif key == "class_roles":
                    state[key] = protocol._clean_roles(val)
        return state

    # ---- capture geometry ----
    @property
    def capture(self) -> dict:
        return dict(self.defaults.get("capture") or {})

    @property
    def roi_px(self) -> int:
        return int(self.state().get("roi_px", protocol.DEFAULT_ROI))


def load(machine: Path | str | None = None, profile: str | None = None,
         config_dir: Path | str | None = None) -> Config:
    cdir = Path(config_dir) if config_dir else CONFIG_DIR
    defaults = _read_yaml(cdir / "default.yaml")
    machine_path = Path(machine) if machine else cdir / "machine.yaml"
    mach = _read_yaml(machine_path)
    name = profile or str(mach.get("profile") or "")
    prof: dict = {}
    if name:
        prof = _read_yaml(cdir / "profiles" / f"{name}.yaml")
    return Config(machine=mach, defaults=defaults, profile=prof)


def load_board_profile(path: Path | str) -> dict:
    """Read a `profiles/<name>.json` dumped from the board."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def export_board_profile(state: dict, name: str, display_name: str = "") -> dict:
    """Board-side JSON: runtime-only switches are forced off so a reboot never grabs the mouse."""
    out: dict[str, Any] = {}
    for key in protocol.NUMERIC:
        out[key] = protocol.clamp(key, state.get(key, protocol.NUMERIC[key][1]))
    for key in protocol.BOOLS:
        out[key] = bool(state.get(key, False))
    out["enabled"] = False
    out["auto_fire"] = False
    out["profile_name"] = name
    out["display_name"] = display_name or name
    out["class_roles"] = protocol._clean_roles(state.get("class_roles"))
    for key in protocol.TEXT:
        if key in state and state[key]:
            out[key] = state[key]
    return out


def write_board_profile(state: dict, path: Path | str, name: str, display_name: str = "") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(export_board_profile(state, name, display_name),
                                 ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def ensure_dirs(base: Path | str | None = None) -> list[Path]:
    """Create the data skeleton; harmless when it already exists."""
    base = Path(base) if base else DATA_DIR
    made = []
    for sub in ("datasets", "captures", "calib", "sessions"):
        p = base / sub
        p.mkdir(parents=True, exist_ok=True)
        made.append(p)
    return made
