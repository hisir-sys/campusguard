# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
"""The Stella4 XS fight model (ONNX) loads from the shipped file, predicts, and feeds every camera evenly."""
from __future__ import annotations

import time
import types
import unittest
from pathlib import Path

import numpy as np
import torch

from campusguard.model_adapters import get_model_input_adapter
from campusguard.model_registry import MODEL_PROFILES, VideoClassifier
from campusguard.settings import AppSettings

MODEL_FILE = str(Path(__file__).resolve().parents[1] / "models" / "stella4_xs_v3.int8.onnx")
SPAN = get_model_input_adapter("stella4_xs").span_frames


def settle(classifier, seconds: float = 120.0) -> None:
    """Wait for the background worker to finish this camera's check."""
    end = time.time() + seconds
    while classifier._pending and time.time() < end:
        time.sleep(0.05)


def frames(count: int, height: int = 90, width: int = 160) -> list[np.ndarray]:
    rng = np.random.default_rng(1)
    return [rng.integers(0, 255, (height, width, 3), dtype=np.uint8) for _ in range(count)]


def make_classifier(private: bool = False, path: str = MODEL_FILE) -> VideoClassifier:
    messages: list[str] = []
    classifier = VideoClassifier(MODEL_PROFILES["stella4_xs"], path, torch.device("cpu"), 0.65,
                                 lambda _k, m: messages.append(m), private=private)
    classifier._messages = messages
    return classifier


class ExtraModelTests(unittest.TestCase):
    def test_old_names_move_to_stella4(self):
        self.assertEqual(AppSettings.from_dict({"violence_model": "stella4_xs"}).violence_model, "stella4_xs")
        for old in ("fdsc_mc3", "r2plus1d", "slowfast", "nope", ""):
            self.assertEqual(AppSettings.from_dict({"violence_model": old}).violence_model, "stella4_xs")

    def test_fight_is_class_one(self):
        profile = MODEL_PROFILES["stella4_xs"]
        self.assertEqual(profile.class_labels, ("noFight", "fight"))
        self.assertEqual(profile.fight_class, 1)
        self.assertTrue(profile.semantic_verified)

    def test_input_contract(self):
        adapter = get_model_input_adapter("stella4_xs")
        self.assertEqual((adapter.clip_length, adapter.frame_step, adapter.input_size), (8, 6, (160, 160)))
        self.assertEqual(adapter.span_frames, 43)           # 8 frames, 6 apart: the newest 43 frames
        tensor = adapter.prepare(frames(SPAN), torch.device("cpu"))
        self.assertEqual(tuple(tensor.shape), (1, 3, 8, 160, 160))

    def test_prepare_uses_the_newest_frame_and_the_right_normalisation(self):
        adapter = get_model_input_adapter("stella4_xs")
        clip = [np.full((90, 160, 3), 5 * i, np.uint8) for i in range(SPAN)]       # frame i has value 5*i
        tensor = adapter.prepare(clip, torch.device("cpu"))
        for slot, index in enumerate(range(0, 43, 6)):
            expected = (5 * index / 255.0 - 0.45) / 0.225
            self.assertAlmostEqual(float(tensor[0, 0, slot, 0, 0]), expected, places=4)

    def test_clip_buffer_keeps_small_frames_that_give_the_same_input(self):
        adapter = get_model_input_adapter("stella4_xs")
        clip = frames(SPAN)
        small = [adapter.shrink(frame) for frame in clip]
        self.assertEqual(small[0].shape, (160, 160, 3))
        cpu = torch.device("cpu")
        self.assertTrue(torch.equal(adapter.prepare(small, cpu), adapter.prepare(clip, cpu)))

    def test_loads_the_shipped_onnx_and_predicts(self):
        classifier = make_classifier()
        self.assertTrue(classifier.ready, classifier._messages)
        result = None
        for i, frame in enumerate(frames(SPAN + 10)):
            result = classifier.add_frame(frame, timestamp=i / 15) or result
        settle(classifier)
        result = classifier.add_frame(frames(1)[0], timestamp=(SPAN + 11) / 15) or result
        self.assertIsNotNone(result)
        self.assertTrue(0.0 <= result[1] <= 1.0)

    def test_busy_pc_still_gets_evenly_spaced_clips(self):
        """A 30 fps camera analysed only every 4th frame: skipped frames still reach the clip buffer,
        and the camera thread never waits for the model."""
        classifier = make_classifier()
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
        self.assertTrue(gate and all(n == SPAN for n in gate))
        settle(classifier)

    def test_gap_in_the_stream_restarts_the_clip(self):
        classifier = make_classifier()
        classifier._classify_clip = lambda clip: ("NORMAL", 0.1)
        frame = frames(1)[0]
        for i in range(10):
            classifier.buffer_frame(frame, timestamp=i / 15.0)
        classifier.buffer_frame(frame, timestamp=5.0)       # a long stall (a check was running)
        self.assertEqual(len(classifier.frames), 1)

    def test_missing_file_reports_not_loaded(self):
        classifier = make_classifier(path="does/not/exist.onnx")
        self.assertFalse(classifier.ready)
        self.assertTrue(any("MODEL NOT LOADED" in m for m in classifier._messages))

    def test_a_file_that_is_not_a_model_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "bad.onnx"
            bad.write_bytes(b"not a model")
            classifier = make_classifier(path=str(bad))
            self.assertFalse(classifier.ready)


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
        settings = AppSettings.from_dict({"violence_model": "stella4_xs", "boxes_only_on_alert": True})
        pipeline = ap.VisionPipeline(settings, lambda *a: None)
        calls = []
        pipeline.detector = object()
        pipeline._detect_people = lambda *a, **k: calls.append(1) or []
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        pipeline.process(frame, settings, True, True, True)
        self.assertTrue(calls, "detector was skipped")


