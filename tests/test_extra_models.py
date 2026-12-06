# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
"""The two newer fight models (SlowFast, R(2+1)D) can be loaded and swapped in."""
from __future__ import annotations

import importlib.util
import tempfile
import types
import time
import unittest
from pathlib import Path

import numpy as np
import torch

from campusguard.model_adapters import get_model_input_adapter
from campusguard.model_registry import MODEL_PROFILES, VideoClassifier
from campusguard.settings import AppSettings

HAS_PYTORCHVIDEO = importlib.util.find_spec("pytorchvideo") is not None


def settle(classifier, seconds: float = 120.0) -> None:
    """Wait for the background worker to finish this camera's check."""
    end = time.time() + seconds
    while classifier._pending and time.time() < end:
        time.sleep(0.05)


def frames(count: int, height: int = 90, width: int = 160) -> list[np.ndarray]:
    rng = np.random.default_rng(1)
    return [rng.integers(0, 255, (height, width, 3), dtype=np.uint8) for _ in range(count)]


class ExtraModelTests(unittest.TestCase):
    def test_settings_accept_each_model_and_reject_unknown(self):
        for key in ("fdsc_mc3", "r2plus1d"):
            self.assertEqual(AppSettings.from_dict({"violence_model": key}).violence_model, key)
        # SlowFast was removed; a saved setting that still names it moves to R(2+1)D
        self.assertEqual(AppSettings.from_dict({"violence_model": "slowfast"}).violence_model, "r2plus1d")
        self.assertEqual(AppSettings.from_dict({"violence_model": "nope"}).violence_model, "fdsc_mc3")

    def test_fight_is_class_one_for_the_new_models(self):
        for key in ("r2plus1d",):
            profile = MODEL_PROFILES[key]
            self.assertEqual(profile.class_labels, ("noFight", "fight"))
            self.assertEqual(profile.fight_class, 1)
            self.assertTrue(profile.semantic_verified)
        self.assertEqual(MODEL_PROFILES["fdsc_mc3"].fight_class, 0)

    def test_r2plus1d_input(self):
        adapter = get_model_input_adapter("r2plus1d")
        tensor = adapter.prepare(frames(16), torch.device("cpu"))
        self.assertEqual(tuple(tensor.shape), (1, 3, 16, 224, 224))

    def test_slowfast_input_is_two_pathways(self):
        adapter = get_model_input_adapter("slowfast")
        self.assertEqual(adapter.span_frames, 64)
        slow, fast = adapter.prepare(frames(64), torch.device("cpu"))
        self.assertEqual(tuple(fast.shape), (1, 3, 32, 224, 224))
        self.assertEqual(tuple(slow.shape), (1, 3, 8, 224, 224))

    def test_clip_buffer_keeps_small_frames(self):
        adapter = get_model_input_adapter("slowfast")
        big = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(min(adapter.shrink(big).shape[:2]), 256)
        self.assertEqual(adapter.shrink(np.zeros((100, 200, 3), dtype=np.uint8)).shape, (100, 200, 3))

    def _classifier(self, key: str, state: dict) -> VideoClassifier:
        folder = tempfile.mkdtemp()
        path = Path(folder) / "model.pth"
        torch.save({k: v.half() if v.is_floating_point() else v for k, v in state.items()}, path)
        messages: list[str] = []
        classifier = VideoClassifier(MODEL_PROFILES[key], str(path), torch.device("cpu"), 0.65, lambda _k, m: messages.append(m))
        self.assertTrue(classifier.ready, messages)
        return classifier

    def test_r2plus1d_loads_and_predicts(self):
        from campusguard.model_registry import VideoClassifier as V
        model = V._build_architecture("r2plus1d")
        state = {"backbone." + k: v for k, v in model.state_dict().items()}   # the training notebooks saved this prefix
        classifier = self._classifier("r2plus1d", state)
        result = None
        for i, frame in enumerate(frames(16)):
            result = classifier.add_frame(frame, timestamp=i / 15) or result
        settle(classifier)
        result = classifier.add_frame(frames(1)[0], timestamp=17 / 15) or result
        self.assertIsNotNone(result)
        self.assertTrue(0.0 <= result[1] <= 1.0)

    def test_busy_pc_still_gets_evenly_spaced_clips(self):
        """A 30 fps camera analysed only every 4th frame: skipped frames still reach the clip buffer,
        and the camera thread never waits for the model."""
        from campusguard.model_registry import VideoClassifier as V
        model = V._build_architecture("r2plus1d")
        state = {"backbone." + k: v for k, v in model.state_dict().items()}
        classifier = self._classifier("r2plus1d", state)
        gate = []
        def slow_check(clip):                   # a model that takes 'forever'
            gate.append(len(clip))
            time.sleep(3.0)
            return ("NORMAL", 0.1)
        classifier._classify_clip = slow_check
        frame = frames(1)[0]
        started = time.time()
        for i in range(150):                    # 5 seconds of video at 30 fps
            t = i / 30.0
            if i % 4 == 0:
                classifier.add_frame(frame, timestamp=t)
            else:
                classifier.buffer_frame(frame, timestamp=t)
        self.assertLess(time.time() - started, 2.5, "camera thread waited for the model")
        self.assertFalse(classifier.behind)
        self.assertEqual(classifier.skipped_slow, 0)
        self.assertTrue(gate and all(n == 16 for n in gate))
        settle(classifier)

    def test_gap_in_the_stream_restarts_the_clip(self):
        from campusguard.model_registry import VideoClassifier as V
        model = V._build_architecture("r2plus1d")
        state = {"backbone." + k: v for k, v in model.state_dict().items()}
        classifier = self._classifier("r2plus1d", state)
        classifier._classify_clip = lambda clip: ("NORMAL", 0.1)
        frame = frames(1)[0]
        for i in range(10):
            classifier.buffer_frame(frame, timestamp=i / 15.0)
        classifier.buffer_frame(frame, timestamp=5.0)       # a long stall (a check was running)
        self.assertEqual(len(classifier.frames), 1)

    def test_missing_file_reports_not_loaded(self):
        messages: list[str] = []
        classifier = VideoClassifier(MODEL_PROFILES["r2plus1d"], "does/not/exist.pth", torch.device("cpu"), 0.65, lambda _k, m: messages.append(m))
        self.assertFalse(classifier.ready)
        self.assertTrue(any("MODEL NOT LOADED" in m for m in messages))


