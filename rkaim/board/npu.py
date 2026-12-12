"""NPU inference pool: three RKNNLite instances bound to NPU core 0/1/2.

Device knowledge only.  Tensor layout / post-processing lives in `rkaim.model`.
`rknnlite` is imported lazily so the package stays importable on a PC.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Optional

import numpy as np

from .. import model as model_mod


def npu_available() -> bool:
    try:
        import rknnlite  # noqa: F401
        return True
    except Exception:
        return False


def _core_mask(index: int):
    from rknnlite.api import RKNNLite
    return (RKNNLite.NPU_CORE_0, RKNNLite.NPU_CORE_1, RKNNLite.NPU_CORE_2)[index % 3]


class AsyncNPUPool:
    """Submit RGB frames, collect the newest completed detection set.

    Results are keyed by capture timestamp so a slow worker can never overwrite a
    newer frame with an older one.
    """

    def __init__(self, info: model_mod.ModelInfo, conf: float = 0.25, iou: float = 0.45,
                 cores: int = 3, queue_size: int = 6, verbose: bool = False) -> None:
        self.info = info
        self.conf = float(conf)
        self.iou = float(iou)
        self.cores = max(1, min(3, int(cores)))
        self.verbose = bool(verbose)
        self._q: queue.Queue = queue.Queue(maxsize=max(2, queue_size))
        self._lock = threading.Lock()
        self._latest: Optional[tuple[float, float, np.ndarray]] = None
        self._last_returned = -1.0
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._runtimes: list = []
        self.frames = 0
        self.dropped = 0
        self.profile_ms: dict = {}

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        path = str(self.info.model_path)
        if self.info.needs_compile:
            raise RuntimeError(f"{path} is not an .rknn model; run `rkaim model import` first")
        for i in range(self.cores):
            rt = self._build_runtime(path, i)
            self._runtimes.append(rt)
            th = threading.Thread(target=self._worker, args=(i, rt), daemon=True,
                                  name=f"npu{i}")
            th.start()
            self._threads.append(th)

    def _build_runtime(self, path: str, index: int):
        from rknnlite.api import RKNNLite
        rt = RKNNLite(verbose=self.verbose)
        if rt.load_rknn(path) != 0:
            raise RuntimeError(f"load_rknn failed: {path}")
        if rt.init_runtime(core_mask=_core_mask(index)) != 0:
            raise RuntimeError(f"init_runtime failed on core {index}")
        return rt

    def stop(self) -> None:
        self._stop.set()
        for _ in self._threads:
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
        for th in self._threads:
            th.join(timeout=1.5)
        self._threads.clear()
        for rt in self._runtimes:
            try:
                rt.release()
            except Exception:
                pass
        self._runtimes.clear()

    # -------------------------------------------------------------------- producer
    def submit(self, rgb: np.ndarray, cap_ts: float) -> None:
        if rgb is None:
            return
        if rgb.dtype != np.uint8:
            rgb = rgb.astype(np.uint8, copy=False)
        if not rgb.flags["C_CONTIGUOUS"]:
            rgb = np.ascontiguousarray(rgb)
        try:
            self._q.put_nowait((rgb, float(cap_ts)))
        except queue.Full:
            try:
                self._q.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            try:
                self._q.put_nowait((rgb, float(cap_ts)))
            except queue.Full:
                self.dropped += 1

    # -------------------------------------------------------------------- consumer
    def get_latest_result(self) -> Optional[tuple[float, float, np.ndarray]]:
        with self._lock:
            if self._latest is None:
                return None
            cap_ts, done_ts, dets = self._latest
            if cap_ts <= self._last_returned:
                return None
            self._last_returned = cap_ts
            return cap_ts, done_ts, dets

    def stats(self) -> dict:
        return {"frames": self.frames, "dropped": self.dropped, "cores": self.cores,
                "queued": self._q.qsize()}

    # ---------------------------------------------------------------------- worker
    def _worker(self, index: int, rt) -> None:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            rgb, cap_ts = item
            try:
                outs = rt.inference(inputs=[rgb], data_format="nhwc")
            except Exception:
                continue
            if not outs:
                continue
            dets = model_mod.postprocess(outs, self.info, self.conf, self.iou)
            done = time.perf_counter()
            with self._lock:
                if self._latest is None or cap_ts > self._latest[0]:
                    self._latest = (cap_ts, done, dets)
                    self.profile_ms = {"infer": round((done - cap_ts) * 1000.0, 2)}
            self.frames += 1
