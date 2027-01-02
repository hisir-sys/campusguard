# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
"""The "Auto" detection model: time each model on this PC and pick one the PC can keep up with.

A spec sheet says little about how fast a model runs, so the models are actually run (a second or
two, once per start). Auto takes the first model in AUTO_ORDER whose checks for all cameras fit in
half of the processor; the other half stays free for video, person detection and the screen. If none
fits, it takes the lightest one and each camera is simply checked a little less often.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from campusguard.model_adapters import get_model_input_adapter

AUTO_KEY = "auto"
AUTO_ORDER = ("stella4_xs_16f", "stella4_xs_8f")       # preferred first; the last one is the lightest
FALLBACK_KEY = "stella4_xs"                            # used only if neither of the above can be run
CPU_SHARE = 0.5
TIMING_RUNS = 5


@dataclass(frozen=True)
class AutoChoice:
    key: str
    cameras: int
    milliseconds: float          # one check of one camera
    check_every: float           # seconds between checks of each camera with this many cameras

    def describe(self, name: str) -> str:
        cameras = f"{self.cameras} camera{'' if self.cameras == 1 else 's'}"
        return (f"Auto picked {name}: one check takes {self.milliseconds:.0f} ms on this PC, "
                f"so each of {cameras} is checked about every {self.check_every:.1f} s.")


_lock = threading.Lock()
_timings: dict[str, float] = {}
_camera_count = 1
last_choice: AutoChoice | None = None


def set_camera_count(count: int) -> None:
    global _camera_count
    _camera_count = max(1, int(count))


def physical_cores() -> int:
    try:
        import psutil

        cores = psutil.cpu_count(logical=False)
        if cores:
            return int(cores)
    except ImportError:
        pass
    return max(1, (os.cpu_count() or 2) // 2)


def measure(key: str, path: Path) -> float:
    """Milliseconds for one check on one processor thread (best of a few runs)."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    adapter = get_model_input_adapter(key)
    width, height = adapter.input_size
    clip = np.zeros((1, 3, adapter.clip_length, height, width), np.float32)
    feed = {session.get_inputs()[0].name: clip}
    session.run(None, feed)                            # the first run is always slow
    best = float("inf")
    for _ in range(TIMING_RUNS):
        started = time.perf_counter()
        session.run(None, feed)
        best = min(best, time.perf_counter() - started)
    return best * 1000.0


def check_interval(key: str) -> float:
    adapter = get_model_input_adapter(key)
    return adapter.inference_stride / (adapter.time_grid_fps or 15.0)


def choose(timings: dict[str, float], cameras: int, cores: int) -> AutoChoice:
    """``timings`` holds milliseconds per check for the models that can be run on this PC."""
    usable = [key for key in AUTO_ORDER if key in timings] or list(timings)
    budget = max(1, cores) * CPU_SHARE                 # processor cores the fight model may use
    for key in usable:
        needed = cameras * timings[key] / 1000.0 / check_interval(key)
        if needed <= budget:
            break
    else:
        key = min(usable, key=timings.__getitem__)
    every = max(check_interval(key), cameras * timings[key] / 1000.0 / budget)
    return AutoChoice(key, cameras, timings[key], every)


def resolve(paths: dict[str, Path]) -> AutoChoice | None:
    """Pick from ``paths`` (model key -> file). None if not one of them could be run."""
    global last_choice
    with _lock:                                        # many cameras start at once: time only once
        timings = {}
        for key in (*AUTO_ORDER, FALLBACK_KEY):
            if key == FALLBACK_KEY and timings:
                break
            path = paths.get(key)
            if path is None or not path.is_file():
                continue
            cache_key = f"{key}|{path}"
            try:
                if cache_key not in _timings:
                    _timings[cache_key] = measure(key, path)
                timings[key] = _timings[cache_key]
            except Exception:                          # a damaged file must not stop the app
                continue
        if not timings:
            return None
        last_choice = choose(timings, _camera_count, physical_cores())
        return last_choice