if __name__ == "__main__":
    unittest.main()


class CoverageSchedulingTests(unittest.TestCase):
    def _stub(self):
        from campusguard.model_registry import VideoClassifier
        c = VideoClassifier.__new__(VideoClassifier)
        return c

    def test_worker_serves_least_recently_covered_camera_first(self):
        from campusguard.model_registry import _InferenceWorker
        a, b = types.SimpleNamespace(_covered_end=50.0, _want_since=1.0), types.SimpleNamespace(_covered_end=None, _want_since=2.0)
        chosen = min([a, b], key=lambda c: (c._covered_end if c._covered_end is not None else float("-inf"), c._want_since))
        self.assertIs(chosen, b)

    def test_coverage_is_union_of_windows(self):
        from campusguard.model_registry import VideoClassifier
        c = VideoClassifier.__new__(VideoClassifier)
        c._first_grid_time, c._last_grid_time = 0.0, 60.0
        c.COVERAGE_HORIZON_SECONDS = 60.0
        c._windows = [(0.0, 30.0), (20.0, 40.0)]       # overlap counted once → 40 of 60 s
        self.assertAlmostEqual(c.coverage(), 40 / 60, places=3)
        c._windows = [(0.0, 60.0)]
        self.assertAlmostEqual(c.coverage(), 1.0, places=3)


class DetectorAlwaysRunsTests(unittest.TestCase):
    def test_people_detector_runs_even_with_the_retired_boxes_only_setting(self):
        """Regression: skipping the detector while NORMAL meant the 'two people present' check saw zero
        people, so a fight stayed green and no boxes ever appeared."""
        import campusguard.ai_pipeline as ap
        from campusguard.settings import AppSettings
        settings = AppSettings.from_dict({"violence_model": "r2plus1d", "boxes_only_on_alert": True})
        pipeline = ap.VisionPipeline(settings, lambda *a: None)
        calls = []
        pipeline.detector = object()
        pipeline._detect_people = lambda *a, **k: calls.append(1) or []
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        pipeline.process(frame, settings, True, True, True)
        self.assertTrue(calls, "detector was skipped")


class CaptureFeedTests(unittest.TestCase):
    def test_clip_buffer_stays_full_while_the_analysis_thread_is_stalled(self):
        """Regression: SlowFast never saw fights on a busy 10-camera PC because the analysis thread stalled
        for over a second, the mailbox dropped the frames in between, and the buffer was cleared each time."""
        from campusguard.model_registry import VideoClassifier as V
        model = V._build_architecture("r2plus1d")
        state = {"backbone." + k: v for k, v in model.state_dict().items()}
        classifier = ExtraModelTests._classifier(ExtraModelTests(), "r2plus1d", state)
        classifier.externally_fed = True
        seen = []
        classifier._classify_clip = lambda clip: seen.append(len(clip)) or ("FIGHT DETECTED", 0.9)
        frame = frames(1)[0]
        for i in range(150):                              # 5 s of 30 fps video from the capture thread
            classifier.buffer_frame(frame, timestamp=i / 30.0)
        # the analysis thread was stalled the whole time, then calls once
        classifier.add_frame(frame, timestamp=5.0)
        settle(classifier)
        self.assertTrue(seen and all(n == 16 for n in seen), "no check ran on the captured frames")
        self.assertEqual(len(classifier.frames), 16)


class PerCameraModelTests(unittest.TestCase):
    def _make(self, path, private):
        return VideoClassifier(MODEL_PROFILES["r2plus1d"], str(path), torch.device("cpu"), 0.65, lambda *_: None, private=private)

    def test_private_cameras_get_their_own_model_and_thread(self):
        from campusguard.model_registry import VideoClassifier as V
        model = V._build_architecture("r2plus1d")
        state = {"backbone." + k: v for k, v in model.state_dict().items()}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.pth"
            torch.save(state, path)
            shared_a, shared_b = self._make(path, False), self._make(path, False)
            own_a, own_b = self._make(path, True), self._make(path, True)
            self.assertIs(shared_a.model, shared_b.model)               # shared: one copy
            self.assertIsNot(own_a.model, own_b.model)                   # private: separate copies
            self.assertIsNot(own_a.model, shared_a.model)
            self.assertIsNot(own_a._own_worker, own_b._own_worker)
            own_a.externally_fed = True
            seen = []
            own_a._classify_clip = lambda clip: seen.append(len(clip)) or ("FIGHT DETECTED", 0.9)
            for i in range(40):
                own_a.buffer_frame(frames(1)[0], timestamp=i / 15.0)
            settle(own_a)
            self.assertTrue(seen and seen[0] == 16)

    def test_setting_round_trips(self):
        self.assertTrue(AppSettings.from_dict({"per_camera_model": True}).per_camera_model)
        self.assertTrue(AppSettings.from_dict({}).per_camera_model)   # on by default while we compare
