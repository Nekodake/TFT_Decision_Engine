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
        import tempfile
        from pathlib import Path
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from tft_assistant import overlay_model
        from tft_assistant.qt_ui.app import QtApp

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            tmp_prefs = Path(td) / "overlay.json"
            with mock.patch.object(overlay_model, "OVERLAY_PREFS_PATH", tmp_prefs), \
                 mock.patch.object(QtApp, "comp_update_tick", lambda self: None), \
                 mock.patch.object(QtApp, "_start_release_check", lambda self: None):
                win = QtApp(start_hotkeys=False)
                try:
                    win.set_game_client("jcc")
                    app.processEvents()
                    self.assertEqual(win.game_client, "jcc")
                    self.assertEqual(win.catalog.pack.get("client_mode"), "jcc")
                    self.assertEqual(win.client_switch.value(), "jcc")
                    self.assertEqual(win.quick_lookup.source_switch._buttons["metatft"].text(), "dataj 大数据")
                    self.assertEqual(win.quick_lookup.source_switch._buttons["academy"].text(), "DataTFT 攻略榜")
                    self.assertTrue(win.quick_lookup.source_switch._buttons["academy"].isEnabled())
                    # JCC dark-blue ambient theme applied to main window, header, footer, overlay & F7 popup
                    self.assertIn("#112338", win.styleSheet())
                    self.assertIn("116, 192, 252", win.header_frame.styleSheet())
                    self.assertEqual(win.overlay.shell._client_mode, "jcc")
                    self.assertIn("#112338", win.quick_lookup_overlay.styleSheet())

                    win.set_game_client("tft")
                    app.processEvents()
                    self.assertEqual(win.game_client, "tft")
                    self.assertNotEqual(win.catalog.pack.get("client_mode"), "jcc")
                    self.assertEqual(win.client_switch.value(), "tft")
                    self.assertEqual(win.quick_lookup.source_switch._buttons["metatft"].text(), "MetaTFT 胜率榜")
                    self.assertEqual(win.quick_lookup.source_switch._buttons["academy"].text(), "TFT Academy 专家榜")
                    self.assertNotIn("#112338", win.styleSheet())
                    self.assertEqual(win.overlay.shell._client_mode, "tft")

                    # Switch back to JCC and close -> verify next startup remembers JCC + dark-blue theme!
                    win.set_game_client("jcc")
                    app.processEvents()
                finally:
                    win.close()

                win2 = QtApp(start_hotkeys=False)
                try:
                    app.processEvents()
                    self.assertEqual(win2.game_client, "jcc")
                    self.assertEqual(win2.client_switch.value(), "jcc")
                    self.assertEqual(win2.catalog.pack.get("client_mode"), "jcc")
                    self.assertIn("#112338", win2.styleSheet())
                    self.assertEqual(win2.overlay.shell._client_mode, "jcc")
                finally:
                    win2.closed = True
                    win2.close()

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

    def test_jcc_hero_augment_gate_stage2_fit_and_sona_collab_boost(self):
        from tft_assistant.board_directions import BoardScanStabilizer, recommend_directions

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 1) Hero Augment comps (e.g. 他是电 他是光 / 提伯斯专属) must NOT intrude without the augment
        stage2_sparse = {
            "stage": "2-1",
            "level": 4,
            "traits": [
                {"id": "DA_IonicSpark19", "name": "离子火花", "count": 2, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 2, "active": True},
            ],
            "inventory_items": ["DA_Item_NeedlesslyLargeRod", "DA_Item_TearOfTheGoddess"],
            "equipped_items": [],
            "shop_units": [],
            "recap_units": [],
        }
        recs_s2 = recommend_directions(stage2_sparse, jcc_cat, limit=10)
        names_s2 = [c["name"] for c in recs_s2["candidates"]]
        self.assertFalse(any("他是电" in n or "提伯斯" in n or "狂斧渐强" in n for n in names_s2))
        # Stage 2 sparse evidence should not inflate to 45%-58%
        self.assertLessEqual(recs_s2["candidates"][0]["fit_pct"], 36)

        # Owning the Hero Augment unlocks and promotes the comp
        annie_aug = jcc_cat.resolve("举高点，提伯斯！我看不到舞台", "augments")
        self.assertIsNotNone(annie_aug)
        recs_with_aug = recommend_directions(stage2_sparse, jcc_cat, owned_augments=[annie_aug], limit=5)
        self.assertTrue(any("提伯斯" in c["name"] or "安妮" in c["name"] for c in recs_with_aug["candidates"][:3]))

        # 2) 3+ Collab active on board strongly surfaces Sona 17 in JCC recommendations
        collab_scan = {
            "stage": "3-5",
            "level": 7,
            "traits": [
                {"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 2, "active": True},
                {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
            ],
            "inventory_items": ["DA_Item_TearOfTheGoddess", "DA_Item_NeedlesslyLargeRod"],
            "equipped_items": ["DA_Item_BlueBuff"],
            "shop_units": [],
            "recap_units": [],
        }
        recs_collab = recommend_directions(collab_scan, jcc_cat, limit=5)
        self.assertTrue(
            any("琴女" in c["name"] or "娑娜" in c["name"] for c in recs_collab["candidates"][:3]),
            f"Expected Sona comp in Top 3 with 3 Collab, got {[c['name'] for c in recs_collab['candidates'][:5]]}",
        )

        # 3) Trait occlusion stabilizer preserves traits when left panel vanishes mid-item-drag at Lv10
        stab = BoardScanStabilizer()
        lv10_full = {
            "stage": "6-1",
            "level": 10,
            "traits": [
                {"id": "DA_Collab19", "name": "合奏", "count": 5, "active": True},
                {"id": "DA_Maestro19", "name": "音乐总监", "count": 1, "active": True},
            ],
            "recap_units": [{"id": "DA_Sona19"}],
            "shop_units": [],
        }
        stab.stabilize(lv10_full, now_ts=100.0)
        lv10_occluded = {
            "stage": "6-1",
            "level": 10,
            "traits": [],
            "recap_units": [{"id": "DA_Sona19"}],
            "shop_units": [],
        }
        fixed = stab.stabilize(lv10_occluded, now_ts=115.0)
        self.assertGreaterEqual(len(fixed["traits"]), 2)

    def test_sona_4phase_roadmap_and_smeech_live_overlay_rendering(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.overlay_model import build_overlay_payload
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay
        from tft_assistant.s19_mechanics import SMEECH_ID, SONA_ID, load_s19_mechanics

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        sona_comp = next(c for c in jcc_cat.pack["comps"] if SONA_ID in (c.get("units") or []) or "琴女" in c.get("name", ""))
        mech = load_s19_mechanics()
        g1 = mech["collab_groups"][0]
        collab_units = list(g1["units"])

        # Phase 1: Lv6 -> collab phase + collab units auto-highlighted in shop
        scan_lv6 = {
            "stage": "3-2",
            "level": 6,
            "traits": [{"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True}],
            "shop_units": [collab_units[0], None, None, None, None],
            "inventory_items": [],
            "equipped_items": [],
            "recap_units": [{"id": u} for u in collab_units[:3]],
        }
        p1 = build_overlay_payload(
            scan_lv6, jcc_cat, target_comp=sona_comp["id"],
            collab_units=collab_units, collab_group_id=g1["id"],
        )
        self.assertEqual(p1["mode"], "locked")
        self.assertIsNotNone(p1["sona_plan"])
        self.assertEqual(p1["sona_plan"]["active_phase"], "collab")
        self.assertTrue(any(s["id"] == collab_units[0] for s in p1["shop_highlight_slots"]))

        # Phase 2: Lv8 -> smeech sprint with live non-unique trait count & solver
        scan_lv8 = {
            "stage": "4-5",
            "level": 8,
            "traits": [
                {"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True},
                {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 2, "active": True},
            ],
            "shop_units": [],
            "inventory_items": [],
            "equipped_items": [],
            "recap_units": [{"id": u} for u in collab_units[:4]],
        }
        p2 = build_overlay_payload(
            scan_lv8, jcc_cat, target_comp=sona_comp["id"],
            collab_units=collab_units, collab_group_id=g1["id"],
        )
        self.assertEqual(p2["sona_plan"]["active_phase"], "smeech")
        self.assertIsNotNone(p2["smeech_live"])
        self.assertLess(p2["smeech_live"]["count"], 9)

        # Phase 3: Lv9 with Smeech unlocked -> lv9 bridge
        scan_lv9 = dict(scan_lv8, stage="5-2", level=9, unlocked_units=[SMEECH_ID])
        p3 = build_overlay_payload(
            scan_lv9, jcc_cat, target_comp=sona_comp["id"],
            collab_units=collab_units, collab_group_id=g1["id"],
        )
        self.assertEqual(p3["sona_plan"]["active_phase"], "lv9")

        # Phase 4: Lv10 -> lv10 endgame
        scan_lv10 = dict(scan_lv9, stage="6-1", level=10)
        p4 = build_overlay_payload(
            scan_lv10, jcc_cat, target_comp=sona_comp["id"],
            collab_units=collab_units, collab_group_id=g1["id"],
        )
        self.assertEqual(p4["sona_plan"]["active_phase"], "lv10")

        # Render in QtAdviceOverlay offscreen without errors
        app = QApplication.instance() or QApplication([])
        ov = QtAdviceOverlay(lambda: None)
        try:
            ov.update_structured(p1, True, catalog=jcc_cat)
            ov.update_structured(p2, True, catalog=jcc_cat)
            app.processEvents()
        finally:
            ov.close_overlay()

    def test_sona_collab_lv6_lv8_plans_snapshot_lock_and_lv8_economy_pacing(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from tft_assistant.overlay_model import build_overlay_payload, pacing_advice
        from tft_assistant.qt_ui.dialogs import QtSmeechSnapshotDialog
        from tft_assistant.s19_mechanics import SONA_ID, build_collab_transition_plans, load_s19_mechanics

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        sona_comp = next(c for c in jcc_cat.pack["comps"] if SONA_ID in (c.get("units") or []) or "琴女" in c.get("name", ""))
        mech = load_s19_mechanics()
        g8 = next(g for g in mech["collab_groups"] if g["id"] == 8)
        g8_units = list(g8["units"])

        # 1) Dynamic Lv6 & Lv8 plans tailored to Group #8 (Elise, Kayn, Karthus, Malzahar, Jhin)
        plans = build_collab_transition_plans(g8_units, mechanics=mech)
        self.assertEqual(len(plans["lv6"]["units"]), 6)
        self.assertEqual(plans["lv6"]["carry_name"], "卡尔萨斯")
        self.assertGreaterEqual(plans["lv8"]["non_unique_count"], 7)

        # 2) Lv8 Sona pacing MUST NEVER tell the player to abandon Fast-9 or D to 0 at Lv8 (even at HP=35!)
        p8_hp35 = pacing_advice("4-5", 8, 33, "速9", "琴女17", units=[{"id": SONA_ID}], hp=35)
        self.assertNotIn("放弃存息", p8_hp35)
        self.assertIn("存钱拉 9", p8_hp35)

        # 3) DetailPopup early_board uses match-specific Collab Lv6 transition instead of generic Jazz template
        scan_lv6 = {
            "stage": "3-2", "level": 6, "gold": 48, "hp": 86,
            "traits": [{"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True}],
            "shop_units": [], "inventory_items": [], "equipped_items": [], "recap_units": [],
        }
        pl_lv6 = build_overlay_payload(
            scan_lv6, jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
        )
        eb = pl_lv6["detail"]["early_board"]
        self.assertIn("本局合奏池专属过渡", eb["source_label"])
        self.assertEqual(len(eb["mid_units"]), 6)
        self.assertIn("卡尔萨斯", pl_lv6["sona_plan"]["tip"])
        self.assertTrue(all(isinstance(tr, dict) and tr.get("text") for tr in eb["holder_transfers"]))
        self.assertTrue(eb.get("stage2_tip") and eb.get("stage3_tip"))

        # Verify QtDetailPopup renders BOTH early & mid Collab hex boards without crashing
        app_p = QApplication.instance() or QApplication([])
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay
        ov_p = QtAdviceOverlay(lambda: None)
        try:
            ov_p.update_structured(pl_lv6, True, catalog=jcc_cat)
            ov_p.detail_popup.show_for(None, ov_p, pl_lv6["detail"], jcc_cat, pinned=True)
            ov_p.detail_popup._switch_board_tab(sona_comp["id"], "early")
            ov_p.detail_popup._switch_board_tab(sona_comp["id"], "mid")
            self.assertGreater(ov_p.detail_popup.height(), 360)
            app_p.processEvents()
        finally:
            ov_p.close_overlay()

        # 4) Frozen Smeech snapshot stays 100% stable across noisy recap_units fluctuations & protects Mel/Leona
        snap_board = ["DA_Mel19", "DA_Swain19", "DA_Jax19", "DA_Bard19", "DA_Yone19", "DA_Leona19", "DA_Galio19"]
        scan_a = {
            "stage": "4-5", "level": 8, "gold": 33, "hp": 35,
            "traits": [{"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True}],
            "shop_units": [], "inventory_items": [], "equipped_items": [],
            "recap_units": [{"id": "DA_Kayn19"}, {"id": "DA_Karthus19"}],
        }
        scan_b = dict(scan_a, recap_units=[{"id": "DA_Mel19"}, {"id": "DA_Bard19"}])
        pl_a = build_overlay_payload(
            scan_a, jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_snapshot_units=snap_board,
        )
        pl_b = build_overlay_payload(
            scan_b, jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_snapshot_units=snap_board,
        )
        self.assertTrue(pl_a["sona_plan"]["snapshot_locked"])
        self.assertEqual(pl_a["smeech_live"]["add_units"], pl_b["smeech_live"]["add_units"])
        self.assertNotIn("DA_Mel19", pl_a["smeech_live"]["drop_units"])
        self.assertNotIn("DA_Leona19", pl_a["smeech_live"]["drop_units"])

        # 5) Manual Smeech unlocked at Lv9 shows 9-unit Zeri+Smeech bridge (highlighting Zeri, NOT TF!),
        #    and leveling to Lv10 auto-advances to ④10级 (full 10-unit Sona endgame)
        from tft_assistant.s19_mechanics import TF_ID, ZERI_ID, detect_sona_track
        pl_u9 = build_overlay_payload(
            dict(scan_a, stage="5-1", level=9, shop_units=[ZERI_ID, TF_ID, None, None, None]),
            jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_manual_unlocked=True,
        )
        self.assertEqual(pl_u9["sona_plan"]["active_phase"], "lv9")
        self.assertEqual(pl_u9["sona_plan"]["track"], "ap")
        self.assertTrue(pl_u9["sona_plan"]["smeech_unlocked"])
        self.assertEqual(len(pl_u9["sona_plan"]["phase_roster"]), 9)
        self.assertIn(ZERI_ID, [u["id"] for u in pl_u9["sona_plan"]["phase_roster"]])
        self.assertNotIn(TF_ID, [u["id"] for u in pl_u9["sona_plan"]["phase_roster"]])
        self.assertTrue(any(s["id"] == ZERI_ID for s in pl_u9["shop_highlight_slots"]))
        self.assertFalse(any(s["id"] == TF_ID for s in pl_u9["shop_highlight_slots"]))
        self.assertIn("泽丽+史密奇", pl_u9["sona_plan"]["headline"])
        self.assertNotIn("卡牌", pl_u9["sona_plan"]["headline"])
        self.assertIn("若琴女装备无人可带可考虑暂上卡牌", pl_u9["sona_plan"]["tip"])
        self.assertIn("洛+佛耶戈", pl_u9["sona_plan"]["tip"])

        pl_u10 = build_overlay_payload(
            dict(scan_a, stage="6-1", level=10, in_combat=True, recap_units=[{"id": SONA_ID}]),
            jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_manual_unlocked=True,
        )
        self.assertEqual(pl_u10["sona_plan"]["active_phase"], "lv10")
        self.assertEqual(pl_u10["sona_plan"]["phase_roster"], [])
        self.assertIsNone(pl_u10["roster_progress_line"])

        # 5b) Dual-track AD pool (#09 Yunara) auto-selects AD opener track, and #29/#31/#35 mark no_early_carry;
        #     both AP and AD tracks converge onto Zeri at Lv9 & Lv10.
        g9 = next(g for g in mech["collab_groups"] if g["id"] == 9)
        self.assertEqual(detect_sona_track(g9["units"]), "ad")
        self.assertEqual(detect_sona_track(g9["units"], completed_items=["DA_BlueBuff", "DA_JeweledGauntlet"]), "ap")
        p_ad9 = build_collab_transition_plans(g9["units"], track="ad", mechanics=mech)
        p_ap9 = build_collab_transition_plans(g9["units"], track="ap", mechanics=mech)
        self.assertEqual(p_ad9["lv6"]["carry_name"], "芸阿娜")
        self.assertEqual(p_ad9["lv9"]["carry_id"], ZERI_ID)
        self.assertEqual(p_ap9["lv9"]["carry_id"], ZERI_ID)
        self.assertNotIn("卡牌", p_ap9["lv8"]["tip"])
        self.assertIn("若琴女装备无人可带可考虑暂上卡牌", p_ap9["lv9"]["tip"])
        no_carry_ids = [
            g["id"] for g in mech["collab_groups"]
            if build_collab_transition_plans(g["units"], track=detect_sona_track(g["units"]), mechanics=mech)["lv6"]["no_early_carry"]
        ]
        self.assertEqual(no_carry_ids, [29, 31, 35])

        # 5c) At Lv10 endgame, BOTH AP and AD opener tracks converge onto Zeri with zero TF recommendations!
        pl_ap10 = build_overlay_payload(
            dict(scan_a, stage="5-6", level=10, recap_units=[{"id": SONA_ID}, {"id": ZERI_ID}]),
            jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_manual_unlocked=True, sona_track_override="ap",
        )
        ap10_ids = [u["id"] for u in pl_ap10["roster"]]
        self.assertIn(ZERI_ID, ap10_ids)
        self.assertNotIn(TF_ID, ap10_ids)
        ap_pos_cells = (pl_ap10["detail"]["mini_board"] or {}).get("cells") or []
        zeri_ap_cell = next((c for c in ap_pos_cells if c.get("id") == ZERI_ID), None)
        self.assertIsNotNone(zeri_ap_cell)
        self.assertEqual((zeri_ap_cell["row"], zeri_ap_cell["col"]), (3, 4))
        self.assertNotIn(TF_ID, [c.get("id") for c in ap_pos_cells])
        self.assertIn("泽丽终局", (pl_ap10["detail"]["mini_board"] or {}).get("source_label", ""))
        self.assertNotIn("卡牌", (pl_ap10["detail"]["mini_board"] or {}).get("source_label", ""))
        self.assertNotIn("卡牌", (pl_ap10["sona_plan"] or {}).get("tip", ""))
        self.assertIn("解锁洛后，用洛+佛耶戈替换贾克斯+蔚", (pl_ap10["detail"]["late_cap"] or {}).get("flex_swap_line", ""))
        self.assertNotIn("卡牌", (pl_ap10["detail"]["late_cap"] or {}).get("flex_swap_line", ""))
        self.assertTrue(any("解锁洛后，用洛+佛耶戈替换贾克斯+蔚" in t for t in (pl_ap10["detail"].get("tactical_tips") or [])))
        lv9_ap_tip = ((pl_ap10["sona_plan"] or {}).get("lv9_plan") or {}).get("tip", "")
        self.assertIn("泽丽+史密奇", lv9_ap_tip)
        self.assertIn("2星梅尔", lv9_ap_tip)
        self.assertIn("努努", lv9_ap_tip)
        self.assertIn("若琴女装备无人可带可考虑暂上卡牌", lv9_ap_tip)

        pl_ad10 = build_overlay_payload(
            dict(scan_a, stage="5-6", level=10, recap_units=[{"id": SONA_ID}, {"id": ZERI_ID}]),
            jcc_cat, target_comp=sona_comp["id"],
            collab_units=g8_units, collab_group_id=8,
            smeech_manual_unlocked=True, sona_track_override="ad",
        )
        ad10_ids = [u["id"] for u in pl_ad10["roster"]]
        self.assertIn(ZERI_ID, ad10_ids)
        self.assertNotIn(TF_ID, ad10_ids)
        ad_pos_cells = (pl_ad10["detail"]["mini_board"] or {}).get("cells") or []
        zeri_cell = next((c for c in ad_pos_cells if c.get("id") == ZERI_ID), None)
        self.assertIsNotNone(zeri_cell)
        self.assertEqual((zeri_cell["row"], zeri_cell["col"]), (3, 4))
        self.assertIn("泽丽终局", (pl_ad10["detail"]["mini_board"] or {}).get("source_label", ""))

        # 6) Floating snapshot editor dialog opens non-modal & stay-on-top, prompts Output Stats, uses cost dropdown + portrait tiles
        app = QApplication.instance() or QApplication([])
        applied = []
        dlg = QtSmeechSnapshotDialog(
            jcc_cat,
            initial_units=snap_board,
            initial_source="recap",
            collab_units=g8_units,
            get_live_info=lambda: (["DA_Mel19", "DA_Galio19", "DA_Bard19"], "recap"),
            on_apply=lambda u, h: applied.append((u, h)),
            floating=True,
        )
        try:
            self.assertFalse(dlg.isModal())
            self.assertTrue(bool(dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            self.assertIn("输出统计", dlg.recap_hint_lbl.text())
            # Cost dropdown & tabs switch visible cost group cleanly
            self.assertEqual(dlg.cost_combo.currentData(), 4)
            dlg.cost_tabs.set_value("5", emit=True)
            self.assertEqual(dlg.cost_combo.currentData(), 5)
            # Reload from live info populates live recap units
            dlg._clear_units()
            self.assertEqual(dlg.board_units, [])
            dlg._reload_live_board()
            self.assertEqual(dlg.board_units, ["DA_Mel19", "DA_Galio19", "DA_Bard19"])
            dlg._remove_unit("DA_Galio19")
            self.assertNotIn("DA_Galio19", dlg.board_units)
            dlg._apply_and_close(["DA_Viego19"])
            self.assertEqual(len(applied), 1)
            self.assertEqual(applied[0][1], ["DA_Viego19"])
            app.processEvents()
        finally:
            dlg.close()

        # 7) _TrackSlideSwitch switches between ad (物) and ap (法) cleanly
        from tft_assistant.qt_ui.overlay import _TrackSlideSwitch
        picked_tracks = []
        sw = _TrackSlideSwitch("ap", lambda tr: picked_tracks.append(tr))
        sw._commit("ad")
        sw._commit("ap")
        self.assertEqual(picked_tracks, ["ad", "ap"])

        # 8) _get_live_board_for_tools reads recap_units (fixing empty snapshot bug!)
        from tft_assistant.qt_ui.app import QtApp
        dummy_app = type("DummyApp", (), {"last_board_scan": {
            "recap_units": [{"id": "DA_Mel19", "name": "梅尔"}, {"id": "DA_Galio19", "name": "加里奥"}],
            "level": 8,
            "stage": "4-2",
        }})()
        live_res = QtApp._get_live_board_for_tools(dummy_app)
        self.assertEqual(live_res["units"], ["DA_Mel19", "DA_Galio19"])
        self.assertEqual(live_res["source"], "recap")
        self.assertTrue(live_res["has_recap"])

        # 9) S19Tools Collab tab warns when 2 selected units still leave multiple candidate pools
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog
        tools_dlg = QtS19ToolsDialog(jcc_cat, initial_tab="collab")
        try:
            self.assertIn("2~3", tools_dlg.collab_match_hint.text())
            # Pick a 2-unit pair that matches >1 pool
            ambig_pair = None
            groups = mech["collab_groups"]
            for i, g in enumerate(groups):
                us = g["units"]
                for a in range(len(us)):
                    for b in range(a + 1, len(us)):
                        m = [x for x in groups if us[a] in x["units"] and us[b] in x["units"]]
                        if len(m) > 1:
                            ambig_pair = (us[a], us[b])
                            break
                    if ambig_pair:
                        break
                if ambig_pair:
                    break
            self.assertIsNotNone(ambig_pair)
            tools_dlg.collab_selected = list(ambig_pair)
            tools_dlg._refresh_collab_view()
            self.assertIn("尚未唯一", tools_dlg.collab_match_hint.text())
            app.processEvents()
        finally:
            tools_dlg.close()

    def test_jcc_augment_aliases_hitmaker_trait_guard_and_lv9_shop_cleanup(self):
        from tft_assistant.board_scanner import _parse_trait, _resolve_augment_ocr_detailed
        from tft_assistant.overlay_model import build_overlay_payload
        from tft_assistant.s19_mechanics import SONA_ID, load_s19_mechanics

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 1) Golden Spatula CN augment renames resolve cleanly to canonical S19 entity IDs
        expected_aliases = {
            "拼盘天梯": "DA_TraitLadder",
            "核心位的觉悟": "DA_FindYourCenter",
            "交给运气": "DA_RadiantRascal",
            "嘀嘀街区": "DA_TradeSector",
            "嘀嘀街区加强版": "DA_TradeSectorPlus",
            "8级嘀干的传说": "DA_EpicRolldown",
            "金鳞精粹": "DA_ShimmerscaleEssence",
            "秘法帮派 II++": "DA_BandOfThievesIIPlusPlus",
            "纹章树": "DA_TheTraitTree",
            "爆点 II": "DA_TheDropGold",
        }
        for raw_name, expected_id in expected_aliases.items():
            aid, qual = _resolve_augment_ocr_detailed(raw_name, 0.99, jcc_cat)
            self.assertEqual(aid, expected_id, f"Failed to resolve JCC augment alias: {raw_name}")
            self.assertEqual(qual, 3)

        # 2) 1-char OCR typo on '音乐制作人' ('自乐制作人' / '音东制作人') must NEVER be hijacked by TW '制作人' (Sona)
        for typo in ("自乐制作人", "音东制作人"):
            parsed = _parse_trait(typo, 0.96, jcc_cat)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["id"], "DA_Hitmaker19")
            self.assertFalse(parsed["active"])

        # 3) Lv9 Smeech phase does NOT pollute shop highlights with low-cost Collab units (e.g. Karthus)
        sona_comp = next(c for c in jcc_cat.pack["comps"] if SONA_ID in (c.get("units") or []) or "琴女" in c.get("name", ""))
        mech = load_s19_mechanics()
        g25 = next(g for g in mech["collab_groups"] if g["id"] == 25)["units"]
        pl_lv9 = build_overlay_payload(
            {"stage": "4-6", "level": 9, "gold": 26, "hp": 97, "traits": [], "shop_units": ["DA_Karthus19"]},
            jcc_cat,
            target_comp=sona_comp["id"],
            collab_units=g25,
            collab_group_id=25,
        )
        self.assertEqual(pl_lv9["sona_plan"]["active_phase"], "smeech")
        self.assertNotIn("DA_Karthus19", pl_lv9["sona_plan"]["phase_shop_ids"])

        # 4) Verify app.py has ZERO unbound contextvars.copy_context calls (both armory & aug reroll fast scans)
        import inspect
        import tft_assistant.qt_ui.app as qt_app_mod
        src = inspect.getsource(qt_app_mod)
        self.assertNotIn("contextvars.copy_context", src)

        # 5) Level 11 (4 Heavenscale) pacing advice reports 11级 instead of 10级
        from tft_assistant.overlay_model import pacing_advice
        p11 = pacing_advice("5-7", 11, 13, "速9", "Fast 9", hp=95)
        self.assertIn("11级满人口决战", p11)

    def test_jcc_baodian_ocr_roman_digit_confusion_never_matches_sett_hero_augment(self):
        from tft_assistant.board_scanner import _resolve_augment_ocr_detailed
        from tft_assistant.i18n import get_language, set_language

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # Live JCC regression: RapidOCR reads '爆点 I' as '爆点1' (0.901 conf), which previously
        # skipped _AUG_OCR_ALIASES and fuzzy-matched zh_MY's '爆点' -> DA_Sett19_HeroAugment ('爆梗重拳').
        for raw_drop, expected_id in (
            ("爆点", "DA_TheDrop"),
            ("爆点1", "DA_TheDrop"),
            ("爆点 1", "DA_TheDrop"),
            ("爆点l", "DA_TheDrop"),
            ("爆点I", "DA_TheDrop"),
            ("爆点 I", "DA_TheDrop"),
            ("爆点11", "DA_TheDropGold"),
            ("爆点 11", "DA_TheDropGold"),
            ("爆点I1", "DA_TheDropGold"),
            ("爆点II", "DA_TheDropGold"),
            ("爆点 II", "DA_TheDropGold"),
            ("拥抱1", "DA_GroupHugI"),
            ("星界赐福111", "DA_CelestialBlessingIII"),
            ("秘法帮派11+", "DA_BandOfThievesIIPlus"),
            ("嘀个痛快！1", "DA_RollingForDays"),
        ):
            aid, qual = _resolve_augment_ocr_detailed(raw_drop, 0.901, jcc_cat)
            self.assertEqual(aid, expected_id, f"OCR reading {raw_drop!r} resolved to {aid!r} instead of {expected_id!r}")
            self.assertGreaterEqual(qual, 2)

        # Direct catalog.resolve in JCC mode must also resolve '爆点' / '爆点 I' / '爆点 II' to Drop, never Sett hero augment.
        self.assertEqual(jcc_cat.resolve("爆点", "augments"), "DA_TheDrop")
        self.assertEqual(jcc_cat.resolve("爆点 I", "augments"), "DA_TheDrop")
        self.assertEqual(jcc_cat.resolve("爆点 II", "augments"), "DA_TheDropGold")
        self.assertEqual(jcc_cat.resolve("爆梗重拳", "augments"), "DA_Sett19_HeroAugment")

        # 2-char short aliases must NOT be fuzzy-matched by 3-char noisy strings (e.g. '爆点X' -> '爆点').
        aid_noise, _ = _resolve_augment_ocr_detailed("爆点X", 0.95, jcc_cat)
        self.assertIsNone(aid_noise)

        # In TFT zh_MY mode (non-JCC), bare '爆点' must still resolve to DA_Sett19_HeroAugment (official Riot zh_MY name).
        orig_lang = get_language()
        try:
            set_language("zh_MY", persist=False)
            aid_my, qual_my = _resolve_augment_ocr_detailed("爆点", 0.95, self.base_catalog)
            self.assertEqual(aid_my, "DA_Sett19_HeroAugment")
            self.assertEqual(qual_my, 3)
            # While in JCC mode, '爆点' stays DA_TheDrop even if UI language is zh_MY.
            aid_jcc_my, _ = _resolve_augment_ocr_detailed("爆点", 0.95, jcc_cat)
            self.assertEqual(aid_jcc_my, "DA_TheDrop")
        finally:
            set_language(orig_lang, persist=False)

        # 6) Shop-flicker quarantine stops repeated single-frame OCR glitches from oscillating star inference
        from collections import Counter
        from tft_assistant.qt_ui.app import QtApp
        dummy = type("DummyShop", (), {
            "_prev_match_shop": ["DA_Xayah19", "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"],
            "_prev_match_upgrade_slots": [False] * 5,
            "_match_counted_slots": {},
            "_match_flickered_slots": set(),
            "_match_pending_vanish": {},
            "match_bought_counts": Counter({"DA_Xayah19": 1}),
            "external_unit_copies": {"DA_Xayah19": 1},
            "inferred_unit_stars": {},
        })()
        # First single-frame vanish -> counts once, then immediate reappear rolls back & quarantines slot 0
        self.assertTrue(QtApp._track_match_shop_purchases(dummy, [None, "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
        self.assertEqual(dummy.inferred_unit_stars.get("DA_Xayah19"), 2)
        self.assertTrue(QtApp._track_match_shop_purchases(dummy, ["DA_Xayah19", "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
        self.assertNotIn("DA_Xayah19", dummy.inferred_unit_stars)
        self.assertIn(0, dummy._match_flickered_slots)
        # Subsequent single-frame flickers on quarantined slot 0 must NOT bounce star inference!
        for _ in range(5):
            self.assertFalse(QtApp._track_match_shop_purchases(dummy, [None, "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
            self.assertNotIn("DA_Xayah19", dummy.inferred_unit_stars)
            self.assertFalse(QtApp._track_match_shop_purchases(dummy, ["DA_Xayah19", "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
        # Genuine purchase (2 consecutive None frames) still counts cleanly!
        self.assertFalse(QtApp._track_match_shop_purchases(dummy, [None, "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
        self.assertTrue(QtApp._track_match_shop_purchases(dummy, [None, "DA_Leona19", "DA_Vi19", "DA_Bard19", "DA_Jax19"]))
        self.assertEqual(dummy.inferred_unit_stars.get("DA_Xayah19"), 2)

        # 7) Pillar icon visual confirmation auto-corrects a wrong hover_at_close guess against the 3 modal icons!
        import time
        import numpy as np
        from tft_assistant.augment_pillar import match_pillar_icon_to_modal_choices

        # Build 3 distinct synthetic 64x64 modal card icons (triangle, square, circle)
        m0 = np.full((64, 64, 3), 18, dtype=np.uint8)
        m0[14:50, 14:24] = 240  # vertical left bar
        m1 = np.full((64, 64, 3), 18, dtype=np.uint8)
        m1[14:24, 14:50] = 240  # horizontal top bar
        m2 = np.full((64, 64, 3), 18, dtype=np.uint8)
        m2[18:46, 18:46] = 240  # centered block
        m2[24:40, 24:40] = 18   # hollow ring
        # Simulate pillar icon matching slot 0 (DA_LevelUp) even though hover_at_close guessed slot 1 (DA_WeStickTogether)
        pillar_0 = np.full((46, 46, 3), 24, dtype=np.uint8)
        pillar_0[10:36, 10:18] = 235
        hit = match_pillar_icon_to_modal_choices(
            [pillar_0], [m0, m1, m2], ["DA_LevelUp", "DA_WeStickTogether", "DA_19_RenegadeCrown"], expected_slot=0
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], 0)
        self.assertEqual(hit[1], "DA_LevelUp")

        dummy_aug_app = type("DummyAugApp", (), {
            "_pending_aug_pick": None,
            "owned_augments": ["DA_WeStickTogether"],
            "state": type("St", (), {"augments": ["DA_WeStickTogether"]})(),
            "_last_auto_aug_round": {
                "picked": "DA_WeStickTogether",
                "choices": ["DA_LevelUp", "DA_WeStickTogether", "DA_19_RenegadeCrown"],
                "modal_choices": ["DA_LevelUp", "DA_WeStickTogether", "DA_19_RenegadeCrown"],
                "stage": "2-1",
                "ts": time.monotonic(),
                "via": "hover_at_close",
                "modal_icons": [m0, m1, m2],
                "expected_pillar_slot": 0,
            },
            "_save_active_match_state": lambda self: None,
            "set_status": lambda self, msg: None,
        })()
        QtApp._confirm_aug_pick_from_pillar_icons(dummy_aug_app, [pillar_0], jcc_cat)
        self.assertEqual(dummy_aug_app.owned_augments, ["DA_LevelUp"])
        self.assertEqual(dummy_aug_app._last_auto_aug_round["via"], "pillar_icon")

    def test_smeech_zero_panic_assistant_and_rakan_positioning(self):
        from tft_assistant.overlay_model import build_overlay_payload
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.s19_mechanics import (
            ANNIE_ID,
            MEL_ID,
            RAKAN_ID,
            SMEECH_ID,
            SWAIN_ID,
            VIEGO_ID,
            build_smeech_95_template,
            evaluate_board_traits,
            score_shop_units_for_smeech_traits,
        )

        # 1) Live trait-rail shop scorer accurately detects +2/+3 trait cards (incl. 1-unit R&B / Heartsteel).
        live_traits = [
            {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
            {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
            {"id": "DA_Jazz19", "name": "爵士乐", "count": 2, "active": True},
            {"id": "DA_EDM19", "name": "电子舞曲", "count": 2, "active": True},
            {"id": "DA_Manager19", "name": "经纪人", "count": 2, "active": True},
            {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
            {"id": "DA_Arcanist19", "name": "法师", "count": 1, "active": False},
            {"id": "DA_Juggernaut19", "name": "主宰", "count": 1, "active": False},
            {"id": "DA_DrMundo19_UniqueTrait", "name": "唱片大亨", "count": 1, "active": True},
        ]
        scored = score_shop_units_for_smeech_traits(
            live_traits,
            [MEL_ID, ANNIE_ID, "DA_KSante19", "DA_Bard19"],
            owned_ids={"DA_Bard19"},
        )
        self.assertEqual(scored["active_count"], 6)
        self.assertIn("法师", scored["near_traits"])
        self.assertIn("主宰", scored["near_traits"])
        # Mel adds R&B (1-unit non-unique) + Mage (1/2 -> 2/2) = +2 traits!
        self.assertEqual(scored["shop_gains"][MEL_ID]["delta"], 2)
        # Annie adds Mage (1/2 -> 2/2) + Juggernaut (1/2 -> 2/2) = +2 traits!
        self.assertEqual(scored["shop_gains"][ANNIE_ID]["delta"], 2)
        # Owned Bard is excluded from shop gains.
        self.assertNotIn("DA_Bard19", scored["shop_gains"])

        # 2) Seamless 95 Templates A & B mathematically reach exact 9/9 non-unique traits!
        tpl_b = build_smeech_95_template({"DA_DrMundo19", "DA_Nunu19", "DA_Leona19"})
        self.assertEqual(tpl_b["mode"], "B")
        self.assertEqual(len(tpl_b["units"]), 9)
        self.assertIn(MEL_ID, tpl_b["units"])
        self.assertIn(ANNIE_ID, tpl_b["units"])
        self.assertGreaterEqual(evaluate_board_traits(tpl_b["units"])["smeech_count"], 9)

        tpl_a = build_smeech_95_template({"DA_Leona19", "DA_Vi19"})
        self.assertEqual(tpl_a["mode"], "A")
        self.assertEqual(len(tpl_a["units"]), 9)
        self.assertIn(SWAIN_ID, tpl_a["units"])
        self.assertIn(MEL_ID, tpl_a["units"])
        self.assertIn("斯维因（更重要）", tpl_a["tip"])
        self.assertIn("心之钢", tpl_a["tip"])
        self.assertIn("主宰", tpl_a["tip"])
        self.assertGreaterEqual(evaluate_board_traits(tpl_a["units"])["smeech_count"], 9)

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 3) Locking 琴女17 OR 泽丽95 highlights Annie & Mel as 🔓 史密奇留牌; Template A mentions Swain/Heartsteel/Juggernaut.
        for comp_id in ("jcc_150", "jcc_141"):
            scan_hold = {
                "stage": "4-2",
                "level": 8,
                "gold": 40,
                "traits": [
                    {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
                    {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
                    {"id": "DA_EDM19", "name": "电子舞曲", "count": 2, "active": True},
                    {"id": "DA_Jazz19", "name": "爵士乐", "count": 2, "active": True},
                    {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
                ],
                "recap_units": [
                    {"id": "DA_Leona19", "stars": 2, "stars_known": True},
                    {"id": "DA_Vi19", "stars": 1, "stars_known": True},
                    {"id": "DA_Galio19", "stars": 2, "stars_known": True},
                    {"id": "DA_Bard19", "stars": 2, "stars_known": True},
                    {"id": "DA_Jax19", "stars": 2, "stars_known": True},
                ],
                "shop_units": [ANNIE_ID, MEL_ID, SWAIN_ID, "DA_Lux19", "DA_Zoe19"],
            }
            payload = build_overlay_payload(scan_hold, jcc_cat, source="metatft", target_comp=comp_id)
            by_id = {s["id"]: s for s in payload["shop_highlight_slots"]}
            self.assertIn(ANNIE_ID, by_id)
            self.assertEqual(by_id[ANNIE_ID]["style"], "smeech_key")
            self.assertEqual(by_id[ANNIE_ID]["tag"], "🔓 史密奇留牌")
            self.assertIn(MEL_ID, by_id)
            self.assertEqual(by_id[MEL_ID]["style"], "smeech_key")
            self.assertIn(SWAIN_ID, by_id)
            if comp_id == "jcc_141":
                self.assertIn("斯维因（更重要）", payload["smeech_live"]["summary"])
                self.assertNotIn("史密奇", payload.get("unlock_line") or "")

        # 4) Case 1 (7/9 non-unique traits on a non-95 Smeech comp) highlights live +2 trait card directly WITHOUT forcing Annie/Mel!
        scan_case1 = {
            "stage": "4-5",
            "level": 9,
            "gold": 30,
            "traits": [
                {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
                {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
                {"id": "DA_Jazz19", "name": "爵士乐", "count": 2, "active": True},
                {"id": "DA_EDM19", "name": "电子舞曲", "count": 2, "active": True},
                {"id": "DA_Manager19", "name": "经纪人", "count": 2, "active": True},
                {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
                {"id": "DA_Pentakill19", "name": "五杀乐队", "count": 3, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 1, "active": False},
                {"id": "DA_Juggernaut19", "name": "主宰", "count": 1, "active": False},
            ],
            "shop_units": ["DA_Swain19", "DA_Lux19", "DA_Zoe19", "DA_Gnar19", "DA_Ashe19"],
        }
        payload_c1 = build_overlay_payload(scan_case1, jcc_cat, source="metatft", target_comp="jcc_161")
        by_id_c1 = {s["id"]: s for s in payload_c1["shop_highlight_slots"]}
        # Swain gives Mage (1/2->2/2) on this board (+1); let's also verify a +2 unit (Annie) gets 🔓 +2羁绊 on non-95!
        scan_case1["shop_units"] = [ANNIE_ID, "DA_Gnar19", "DA_Ashe19", "DA_Zoe19", "DA_Lux19"]
        payload_c1b = build_overlay_payload(scan_case1, jcc_cat, source="metatft", target_comp="jcc_161")
        by_id_c1b = {s["id"]: s for s in payload_c1b["shop_highlight_slots"]}
        self.assertEqual(by_id_c1b[ANNIE_ID]["style"], "smeech")
        self.assertEqual(by_id_c1b[ANNIE_ID]["tag"], "🔓 +2羁绊")

        # 5) Auto-advance past stale sona_phase_override == "smeech" as soon as Smeech is unlocked!
        scan_unlocked = {
            "stage": "5-2",
            "level": 9,
            "gold": 25,
            "unlocked_units": [SMEECH_ID],
            "shop_units": [SMEECH_ID, "DA_Bard19", "DA_Galio19", "DA_Leona19", "DA_Vi19"],
        }
        payload_un = build_overlay_payload(
            scan_unlocked, jcc_cat, source="metatft", target_comp="jcc_150",
            sona_phase_override="smeech",
        )
        self.assertEqual(payload_un["sona_plan"]["active_phase"], "lv9")
        self.assertTrue(payload_un["sona_plan"]["smeech_unlocked"])

        dummy_unlock_app = type("DummyUnlockApp", (), {
            "unlocked_champions": set(),
            "smeech_snapshot_units": ["DA_Leona19", "DA_Vi19"],
            "smeech_highlight_units": [MEL_ID],
            "sona_phase_override": "smeech",
            "_save_active_match_state": lambda self: None,
        })()
        QtApp._record_unlocked_champions(dummy_unlock_app, {"shop_units": [SMEECH_ID]})
        self.assertIn(SMEECH_ID, dummy_unlock_app.unlocked_champions)
        self.assertEqual(dummy_unlock_app.smeech_snapshot_units, [])
        self.assertEqual(dummy_unlock_app.smeech_highlight_units, [])
        self.assertIsNone(dummy_unlock_app.sona_phase_override)

        # 6) Unlocking Rakan switches 琴女17 endgame positioning to the 2-Choreographer Rakan + Viego layout!
        scan_rakan = {
            "stage": "5-5",
            "level": 10,
            "gold": 20,
            "unlocked_units": [SMEECH_ID, RAKAN_ID],
            "shop_units": [],
        }
        payload_rk = build_overlay_payload(scan_rakan, jcc_cat, source="metatft", target_comp="jcc_150")
        cells_rk = {c["id"]: (c["row"], c["col"]) for c in payload_rk["detail"]["mini_board"]["cells"]}
        self.assertIn(RAKAN_ID, cells_rk)
        self.assertIn(VIEGO_ID, cells_rk)
        self.assertNotIn("DA_Vi19", cells_rk)
        self.assertNotIn("DA_Jax19", cells_rk)
        self.assertEqual(cells_rk["DA_DrMundo19"], (0, 3))
        self.assertEqual(cells_rk[VIEGO_ID], (2, 0))
        self.assertEqual(cells_rk[RAKAN_ID], (2, 5))
        self.assertIn("洛+佛耶戈上限变阵", payload_rk["detail"]["mini_board"]["source_label"])

    def test_kda_star_counting_akali_mutex_and_beam_search_smeech_solver(self):
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog
        from tft_assistant.s19_mechanics import (
            AKALI_KDA_ID,
            AKALI_TD_ID,
            BARON_ID,
            KDA_TRAIT_ID,
            SONA_ID,
            beam_solve_smeech_9,
            champion_slot_cost,
            evaluate_board_traits,
        )

        # 1) K/DA star-level counting: 2★ Leona (2 K/DA) + 1★ Neeko (1 K/DA) = 3 K/DA active!
        ev_1star = evaluate_board_traits(["DA_Leona19", "DA_Neeko19"])
        self.assertEqual(ev_1star["counts"].get(KDA_TRAIT_ID), 2)
        self.assertNotIn(KDA_TRAIT_ID, {t["id"] for t in ev_1star["non_unique_active"]})

        ev_2star = evaluate_board_traits(
            ["DA_Leona19", "DA_Neeko19"],
            unit_stars={"DA_Leona19": 2, "DA_Neeko19": 1},
        )
        self.assertEqual(ev_2star["counts"].get(KDA_TRAIT_ID), 3)
        self.assertIn(KDA_TRAIT_ID, {t["id"] for t in ev_2star["non_unique_active"]})

        # 2) Baron = 2 slots, Sona = 0 slots
        self.assertEqual(champion_slot_cost(BARON_ID), 2)
        self.assertEqual(champion_slot_cost(SONA_ID), 0)
        self.assertEqual(champion_slot_cost("DA_Leona19"), 1)

        # 3) Beam Search across all 6 sort modes: mathematically valid >=9 non-unique, Akali mutex, overlap diversity
        for mode in ("easiest", "high_cap", "most_traits", "most_collab", "most_jazz", "most_mosher"):
            sols = beam_solve_smeech_9(
                collab_units=["DA_Katarina19", "DA_Karthus19", "DA_Galio19"],
                sort_by=mode,
                max_results=12,
            )
            self.assertGreaterEqual(len(sols), 5, f"Too few solutions for {mode}")
            for sol in sols:
                units = sol["units"]
                self.assertEqual(len(units), 9)
                self.assertFalse(AKALI_KDA_ID in units and AKALI_TD_ID in units)
                ev = evaluate_board_traits(units, collab_units=["DA_Katarina19", "DA_Karthus19", "DA_Galio19"])
                self.assertGreaterEqual(ev["smeech_count"], 9)
                self.assertEqual(ev["smeech_count"], sol["active_trait_count"])
            # Diversity check: no pair overlaps >= 8/9 champions
            for i in range(len(sols)):
                s_i = set(sols[i]["units"])
                for j in range(i + 1, len(sols)):
                    self.assertLess(len(s_i & set(sols[j]["units"])), 8)

        easiest_top = beam_solve_smeech_9(sort_by="easiest", max_results=5)[0]
        highcap_top = beam_solve_smeech_9(sort_by="high_cap", max_results=5)[0]
        jazz_top = beam_solve_smeech_9(sort_by="most_jazz", max_results=5)[0]
        mosher_top = beam_solve_smeech_9(sort_by="most_mosher", max_results=5)[0]
        self.assertEqual(easiest_top["five_cost_count"], 0)
        self.assertGreaterEqual(highcap_top["five_cost_count"], 1)
        self.assertGreaterEqual(jazz_top["jazz_count"], 3)
        self.assertGreaterEqual(mosher_top["mosher_count"], 3)

        # 4) Offscreen Qt S19ToolsDialog switches to Beam Search mode, changes sort, and paginates cleanly
        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        app = QApplication.instance() or QApplication([])
        dlg = QtS19ToolsDialog(jcc_cat, initial_tab="smeech")
        try:
            dlg._set_smeech_view_mode("beam")
            dlg._set_smeech_beam_keep_board(False)
            dlg._set_smeech_beam_sort("most_jazz")
            sols_cached = dlg._get_cached_beam_solutions()
            self.assertGreaterEqual(len(sols_cached), 6)
            dlg._next_smeech_beam_page(2)
            self.assertEqual(dlg.smeech_beam_page, 1)
            app.processEvents()
        finally:
            dlg.close()

    def test_jcc_mode_switches_artifact_emblem_radiant_and_craftable_stats(self):
        from PySide6.QtWidgets import QApplication
        from tft_assistant.artifacts import artifact_stats_table
        from tft_assistant.item_intelligence import (
            craftable_stats_table,
            emblem_stats_table,
            radiant_stats_table,
        )
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 1) Artifact, Emblem, Radiant, and Craftable tables switch from TFT MetaTFT stats to JCC dataj.cc stats
        tft_art = artifact_stats_table(self.base_catalog)
        jcc_art = artifact_stats_table(jcc_cat)
        self.assertEqual(len(jcc_art), 32)
        self.assertNotEqual(
            tft_art["DA_Artifact_GamblersBlade"]["count"],
            jcc_art["DA_Artifact_GamblersBlade"]["count"],
        )
        self.assertLess(jcc_art["DA_Artifact_GamblersBlade"]["count"], 50_000)

        tft_emb = emblem_stats_table(self.base_catalog)
        jcc_emb = emblem_stats_table(jcc_cat)
        self.assertIn("DA_Manager19_Emblem", jcc_emb)
        self.assertNotEqual(
            tft_emb["DA_Manager19_Emblem"]["count"],
            jcc_emb["DA_Manager19_Emblem"]["count"],
        )
        self.assertIsNone(jcc_emb["DA_Manager19_Emblem"]["academy_tier"])

        jcc_rad = radiant_stats_table(jcc_cat)
        self.assertGreaterEqual(len(jcc_rad), 25)
        self.assertTrue(any(r["tier"] == "S" for r in jcc_rad.values()))

        jcc_craft = craftable_stats_table(jcc_cat)
        self.assertGreaterEqual(len(jcc_craft), 30)
        self.assertIsNotNone(jcc_craft["DA_EdgeOfNight"]["avg"])

        # 2) QtS19ToolsDialog.replace_catalog hot-swaps TFT <-> JCC live without stale caches
        app = QApplication.instance() or QApplication([])
        dlg = QtS19ToolsDialog(self.base_catalog, initial_tab="artifacts")
        try:
            self.assertFalse(dlg._is_jcc_mode())
            self.assertEqual(dlg._stats_provider_label(), "MetaTFT")
            dlg.replace_catalog(jcc_cat)
            self.assertTrue(dlg._is_jcc_mode())
            self.assertIn("dataj.cc", dlg._stats_provider_label())
            self.assertEqual(
                dlg._artifact_stats_cache["DA_Artifact_GamblersBlade"]["count"],
                jcc_art["DA_Artifact_GamblersBlade"]["count"],
            )
            app.processEvents()
        finally:
            dlg.close()

    def test_jcc_smeech_emblem_bias_raw_tiers_isolation_and_augment_winrates(self):
        from tft_assistant.academy import augment_rating
        from tft_assistant.item_intelligence import emblem_stats_table
        from tft_assistant.lookup import compare_augments
        from tft_assistant.overlay_model import build_overlay_payload

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 1) JCC emblem Smeech survivorship bias correction catches inflated non-vertical/Smeech-printer emblems
        jcc_emb = emblem_stats_table(jcc_cat)
        for biased_id in ("DA_Manager19_Emblem", "DA_Hitmaker19_Emblem", "DA_Mosher19_Emblem"):
            row = jcc_emb[biased_id]
            self.assertTrue(row["survivorship_biased"], f"Expected Smeech bias flag on {biased_id}")
            self.assertIn("史密奇", row.get("bias_note") or "")
            self.assertNotEqual(row["tier"], "S")
        # Genuine vertical commit emblems remain unbiased at top
        self.assertFalse(jcc_emb["DA_Juggernaut19_Emblem"]["survivorship_biased"])
        self.assertEqual(jcc_emb["DA_Juggernaut19_Emblem"]["tier"], "S")

        # 2) raw.tiers has zero inherited TFT MetaTFT tierList leak in JCC mode
        raw_tl = (
            ((jcc_cat.pack.get("raw") or {}).get("tiers") or {})
            .get("content", {}).get("content", {}).get("tierList", [])
        )
        self.assertEqual(raw_tl, [])
        # Unrecorded augment in JCC mode must return {} rather than silently falling back to TFT MetaTFT
        self.assertEqual(augment_rating(jcc_cat, "DA_NonExistent_Jcc_Augment", stage="2-1"), {})

        # 3) JCC augment comparison & overlay 3-choice card display concrete avg/top4/win/count stats
        tower_meta = augment_rating(jcc_cat, "DA_TheTower", stage="2-1")
        self.assertIsNotNone(tower_meta.get("avg"))
        self.assertIsNotNone(tower_meta.get("win"))
        comp_res = compare_augments(jcc_cat, ["DA_CalledShot", "DA_TheTower", "DA_Flexible"], stage="2-1")
        r_tower = next(r for r in comp_res["ranked"] if r["id"] == "DA_TheTower")
        self.assertIn(f"均名 {tower_meta['avg']:.2f}", r_tower["reasons"][0])
        self.assertIn("前四", r_tower["reasons"][0])
        self.assertIn("吃鸡", r_tower["reasons"][0])

        pl = build_overlay_payload(
            {"stage": "2-1", "augment_choices": ["DA_CalledShot", "DA_TheTower", "DA_Flexible"]},
            jcc_cat,
        )
        card_tower = next(it for it in pl["items"] if it["id"] == "DA_TheTower")
        self.assertIn(f"均{tower_meta['avg']:.2f}", card_tower["tags"])
        self.assertIn(f"鸡{tower_meta['win'] * 100:.1f}%", card_tower["tags"])

    def test_smeech_page2_traits_plus1_plus2_core_tags_and_recap_snapshot_preservation(self):
        from tft_assistant.overlay_model import build_overlay_payload
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.s19_mechanics import score_shop_units_for_smeech_traits

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # Replay exact real match board at Lv9 (4-7): 8 units on recap, left rail ONLY shows active traits (Page 2 hidden!)
        recap_board = [
            "DA_Mel19", "DA_Yone19", "DA_Swain19", "DA_Bard19",
            "DA_Jax19", "DA_Viego19", "DA_Annie19", "DA_Leona19",
        ]
        # Left rail visible Page 1 only has the 6 active traits (all 1/2 pending traits like Jazz/Frontman/EDM/Juggernaut are on Page 2!)
        visible_page1_traits = [
            {"id": "DA_RnB19", "name": "R&B", "count": 1, "active": True},
            {"id": "DA_Arcanist19", "name": "法师", "count": 3, "active": True},
            {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
            {"id": "DA_Mosher19", "name": "舞者", "count": 2, "active": True},
            {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
            {"id": "DA_Heartsteel19", "name": "心之钢", "count": 1, "active": True},
        ]

        # 1) Merging board_units recovers ALL Page-2 1/2 traits -> Vi (+2: EDM+Juggernaut), Galio (+2: Jazz+Frontman), Nunu (+1: Frontman)!
        scored = score_shop_units_for_smeech_traits(
            visible_page1_traits,
            ["DA_Vi19", "DA_Galio19", "DA_Nunu19", "DA_Rell19", "DA_Braum19"],
            owned_ids=set(recap_board),
            board_units=recap_board,
        )
        self.assertEqual(scored["shop_gains"]["DA_Vi19"]["delta"], 2)
        self.assertEqual(scored["shop_gains"]["DA_Galio19"]["delta"], 2)
        self.assertEqual(scored["shop_gains"]["DA_Nunu19"]["delta"], 1)
        self.assertEqual(scored["shop_gains"]["DA_Braum19"]["delta"], 1)

        # 2) On locked 琴女17 at Lv9, core shop cards (Vi / Galio) show "核心·+2羁绊", and non-roster +1 card (Braum) shows "🔓 +1羁绊"!
        scan_lv9 = {
            "stage": "4-7",
            "level": 9,
            "gold": 32,
            "traits": visible_page1_traits,
            "recap_units": [{"id": u, "stars": 1, "stars_known": False} for u in recap_board],
            "shop_units": ["DA_Vi19", "DA_Galio19", "DA_Braum19", "DA_Garen19", "DA_Lulu19"],
        }
        pl = build_overlay_payload(scan_lv9, jcc_cat, source="metatft", target_comp="jcc_150")
        slots = {s["id"]: s for s in pl["shop_highlight_slots"]}
        self.assertEqual(slots["DA_Vi19"]["style"], "core")
        self.assertEqual(slots["DA_Vi19"]["tag"], "核心·+2羁绊")
        self.assertEqual(slots["DA_Galio19"]["style"], "core")
        self.assertEqual(slots["DA_Galio19"]["tag"], "核心·+2羁绊")
        self.assertEqual(slots["DA_Braum19"]["style"], "smeech")
        self.assertEqual(slots["DA_Braum19"]["tag"], "🔓 +1羁绊")

        # 3) _live_smeech_snapshot_info NEVER drops real Output Stats units when their traits are scrolled to Page 2!
        dummy_snap_app = type("DummySnapApp", (), {
            "last_board_scan": {
                "stage": "4-7",
                "level": 9,
                "traits": [{"id": "DA_Arcanist19", "name": "法师", "count": 3, "active": True}],
                "recap_units": [{"id": u} for u in recap_board],
            },
            "active_collab_units": [],
            "_get_live_board_for_tools": lambda self: {
                "units": list(recap_board),
                "source": "recap",
                "has_recap": True,
                "level": 9,
            },
        })()
        snap_units, snap_src = QtApp._live_smeech_snapshot_info(dummy_snap_app)
        self.assertEqual(snap_src, "recap")
        self.assertEqual(snap_units, recap_board)

    def test_jcc_top15_full_count_and_per_client_comp_pool_isolation(self):
        import json
        import tempfile
        from pathlib import Path
        from PySide6.QtWidgets import QApplication
        from tft_assistant.board_directions import recommend_directions
        from tft_assistant.comp_library import CompLibrary
        from tft_assistant.jcc_data import apply_jcc_snapshot
        from tft_assistant.overlay_model import active_pool_ids, load_comp_pool, save_comp_pool
        from tft_assistant.qt_ui.dialogs import QtCompPoolDialog
        from tft_assistant.qt_ui.quick_lookup import QtQuickLookupPanel

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)

        # 1) JCC Win-Rate Top 15 has a full 15 comps BOTH without board scan and WITH board scan (even with custom pool enabled)!
        lib_jcc = CompLibrary(jcc_cat, "metatft")
        win_top15 = lib_jcc.entries("win")
        self.assertEqual(len(win_top15), 15)
        self.assertIn("jcc_141", {e["id"] for e in win_top15})

        dummy_scan = {"stage": "2-1", "level": 4, "traits": [], "items": [], "shop_units": [], "recap_units": []}
        rec_jcc = recommend_directions(dummy_scan, jcc_cat, source="metatft", goal="win", limit=5)
        self.assertGreaterEqual(len(rec_jcc["deduped_ids"]), 15)

        # Hand-picked custom pool including a low-sample JCC comp must never be silently dropped by recommend_directions
        allowed_jcc = ["jcc_150", "jcc_141", "jcc_154"]
        rec_allowed = recommend_directions(dummy_scan, jcc_cat, source="metatft", goal="win", limit=5, allowed_comps=allowed_jcc)
        self.assertIn("jcc_141", rec_allowed["by_id"])
        self.assertIn("jcc_154", rec_allowed["by_id"])

        # QtQuickLookupPanel keeps full 15 comps in "吃鸡优先前15" browse list even when board scan + custom pool are active
        app = QApplication.instance() or QApplication([])
        panel = QtQuickLookupPanel(
            jcc_cat,
            get_allowed_comps=lambda _src: list(allowed_jcc),
            get_comp_pool=lambda: {"enabled": True, "season": jcc_cat.season, "client_mode": "jcc",
                                   "metatft": list(allowed_jcc), "academy": [], "custom": []},
            initial_goal="win",
        )
        try:
            panel.apply_board_scan(dummy_scan)
            self.assertEqual(len(panel.visible_entries), 15)
            # Top banner recommendation stays strictly scoped to custom pool
            self.assertTrue(panel.direction_result["candidates"])
            self.assertTrue(all(c["id"] in set(allowed_jcc) for c in panel.direction_result["candidates"]))
        finally:
            panel.close()
            panel.deleteLater()

        # 2) Legacy mixed comp_pool.json auto-migrates cleanly into isolated TFT and JCC buckets
        tft_ids = [str(c["id"]) for c in self.base_catalog.pack.get("comps", [])[:4]]
        jcc_ids = ["jcc_150", "jcc_161", "jcc_141"]
        with tempfile.TemporaryDirectory() as tmpdir:
            pool_file = Path(tmpdir) / "comp_pool.json"
            legacy = {
                "enabled": True,
                "season": self.base_catalog.season,
                "metatft": tft_ids + jcc_ids,
                "academy": [],
                "custom": [],
            }
            pool_file.write_text(json.dumps(legacy), encoding="utf-8")

            tft_pool = load_comp_pool(path=pool_file, season=self.base_catalog.season, client_mode="tft")
            jcc_pool = load_comp_pool(path=pool_file, season=self.base_catalog.season, client_mode="jcc")
            self.assertEqual(tft_pool["metatft"], tft_ids)
            self.assertEqual(jcc_pool["metatft"], jcc_ids)
            self.assertEqual(len(active_pool_ids(tft_pool, "metatft", self.base_catalog)), len(tft_ids))
            self.assertEqual(len(active_pool_ids(jcc_pool, "metatft", jcc_cat)), len(jcc_ids))

            # Updating JCC pool must preserve TFT pool untouched, and vice versa
            save_comp_pool(
                {"enabled": True, "season": jcc_cat.season, "client_mode": "jcc",
                 "metatft": ["jcc_150"], "academy": [], "custom": []},
                path=pool_file,
            )
            self.assertEqual(
                load_comp_pool(path=pool_file, season=self.base_catalog.season, client_mode="tft")["metatft"],
                tft_ids,
            )
            self.assertEqual(
                load_comp_pool(path=pool_file, season=jcc_cat.season, client_mode="jcc")["metatft"],
                ["jcc_150"],
            )

        # 3) QtCompPoolDialog renders client-specific titles & isolated counts (never combining TFT + JCC)
        dlg_jcc = QtCompPoolDialog(jcc_cat, jcc_pool, initial_source="metatft")
        dlg_tft = QtCompPoolDialog(self.base_catalog, tft_pool, initial_source="metatft")
        try:
            self.assertIn("金铲铲", dlg_jcc.windowTitle())
            self.assertIn(f"dataj 大数据 {len(jcc_ids)} 套", dlg_jcc.summary_label.text())
            self.assertEqual(dlg_jcc.result_pool()["client_mode"], "jcc")
            self.assertIn("云顶", dlg_tft.windowTitle())
            self.assertIn(f"MetaTFT {len(tft_ids)} 套", dlg_tft.summary_label.text())
            self.assertEqual(dlg_tft.result_pool()["client_mode"], "tft")
        finally:
            dlg_jcc.close()
            dlg_jcc.deleteLater()
            dlg_tft.close()
            dlg_tft.deleteLater()

    def test_smeech_two_row_overlay_recognized_units_and_min_or_plus_one_combos(self):
        from PySide6.QtWidgets import QApplication, QLabel
        from tft_assistant.jcc_data import apply_jcc_snapshot
        from tft_assistant.overlay_model import build_overlay_payload
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay
        from tft_assistant.s19_mechanics import solve_smeech_unlock

        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        # Real 7-unit Lv8 board (6/9 non-unique traits) where some 1-unit and 2-unit solutions both exist at Lv9!
        board_7 = [
            "DA_Mel19", "DA_Yone19", "DA_Swain19", "DA_Bard19",
            "DA_Jax19", "DA_Viego19", "DA_Annie19",
        ]
        # 1) Solver with include_plus_one=True returns multiple non-unique solutions strictly in [min_add, min_add + 1]
        res = solve_smeech_unlock(
            board_7,
            level=9,
            max_solutions=6,
            include_plus_one=True,
            shop_units={"DA_Galio19"},
        )
        self.assertEqual(res["status"], "solved")
        sols = res["solutions"]
        min_add = res["min_add_count"]
        self.assertIsInstance(min_add, int)
        self.assertGreaterEqual(len(sols), 2)
        for s in sols:
            self.assertGreaterEqual(s["add_count"], min_add)
            self.assertLessEqual(s["add_count"], min_add + 1)
        # No +1 solution may be a trivial superset of a min_add solution with the same drops
        min_sets = [(frozenset(s["drop_units"]), frozenset(s["add_units"])) for s in sols if s["add_count"] == min_add]
        for s in sols:
            if s["add_count"] == min_add + 1:
                sd, sa = frozenset(s["drop_units"]), frozenset(s["add_units"])
                self.assertFalse(any(md <= sd and ma < sa for md, ma in min_sets))

        # Also test exact 8-unit 7/9 Lv9 board (needs 1 card Galio -> min_add=1, plus-1=2 non-unique alternatives)
        board_8_7of9 = board_7 + ["DA_Vi19"]
        res8 = solve_smeech_unlock(
            board_8_7of9,
            level=9,
            max_solutions=6,
            include_plus_one=True,
            shop_units={"DA_Galio19"},
        )
        self.assertEqual(res8["status"], "solved")
        self.assertEqual(res8["min_add_count"], 1)
        self.assertGreaterEqual(len(res8["solutions"]), 2)
        self.assertEqual(res8["solutions"][0]["add_units"], ["DA_Galio19"])
        self.assertTrue(any(s["add_count"] == 2 for s in res8["solutions"]))
        for s in res8["solutions"]:
            self.assertIn(s["add_count"], (1, 2))

        # 2) Overlay payload + offscreen QtOverlay render Row 1 (recognized units) and Row 2 (non-unique combos)
        scan = {
            "stage": "4-7",
            "level": 9,
            "gold": 30,
            "traits": [
                {"id": "DA_RnB19", "name": "R&B", "count": 1, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 3, "active": True},
                {"id": "DA_EDM19", "name": "电子舞曲", "count": 2, "active": True},
                {"id": "DA_Juggernaut19", "name": "主宰", "count": 2, "active": True},
                {"id": "DA_Mosher19", "name": "舞者", "count": 2, "active": True},
                {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
                {"id": "DA_Heartsteel19", "name": "心之钢", "count": 1, "active": True},
            ],
            "recap_units": [{"id": u, "stars": 1, "stars_known": False} for u in board_8_7of9],
            "shop_units": ["DA_Galio19", "DA_Braum19", "DA_Garen19", "DA_Lulu19", "DA_Rell19"],
        }
        pl = build_overlay_payload(scan, jcc_cat, source="metatft", target_comp="jcc_150", sona_phase_override="smeech")
        sp = pl["sona_plan"]
        self.assertEqual(sp["smeech_recognized_source"], "recap")
        self.assertEqual([u["id"] for u in sp["smeech_recognized_units"]], board_8_7of9)
        self.assertEqual(sp["smeech_min_add_count"], 1)
        self.assertGreaterEqual(len(sp["smeech_solutions"]), 2)
        for s in sp["smeech_solutions"]:
            self.assertIn(s["add_count"], (1, 2))

        app = QApplication.instance() or QApplication([])
        opened_tabs = []
        ov = QtAdviceOverlay(lambda: None, on_open_s19_tab=lambda tab: opened_tabs.append(tab))
        try:
            ov.update_structured(pl, True, catalog=jcc_cat)
            app.processEvents()
            texts = [lbl.text() for lbl in ov.findChildren(QLabel)]
            self.assertTrue(any("识别到的场上棋子（8人" in t for t in texts), texts)
            self.assertTrue(any("可补齐羁绊组合（最少 1 张 · 仅列 1~2 张组合）" in t for t in texts), texts)

            # Bottom-right collab shortcut is present in BOTH locked mode AND unlocked list mode (so player can lock Sona without Alt-Tabbing)
            from PySide6.QtWidgets import QPushButton
            pl_list = build_overlay_payload(scan, jcc_cat, source="metatft", target_comp=None)
            ov.update_structured(pl_list, True, catalog=jcc_cat)
            app.processEvents()
            collab_btns = [b for b in ov.findChildren(QPushButton) if "选合奏" in b.text()]
            self.assertTrue(collab_btns)
            collab_btns[0].click()
            self.assertEqual(opened_tabs, ["collab"])

            # When collab group is selected, bottom-right shortcut displays group ID badge
            pl_with_gid = build_overlay_payload(
                scan, jcc_cat, source="metatft", target_comp=None,
                collab_units=["DA_Katarina19", "DA_Karthus19", "DA_Galio19"], collab_group_id=21,
            )
            ov.update_structured(pl_with_gid, True, catalog=jcc_cat)
            app.processEvents()
            self.assertTrue(any("合奏#21" in b.text() for b in ov.findChildren(QPushButton)))
        finally:
            ov.close_overlay()

    def test_jcc_recap_panel_button_gate_and_no_60s_sync_loop(self):
        from datetime import datetime, timezone
        import numpy as np
        from PIL import Image
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.recap import portrait_rows

        # 1) Plain dark/bright non-recap canvas (missing bottom 3-button bar & active gold left tab) MUST be rejected
        w, h = 1920, 1080
        dark_canvas = Image.fromarray(np.full((h, w, 3), 24, dtype=np.uint8))
        boxes_dark, err_dark = portrait_rows(dark_canvas, client_mode="jcc")
        self.assertEqual(boxes_dark, [])
        self.assertIsNotNone(err_dark)

        # Synthetic valid JCC recap frame: dark panel + 3 bottom mode icons + gold left switcher tab + 2 hero rows
        arr = np.full((h, w, 3), 185, dtype=np.uint8)
        bx0, bx1 = round(w - 0.186 * h), round(w - 0.029 * h)
        # Panel body & header dark frame
        arr[round(0.172 * h):round(0.621 * h), bx0:bx1] = (46, 44, 52)
        # Bottom 3-button bar with 3 centered bright icons (Damage / Tanked / Shield+Heal)
        by0, by1 = round(0.594 * h), round(0.621 * h)
        arr[by0:by1, bx0:bx1] = (32, 30, 36)
        bw = bx1 - bx0
        bh = by1 - by0
        for k in range(3):
            cx = bx0 + int((k + 0.5) * bw / 3)
            cy = by0 + bh // 2
            arr[cy - 4:cy + 4, cx - 5:cx + 5] = (225, 225, 230)
        # Dual switcher underneath: dark capsule with gold highlight on LEFT (combat recap) tab
        ty0, ty1 = round(0.648 * h), round(0.680 * h)
        tx_mid = round(w - 0.107 * h)
        arr[ty0:ty1, bx0:bx1] = (34, 34, 42)
        arr[ty0:ty0 + 4, bx0:tx_mid] = (210, 180, 95)
        arr[ty1 - 4:ty1, bx0:tx_mid] = (210, 180, 95)
        # 2 champion rows (icon texture + orange damage bar)
        x0 = round(w - 0.1765 * h)
        size = round(0.0385 * h)
        for i in range(2):
            y0 = round((0.207 + i * 0.0508) * h)
            arr[y0:y0 + size, x0:x0 + size] = (50, 70, 90)
            arr[y0 + 4:y0 + size // 2, x0 + 4:x0 + size - 4] = (220, 180, 140)
            arr[y0 + int(size * 0.55):y0 + int(size * 0.85), x0 + size + 8:x0 + size + 50] = (230, 110, 35)

        boxes_ok, err_ok = portrait_rows(Image.fromarray(arr), client_mode="jcc")
        self.assertIsNone(err_ok)
        self.assertEqual(len(boxes_ok), 2)

        # Flip gold border to RIGHT tab (HP leaderboard) -> MUST reject immediately!
        arr_hp = arr.copy()
        arr_hp[ty0:ty1, bx0:bx1] = (34, 34, 42)
        arr_hp[ty0:ty0 + 4, tx_mid:bx1] = (210, 180, 95)
        arr_hp[ty1 - 4:ty1, tx_mid:bx1] = (210, 180, 95)
        boxes_hp, err_hp = portrait_rows(Image.fromarray(arr_hp), client_mode="jcc")
        self.assertEqual(boxes_hp, [])
        self.assertIn("血量榜", err_hp or "")

        # 2) comp_update_tick in JCC mode MUST NOT trigger repeated syncs when local JCC snapshot is fresh
        sync_calls = []
        dummy_app = type("DummyTickApp", (), {
            "closed": False,
            "ranking_catalog": self.base_catalog,
            "comp_update_running": False,
            "game_client": "jcc",
            "jcc_sync_running": False,
            "_jcc_auto_sync_cooldown_until": 0.0,
            "_jcc_snapshot": {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
            "_tft_catalog": self.base_catalog,
            "catalog": self.base_catalog,
            "comp_updater": type("StubUpdater", (), {
                "due": lambda _s, _c: True,
                "describe": lambda _s, _c: "should not be called in jcc",
            })(),
            "set_update_status": lambda _s, _m: (_ for _ in ()).throw(AssertionError("should not overwrite JCC status")),
            "sync_jcc_rankings": lambda _s, manual=False: sync_calls.append(manual),
            "update_comp_rankings": lambda _s, manual=False: sync_calls.append(("tft", manual)),
            "_jcc_snapshot_due": QtApp._jcc_snapshot_due,
        })()
        QtApp.comp_update_tick(dummy_app)
        self.assertEqual(sync_calls, [])

        # 3) JCC bundled 7-cost DA_Sona19 multi-template loads cleanly and matches high-confidence
        from tft_assistant.jcc_data import apply_jcc_snapshot
        from tft_assistant.recap import RecapRecognizer
        from tft_assistant.data import ASSETS

        sona_extra = ASSETS / "recap_jcc" / "DA_Sona19.png"
        self.assertTrue(sona_extra.exists())
        jcc_cat = apply_jcc_snapshot(self.base_catalog, self.snap)
        rec_jcc = RecapRecognizer(jcc_cat)
        sona_img = Image.open(sona_extra).convert("RGB")
        sw, sh = sona_img.size
        m_sona = rec_jcc.match(sona_img, [0, 0, sw, sh], client_mode="jcc")
        self.assertEqual(m_sona["id"], "DA_Sona19")
        self.assertEqual(m_sona["status"], "matched")
        self.assertGreaterEqual(m_sona["score"], 0.90)

        # 4) Stage 1-1 opening carousel / empty left rail must NEVER report phantom Emblems
        from tft_assistant.board_scanner import FastBoardScanner
        from tft_assistant.visual_attributes import ItemIcons, scan_inventory
        from unittest.mock import patch

        icons = ItemIcons(jcc_cat)
        # Paste a real emblem icon way down at y=500/1000 with empty top rail -> JCC孤立低位纹章过滤 must reject it
        emb_id = "DA_Mosher19_Emblem"
        emb_canvas = Image.new("RGB", (1920, 1080), (40, 40, 52))
        tmpl_pixels = next((px for tid, px in icons.templates if tid == emb_id), None)
        if tmpl_pixels is not None:
            emb_icon = Image.fromarray(tmpl_pixels).resize((44, 44))
            emb_canvas.paste(emb_icon, (round(1080 * 0.028), round(1080 * 0.50)))
            res_low = scan_inventory(emb_canvas, icons, client_mode="jcc")
            self.assertNotIn(emb_id, res_low["items"])

        scanner = FastBoardScanner(jcc_cat)
        fake_text = {
            "stage": "1-1", "level": 1, "gold": None, "traits": [], "shop_units": [None] * 5,
            "augment_choices": [], "hud_raw": {}, "aug_raw": None, "shop_raw": [""] * 5,
        }
        with patch("tft_assistant.board_scanner.scan_inventory", return_value={"visible": True, "complete": True, "items": [emb_id], "evidence": []}), \
             patch("tft_assistant.board_scanner.scan_unit_slots", return_value=[]), \
             patch.object(scanner.recap, "read", return_value={"rows": [], "warnings": []}), \
             patch.object(scanner, "_read_text", return_value=fake_text):
            scan_11 = scanner.scan(Image.new("RGB", (1920, 1080), (20, 20, 20)))
        self.assertEqual(scan_11["inventory_items"], [])

    def test_jcc_overlay_uses_native_game_code_and_never_falls_back_to_tft_hex_code(self):
        from tft_assistant.data import DataStore
        from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot
        from tft_assistant.overlay_model import build_overlay_payload

        base = DataStore().load()
        snap = load_local_jcc_snapshot(base.season)
        jcc_cat = apply_jcc_snapshot(base, snap)

        with_code = next(c for c in jcc_cat.pack["comps"] if str(c.get("game_code") or "").startswith("【阵容码】"))
        without_code = next(c for c in jcc_cat.pack["comps"] if not str(c.get("game_code") or "").strip())

        pl_ok = build_overlay_payload({"stage": "3-2"}, jcc_cat, source="metatft", target_comp=with_code["id"])
        self.assertTrue(str(pl_ok["detail"]["team_code"] or "").startswith("【阵容码】"))

        pl_none = build_overlay_payload({"stage": "3-2"}, jcc_cat, source="metatft", target_comp=without_code["id"])
        self.assertIsNone(pl_none["detail"]["team_code"])
        self.assertTrue(pl_none["detail"].get("is_jcc"))

        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QPushButton
        from tft_assistant.qt_ui.quick_lookup import QtQuickLookupPanel

        _ = QApplication.instance() or QApplication([])
        panel = QtQuickLookupPanel(jcc_cat, request_update=lambda: None)
        panel.change_source("metatft")
        panel._render_detail(panel.library.details(without_code["id"]), None)
        btns = [b for b in panel.detail_inner.findChildren(QPushButton) if b.text() == "暂无铲铲码"]
        self.assertEqual(len(btns), 1)
        self.assertFalse(btns[0].isEnabled())
        self.assertIn("金铲铲", btns[0].toolTip())
        panel.close()

    def test_jcc_datatft_academy_supports_goal_sorting_and_enables_ui_switch(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.comp_library import CompLibrary
        from tft_assistant.data import DataStore
        from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot
        from tft_assistant.qt_ui.quick_lookup import QtQuickLookupPanel

        base = DataStore().load()
        snap = load_local_jcc_snapshot(base.season)
        jcc_cat = apply_jcc_snapshot(base, snap)

        # JCC DataTFT guides carry avg/top4/win metrics -> supports_goal_sort must be True
        lib_jcc_ac = CompLibrary(jcc_cat, source="academy")
        self.assertTrue(lib_jcc_ac.supports_goal_sort)
        win_entries = lib_jcc_ac.entries("win", "", True, limit=None)
        top4_entries = lib_jcc_ac.entries("top4", "", True, limit=None)
        avg_entries = lib_jcc_ac.entries("placement", "", True, limit=None)
        self.assertGreaterEqual(len(win_entries), 10)
        # Verify win/top4 ordering actually respects the underlying metrics (not static tier order)
        self.assertGreaterEqual(win_entries[0]["stats"]["win"], win_entries[1]["stats"]["win"])
        self.assertGreaterEqual(top4_entries[0]["stats"]["top4"], top4_entries[1]["stats"]["top4"])
        self.assertNotEqual([e["id"] for e in win_entries[:8]], [e["id"] for e in top4_entries[:8]])
        self.assertTrue(avg_entries)

        # TFT Academy without metrics stays tier-only (supports_goal_sort is False)
        lib_tft_ac = CompLibrary(base, source="academy")
        self.assertFalse(lib_tft_ac.supports_goal_sort)

        app = QApplication.instance() or QApplication([])
        panel = QtQuickLookupPanel(jcc_cat, request_update=lambda: None)
        panel.change_source("academy")
        self.assertTrue(all(btn.isEnabled() for btn in panel.goal_switch._buttons.values()))
        panel.set_goal("win", render=True)
        win_ids = [e["id"] for e in panel.visible_entries[:5]]
        panel.set_goal("top4", render=True)
        top4_ids = [e["id"] for e in panel.visible_entries[:5]]
        self.assertNotEqual(win_ids, top4_ids)

        panel.replace_catalog(base)
        panel.change_source("academy")
        self.assertFalse(any(btn.isEnabled() for btn in panel.goal_switch._buttons.values()))
        panel.close()


if __name__ == "__main__":
    unittest.main()
