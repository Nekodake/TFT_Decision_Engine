from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from tft_assistant import capture


class ForegroundCaptureTests(unittest.TestCase):
    def setUp(self):
        self.window = capture.Window(123, "TFT", 1920, 1080)
        self.user = SimpleNamespace(ClientToScreen=Mock(return_value=1))
        self.api = patch.object(capture.ctypes.windll, "user32", self.user)
        self.api.start()
        self.addCleanup(self.api.stop)

    def test_background_window_is_never_read_from_screen(self):
        with patch.object(capture, "is_foreground", return_value=False), patch.object(capture.ImageGrab, "grab") as grab:
            with self.assertRaisesRegex(ValueError, "F8"):
                capture._visible_capture(self.window, 1920, 1080)
            grab.assert_not_called()

    def test_focus_change_during_grab_discards_image(self):
        with patch.object(capture, "is_foreground", side_effect=[True, False]), patch.object(capture.ImageGrab, "grab", return_value=Image.new("RGB", (20, 20))):
            with self.assertRaisesRegex(ValueError, "已丢弃"):
                capture._visible_capture(self.window, 1920, 1080)

    def test_foreground_grab_uses_client_rectangle(self):
        image = Image.new("RGB", (1920, 1080))
        with patch.object(capture, "is_foreground", return_value=True), patch.object(capture.ImageGrab, "grab", return_value=image) as grab:
            self.assertIs(capture._visible_capture(self.window, 1920, 1080), image)
            grab.assert_called_once_with(bbox=(0, 0, 1920, 1080), all_screens=True)


class TargetRecoveryTests(unittest.TestCase):
    def test_recreated_game_window_is_reattached(self):
        previous = capture.Window(1, "TFT  ", 1920, 1080)
        current = capture.Window(2, "TFT", 2560, 1440)
        self.assertIs(capture.resolve_target(previous, [current], 2), current)

    def test_foreground_game_instance_wins_over_old_lobby(self):
        previous = capture.Window(1, "TFT", 1920, 1080)
        current = capture.Window(2, "TFT", 1920, 1080)
        self.assertIs(capture.resolve_target(previous, [previous, current], 2), current)

    def test_ambiguous_replacement_waits_instead_of_guessing(self):
        previous = capture.Window(1, "TFT", 1920, 1080)
        candidates = [capture.Window(handle, "TFT", 1920, 1080) for handle in (2, 3)]
        self.assertIsNone(capture.resolve_target(previous, candidates, 999))

    def test_reused_handle_with_different_title_is_rejected(self):
        previous = capture.Window(1, "TFT", 1920, 1080)
        other = capture.Window(1, "Unrelated application", 1920, 1080)
        self.assertIsNone(capture.resolve_target(previous, [other], 1))


if __name__ == "__main__":
    unittest.main()