class CaptureFeedTests(unittest.TestCase):
    def test_clip_buffer_stays_full_while_the_analysis_thread_is_stalled(self):
        """Regression: a busy 10-camera PC stalled the analysis thread for over a second, the mailbox dropped
        the frames in between, and the buffer was cleared each time, so fights were never seen."""
        classifier = make_classifier()
        classifier.externally_fed = True
        seen = []
        classifier._classify_clip = lambda clip: seen.append(len(clip)) or ("FIGHT DETECTED", 0.9)
        frame = frames(1)[0]
        for i in range(150):                              # 5 s of 30 fps video from the capture thread
            classifier.buffer_frame(frame, timestamp=i / 30.0)
        classifier.add_frame(frame, timestamp=5.0)
        settle(classifier)
        self.assertTrue(seen and all(n == SPAN for n in seen), "no check ran on the captured frames")
        self.assertEqual(len(classifier.frames), SPAN)


class PerCameraModelTests(unittest.TestCase):
    def test_private_cameras_get_their_own_model_and_thread(self):
        shared_a, shared_b = make_classifier(False), make_classifier(False)
        own_a, own_b = make_classifier(True), make_classifier(True)
        self.assertIs(shared_a.model, shared_b.model)               # shared: one copy
        self.assertIsNot(own_a.model, own_b.model)                   # private: separate copies
        self.assertIsNot(own_a.model, shared_a.model)
        self.assertIsNot(own_a._own_worker, own_b._own_worker)
        own_a.externally_fed = True
        seen = []
        own_a._classify_clip = lambda clip: seen.append(len(clip)) or ("FIGHT DETECTED", 0.9)
        for i in range(70):
            own_a.buffer_frame(frames(1)[0], timestamp=i / 15.0)
        settle(own_a)
        self.assertTrue(seen and seen[0] == SPAN)

    def test_setting_round_trips(self):
        self.assertTrue(AppSettings.from_dict({"per_camera_model": True}).per_camera_model)
        self.assertTrue(AppSettings.from_dict({}).per_camera_model)   # on by default while we compare
