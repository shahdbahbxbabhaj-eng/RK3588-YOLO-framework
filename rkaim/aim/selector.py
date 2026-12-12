"""Four-level target selection.

    level 1  filter      confidence / minimum box / unmapped class
    level 2  down-unlock IoU with the previous lock box, so a corpse frees the lock in one frame
    level 3  pairing     head boxes bound to body boxes inside a geometric window
    level 4  veto        crosshair inside a friendly box (+margin) blocks fire

Between levels 3 and 4 the aim point is chosen (`head` / `chest` / learned prior),
then a sticky lock decides which candidate survives across frames.

Only numpy is used; no IO, no configuration globals.  `center` is injected so the
same class can run against different ROI sizes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from . import geometry as geo

DOWN_IOU = 0.40
DOWN_CENTER_PX = 45.0
PAIR_X_MARGIN = 0.15      # head centre may sit this far outside the body box, relative to width
PAIR_Y_ABOVE = 0.25       # ... and this far above its top, relative to body height
PAIR_Y_BELOW = 0.50       # ... and this far below its top
DEDUP_PX = 14.0           # two boxes of the same class this close are one detection
PRIOR_DECAY = 4.0         # frames; larger = trust the head prior longer


@dataclass
class EntityTarget:
    aim_x: float
    aim_y: float
    box_w: float
    box_h: float
    conf: float
    anchor_kind: str = "head"
    body_box: Optional[tuple] = None
    head_box: Optional[tuple] = None


@dataclass
class SelectionResult:
    target: Optional[EntityTarget] = None
    switched: bool = False
    friendly_veto_active: bool = False
    annotated_boxes: list = field(default_factory=list)
    primary_idx: Optional[int] = None
    has_lock: bool = False
    miss_frames: int = 0


class TacticalSelector:
    def __init__(self, center: float = 320.0, lock_gate_px: float = 50.0,
                 friendly_margin_px: float = 12.0, down_iou_thr: float = DOWN_IOU) -> None:
        self.center = float(center)
        self.lock_gate_px = float(lock_gate_px)
        self.friendly_margin_px = float(friendly_margin_px)
        self.down_iou_thr = float(down_iou_thr)
        self._reset_memory()

    # ------------------------------------------------------------------ memory
    def _reset_memory(self) -> None:
        self._has_lock = False
        self._miss = 0
        self._last_aim: Optional[tuple] = None
        self._last_box: Optional[tuple] = None
        self._last_aim_any: Optional[tuple] = None
        self._last_aim_any_age = 0
        self._last_world: Optional[tuple] = None
        self._last_world_age = 0
        self._pending: Optional[tuple] = None       # (aim_xy, box, count)
        self._prior: dict[tuple, tuple] = {}        # body signature -> last known head centre
        self._last_target: Optional[EntityTarget] = None

    def reset(self) -> None:
        self._reset_memory()

    @property
    def has_lock(self) -> bool:
        return self._has_lock

    @property
    def miss_frames(self) -> int:
        return self._miss

    # ------------------------------------------------------------------ public
    def select(self, dets: Optional[np.ndarray], cfg: dict,
               ref_xy: Optional[tuple] = None,
               lock_roi: Optional[tuple] = None,
               world_offset: tuple[float, float] = (0.0, 0.0)) -> SelectionResult:
        """Pick one target for this frame.

        `world_offset` is the cursor displacement since the session started
        (`controller.motion.cum_px`).  ROI coordinates shift whenever the camera
        moves, so identity is tracked in world space: ``world = roi - center + offset``.
        Without it, every frame of a fast approach looks like a target switch.
        """
        cfg = cfg or {}
        ref = (float(ref_xy[0]), float(ref_xy[1])) if ref_xy else (self.center, self.center)
        self._last_aim_any_age = min(999, self._last_aim_any_age + 1)
        self._last_world_age = min(999, self._last_world_age + 1)

        conf_thres = float(cfg.get("conf_thres", 0.45))
        fov_radius = float(cfg.get("fov_radius", 128.0))
        min_box = float(cfg.get("min_box_px", 8.0))
        roles = _role_lookup(cfg.get("class_roles"))
        enable_body = bool(cfg.get("enable_body", True))
        enable_veto = bool(cfg.get("enable_friendly_veto", True))
        enable_down = bool(cfg.get("enable_ignore_down", True))
        prone_guard = float(cfg.get("prone_guard", 0.0)) > 0.0
        prone_hw = float(cfg.get("prone_hw", 0.80))

        critical, body, friendly, ignore, annotated = [], [], [], [], []
        if dets is not None and len(dets):
            for row in np.asarray(dets, dtype=np.float32):
                x1, y1, x2, y2, score, cls = [float(v) for v in row[:6]]
                w, h = x2 - x1, y2 - y1
                if score < conf_thres or w < min_box or h < min_box:
                    continue
                role = roles.get(int(round(cls)), "unmapped")
                if role == "unmapped":
                    continue
                annotated.append([round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1),
                                  round(score, 2), role])
                item = (x1, y1, x2, y2, score)
                if role == "critical":
                    critical.append(item)
                elif role == "body":
                    body.append(item)
                elif role == "friendly":
                    friendly.append(item)
                elif role == "ignore":
                    (ignore if enable_down else body).append(item)

        if prone_guard:
            body = [b for b in body if (b[3] - b[1]) > 1e-3 and
                    ((b[3] - b[1]) / max(1e-3, b[2] - b[0])) >= prone_hw]

        # ---- level 4a: friendly veto (crosshair inside an expanded friendly box)
        veto = False
        if enable_veto:
            m = self.friendly_margin_px
            for fx1, fy1, fx2, fy2, _ in friendly:
                if (fx1 - m) <= self.center <= (fx2 + m) and (fy1 - m) <= self.center <= (fy2 + m):
                    veto = True
                    break

        # ---- level 2: down-unlock (corpse under the previous lock box)
        shifted_prev = None
        if self._last_box is not None:
            dx = dy = 0.0
            if lock_roi is not None and self._last_aim is not None:
                dx = float(lock_roi[0]) - self._last_aim[0]
                dy = float(lock_roi[1]) - self._last_aim[1]
            shifted_prev = (self._last_box[0] + dx, self._last_box[1] + dy,
                            self._last_box[2] + dx, self._last_box[3] + dy)
        downed: list[tuple] = []
        if enable_down and self._has_lock and shifted_prev is not None:
            pcx, pcy = geo.center(shifted_prev)
            for ib in ignore:
                if geo.iou(shifted_prev, ib[:4]) >= self.down_iou_thr:
                    icx, icy = geo.center(ib)
                    if math.hypot(pcx - icx, pcy - icy) < DOWN_CENTER_PX:
                        downed.append(ib[:4])
            if downed:
                self._has_lock = False
                self._last_box = None
                self._last_aim = None

        # ---- level 3: head/body pairing
        body = _dedup(sorted(body, key=lambda b: b[4], reverse=True))
        entities: list[tuple[Optional[tuple], Optional[tuple]]] = []
        used_heads: set[int] = set()
        for b in body:
            if downed and any(geo.iou(b[:4], d) >= self.down_iou_thr for d in downed):
                continue
            best, best_cost = None, float("inf")
            bw, bh = b[2] - b[0], b[3] - b[1]
            bcx = 0.5 * (b[0] + b[2])
            for hi, hbox in enumerate(critical):
                if hi in used_heads:
                    continue
                hcx, hcy = geo.center(hbox[:4])
                if (b[0] - PAIR_X_MARGIN * bw) <= hcx <= (b[2] + PAIR_X_MARGIN * bw) and \
                   (b[1] - PAIR_Y_ABOVE * bh) <= hcy <= (b[1] + PAIR_Y_BELOW * bh):
                    cost = hcy + 0.25 * abs(hcx - bcx)
                    if cost < best_cost:
                        best, best_cost = hi, cost
            if best is not None:
                used_heads.add(best)
                entities.append((b, critical[best]))
            else:
                entities.append((b, None))
        for hi, hbox in enumerate(critical):
            if hi not in used_heads:
                if downed and any(geo.iou(hbox[:4], d) >= self.down_iou_thr for d in downed):
                    continue
                entities.append((None, hbox))
        if not enable_body:
            entities = [e for e in entities if e[1] is not None]

        # ---- aim point per entity
        candidates: list[EntityTarget] = []
        for b, hbox in entities:
            target = self._aim_point(b, hbox, cfg)
            if target is not None:
                candidates.append(target)

        # ---- sticky selection
        result = self._pick(candidates, cfg, ref, fov_radius, annotated, world_offset)
        result.annotated_boxes = annotated
        result.friendly_veto_active = veto
        return result

    # ------------------------------------------------------------------ helpers
    def _aim_point(self, body, head, cfg) -> Optional[EntityTarget]:
        part = str(cfg.get("aim_part") or ("chest" if str(cfg.get("aim_mode", "")) == "chest_steady" else "head"))
        if part not in ("head", "chest"):
            part = "head"
        fallback = str(cfg.get("head_fallback", "prior"))
        if fallback not in ("prior", "chest", "none"):
            fallback = "prior"
        y_bias = float(cfg.get("aim_y_bias", 0.0))
        head_ratio = float(cfg.get("head_anchor_ratio", 0.13))
        chest_ratio = float(cfg.get("chest_anchor_ratio", 0.30))
        far_chest_h = float(cfg.get("far_chest_h", 0.0))
        miss_ratio = max(0.0, min(0.30, float(cfg.get("miss_ratio", 0.0))))

        def chest_target(box, hb) -> EntityTarget:
            bh = box[3] - box[1]
            return EntityTarget(
                aim_x=0.5 * (box[0] + box[2]),
                aim_y=box[1] + (chest_ratio + y_bias) * bh,
                box_w=box[2] - box[0], box_h=bh, conf=box[4],
                anchor_kind="chest", body_box=box[:4], head_box=hb[:4] if hb else None,
            )

        if part == "chest":
            if body is not None:
                return chest_target(body, head)
            return None

        if head is not None:
            hw, hh = head[2] - head[0], head[3] - head[1]
            hcx, hcy = geo.center(head[:4])
            if far_chest_h > 0.0 and body is not None and (body[3] - body[1]) < far_chest_h:
                return chest_target(body, head)
            if miss_ratio > 0.0 and (hash((round(hcx), round(hcy))) % 1000) / 1000.0 < miss_ratio:
                return EntityTarget(
                    aim_x=hcx + (0.35 + 0.25 * ((hcx % 7) / 7.0)) * max(hw, 8.0) * (
                        1.0 if int(hcx) % 2 else -1.0),
                    aim_y=hcy + 0.5 * max(hh, 8.0),
                    box_w=hw, box_h=hh, conf=head[4], anchor_kind="head_miss",
                    body_box=body[:4] if body else None, head_box=head[:4],
                )
            return EntityTarget(aim_x=hcx, aim_y=hcy + y_bias * hh, box_w=hw, box_h=hh,
                                conf=head[4], anchor_kind="head",
                                body_box=body[:4] if body else None, head_box=head[:4])

        if body is None or fallback == "none":
            return None
        if fallback == "chest":
            return chest_target(body, None)

        bh = body[3] - body[1]
        base = body[1] + head_ratio * bh
        chest = body[1] + chest_ratio * bh
        key = _body_key(body)
        prior = self._prior.get(key)
        if prior is not None:
            age = max(0.0, (geo.center(body)[1] - prior[1]) / max(1.0, bh)) * 0.0  # geometric only
            del age
            w = math.exp(-self._miss / PRIOR_DECAY)
            aim_y = w * prior[1] + (1.0 - w) * chest
            aim_x = prior[0]
            kind = "head_prior"
        else:
            aim_y = base
            aim_x = 0.5 * (body[0] + body[2])
            kind = "head_prior"
        return EntityTarget(aim_x=aim_x, aim_y=aim_y + y_bias * bh,
                            box_w=body[2] - body[0], box_h=bh, conf=body[4],
                            anchor_kind=kind, body_box=body[:4], head_box=None)

    def _pick(self, candidates: list[EntityTarget], cfg: dict, ref: tuple,
              fov_radius: float, annotated: list,
              world_offset: tuple[float, float] = (0.0, 0.0)) -> SelectionResult:
        self.lock_gate_px = float(cfg.get("lock_gate_px", self.lock_gate_px))
        miss_frames = float(cfg.get("miss_frames", 30.0))
        confirm = max(1, int(round(float(cfg.get("acquire_confirm_frames", 2.0)))))
        same_px = float(cfg.get("switch_same_px", 25.0))
        margin = float(cfg.get("switch_margin_px", 0.0))
        ox, oy = float(world_offset[0]), float(world_offset[1])

        def world(c: EntityTarget) -> tuple[float, float]:
            return (c.aim_x - self.center + ox, c.aim_y - self.center + oy)

        def nearest(pool, to):
            return min(pool, key=lambda c: math.hypot(world(c)[0] - to[0],
                                                      world(c)[1] - to[1]), default=None)

        in_circle = [c for c in candidates
                     if math.hypot(c.aim_x - ref[0], c.aim_y - ref[1]) <= fov_radius]
        chosen: Optional[EntityTarget] = None
        switched = False

        if self._has_lock and self._last_world is not None:
            near = nearest(in_circle, self._last_world)
            if near is not None:
                wx, wy = world(near)
                if math.hypot(wx - self._last_world[0], wy - self._last_world[1]) <= self.lock_gate_px:
                    chosen = near
                    self._miss = 0
            if chosen is None:
                if in_circle:
                    nxt = min(in_circle, key=lambda c: math.hypot(c.aim_x - ref[0],
                                                                  c.aim_y - ref[1]))
                    wx, wy = world(nxt)
                    if (self._pending is not None and
                            math.hypot(wx - self._pending[0][0], wy - self._pending[0][1]) <= self.lock_gate_px):
                        count = self._pending[2] + 1
                    else:
                        count = 1
                    self._pending = ((wx, wy), nxt, count)
                    moved = math.hypot(wx - self._last_world[0], wy - self._last_world[1])
                    if count >= confirm and moved > max(margin, same_px):
                        chosen = nxt
                        switched = True
                        self._miss = 0
                    else:
                        chosen = self._last_target
                        self._miss += 1
                else:
                    self._miss += 1
                    chosen = self._last_target if self._miss <= miss_frames else None
        elif in_circle:
            nxt = min(in_circle, key=lambda c: math.hypot(c.aim_x - ref[0], c.aim_y - ref[1]))
            wx, wy = world(nxt)
            if (self._pending is not None and
                    math.hypot(wx - self._pending[0][0], wy - self._pending[0][1]) <= self.lock_gate_px):
                count = self._pending[2] + 1
            else:
                count = 1
            self._pending = ((wx, wy), nxt, count)
            if count >= confirm:
                chosen = nxt
                same = (self._last_world is not None and self._last_world_age <= 90
                        and math.hypot(wx - self._last_world[0], wy - self._last_world[1]) <= same_px)
                switched = bool(self._last_world is not None and not same)
                self._miss = 0
        else:
            self._miss += 1

        if chosen is None:
            self._has_lock = False
            if self._miss > miss_frames:
                self._last_target = None
            return SelectionResult(target=None, has_lock=False, miss_frames=self._miss)

        if chosen.anchor_kind == "head" and chosen.head_box is not None and chosen.body_box is not None:
            self._prior[_body_key((*chosen.body_box, 1.0))] = (chosen.aim_x, chosen.aim_y)

        self._has_lock = True
        self._last_target = chosen
        self._last_aim = (chosen.aim_x, chosen.aim_y)
        self._last_aim_any = (chosen.aim_x, chosen.aim_y)
        self._last_aim_any_age = 0
        self._last_world = world(chosen)
        self._last_world_age = 0
        self._last_box = chosen.body_box or chosen.head_box
        return SelectionResult(target=chosen, switched=switched,
                               primary_idx=_primary_index(annotated, chosen),
                               has_lock=True, miss_frames=self._miss)


def _role_lookup(class_roles) -> dict[int, str]:
    lookup: dict[int, str] = {}
    if isinstance(class_roles, dict):
        for role, ids in class_roles.items():
            for cid in ids or []:
                lookup[int(cid)] = str(role)
    return lookup


def _body_key(box) -> tuple:
    x1, y1, x2, y2 = box[:4]
    return (int(round((x1 + x2) / 8.0)), int(round((y1 + y2) / 8.0)),
            int(round((x2 - x1) / 8.0)), int(round((y2 - y1) / 8.0)))


def _dedup(boxes: list, tol: float = DEDUP_PX) -> list:
    kept: list = []
    for b in boxes:
        cx, cy = geo.center(b[:4])
        if all(math.hypot(cx - geo.center(k[:4])[0], cy - geo.center(k[:4])[1]) > tol for k in kept):
            kept.append(b)
    return kept


def _primary_index(annotated: list, target: Optional[EntityTarget]) -> Optional[int]:
    if target is None or not annotated:
        return None
    best, best_d = None, float("inf")
    for idx, row in enumerate(annotated):
        cx = 0.5 * (row[0] + row[2])
        cy = 0.5 * (row[1] + row[3])
        d = math.hypot(cx - target.aim_x, cy - target.aim_y)
        if d < best_d:
            best, best_d = idx, d
    return best
