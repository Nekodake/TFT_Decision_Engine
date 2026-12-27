"""Tests for Golden Spatula (JCC / dataj.cc) rankings snapshot, CompLibrary integration, and TFT/JCC switching."""
from __future__ import annotations

import os
import unittest

from tft_assistant import capture
from tft_assistant.academy import augment_rating
from tft_assistant.calibration import (
    calibration_path_for,
    compute_preview_boxes,
    get_geometry,
    shop_strip_rect,
)
from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import DataStore
from tft_assistant.jcc_data import (
    JCC_GUIDE_PROVIDER,
    JCC_PROVIDER,
    apply_jcc_snapshot,
    load_local_jcc_snapshot,
)
from tft_assistant.overlay_model import resolve_early_board, resolve_positioning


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
        guides = self.snap.get("guides") or {}
        self.assertEqual(guides.get("provider"), JCC_GUIDE_PROVIDER)
        self.assertGreaterEqual(len(guides.get("comps") or []), 20)
        self.assertGreaterEqual(diag.get("guides_with_positions", 0), 20)
        self.assertGreaterEqual(diag.get("guides_with_early", 0), 20)

    def test_apply_jcc_snapshot_drives_comp_library_positioning_and_augments(self):
        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        self.assertEqual(jcc_cat.pack.get("client_mode"), "jcc")
        lib = CompLibrary(jcc_cat, source="metatft")
        self.assertEqual(lib.scope["provider"], JCC_PROVIDER)
        self.assertTrue(lib.has_academy)
        self.assertIn("metatft", lib.available_sources)
        self.assertIn("academy", lib.available_sources)

        for goal in ("win", "top4", "placement"):
            entries = lib.entries(goal=goal, limit=15)
            self.assertEqual(len(entries), 15, f"Expected full 15 qualified JCC comps for goal={goal}")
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

        # Verify secondary curated guide source (jcc.datatft.com) loads cleanly with positions, early boards & Chinese tips
        guide_lib = CompLibrary(jcc_cat, source="academy")
        self.assertEqual(guide_lib.scope["provider"], JCC_GUIDE_PROVIDER)
        guide_entries = guide_lib.entries(goal="placement", all_comps=True)
        self.assertGreaterEqual(len(guide_entries), 20)
        g_det = guide_lib.details(guide_entries[0]["id"])
        self.assertEqual(g_det["provider"], JCC_GUIDE_PROVIDER)
        self.assertIsNotNone(g_det["stats"].get("pick_rate"))
        self.assertTrue(g_det["tips"], "Expected Chinese strategy tips from jcc.datatft.com")
        g_pos = resolve_positioning(g_det, jcc_cat)
        self.assertIsNotNone(g_pos)
        self.assertGreaterEqual(len(g_pos["cells"]), 6)
        g_early = resolve_early_board(g_det, jcc_cat)
        self.assertIsNotNone(g_early)
        self.assertTrue(g_early["early_cells"])
        self.assertTrue(g_early["mid_cells"])
        self.assertFalse(g_early["synthesized"])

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
            self.assertEqual(win.quick_lookup.source_switch._buttons["metatft"].text(), "dataj 大数据")
            self.assertEqual(win.quick_lookup.source_switch._buttons["academy"].text(), "DataTFT 攻略榜")
            self.assertTrue(win.quick_lookup.source_switch._buttons["academy"].isEnabled())

            win.set_game_client("tft")
            app.processEvents()
            self.assertEqual(win.game_client, "tft")
            self.assertNotEqual(win.catalog.pack.get("client_mode"), "jcc")
            self.assertEqual(win.client_switch.value(), "tft")
            self.assertEqual(win.quick_lookup.source_switch._buttons["metatft"].text(), "MetaTFT 胜率榜")
            self.assertEqual(win.quick_lookup.source_switch._buttons["academy"].text(), "TFT Academy 专家榜")

            # Restore original saved preference
            win.set_game_client(orig_mode)
            app.processEvents()
        finally:
            win.closed = True
            win.close()

    def test_jcc_official_pc_window_detection_and_calibration_isolation(self):
        jcc_win = capture.Window(101, "金铲铲之战", 1920, 1080, "UnityWndClass")
        wegame_jcc_win = capture.Window(104, "jkchess_hd", 2560, 1440, "UnityWndClass")
        tft_win = capture.Window(102, "League of Legends (TM) Client", 1920, 1080, "RiotWindowClass")
        chrome_win = capture.Window(103, "金铲铲之战 - 哔哩哔哩 - Google Chrome", 1920, 1080, "Chrome_WidgetWin_1")

        self.assertTrue(capture.is_jcc_game_window(jcc_win))
        self.assertTrue(capture.is_jcc_game_window(wegame_jcc_win))
        self.assertFalse(capture.is_jcc_game_window(tft_win))
        self.assertFalse(capture.is_jcc_game_window(chrome_win))
        self.assertTrue(capture.is_likely_game_window(jcc_win, client_mode="jcc"))
        self.assertTrue(capture.is_likely_game_window(wegame_jcc_win, client_mode="jcc"))
        self.assertFalse(capture.is_likely_game_window(tft_win, client_mode="jcc"))
        self.assertFalse(capture.is_likely_game_window(chrome_win, client_mode="any"))

        self.assertLess(
            capture.game_window_priority(wegame_jcc_win, client_mode="jcc"),
            capture.game_window_priority(tft_win, client_mode="jcc"),
        )
        self.assertLess(
            capture.game_window_priority(tft_win, client_mode="tft"),
            capture.game_window_priority(wegame_jcc_win, client_mode="tft"),
        )

        # Calibration files & geometry profiles stay cleanly isolated per client
        self.assertNotEqual(calibration_path_for("tft"), calibration_path_for("jcc"))
        tft_geo = get_geometry("tft")
        jcc_geo = get_geometry("jcc")
        self.assertIsNot(tft_geo, jcc_geo)
        self.assertNotAlmostEqual(tft_geo["shop_center_cx"], jcc_geo["shop_center_cx"], places=2)
        self.assertNotAlmostEqual(tft_geo["trait_y0"], jcc_geo["trait_y0"], places=2)
        self.assertTrue(compute_preview_boxes(1920, 1080, client_mode="jcc"))
        sx, sy, sw, sh = shop_strip_rect(0, 0, 1920, 1080, client_mode="jcc")
        self.assertGreater(sw, 500)
        self.assertGreater(sh, 80)

    def test_jcc_stage_dot_and_compact_ocr_parsing(self):
        from tft_assistant.board_scanner import _parse_hud_number

        self.assertEqual(_parse_hud_number("2·7", "stage", client_mode="jcc"), "2-7")
        self.assertEqual(_parse_hud_number("3·2", "stage", client_mode="jcc"), "3-2")
        self.assertEqual(_parse_hud_number("32", "stage", client_mode="jcc"), "3-2")
        self.assertEqual(_parse_hud_number("13", "stage", client_mode="jcc"), "1-3")
        # TFT mode remains strict on separator-less 2-digit numbers to avoid false triggers.
        self.assertIsNone(_parse_hud_number("32", "stage", client_mode="tft"))

    def test_jcc_deep_vertical_trait_ranks_first_and_scout_guard_blocks_hidden_shop(self):
        from tft_assistant.board_directions import recommend_directions
        from tft_assistant.qt_ui.app import _is_suspected_scout_frame

        base_cat = DataStore().load()
        snap = load_local_jcc_snapshot()
        jcc_cat = apply_jcc_snapshot(base_cat, snap)

        scan_7ionic = {
            "stage": "6-2",
            "level": 9,
            "gold": 21,
            "hp": 70,
            "traits": [
                {"id": "DA_Gwen19_UniqueTrait", "name": "灵罗吉他", "count": 1, "active": True},
                {"id": "DA_MissFortune19_UniqueTrait", "name": "8比特音乐", "count": 1, "active": True},
                {"id": "DA_DrMundo19_UniqueTrait", "name": "唱片大亨", "count": 1, "active": True},
                {"id": "DA_IonicSpark19", "name": "离子火花", "count": 7, "active": True},
                {"id": "DA_Hitmaker19", "name": "音乐制作人", "count": 2, "active": True},
                {"id": "DA_Manager19", "name": "经纪人", "count": 2, "active": True},
                {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
                {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
            ],
            "shop_units": [],
            "inventory_items": [],
            "equipped_items": [],
            "recap_units": [],
        }
        recs = recommend_directions(scan_7ionic, jcc_cat)
        self.assertTrue(recs["candidates"])
        self.assertIn("离子火花", recs["candidates"][0]["name"])
        self.assertGreater(recs["candidates"][0]["score"], recs["candidates"][1]["score"] + 15.0)

        scout_scan = {
            "stage": "6-2",
            "level": None,
            "gold": None,
            "shop_units": [None, None, None, None, None],
            "traits": [{"id": "DA_Heavenscale19", "name": "国风", "count": 2, "active": True}],
        }
        self.assertTrue(_is_suspected_scout_frame(scan_7ionic, scout_scan))


if __name__ == "__main__":
    unittest.main()
