import unittest
from datetime import datetime, timedelta, timezone

from campusguard.false_alarm_tuner import AutoTuneCooldown, suggest_offset

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def row(status, hours_ago=1.0, camera="CAM-001"):
    return {"camera_id": camera, "status": status, "happened_at": (NOW - timedelta(hours=hours_ago)).isoformat()}


class TunerTests(unittest.TestCase):
    def test_three_false_alarms_raise_the_threshold(self):
        rows = [row("FALSE_ALARM")] * 3
        self.assertEqual(suggest_offset(rows, "CAM-001", 0.0, NOW), (0.03, 3, 0))

    def test_two_are_not_enough(self):
        self.assertIsNone(suggest_offset([row("FALSE_ALARM")] * 2, "CAM-001", 0.0, NOW))

    def test_a_confirmed_fight_blocks_any_change(self):
        rows = [row("FALSE_ALARM")] * 5 + [row("CONFIRMED")]
        self.assertIsNone(suggest_offset(rows, "CAM-001", 0.0, NOW))

    def test_old_reviews_and_other_cameras_do_not_count(self):
        rows = [row("FALSE_ALARM", 24 * 5)] * 3 + [row("FALSE_ALARM", camera="CAM-002")] * 3
        self.assertIsNone(suggest_offset(rows, "CAM-001", 0.0, NOW))

    def test_never_above_the_ceiling(self):
        rows = [row("FALSE_ALARM")] * 4
        self.assertEqual(suggest_offset(rows, "CAM-001", 0.08, NOW)[0], 0.10)
        self.assertIsNone(suggest_offset(rows, "CAM-001", 0.10, NOW))

    def test_cooldown(self):
        cooldown = AutoTuneCooldown()
        self.assertTrue(cooldown.ready("CAM-001", NOW))
        cooldown.mark("CAM-001", NOW)
        self.assertFalse(cooldown.ready("CAM-001", NOW + timedelta(hours=1)))
        self.assertTrue(cooldown.ready("CAM-001", NOW + timedelta(hours=7)))


if __name__ == "__main__":
    unittest.main()
