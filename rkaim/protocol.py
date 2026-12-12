"""Wire format and runtime-state contract. Single source of truth.

Two things live here and nowhere else:

1. the UDP packet layout between PC and board,
2. the key/type/range table for the runtime state dict (`/api/state`, `profiles/*.json`).

No numpy, no cv2: this module must be importable anywhere.
"""
from __future__ import annotations

import struct
from typing import Any

# ---------------------------------------------------------------- wire format
MAGIC_ROI = b"AROI"                      # PC -> board
MAGIC_ACK = b"AACK"                      # board -> PC
HEADER_FMT = "!4sIdHH"                   # magic, seq, pc_ts, flags, roi_px
ACK_FMT = "!4sIdf"                       # magic, seq, pc_ts, decode_ms
HEADER_SIZE = struct.calcsize(HEADER_FMT)
ACK_SIZE = struct.calcsize(ACK_FMT)
MAX_DATAGRAM = 65507                     # UDP payload ceiling

FLAG_ACK = 0x01                          # caller wants an AACK back
FLAG_USER_FIRE = 0x02                    # physical left button is held by the human

DEFAULT_ROI = 640
DEFAULT_PORT = 9999
DEFAULT_HTTP_PORT = 8090
JPEG_QUALITY = 85
JPEG_MAX_BYTES = 60000                   # compress harder above this (datagram ceiling)


def pack_aroi(jpeg: bytes, seq: int, pc_ts: float, roi_px: int,
              ack: bool = False, user_fire: bool = False) -> bytes:
    """Frame a JPEG payload into one AROI datagram."""
    if len(jpeg) + HEADER_SIZE > MAX_DATAGRAM:
        raise ValueError(f"payload {len(jpeg)} B exceeds UDP datagram limit")
    flags = (FLAG_ACK if ack else 0) | (FLAG_USER_FIRE if user_fire else 0)
    return struct.pack(HEADER_FMT, MAGIC_ROI, int(seq), float(pc_ts), flags, int(roi_px)) + jpeg


def parse_aroi(data: bytes):
    """Return (seq, pc_ts, flags, roi_px, jpeg) or None when the datagram is not ours."""
    if len(data) <= HEADER_SIZE:
        return None
    magic, seq, pc_ts, flags, roi_px = struct.unpack_from(HEADER_FMT, data, 0)
    if magic != MAGIC_ROI:
        return None
    return seq, pc_ts, flags, roi_px, data[HEADER_SIZE:]


def pack_ack(seq: int, pc_ts: float, decode_ms: float) -> bytes:
    return struct.pack(ACK_FMT, MAGIC_ACK, int(seq), float(pc_ts), float(decode_ms))


def parse_ack(data: bytes):
    """Return (seq, pc_ts, decode_ms) or None."""
    if len(data) != ACK_SIZE:
        return None
    magic, seq, pc_ts, dec_ms = struct.unpack(ACK_FMT, data)
    if magic != MAGIC_ACK:
        return None
    return seq, pc_ts, dec_ms


