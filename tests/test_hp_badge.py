"""Synthetic TW badge geometry. No player screenshots required."""
import unittest

import numpy as np
from PIL import Image

from tft_assistant.board_scanner import _find_player_hp_crops, _self_badge_crop


def draw_badge(strip, y, width=22, arc=True):
    gold = (160, 120, 50)
    for edge in (y - 34, y + 34):
        strip[edge-2:edge+2, 65:135] = gold
    strip[y-5:y+5, 29:33] = gold
    strip[y-84:y-80, 198:234] = gold
    if arc:
        strip[y+10:y+25, 150:157] = (225, 180, 30)
    x = 97 - width // 2
    strip[y-16:y+16, x:x+width] = 245


class BadgeTests(unittest.TestCase):
    def test_tight_single_digit_and_wider_labels(self):
        for y, width in [(408, 22), (728, 48), (1048, 72)]:
            frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
            draw_badge(frame[:, -320:], y, width)
            for height in (1080, 1440, 2160):
                with self.subTest(y=y, height=height):
                    image = Image.fromarray(frame).resize((height * 16 // 9, height))
                    crops = _find_player_hp_crops(image)
                    self.assertEqual(len(crops), 1)
                    if width == 22:
                        self.assertLess(crops[0].shape[1], 40)
                    else:
                        self.assertEqual(crops[0].shape[1], 87)

    def test_missing_arc_and_duplicate_badges_skip_fast_path(self):
        strip = np.zeros((2160, 320, 3), dtype=np.uint8)
        draw_badge(strip, 408, arc=False)
        self.assertIsNone(_self_badge_crop(Image.fromarray(strip)))
        draw_badge(strip, 408)
        draw_badge(strip, 728)
        self.assertIsNone(_self_badge_crop(Image.fromarray(strip)))
