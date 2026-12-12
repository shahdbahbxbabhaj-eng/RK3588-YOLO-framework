"""Single entry point: `python -m rkaim <group> <command> [options]`.

Groups
    doctor                       environment / model / board self-check
    model  list|inspect|use|import
    board  run|panel
    pc     run|capture
    train  prepare|fit|convert
    bench  score|record
    patch  <key> <value>
    profile list|pull|export
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, config as config_mod, model as model_mod, protocol
from . import train as train_mod


# ---------------------------------------------------------------------- helpers
def _models_dir() -> Path:
    return config_mod.MODELS_DIR


def _conf(args) -> config_mod.Config:
    return config_mod.load(machine=getattr(args, "machine", None),
                           profile=getattr(args, "profile", None))


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _tcp_ok(host: str, port: int = 22, timeout: float = 1.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ----------------------------------------------------------------------- doctor
def cmd_doctor(args) -> int:
    conf = _conf(args)
    checks = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    add("python", sys.version_info >= (3, 9), sys.version.split()[0])
    for mod in ("numpy", "cv2", "yaml"):
        try:
            m = __import__(mod)
            add(f"import {mod}", True, getattr(m, "__version__", ""))
        except Exception as exc:
            add(f"import {mod}", False, str(exc))

    models = model_mod.list_models(_models_dir())
    add("models", bool(models), ", ".join(m.name for m in models) or f"none under {_models_dir()}")
    if models:
        default = model_mod.read_default_name(_models_dir())
        add("default model", bool(default), default)
        try:
            info = model_mod.resolve_model(_models_dir(), default)
            add("model file", info.model_path.exists(),
                f"{info.model_path.name} ({info.bytes or info.model_path.stat().st_size} B, {info.layout})")
        except Exception as exc:
            add("model file", False, str(exc))

    machine = Path(config_mod.CONFIG_DIR) / "machine.yaml"
    add("machine.yaml", machine.exists(),
        str(machine) if machine.exists() else "copy configs/machine.example.yaml")

    host = conf.board_host
    add("board tcp/22", _tcp_ok(host), f"{host}:22")
    hidg = Path("/dev/hidg0")
    if sys.platform.startswith("linux"):
        add("/dev/hidg0", hidg.exists(), str(hidg))

    failed = [c for c in checks if not c["ok"]]
    _print_json({"version": __version__, "checks": checks,
                 "ok": not failed, "failed": [c["check"] for c in failed]})
    return 0 if not failed else 1


# ------------------------------------------------------------------------ model
def cmd_model(args) -> int:
    root = _models_dir()
    if args.model_cmd == "list":
        rows = []
        for info in model_mod.list_models(root):
            rows.append({"name": info.name, "imgsz": info.imgsz, "nc": info.nc,
                         "layout": info.layout, "file": info.model_path.name,
                         "bytes": info.bytes or (info.model_path.stat().st_size
                                                 if info.model_path.exists() else 0)})
        _print_json({"models": rows, "default": model_mod.read_default_name(root)})
        return 0
    if args.model_cmd == "inspect":
        info = model_mod.resolve_model(root, args.name)
        _print_json({"name": info.name, "imgsz": info.imgsz, "nc": info.nc,
                     "names": info.names, "layout": info.layout, "roles": info.roles,
                     "outputs": info.outputs, "sha256": info.sha256, "bytes": info.bytes,
                     "path": str(info.model_path), "needs_compile": info.needs_compile})
        return 0
    if args.model_cmd == "use":
        info = model_mod.resolve_model(root, args.name)
        model_mod.write_default_name(root, info.name)
        print(f"default model -> {info.name} ({info.imgsz}, nc={info.nc}, {info.layout})")
        return 0
    if args.model_cmd == "import":
        names = [n for n in (args.names or "").split(",") if n]
        info = train_mod.convert.import_model(
            args.source, args.name, root, imgsz=args.imgsz, nc=args.nc, names=names,
            remote=args.remote, board_root=args.board_root, calib_dir=args.calib)
        print(f"imported {info.name}: {info.model_path} ({info.layout}, nc={info.nc})")
        return 0
    return 2


# ------------------------------------------------------------------------ board
def cmd_board(args) -> int:
    from .board import build
    engine = build(profile=args.profile, source=args.source, dry_run=args.dry_run_hid,
                   machine=getattr(args, "machine", None), replay_dir=args.replay,
                   udp_port=args.udp_port, http_port=args.web_port)
    print(f"engine: model={engine.info.name} roi={engine.roi} source={args.source} "
          f"http=:{args.web_port} dry_run={args.dry_run_hid}")
    return engine.run()


# --------------------------------------------------------------------------- pc
def cmd_pc(args) -> int:
    from .pc import Hotkeys, Streamer, http_patch, open_grabber
    conf = _conf(args)
    if args.pc_cmd == "capture":
        return _pc_capture(args, conf)
    grabber, backend = open_grabber(args.capture)
    roi = int(args.roi or conf.roi_px)
    width, height = (int(v) for v in conf.capture.get("resolution", "2560x1440").split("x"))
    streamer = Streamer(conf.board_host, grabber, roi_px=roi, fps=args.fps,
                        port=conf.udp_port, screen=(width, height))
    hotkeys = Hotkeys() if not args.no_hotkeys else None

    def status(s: Streamer) -> None:
        state = {}
        try:
            state = Streamer.__dict__ and __import__("rkaim.pc.streamer", fromlist=["x"]).http_state(
                conf.board_host, conf.http_port)
        except Exception:
            state = {}
        print(f"[pc] {backend} roi={roi} sent={s.sent} drop={s.dropped} "
              f"rtt={s.last_rtt_ms:.1f}ms board={'up' if state else 'down'} "
              f"fps={state.get('fps', '-')} lock={'on' if state.get('enabled') else 'off'}")

    def handle(fired):
        for action in fired:
            if action == "track":
                st = __import__("rkaim.pc.streamer", fromlist=["x"]).http_state(conf.board_host, conf.http_port)
                http_patch(conf.board_host, conf.http_port, {"enabled": not bool(st.get("enabled"))})
            elif action == "fire":
                st = __import__("rkaim.pc.streamer", fromlist=["x"]).http_state(conf.board_host, conf.http_port)
                http_patch(conf.board_host, conf.http_port, {"auto_fire": not bool(st.get("auto_fire"))})
            elif action == "panic":
                for key in ("enabled", "auto_fire"):
                    try:
                        http_patch(conf.board_host, conf.http_port, {key: False})
                    except Exception:
                        pass
            elif action == "aim_part":
                st = __import__("rkaim.pc.streamer", fromlist=["x"]).http_state(conf.board_host, conf.http_port)
                nxt = "chest" if st.get("aim_part") == "head" else "head"
                http_patch(conf.board_host, conf.http_port, {"aim_part": nxt})
            elif action == "calibrate":
                try:
                    __import__("rkaim.pc.streamer", fromlist=["x"]).http_action(
                        conf.board_host, conf.http_port, "/api/calibrate")
                except Exception:
                    pass
        return []

    print(f"[pc] board={conf.board_host}:{conf.http_port} roi={roi} fps={args.fps} backend={backend}")
    streamer.run(seconds=args.seconds, on_hotkey=(hotkeys.poll if hotkeys else None),
                 status=status)
    return 0


def _pc_capture(args, conf) -> int:
    import cv2
    from .pc.capture import open_grabber
    from .aim import geometry as geo
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    grabber, backend = open_grabber(args.capture)
    width, height = (int(v) for v in conf.capture.get("resolution", "2560x1440").split("x"))
    region = geo.roi_region(width, height, int(args.roi or conf.roi_px))
    period = 1.0 / max(0.5, float(args.fps))
    saved = 0
    print(f"[capture] backend={backend} region={region} -> {out}")
    try:
        while args.count <= 0 or saved < args.count:
            frame = grabber.grab(region)
            if frame is not None:
                name = out / f"cap_{int(time.time() * 1000)}_{saved:05d}.jpg"
                cv2.imwrite(str(name), frame)
                saved += 1
            time.sleep(period)
    except KeyboardInterrupt:
        pass
    finally:
        grabber.close()
    print(f"[capture] saved {saved} frames")
    return 0


# ------------------------------------------------------------------------ train
def cmd_train(args) -> int:
    if args.train_cmd == "prepare":
        rep = train_mod.prepare.audit(args.data)
        print(json.dumps(rep.summary(), ensure_ascii=False, indent=2))
        if args.out:
            res = train_mod.prepare.prepare(args.data, args.out, names=args.names.split(",")
                                            if getattr(args, "names", "") else None)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.train_cmd == "fit":
        best = train_mod.fit.train(args.data, imgsz=args.imgsz, epochs=args.epochs,
                                   batch=args.batch, device=args.device,
                                   model=args.model, project=args.project, name=args.name)
        print(f"best checkpoint: {best}")
        return 0
    if args.train_cmd == "convert":
        info = train_mod.convert.import_model(args.source, args.name, _models_dir(),
                                              imgsz=args.imgsz, remote=args.remote,
                                              calib_dir=args.calib)
        print(f"imported {info.name}: {info.model_path}")
        return 0
    return 2


# ------------------------------------------------------------------------ bench
def cmd_bench(args) -> int:
    if args.bench_cmd == "score":
        return _bench_score(Path(args.trace), getattr(args, "json", None))
    if args.bench_cmd == "record":
        conf = _conf(args)
        from .pc.streamer import http_action, http_patch
        try:
            http_patch(conf.board_host, conf.http_port, {"trace": 1})
        except Exception as exc:
            print(f"[bench] board unreachable: {exc}")
            return 1
        print(f"[bench] recording {args.seconds}s — play normally, then this pulls /tmp/trace.csv")
        time.sleep(max(1, args.seconds))
        try:
            http_patch(conf.board_host, conf.http_port, {"trace": 0})
            local = Path(args.out or "data/sessions/trace.csv")
            local.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["scp", "-q", f"{conf.ssh_alias}:/tmp/trace.csv", str(local)], check=True)
            print(f"[bench] saved {local}")
            return _bench_score(local, None)
        except Exception as exc:
            print(f"[bench] pull failed: {exc}")
            return 1
    return 2


def _bench_score(trace: Path, out_json: str | None) -> int:
    if not trace.exists():
        print(f"[bench] no trace at {trace}")
        return 1
    rows = []
    for line in trace.read_text(encoding="utf-8").splitlines():
        parts = line.split(",")
        if len(parts) < 13:
            continue
        try:
            rows.append({"t": float(parts[0]), "dist_obs": float(parts[9]),
                         "dist_now": float(parts[10]), "pipe_ms": float(parts[11]),
                         "dt": float(parts[12]), "switched": int(parts[6])})
        except ValueError:
            continue
    if not rows:
        print("[bench] trace has no usable rows")
        return 1

    def pct(values, q):
        values = sorted(v for v in values if v == v)
        if not values:
            return 0.0
        idx = min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))
        return values[idx]

    dur = rows[-1]["t"] - rows[0]["t"]
    gaps = sum(max(0.0, r["dt"] - 0.15) for r in rows)
    dts = [r["dt"] for r in rows if r["dt"] > 0]
    fps_med = (1.0 / pct(dts, 0.5)) if dts else 0.0
    report = {
        "n": len(rows),
        "dur_s": round(dur, 1),
        "fps_p50": round(fps_med, 1),
        "lat_p50": round(pct([r["pipe_ms"] for r in rows], 0.5), 2),
        "lat_p95": round(pct([r["pipe_ms"] for r in rows], 0.95), 2),
        "lost_ratio": round(gaps / dur, 3) if dur > 0 else 0.0,
        "switch_per_10s": round(10.0 * sum(r["switched"] for r in rows) / dur, 2) if dur > 0 else 0.0,
        "err_p50": round(pct([r["dist_obs"] for r in rows], 0.5), 1),
        "err_p90": round(pct([r["dist_obs"] for r in rows], 0.9), 1),
        "settled_ratio": round(sum(1 for r in rows if r["dist_now"] <= 5.0) / len(rows), 3),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if out_json:
        Path(out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    return 0


# ------------------------------------------------------------------------ patch
def cmd_patch(args) -> int:
    conf = _conf(args)
    from .pc.streamer import http_patch
    try:
        value = json.loads(args.value)
    except ValueError:
        value = args.value
    res = http_patch(conf.board_host, conf.http_port, {args.key: value})
    state = res.get("state", {})
    print(f"[patch] {args.key} = {state.get(args.key, value)!r}  ok={res.get('ok')}")
    return 0 if res.get("ok") else 1


# ---------------------------------------------------------------------- profile
def cmd_profile(args) -> int:
    root = Path(config_mod.CONFIG_DIR) / "profiles"
    root.mkdir(parents=True, exist_ok=True)
    if args.profile_cmd == "list":
        rows = [{"file": p.name, "board_dump": p.name.startswith("_board_")}
                for p in sorted(root.glob("*.yaml")) + sorted(root.glob("*.json"))]
        _print_json({"profiles": rows})
        return 0
    if args.profile_cmd == "export":
        info = model_mod.resolve_model(_models_dir(), args.name)
        state = config_mod.load(profile=info.name).state()
        out = root / f"{info.name}.json"
        config_mod.write_board_profile(state, out, info.name, info.name)
        print(f"wrote {out}")
        return 0
    if args.profile_cmd == "pull":
        machine = _conf(args)
        local = root / f"_board_{args.name}.json"
        subprocess.run(["scp", "-q", f"{machine.ssh_alias}:{machine.board_root}/profiles/{args.name}.json",
                        str(local)], check=True)
        print(f"pulled {local}")
        return 0
    return 2


# ------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rkaim", description="RK3588 vision-servo + HID framework")
    p.add_argument("--version", action="version", version=f"rkaim {__version__}")
    p.add_argument("--machine", default=None, help="path to machine.yaml")
    p.add_argument("--profile", default=None, help="model profile name")
    sub = p.add_subparsers(dest="group", required=True)

    sub.add_parser("doctor", help="self-check").set_defaults(func=cmd_doctor)

    m = sub.add_parser("model", help="model profiles")
    ms = m.add_subparsers(dest="model_cmd", required=True)
    ms.add_parser("list").set_defaults(func=cmd_model)
    mi = ms.add_parser("inspect")
    mi.add_argument("name")
    mi.set_defaults(func=cmd_model)
    mu = ms.add_parser("use")
    mu.add_argument("name")
    mu.set_defaults(func=cmd_model)
    mim = ms.add_parser("import")
    mim.add_argument("source")
    mim.add_argument("--name", required=True)
    mim.add_argument("--imgsz", type=int, default=0)
    mim.add_argument("--nc", type=int, default=0)
    mim.add_argument("--names", default="")
    mim.add_argument("--remote", default=None)
    mim.add_argument("--board-root", default="/opt/rkaim")
    mim.add_argument("--calib", default=None)
    mim.set_defaults(func=cmd_model)

    b = sub.add_parser("board", help="board runtime")
    bs = b.add_subparsers(dest="board_cmd", required=True)
    for name in ("run", "panel"):
        br = bs.add_parser(name)
        br.add_argument("--source", default="net", choices=["net", "hdmirx", "replay"])
        br.add_argument("--replay", default=None)
        br.add_argument("--dry-run-hid", action="store_true")
        br.add_argument("--udp-port", type=int, default=protocol.DEFAULT_PORT)
        br.add_argument("--web-port", type=int, default=protocol.DEFAULT_HTTP_PORT)
        br.set_defaults(func=cmd_board)

    pc = sub.add_parser("pc", help="PC side")
    pcs = pc.add_subparsers(dest="pc_cmd", required=True)
    pr = pcs.add_parser("run")
    pr.add_argument("--capture", default="auto", choices=["auto", "dxgi", "gdi", "stub"])
    pr.add_argument("--roi", type=int, default=0)
    pr.add_argument("--fps", type=float, default=120.0)
    pr.add_argument("--seconds", type=float, default=0.0)
    pr.add_argument("--no-hotkeys", action="store_true")
    pr.set_defaults(func=cmd_pc)
    pcapt = pcs.add_parser("capture")
    pcapt.add_argument("--out", default="data/captures/session")
    pcapt.add_argument("--capture", default="auto", choices=["auto", "dxgi", "gdi", "stub"])
    pcapt.add_argument("--roi", type=int, default=0)
    pcapt.add_argument("--fps", type=float, default=2.0)
    pcapt.add_argument("--count", type=int, default=0)
    pcapt.set_defaults(func=cmd_pc)

    t = sub.add_parser("train", help="dataset / training / conversion")
    ts = t.add_subparsers(dest="train_cmd", required=True)
    tp = ts.add_parser("prepare")
    tp.add_argument("--data", required=True)
    tp.add_argument("--out", default=None)
    tp.add_argument("--names", default="")
    tp.set_defaults(func=cmd_train)
    tf = ts.add_parser("fit")
    tf.add_argument("--data", required=True)
    tf.add_argument("--imgsz", type=int, default=416)
    tf.add_argument("--epochs", type=int, default=80)
    tf.add_argument("--batch", type=int, default=16)
    tf.add_argument("--device", default="0")
    tf.add_argument("--model", default="yolo11n.pt")
    tf.add_argument("--project", default="runs")
    tf.add_argument("--name", default="train")
    tf.set_defaults(func=cmd_train)
    tc = ts.add_parser("convert")
    tc.add_argument("source")
    tc.add_argument("--name", required=True)
    tc.add_argument("--imgsz", type=int, default=0)
    tc.add_argument("--remote", default=None)
    tc.add_argument("--calib", default=None)
    tc.set_defaults(func=cmd_train)

    be = sub.add_parser("bench", help="trace recording and scoring")
    bes = be.add_subparsers(dest="bench_cmd", required=True)
    bsc = bes.add_parser("score")
    bsc.add_argument("trace")
    bsc.add_argument("--json", default=None)
    bsc.set_defaults(func=cmd_bench)
    brec = bes.add_parser("record")
    brec.add_argument("--seconds", type=int, default=60)
    brec.add_argument("--out", default="data/sessions/trace.csv")
    brec.set_defaults(func=cmd_bench)

    pa = sub.add_parser("patch", help="single-key runtime patch")
    pa.add_argument("key")
    pa.add_argument("value")
    pa.set_defaults(func=cmd_patch)

    pf = sub.add_parser("profile", help="profile export / pull")
    pfs = pf.add_subparsers(dest="profile_cmd", required=True)
    pfs.add_parser("list").set_defaults(func=cmd_profile)
    pex = pfs.add_parser("export")
    pex.add_argument("name")
    pex.set_defaults(func=cmd_profile)
    ppu = pfs.add_parser("pull")
    ppu.add_argument("name")
    ppu.set_defaults(func=cmd_profile)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"[rkaim] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
