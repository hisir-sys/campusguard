"""The live picture must keep a steady rhythm no matter how long the AI takes."""
import time
import unittest

import numpy as np
from PySide6.QtCore import Qt

from campusguard.camera_runtime import FrameAnalysisThread, LatestFrameMailbox, PreviewThread, RuntimeOptions
from campusguard.engine.hardware import preview_fps_for
from campusguard.settings import AppSettings


class PreviewRateTests(unittest.TestCase):
    def test_few_cameras_are_smooth(self):
        self.assertEqual(preview_fps_for(0.0, 4), 25.0)

    def test_many_cameras_share_the_budget_but_stay_watchable(self):
        self.assertEqual(preview_fps_for(0.0, 40), 7.5)
        self.assertGreaterEqual(preview_fps_for(0.0, 500), 5.0)

    def test_profile_cap_still_applies(self):
        self.assertLessEqual(preview_fps_for(3.0, 2), 25.0)
        self.assertGreaterEqual(preview_fps_for(3.0, 2), 12.0)


class MailboxLatestTests(unittest.TestCase):
    def test_latest_does_not_wait_and_does_not_consume(self):
        box = LatestFrameMailbox()
        self.assertEqual(box.latest(), (None, None))
        frame = np.zeros((4, 4, 3), np.uint8)
        box.publish(frame)
        self.assertEqual(box.latest()[0], 1)
        self.assertEqual(box.latest()[0], 1)


class PreviewThreadTests(unittest.TestCase):
    def test_draws_without_the_analysis_thread_running(self):
        box = LatestFrameMailbox()
        options = RuntimeOptions(AppSettings(), True, 0.0, "", "", 5.0, 5.0)
        analysis = FrameAnalysisThread(box, options, external_preview=True)
        analysis.overlay = ("NORMAL", None)
        preview = PreviewThread(box, options, analysis)
        got = []
        preview.frame_ready.connect(lambda image, state, confidence: got.append((image.width(), state)), Qt.ConnectionType.DirectConnection)
        preview.start()
        try:
            for _ in range(10):
                box.publish(np.full((720, 1280, 3), 90, np.uint8))
                time.sleep(0.06)
        finally:
            box.close()
            preview.requestInterruption()
            preview.wait(3000)
        self.assertGreaterEqual(len(got), 3)
        self.assertTrue(all(width <= 960 and state == "NORMAL" for width, state in got))


if __name__ == "__main__":
    unittest.main()
