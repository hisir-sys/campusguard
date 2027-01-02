import unittest
from pathlib import Path

import numpy as np

from campusguard.ai_pipeline import FightDecision, InteractionEngine, TrackedPerson
from campusguard.model_adapters import MODEL_INPUT_ADAPTERS
from campusguard.model_registry import MODEL_PROFILES
from campusguard.settings import AppSettings
from campusguard.server.recorder import severity_for


class SettingsTests(unittest.TestCase):
    def test_incident_severity_matches_alert_thresholds(self):
        self.assertEqual(severity_for(0.69), "LOW")
        self.assertEqual(severity_for(0.70), "MEDIUM")
        self.assertEqual(severity_for(0.849), "MEDIUM")
        self.assertEqual(severity_for(0.85), "HIGH")
        self.assertEqual(severity_for(0.949), "HIGH")
        self.assertEqual(severity_for(0.95), "CRITICAL")

    def test_registered_models(self):
        keys = {"stella4_xs", "stella4_xs_8f", "stella4_xs_16f"}
        self.assertEqual(set(MODEL_PROFILES), keys)
        self.assertEqual(set(MODEL_INPUT_ADAPTERS), keys)
        self.assertEqual(MODEL_PROFILES["stella4_xs"].name, "Stella4 XS v3")
        from campusguard.settings import VIOLENCE_MODEL_KEYS
        self.assertEqual(set(VIOLENCE_MODEL_KEYS), set(MODEL_PROFILES))

    def test_any_saved_model_name_resolves_to_stella4(self):
        for key in ("mc3", "fdsc_mc3", "r2plus1d", "slowfast", "r3d", "x3d", "enhanced", ""):
            self.assertEqual(AppSettings.from_dict({"violence_model": key}).violence_model, "stella4_xs")

    def test_old_settings_files_with_removed_model_paths_still_load(self):
        settings = AppSettings.from_dict({"r3d_model_path": "x", "x3d_model_path": "y", "fight_model_path": "z"})
        self.assertEqual(settings.violence_model, "stella4_xs")

    def test_stella4_contract(self):
        profile = MODEL_PROFILES["stella4_xs"]
        self.assertEqual(profile.fight_class, 1)
        self.assertEqual(profile.class_labels, ("noFight", "fight"))
        self.assertTrue(profile.semantic_verified)
        adapter = MODEL_INPUT_ADAPTERS["stella4_xs"]
        self.assertEqual(adapter.clip_length, 8)
        self.assertEqual(adapter.input_size, (160, 160))
        self.assertEqual(adapter.mean, (0.45, 0.45, 0.45))
        self.assertEqual(adapter.std, (0.225, 0.225, 0.225))

    def test_input_adapter_produces_expected_tensor_layout(self):
        adapter = MODEL_INPUT_ADAPTERS["stella4_xs"]
        frames = [np.zeros((80, 120, 3), dtype=np.uint8) for _ in range(adapter.span_frames)]
        prepared = adapter.prepare(frames, __import__("torch").device("cpu"))
        self.assertEqual(tuple(prepared.shape), (1, 3, 8, 160, 160))

    def test_model_defaults_are_portable(self):
        settings = AppSettings()
        self.assertEqual(settings.stella4_xs_model_path, "models/stella4_xs_v3.int8.onnx")
        self.assertTrue((Path(__file__).resolve().parents[1] / settings.stella4_xs_model_path).is_file())


class InteractionTests(unittest.TestCase):
    def test_close_people_become_an_interaction_candidate(self):
        engine = InteractionEngine()
        people = [
            TrackedPerson(1, 1, (10, 10, 110, 210), 0.95, center=(60, 110)),
            TrackedPerson(2, 2, (80, 20, 180, 220), 0.94, center=(130, 120)),
        ]
        self.assertEqual(engine.update(people), [])
        self.assertEqual(engine.update(people), [(1, 2)])
        self.assertIn(2, people[0].close_to)
        self.assertIn(1, people[1].close_to)


class DecisionTests(unittest.TestCase):
    def _decision(self):
        decision = FightDecision(0.65)
        decision.now = 0.0
        decision.clock = lambda: decision.now
        return decision

    def test_strong_single_check_triggers_once_until_normal_release(self):
        decision = self._decision()
        event = decision.update("FIGHT DETECTED", 0.85)           # 80% or more is a fight on its own
        self.assertEqual(event, ("FIGHT DETECTED", 0.85, "HIGH"))
        for _ in range(3):
            self.assertIsNone(decision.update("FIGHT DETECTED", 0.85))
        self.assertTrue(decision.event_latched)

    def test_ordinary_checks_need_two_inside_nine_seconds(self):
        decision = self._decision()
        self.assertIsNone(decision.update("FIGHT DETECTED", 0.70))
        decision.now = 8.0
        self.assertEqual(decision.update("FIGHT DETECTED", 0.72)[0], "FIGHT DETECTED")

    def test_two_ordinary_checks_further_apart_do_not_trigger(self):
        decision = self._decision()
        decision.update("FIGHT DETECTED", 0.70)
        decision.now = 10.0
        self.assertIsNone(decision.update("FIGHT DETECTED", 0.72))

    def test_calm_or_possible_checks_in_between_do_not_cancel_the_first(self):
        decision = self._decision()
        decision.update("FIGHT DETECTED", 0.70)
        decision.now = 3.0
        decision.update("NORMAL", 0.1)
        decision.now = 5.0
        decision.update("POSSIBLE ALTERCATION", 0.55)
        decision.now = 7.0
        self.assertEqual(decision.update("FIGHT DETECTED", 0.70)[0], "FIGHT DETECTED")

    def test_higher_confidence_updates_same_latched_event(self):
        decision = self._decision()
        decision.update("FIGHT DETECTED", 0.70)
        self.assertEqual(decision.update("FIGHT DETECTED", 0.70), ("FIGHT DETECTED", 0.70, "HIGH"))
        self.assertEqual(decision.update("FIGHT DETECTED", 0.94), ("UPDATE", 0.94, "HIGH"))
        self.assertIsNone(decision.update("FIGHT DETECTED", 0.91))
        self.assertEqual(decision.peak_confidence, 0.94)

    def test_isolated_weak_spikes_never_trigger(self):
        decision = self._decision()
        for i in range(5):
            decision.now = i * 20.0                                # one weak spike every 20 s
            self.assertIsNone(decision.update("NORMAL", 0.1))
            self.assertIsNone(decision.update("FIGHT DETECTED", 0.70))
        self.assertFalse(decision.event_latched)

    def test_normal_resets_event_latch(self):
        decision = self._decision()
        decision.update("FIGHT DETECTED", 0.90)
        self.assertTrue(decision.event_latched)
        for _ in range(FightDecision.NORMAL_RELEASE_PREDICTIONS):
            decision.update("NORMAL", 0.20)
        self.assertFalse(decision.event_latched)


class InteractionStateTests(unittest.TestCase):
    def test_close_to_is_not_stale_after_people_separate(self):
        engine = InteractionEngine()
        people = [
            TrackedPerson(1, 1, (10, 10, 110, 210), 0.95, center=(60, 110)),
            TrackedPerson(2, 2, (80, 20, 180, 220), 0.94, center=(130, 120)),
        ]
        engine.update(people)
        self.assertIn(2, people[0].close_to)
        people[1].center = (600, 600)
        engine.update(people)
        self.assertNotIn(2, people[0].close_to)


if __name__ == "__main__":
    unittest.main()
