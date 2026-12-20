import unittest
from unittest.mock import Mock, patch

from PIL import Image

from tft_assistant.monitor import HudMonitor
from test_core import catalog


def reading(**values):
    return {"observed_at": "2026-12-03T10:23:41+00:00", "readings": [
        {"field": key, "value": value, "confidence": 0.99} for key, value in values.items()]}


class LocalMonitorTests(unittest.TestCase):
    def test_two_samples_required_and_missing_values_do_not_become_old_facts(self):
        monitor = HudMonitor()
        self.assertEqual(monitor.update(reading(stage="4-1", gold=25))["values"], {})
        result = monitor.update(reading(stage="4-1", gold=25))
        self.assertEqual(result["values"]["stage"], "4-1")
        self.assertIn("止血", result["hint"])
        self.assertEqual(result["api_calls"], 0)
        self.assertEqual(monitor.update(reading())["values"], {})

    def test_augment_reminder_requires_matching_actual_names_in_two_frames(self):
        monitor = HudMonitor()
        sample = reading(choice_1="DA_Economy", choice_2="DA_Combat")
        self.assertNotIn("强化选项", monitor.update(sample)["hint"])
        self.assertIn("强化选项", monitor.update(sample)["hint"])

    def test_local_read_does_not_create_a_vision_client(self):
        recognizer = Mock()
        recognizer.read.return_value = reading(stage="4-1")
        with patch("tft_assistant.model_api.VisionClient.complete", side_effect=AssertionError("No paid request")):
            result = HudMonitor(recognizer).read(Image.new("RGB", (640, 360)), catalog())
        self.assertEqual(result["api_calls"], 0)
        self.assertIsNone(recognizer.read.call_args.args[2].get("hp"))


if __name__ == "__main__":
    unittest.main()
