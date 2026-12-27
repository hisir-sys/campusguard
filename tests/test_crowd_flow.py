import random
import unittest
from types import SimpleNamespace

from campusguard.ai_pipeline import FightDecision
from campusguard.crowd_flow import CrowdFlow


def person(track_id, x, y, height=100):
    return SimpleNamespace(track_id=track_id, center=(x, y), bbox=(int(x - 20), int(y - height / 2), int(x + 20), int(y + height / 2)))


def run(movement, people=8, seconds=3.0, fps=10):
    """movement(i, t) -> (dx_per_second, dy_per_second) in body heights; returns the last reading."""
    flow, rng = CrowdFlow(), random.Random(3)
    starts = [(rng.uniform(100, 900), rng.uniform(100, 500)) for _ in range(people)]
    reading = None
    for step in range(int(seconds * fps) + 1):
        t = step / fps
        group = []
        for i, (x0, y0) in enumerate(starts):
            vx, vy = movement(i, t)
            group.append(person(i, x0 + vx * 100 * t, y0 + vy * 100 * t))
        reading = flow.update(group, t)
    return reading


class CrowdFlowTests(unittest.TestCase):
    def test_everyone_running_is_a_rush(self):
        reading = run(lambda i, t: (2.0 if i % 2 else -1.8, random.Random(i).uniform(-0.3, 0.3)))
        self.assertTrue(reading.crowd)
        self.assertEqual(reading.kind, "rush")

    def test_a_corridor_emptying_at_walking_pace_is_a_flow(self):
        reading = run(lambda i, t: (0.9, 0.05), people=8)
        self.assertEqual(reading.kind, "flow")

    def test_a_fight_with_bystanders_is_not_a_crowd(self):
        # two people grapple in place, six stand or shuffle
        reading = run(lambda i, t: (0.2, 0.0) if i < 2 else (0.05, 0.0))
        self.assertFalse(reading.crowd)

    def test_a_small_group_running_is_not_enough(self):
        self.assertFalse(run(lambda i, t: (2.0, 0.0), people=3).crowd)

    def test_everyone_milling_about_at_random_is_not_a_flow(self):
        reading = run(lambda i, t: ((0.8 if i % 2 else -0.8), 0.0), people=8)
        self.assertNotEqual(reading.kind, "flow")      # opposite directions cancel out

    def test_rush_state_is_held_briefly_then_released(self):
        flow = CrowdFlow()
        for step in range(30):
            t = step / 10
            flow.update([person(i, 100 + 200 * t + 30 * i, 100 + 20 * i) for i in range(6)], t)
        self.assertTrue(flow.last.crowd)
        stopped = [person(i, 700 + 30 * i, 100 + 20 * i) for i in range(6)]
        flow.update(stopped, 3.1)
        self.assertTrue(flow.last.crowd)                 # held
        for step in range(40):
            flow.update(stopped, 3.2 + step / 10)
        self.assertFalse(flow.last.crowd)


class DecisionInACrowdTests(unittest.TestCase):
    def _decision(self, crowd):
        d = FightDecision(0.65, 2)
        clock = [0.0]
        d.clock = lambda: clock[0]
        d.crowd = crowd
        return d, clock

    def test_a_single_85_percent_check_alerts_normally_but_not_in_a_rush(self):
        d, _ = self._decision(False)
        self.assertIsNotNone(d.update("FIGHT DETECTED", 0.85))
        d, _ = self._decision(True)
        self.assertIsNone(d.update("FIGHT DETECTED", 0.85))

    def test_very_sure_single_check_still_alerts_in_a_rush(self):
        d, _ = self._decision(True)
        self.assertIsNotNone(d.update("FIGHT DETECTED", 0.95))

    def test_in_a_rush_three_checks_are_needed_and_they_must_be_strong(self):
        d, clock = self._decision(True)
        self.assertIsNone(d.update("FIGHT DETECTED", 0.70))
        clock[0] = 1.0
        self.assertIsNone(d.update("FIGHT DETECTED", 0.72))
        clock[0] = 2.0
        self.assertIsNone(d.update("FIGHT DETECTED", 0.74))      # three checks but average below 0.80
        d, clock = self._decision(True)
        for i, c in enumerate((0.82, 0.85, 0.88)):
            clock[0] = i
            event = d.update("FIGHT DETECTED", c)
        self.assertIsNotNone(event)

    def test_without_a_rush_nothing_changed(self):
        d, clock = self._decision(False)
        self.assertIsNone(d.update("FIGHT DETECTED", 0.70))
        clock[0] = 1.0
        self.assertIsNotNone(d.update("FIGHT DETECTED", 0.72))


if __name__ == "__main__":
    unittest.main()