# ------------------------------------------------------------- state contract
# key -> (kind, default, lo, hi).  `kind` is "f" float, "i" int, "b" bool, "s" str.
# Numeric bounds are enforced on every PATCH; out-of-range values are clamped,
# never rejected, so a stuck control never blocks a safety write.
NUMERIC: dict[str, tuple[str, Any, float, float]] = {
    "imgsz":              ("i", 416, 64, 1280),
    "nc":                 ("i", 7, 1, 99),
    "roi_px":             ("f", 480.0, 160.0, 1280.0),
    "fov_radius":         ("f", 128.0, 20.0, 640.0),
    "conf_thres":         ("f", 0.45, 0.10, 0.95),
    "px2cnt":             ("f", 0.80, 0.05, 20.0),
    "px2cnt_calib":       ("f", 0.0, 0.0, 20.0),
    "focal_px":           ("f", 1280.0, 200.0, 6000.0),
    "kp_far":             ("f", 0.50, 0.05, 1.00),
    "kp_near":            ("f", 0.15, 0.02, 1.00),
    "pre_delay_s":        ("f", 0.014, 0.0, 0.20),
    "humanize":           ("f", 0.0, 0.0, 1.0),
    "auto_gain":          ("f", 0.0, 0.0, 1.0),
    "crop_mode":          ("f", 0.0, 0.0, 1.0),
    "aim_y_bias":         ("f", 0.0, -0.5, 0.5),
    "head_anchor_ratio":  ("f", 0.13, 0.02, 0.60),
    "chest_anchor_ratio": ("f", 0.30, 0.05, 0.80),
    "prone_guard":        ("f", 0.0, 0.0, 1.0),
    "prone_hw":           ("f", 0.80, 0.20, 2.00),
    "react_min_s":        ("f", 0.0, 0.0, 0.60),
    "react_max_s":        ("f", 0.0, 0.0, 0.60),
    "hid_jitter":         ("f", 0.0, 0.0, 0.6),
    "far_chest_h":        ("f", 0.0, 0.0, 400.0),
    "miss_ratio":         ("f", 0.0, 0.0, 0.30),
    "aim_smooth":         ("f", 0.0, 0.0, 0.95),
    "track_speed_px_s":   ("f", 120.0, 0.0, 2000.0),
    "smooth_below_px_s":  ("f", 80.0, 0.0, 2000.0),
    "lead_max_s":         ("f", 0.055, 0.0, 0.30),
    "switch_margin_px":   ("f", 0.0, 0.0, 300.0),
    "switch_frames":      ("f", 6.0, 0.0, 30.0),
    "kf_always":          ("f", 1.0, 0.0, 1.0),
    "track_boost":        ("f", 0.0, 0.0, 2.0),
    "track_kp":           ("f", 0.65, 0.05, 1.5),
    "lead_extra_s":       ("f", 0.0, -0.10, 0.30),
    "max_lead_px":        ("f", 120.0, 0.0, 400.0),
    "lead_speed_cap":     ("f", 1000.0, 100.0, 4000.0),
    "lead_min_speed":     ("f", 150.0, 0.0, 2000.0),
    "lead_cut_px":        ("f", 150.0, 0.0, 600.0),
    "kf_max_speed":       ("f", 2200.0, 100.0, 8000.0),
    "deadzone_px":        ("f", 1.5, 0.0, 40.0),
    "lock_gate_px":       ("f", 50.0, 4.0, 400.0),
    "miss_frames":        ("f", 30.0, 0.0, 120.0),
    "acquire_confirm_frames": ("f", 2.0, 0.0, 20.0),
    "min_box_px":         ("f", 8.0, 1.0, 64.0),
    "soft_follow":        ("f", 0.0, 0.0, 1.0),
    "ballistic_on":       ("f", 0.0, 0.0, 1.0),
    "muzzle_mps":         ("f", 800.0, 100.0, 2000.0),
    "zero_m":             ("f", 50.0, 1.0, 500.0),
    "target_h_m":         ("f", 1.70, 0.5, 2.5),
    "aim_dx":             ("f", 0.0, -200.0, 200.0),
    "aim_dy":             ("f", 0.0, -200.0, 200.0),
    "recoil_on":          ("f", 0.0, 0.0, 1.0),
    "recoil_px":          ("f", 0.0, 0.0, 120.0),
    "recoil_h_px":        ("f", 0.0, 0.0, 60.0),
    "recoil_ms":          ("f", 70.0, 5.0, 600.0),
    "recoil_recover":     ("f", 0.0, 0.0, 1.0),
    "reticle_on":         ("f", 0.0, 0.0, 1.0),
    "reticle_gain":       ("f", 0.0, 0.0, 2.0),
    "switch_same_px":     ("f", 25.0, 0.0, 200.0),
    "radius_cm":          ("f", 3.0, 0.5, 20.0),
    "fire_cd_s":          ("f", 0.105, 0.02, 1.0),
    "fire_hold_s":        ("f", 0.020, 0.004, 0.200),
    "trace":              ("f", 0.0, 0.0, 1.0),
}

BOOLS = ("enabled", "auto_fire", "enable_body", "enable_friendly_veto", "enable_ignore_down")
TEXT = ("profile_name", "display_name", "model_file", "aim_mode", "aim_part", "head_fallback")

