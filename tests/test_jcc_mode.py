"""Tests for Golden Spatula (JCC / dataj.cc) rankings snapshot, CompLibrary integration, and TFT/JCC switching."""
from __future__ import annotations

import os
import unittest

from tft_assistant.academy import augment_rating
from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import DataStore
from tft_assistant.jcc_data import (
    JCC_PROVIDER,
    apply_jcc_snapshot,
    load_local_jcc_snapshot,
)
from tft_assistant.overlay_model import resolve_positioning


class TestJccMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_catalog = DataStore().load()
        cls.snap = load_local_jcc_snapshot(cls.base_catalog.season)

    def test_bundled_jcc_snapshot_is_complete(self):
        self.assertIsNotNone(self.snap, "Bundled/local rankings_jcc_s19.json.gz should exist")
        self.assertEqual(self.snap["client"], "jcc")
        self.assertGreaterEqual(len(self.snap["comps"]), 20)
        diag = self.snap.get("diagnostics") or {}
        self.assertEqual(diag.get("heroes_unresolved") or [], [])
        self.assertEqual(diag.get("equips_unresolved") or [], [])
        self.assertGreaterEqual(diag.get("comps_with_positions", 0), 20)
        self.assertGreaterEqual(diag.get("comps_with_game_code", 0), 15)

    def test_apply_jcc_snapshot_drives_comp_library_positioning_and_augments(self):
        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        self.assertEqual(jcc_cat.pack.get("client_mode"), "jcc")
        lib = CompLibrary(jcc_cat, source="auto")
        self.assertEqual(lib.scope["provider"], JCC_PROVIDER)

        for goal in ("win", "top4", "placement"):
            entries = lib.entries(goal=goal, limit=15)
            self.assertGreaterEqual(len(entries), 8, f"Expected >=8 qualified JCC comps for goal={goal}")
        self.assertGreaterEqual(len(lib.entries(goal="win", all_comps=True)), 25)

        first = lib.entries(goal="win", limit=15)[0]
        details = lib.details(first["id"])
        self.assertEqual(details["provider"], JCC_PROVIDER)
        self.assertTrue(details["units"])
        self.assertTrue(details["gear"])

        pos = resolve_positioning(details, jcc_cat)
        self.assertIsNotNone(pos)
        self.assertTrue(pos["cells"])
        self.assertIn("金铲铲", pos["source_label"])

        # Verify at least one JCC comp exposes native 【阵容码】#...
        with_code = [e for e in lib.entries(goal="win", all_comps=True) if str(e.get("game_code") or "").startswith("【阵容码】")]
        self.assertGreaterEqual(len(with_code), 15)

        # Verify stage-specific JCC augment ratings resolve cleanly
        sample_aug_id = next(iter((self.snap.get("augment_tiers") or {}).get("2-1", {}).keys()))
        rating_21 = augment_rating(jcc_cat, sample_aug_id, stage="2-1")
        self.assertEqual(rating_21.get("provider"), JCC_PROVIDER)
        self.assertEqual(rating_21.get("stage"), "2-1")
        self.assertIn(rating_21.get("tier"), ("S", "A", "B", "C"))

    def test_qt_main_window_switches_between_tft_and_jcc_cleanly(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.app import QtApp

        app = QApplication.instance() or QApplication([])
        win = QtApp(start_hotkeys=False)
        try:
            orig_mode = win.game_client
            win.set_game_client("jcc")
            app.processEvents()
            self.assertEqual(win.game_client, "jcc")
            self.assertEqual(win.catalog.pack.get("client_mode"), "jcc")
            self.assertEqual(win.client_switch.value(), "jcc")

            win.set_game_client("tft")
            app.processEvents()
            self.assertEqual(win.game_client, "tft")
            self.assertNotEqual(win.catalog.pack.get("client_mode"), "jcc")
            self.assertEqual(win.client_switch.value(), "tft")

            # Restore original saved preference
            win.set_game_client(orig_mode)
            app.processEvents()
        finally:
            win.closed = True
            win.close()


if __name__ == "__main__":
    unittest.main()
