"""Regression tests preventing mid-match false unlocks of locked target_comp during shop rolling."""
from __future__ import annotations

import os
import unittest

from tft_assistant.data import DataStore
from tft_assistant.qt_ui.app import QtApp, is_new_match_transition


class TestAutoResetGuard(unittest.TestCase):
    def test_stage_ocr_misread_at_high_level_or_traits_is_rejected(self):
        prev = {"stage": "4-1", "level": 8, "gold": 40}
        # Single-frame OCR glitch: 4-1 misread as 1-1 while player is clearly Level 8
        glitch_lv8 = {
            "stage": "1-1", "level": 8, "gold": 28,
            "traits": [{"id": "guard", "name": "护卫", "count": 4, "active": True}, {"id": "mage", "name": "法师", "count": 2, "active": True}],
            "equipped_items": ["DA_GuinsoosRageblade"],
        }
        self.assertFalse(is_new_match_transition(prev, glitch_lv8))

        # Even if level OCR also missed (None), completed items + 2 active traits proves it's NOT Stage 1
        glitch_no_lv = {
            "stage": "1-2", "level": None, "gold": 12,
            "traits": [{"id": "guard", "name": "护卫", "count": 4, "active": True}, {"id": "mage", "name": "法师", "count": 2, "active": True}],
            "equipped_items": ["DA_InfinityEdge"],
        }
        self.assertFalse(is_new_match_transition(prev, glitch_no_lv))

        # Clean genuine Stage 1-1 of a brand-new match still returns True
        real_new = {"stage": "1-1", "level": 1, "gold": 0, "traits": [], "equipped_items": []}
        self.assertTrue(is_new_match_transition(prev, real_new))

    def test_mid_match_single_frame_stage1_glitch_requires_two_confirmations(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        win = QtApp(start_hotkeys=False)
        try:
            cat = DataStore().load()
            win.set_catalog(cat)
            comp_id = str(cat.pack["comps"][0]["id"])
            win.set_target_comp(comp_id)

            # Establish normal mid-match state at 4-1 Lv 8
            win._apply_board_scan(
                {
                    "stage": "4-1", "level": 8, "gold": 42,
                    "traits": [{"id": "guard", "name": "护卫", "count": 4, "active": True}],
                    "equipped_items": ["DA_InfinityEdge"],
                    "inventory_items": [], "inventory_components": {},
                    "recap_units": [], "shop_units": [None] * 5, "elapsed_ms": 50.0,
                },
                cat, restore=False, trigger="auto",
            )
            self.assertEqual(win.state.target_comp, comp_id)

            # 1 single corrupted scan reading Stage 1-1 & Level None with no items/traits MUST NOT unlock comp!
            corrupted = {
                "stage": "1-1", "level": None, "gold": 0,
                "traits": [], "equipped_items": [],
                "inventory_items": [], "inventory_components": {},
                "recap_units": [], "shop_units": [None] * 5, "elapsed_ms": 50.0,
            }
            win._apply_board_scan(corrupted, cat, restore=False, trigger="auto")
            self.assertEqual(win.state.target_comp, comp_id, "Single-frame OCR glitch must not unlock locked comp!")

            # Next frame recovers cleanly to 4-1 Lv 8 -> streak resets to 0, comp stays locked!
            win._apply_board_scan(
                {
                    "stage": "4-1", "level": 8, "gold": 38,
                    "traits": [{"id": "guard", "name": "护卫", "count": 4, "active": True}],
                    "equipped_items": ["DA_InfinityEdge"],
                    "inventory_items": [], "inventory_components": {},
                    "recap_units": [], "shop_units": [None] * 5, "elapsed_ms": 50.0,
                },
                cat, restore=False, trigger="auto",
            )
            self.assertEqual(win.state.target_comp, comp_id)
            self.assertEqual(win._pending_new_match_streak, 0)

            # Two consecutive clean Stage 1-1 frames DO properly reset for a genuine new match
            real_s1 = {
                "stage": "1-1", "level": 1, "gold": 0,
                "traits": [], "equipped_items": [],
                "inventory_items": [], "inventory_components": {},
                "recap_units": [], "shop_units": [None] * 5, "elapsed_ms": 50.0,
            }
            win._apply_board_scan(real_s1, cat, restore=False, trigger="auto")
            self.assertEqual(win.state.target_comp, comp_id)
            win._apply_board_scan(real_s1, cat, restore=False, trigger="auto")
            self.assertIsNone(win.state.target_comp)
        finally:
            win.closed = True
            win.close()


if __name__ == "__main__":
    unittest.main()