# Telemetry keys: read-only, never persisted, never patched.
TELEMETRY = (
    "fps", "lat_ms", "n_det", "shots", "friendly_veto_active", "calib_msg",
    "boxes", "lock", "pred_xy", "primary_idx", "anchor_kind", "human_active",
    "recoil_active", "recoil_px_out", "recoil_cnt_out", "frame_px", "pipe_ms",
    "dist_m", "tof_s", "drop_px", "stage_ms", "available_profiles", "CENTER",
)

DEFAULTS_ROLES = {"critical": [], "body": [0], "friendly": [], "ignore": []}
AIM_MODES = ("head_smart", "head_only", "chest_steady")
AIM_PARTS = ("head", "chest")
HEAD_FALLBACKS = ("prior", "chest", "none")


def clamp(key: str, value: Any) -> Any:
    """Coerce + clamp one numeric field. Unknown keys pass through unchanged."""
    spec = NUMERIC.get(key)
    if spec is None:
        return value
    kind, _default, lo, hi = spec
    try:
        val = float(value)
    except (TypeError, ValueError):
        return _default
    val = max(lo, min(hi, val))
    return int(round(val)) if kind == "i" else float(val)


def normalize_patch(patch: dict) -> dict:
    """Clamp numeric fields, coerce bools, drop telemetry and unknown keys."""
    out: dict[str, Any] = {}
    for key, val in (patch or {}).items():
        if key in NUMERIC:
            out[key] = clamp(key, val)
        elif key in BOOLS:
            out[key] = bool(val)
        elif key in TEXT:
            out[key] = str(val)
        elif key == "class_roles":
            out[key] = _clean_roles(val)
        elif key in TELEMETRY:
            continue
    return out


def _clean_roles(roles: Any) -> dict:
    """Keep only the four role lists, integers, pairwise disjoint."""
    clean = {k: [] for k in DEFAULTS_ROLES}
    if isinstance(roles, dict):
        for role in clean:
            vals = roles.get(role) or []
            if isinstance(vals, (list, tuple)):
                clean[role] = sorted({int(v) for v in vals})
    owner: dict[int, str] = {}
    for role, vals in clean.items():
        clean[role] = [v for v in vals if not (v in owner and owner.setdefault(v, role) != role)]
        for v in clean[role]:
            owner.setdefault(v, role)
    return clean


def default_state() -> dict:
    """Factory state: everything safe, aim disabled."""
    state: dict[str, Any] = {k: spec[1] for k, spec in NUMERIC.items()}
    state.update({k: False for k in BOOLS})
    state.update({"profile_name": "", "display_name": "", "model_file": ""})
    state.update({"aim_mode": "head_smart", "aim_part": "head", "head_fallback": "prior"})
    state["class_roles"] = {k: list(v) for k, v in DEFAULTS_ROLES.items()}
    return state


def trace_row(ts: float, aim_xy, cnt, px2cnt: float, switched: bool, n_det: int,
              anchor: str, dist_obs: float, dist_now: float, pipe_ms: float,
              dt: float, has_lock: int, miss: int, pending: int, shots: int,
              recoil_active: int, recoil_cnt: int) -> str:
    """One CSV line, 19 columns. Column order is frozen: bench tools depend on it."""
    return "%.4f,%.1f,%.1f,%d,%d,%.3f,%d,%d,%s,%.1f,%.1f,%.1f,%.4f,%d,%d,%d,%d,%d,%d\n" % (
        float(ts), float(aim_xy[0]), float(aim_xy[1]), int(cnt[0]), int(cnt[1]),
        float(px2cnt), 1 if switched else 0, int(n_det), str(anchor or ""),
        float(dist_obs), float(dist_now), float(pipe_ms), float(dt),
        int(has_lock), int(miss), int(pending), int(shots), int(recoil_active), int(recoil_cnt),
    )


TRACE_COLUMNS = (
    "t", "aim_x", "aim_y", "cnt_x", "cnt_y", "px2cnt", "switched", "n_det",
    "anchor", "dist_obs", "dist_now", "pipe_ms", "dt", "has_lock", "miss",
    "pending", "shots", "recoil_active", "recoil_cnt",
)
