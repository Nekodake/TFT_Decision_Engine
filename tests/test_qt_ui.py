"""Automated tests for the PySide6 Frosted Obsidian Glass UI (方案 B)."""
import sys
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from tft_assistant import capture
from tft_assistant.data import DATA
from tft_assistant.overlay_model import DEFAULT_OVERLAY_PREFS
from tft_assistant.qt_ui.app import QtApp
from tft_assistant.qt_ui.dialogs import (
    QtAugmentHelperDialog, QtCompDetailDialog, QtDiagnosticsDialog, QtSettingsDialog, QtTimelineDialog,
)
from tft_assistant.qt_ui.theme import APP_QSS
from tft_assistant.qt_ui.widgets import HexBoardWidget
from tft_assistant.hotkeys import load_hotkey_config, save_hotkey_config
from tft_assistant.match_timeline import MatchTimeline
from tft_assistant.overlay_model import flexible_item_slams
from tft_assistant.team_planner import encode_team_code


def _ensure_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
        app.setStyleSheet(APP_QSS)
    return app


@unittest.skipUnless((DATA / "current.json").exists(), "requires local S19 catalog")
class QtSchemeBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = _ensure_qapp()

    def test_main_window_f7_overlay_locked_focus_pin_mini_board_and_dialogs(self):
        with patch("tft_assistant.qt_ui.overlay.load_overlay_prefs", return_value=dict(DEFAULT_OVERLAY_PREFS)), \
             patch("tft_assistant.qt_ui.overlay.save_overlay_prefs"), \
             patch("tft_assistant.qt_ui.app.load_overlay_prefs", return_value=dict(DEFAULT_OVERLAY_PREFS)), \
             patch.object(QtApp, "save_strategy"), \
             patch("tft_assistant.capture.is_foreground", return_value=True):
            win = QtApp(start_hotkeys=False)
            win.state.target_comp = None
            try:
                self.assertIsNotNone(win.catalog)
                self.assertTrue(win.quick_lookup.visible_entries)

                # Switch to Academy & back to MetaTFT
                if "academy" in win.quick_lookup.library.available_sources:
                    win.quick_lookup.source_switch.set_value("academy", emit=True)
                    self.qapp.processEvents()
                    self.assertTrue(win.quick_lookup.visible_entries)
                    win.quick_lookup.source_switch.set_value("metatft", emit=True)
                    self.qapp.processEvents()

                # F7 toggles the compact advice overlay cleanly even when main window is minimized
                win.showMinimized()
                self.qapp.processEvents()
                win.toggle_advice_overlay()
                self.qapp.processEvents()
                self.assertTrue(win.overlay.visible)
                self.assertTrue(win.overlay.isVisible())
                self.assertTrue(win.overlay_toggle.isChecked())
                self.assertFalse(win.quick_lookup_overlay.isVisible())
                win.toggle_advice_overlay()
                self.qapp.processEvents()
                self.assertFalse(win.overlay.visible)
                self.assertFalse(win.overlay.isVisible())
                self.assertFalse(win.overlay_toggle.isChecked())
                # Re-enable overlay for subsequent foreground game tests
                win.overlay_toggled(True)
                self.qapp.processEvents()

                # Auto board scan (5s) defaults to enabled on startup
                self.assertTrue(win.auto_board_scan)
                self.assertTrue(win.quick_lookup.auto_scan_toggle.isChecked())
                win._auto_timer.stop()

                # Simulate active game window + board scan -> Top 3 -> Locked Focus -> Pin Detail + Mini Hex Board
                win.windows = [capture.Window(1, "TFT", 2560, 1369)]
                win.window_picker.clear()
                win.window_picker.addItem("TFT · 2560×1369")
                win.window_picker.setCurrentIndex(0)

                sample_scan = {
                    "stage": "3-5", "level": 6, "gold": 54,
                    "equipped_items": ["DA_InfinityEdge"],
                    "inventory_items": ["DA_Component_BFSword", "DA_Component_SparringGloves"],
                    "inventory_components": {"DA_Component_BFSword": 1, "DA_Component_SparringGloves": 1},
                    "traits": [], "recap_units": [], "shop_units": [None] * 5,
                    "summary": "3-5 · 6级 · 54金币", "elapsed_ms": 140.0,
                }
                win._apply_board_scan(sample_scan, win.catalog, restore=False, trigger="import")
                self.qapp.processEvents()
                self.assertTrue(win.overlay.visible)
                self.assertTrue(win.overlay.structured_mode)
                self.assertEqual(win.overlay.hud_label.text(), "3-5")
                self.assertNotIn("级", win.overlay.hud_label.text())
                self.assertNotIn("金", win.overlay.hud_label.text())

                # Lock top comp -> focus mode + pin detail popup
                top_id = win._build_board_overlay_payload()["items"][0]["id"]
                win.set_overlay_lock_comp(top_id)
                self.qapp.processEvents()
                self.assertEqual(win._build_board_overlay_payload()["mode"], "locked")

                win.overlay.toggle_detail_pin()
                self.qapp.processEvents()
                self.assertTrue(win.overlay.detail_pinned)
                self.assertTrue(win.overlay.detail_popup.visible)
                # Switch to final board tab and verify HexBoardWidget renders when available
                win.overlay.detail_popup._switch_board_tab(top_id, "final")
                self.qapp.processEvents()
                boards = win.overlay.detail_popup.findChildren(HexBoardWidget)
                if win._build_board_overlay_payload()["detail"].get("mini_board"):
                    self.assertTrue(boards)

                # Collapse to mini capsule & expand back
                win.overlay.toggle_collapsed()
                self.qapp.processEvents()
                self.assertTrue(win.overlay.collapsed)
                win.overlay.toggle_collapsed()
                self.qapp.processEvents()
                self.assertFalse(win.overlay.collapsed)

                # Unpin hides popup cleanly
                win.overlay.toggle_detail_pin()
                self.qapp.processEvents()
                self.assertFalse(win.overlay.detail_popup.visible)

                # Contested comp exclusion reranks to next best pivot & restores cleanly
                win.set_target_comp(None)
                before_top = win._build_board_overlay_payload()["items"][0]["id"]
                win.toggle_exclude_comp(before_top)
                self.qapp.processEvents()
                after_top = win._build_board_overlay_payload()["items"][0]["id"]
                self.assertNotEqual(before_top, after_top)
                win.clear_excluded_comps()
                self.qapp.processEvents()
                self.assertEqual(win._build_board_overlay_payload()["items"][0]["id"], before_top)

                # Team planner code encoding produces valid 40-char official S19 code
                detail = win._build_board_overlay_payload()["items"][0]["detail"]
                code = detail["team_code"]
                self.assertIsNotNone(code)
                self.assertTrue(code.startswith("02"))
                self.assertTrue(code.endswith("TFTSet19"))
                self.assertEqual(len(code), 2 + 30 + len("TFTSet19"))

                # Flexible item slams & timeline recording
                slams = flexible_item_slams(sample_scan, win.catalog)
                self.assertTrue(slams)
                self.assertGreaterEqual(len(win.timeline.entries), 1)
                win.overlay.reset_position()

                # Auxiliary dialogs instantiate cleanly
                for dlg in (
                    QtCompDetailDialog(win.catalog, top_id),
                    QtAugmentHelperDialog(win.catalog, top_id),
                    QtSettingsDialog(win),
                    QtDiagnosticsDialog(win),
                    QtTimelineDialog(win.timeline),
                ):
                    dlg.close()
                    dlg.deleteLater()
            finally:
                win.close()
                self.qapp.processEvents()

    def test_custom_hotkey_config_and_match_timeline_logic(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hotkeys.json"
            self.assertEqual(load_hotkey_config(p), {"capture": "F8", "quick_lookup": "F7"})
            save_hotkey_config("F9", "Alt+X", p)
            self.assertEqual(load_hotkey_config(p), {"capture": "F9", "quick_lookup": "Alt+X"})
            # Custom user-entered hotkeys: single symbol, function key, numpad, multi-modifier
            from tft_assistant.hotkeys import hotkey_conflict_warning, parse_hotkey
            self.assertEqual(parse_hotkey("`"), ("`", 0x4000, 0xC0))
            self.assertEqual(parse_hotkey("shift+ctrl+1"), ("Ctrl+Shift+1", 0x4006, 0x31))
            self.assertEqual(parse_hotkey("num5"), ("Num5", 0x4000, 0x65))
            self.assertIsNotNone(hotkey_conflict_warning("D"))
            self.assertIsNone(hotkey_conflict_warning("Alt+D"))
            save_hotkey_config("`", "Ctrl+Shift+1", p)
            self.assertEqual(load_hotkey_config(p), {"capture": "`", "quick_lookup": "Ctrl+Shift+1"})
            with self.assertRaises(ValueError):
                save_hotkey_config("F9", "F9", p)
            with self.assertRaises(ValueError):
                save_hotkey_config("Ctrl", "F7", p)

        # HotkeyRecorderEdit records real Qt key events (including Tab and combos) & cancels on Esc
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QFocusEvent, QKeyEvent
        from tft_assistant.qt_ui.dialogs import HotkeyRecorderEdit
        rec_edit = HotkeyRecorderEdit("F7")
        try:
            rec_edit.focusInEvent(QFocusEvent(QEvent.Type.FocusIn))
            self.assertTrue(rec_edit._recording)
            rec_edit.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_1, Qt.KeyboardModifier.AltModifier))
            self.assertEqual(rec_edit.hotkey_value(), "Alt+1")
            rec_edit.focusInEvent(QFocusEvent(QEvent.Type.FocusIn))
            rec_edit.event(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(rec_edit.hotkey_value(), "Tab")
            rec_edit.focusInEvent(QFocusEvent(QEvent.Type.FocusIn))
            rec_edit.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(rec_edit.hotkey_value(), "Tab")
        finally:
            rec_edit.deleteLater()

        tl = MatchTimeline()
        tl.record({"stage": "2-1", "level": 4, "gold": 12, "traits": [], "equipped_items": []}, top_comp="护卫 · 凯南")
        # Identical duplicate ignored
        self.assertFalse(tl.record({"stage": "2-1", "level": 4, "gold": 12, "traits": [], "equipped_items": []}, top_comp="护卫 · 凯南"))
        tl.record({"stage": "3-2", "level": 6, "gold": 54, "traits": [], "equipped_items": []}, target_comp="花式射手 · 德莱文")
        summary = tl.summary()
        self.assertEqual((summary["count"], summary["max_gold"], summary["max_level"]), (2, 54, 6))
        self.assertEqual(len(summary["pivots"]), 2)
        self.assertEqual(encode_team_code(["DA_Kennen19", "DA_Gnar19"], 19, hex_map={"DA_Kennen19": "40f", "DA_Gnar19": "402"}),
                         "0240f402" + "000" * 8 + "TFTSet19")

    def test_s19_mechanics_engine_and_toolbox_dialog(self):
        from tft_assistant.s19_mechanics import (
            build_smeech_meta_presets,
            evaluate_board_traits,
            evaluate_collab_group,
            list_unlockable_champions,
            load_s19_mechanics,
            match_collab_groups,
            solve_smeech_unlock,
        )
        from tft_assistant.data import DataStore
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog

        mech = load_s19_mechanics()
        self.assertEqual(mech.get("season"), 19)
        self.assertEqual(len(mech.get("collab_groups") or []), 40)
        self.assertGreaterEqual(len(mech.get("champions") or {}), 94)

        # Unique traits (Garen / Mundo / Zeri) must NOT count toward Smeech 9 non-unique traits
        ev_unique = evaluate_board_traits(["DA_DrMundo19", "DA_Garen19", "DA_Zeri19"], mechanics=mech)
        self.assertGreaterEqual(len(ev_unique["unique_active"]), 3)
        self.assertEqual(ev_unique["smeech_count"], 0)

        # Classical Thresh 8-unit board (without Smeech) -> 1 cheap card immediately unlocks 9/9
        thresh_8 = [
            "DA_Galio19", "DA_Jhin19", "DA_KSante19", "DA_Lucian19",
            "DA_Mel19", "DA_Nasus19", "DA_Thresh19", "DA_Vladimir19",
        ]
        sol = solve_smeech_unlock(thresh_8, level=9, max_solutions=3, mechanics=mech)
        self.assertEqual(sol["status"], "solved")
        self.assertGreaterEqual(len(sol["solutions"]), 1)
        self.assertEqual(sol["solutions"][0]["swap_count"], 0)
        self.assertGreaterEqual(sol["solutions"][0]["total_non_unique"], 9)

        # Emblem bonus reduces missing count
        ev_emb = evaluate_board_traits(thresh_8, emblems={"DA_Hitmaker19": 1}, mechanics=mech)
        self.assertTrue(ev_emb["smeech_ready"])

        # Collab reverse lookup narrows 40 groups -> 1 exact group
        m2 = match_collab_groups(["DA_19_Ahri", "DA_KSante19"], mechanics=mech)
        self.assertEqual(len(m2), 1)
        self.assertEqual(m2[0]["id"], 40)

        store = DataStore()
        catalog = store.load()
        presets = build_smeech_meta_presets(catalog.pack, mechanics=mech)
        self.assertGreaterEqual(len(presets), 5)

        rep = evaluate_collab_group(m2[0]["units"], pack=catalog.pack, mechanics=mech, group_id=40)
        self.assertIn(rep["grade"], ("S", "A", "B"))
        self.assertTrue(rep["team_code"] and rep["team_code"].endswith("TFTSet19"))

        unlocks = list_unlockable_champions(mech, pack=catalog.pack)
        self.assertEqual(len(unlocks), 32)
        self.assertEqual(len(list_unlockable_champions(mech, pack=catalog.pack, cost_filter=7)), 4)
        self.assertTrue(any(u["id"] == "DA_Smeech19" for u in list_unlockable_champions(mech, query="史密奇")))

        # TFT Academy comp names are translated to Simplified Chinese and searchable by both ZH and EN
        from tft_assistant.comp_library import CompLibrary
        acad_lib = CompLibrary(catalog, "academy")
        all_acad = acad_lib.entries(all_comps=True, limit=None)
        self.assertGreaterEqual(len(all_acad), 40)
        self.assertTrue(all(any("\u4e00" <= ch <= "\u9fff" for ch in e["name"]) for e in all_acad))
        self.assertTrue(any(e["name"] == "赌狗贾克斯" for e in acad_lib.entries(query="JAXDD", all_comps=True)))
        self.assertTrue(any(e["name"] == "十人口大成琴女" for e in acad_lib.entries(query="琴女", all_comps=True)))

        # Comp-specific S19 tactical tips cover Illbeats, Mundo contract, and Heartsteel bias
        from tft_assistant.s19_mechanics import build_comp_tactical_tips
        from tft_assistant.board_directions import recommend_directions
        tips = build_comp_tactical_tips(
            ["DA_Illaoi19", "DA_Yuumi19", "DA_DrMundo19", "DA_Sett19", "DA_KSante19", "DA_Aphelios19", "DA_19_Ahri"],
            primary_id="DA_19_Ahri",
            max_tips=5,
        )
        joined_tips = " ".join(tips)
        self.assertIn("大触打击乐", joined_tips)
        self.assertIn("蒙多签约", joined_tips)
        self.assertIn("心之钢心选", joined_tips)

        # Draven reroll board must deduplicate closely related Draven variants, keeping only the highest win-rate one
        draven_scan = {
            "stage": "3-5", "level": 7, "gold": 40,
            "equipped_items": ["DA_GuinsoosRageblade", "DA_InfinityEdge"],
            "inventory_items": [], "inventory_components": {},
            "traits": [{"id": "DA_Trickshot19", "name": "花式射手", "count": 2, "active": True},
                       {"id": "DA_Juggernaut19", "name": "主宰", "count": 2, "active": True}],
            "recap_units": [{"id": "DA_Draven19", "name": "德莱文", "stars": 2, "stars_known": True},
                            {"id": "DA_Braum19", "name": "布隆", "stars": 2, "stars_known": True}],
            "shop_units": [None] * 5,
        }
        rec = recommend_directions(draven_scan, catalog, source="metatft", goal="win", limit=3)
        draven_hits = [c for c in rec["candidates"] if "德莱文" in c["name"]]
        self.assertLessEqual(len(draven_hits), 1)
        if draven_hits:
            self.assertEqual(draven_hits[0]["name"], "花式射手 · 德莱文")

        # QtS19ToolsDialog renders all 3 tabs cleanly and wires live board + collab highlight callback
        hl_calls = []
        dlg = QtS19ToolsDialog(
            catalog,
            get_live_board=lambda: {"units": thresh_8, "level": 9},
            on_set_collab_highlight=lambda units, enabled, gid: hl_calls.append((len(units), enabled, gid)),
        )
        try:
            self.qapp.processEvents()
            self.assertEqual(len(dlg.smeech_board), 8)
            dlg.tab_switch.set_value("collab", emit=True)
            self.qapp.processEvents()
            dlg._toggle_collab_unit("DA_19_Ahri", True)
            dlg._toggle_collab_unit("DA_KSante19", True)
            self.qapp.processEvents()
            self.assertEqual(dlg.active_collab_group_id, 40)
            dlg._toggle_collab_shop_highlight(m2[0]["units"], 40)
            self.assertEqual(hl_calls[-1], (len(m2[0]["units"]), True, 40))

            dlg.tab_switch.set_value("unlocks", emit=True)
            dlg.unlock_search.setText("史密奇")
            self.qapp.processEvents()
        finally:
            dlg.close()
            dlg.deleteLater()
            self.qapp.processEvents()

    def test_calibration_config_and_wizard_dialog(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from PIL import Image
        from tft_assistant.calibration import (
            DEFAULT_CALIBRATION,
            compute_preview_boxes,
            load_calibration,
            reset_calibration,
            save_calibration,
            shop_strip_rect,
        )
        from tft_assistant.qt_ui.calibration_dialog import QtCalibrationDialog

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "calibration.json"
            self.assertEqual(load_calibration(p), DEFAULT_CALIBRATION)
            saved = save_calibration({"shop_dx": 0.02, "shop_w_scale": 1.05, "hud_dy": -0.015}, p)
            self.assertAlmostEqual(saved["shop_dx"], 0.02)
            self.assertAlmostEqual(saved["shop_w_scale"], 1.05)
            self.assertEqual(load_calibration(p)["hud_dy"], -0.015)

            # Out-of-range values are clamped safely
            clamped = save_calibration({"shop_dx": 9.9, "shop_w_scale": 0.1}, p)
            self.assertLessEqual(clamped["shop_dx"], 0.08)
            self.assertGreaterEqual(clamped["shop_w_scale"], 0.85)

            # Shop strip rect shifts with shop_dx and scales with shop_w_scale
            base_rect = shop_strip_rect(0, 0, 1920, 1080, DEFAULT_CALIBRATION)
            shifted_rect = shop_strip_rect(0, 0, 1920, 1080, {"shop_dx": 0.02, "shop_w_scale": 1.05})
            self.assertGreater(shifted_rect[0], base_rect[0])
            self.assertGreater(shifted_rect[2], base_rect[2])

            boxes = compute_preview_boxes(1920, 1080, saved)
            groups = {b["group"] for b in boxes}
            self.assertTrue({"hud", "traits", "shop", "shop_txt", "augment"}.issubset(groups))

            reset_cfg = reset_calibration(p)
            self.assertEqual(reset_cfg, DEFAULT_CALIBRATION)

            # QtCalibrationDialog renders cleanly with an image and slider interaction
            sample_img = Image.new("RGB", (1280, 720), (18, 22, 32))
            with patch("tft_assistant.qt_ui.calibration_dialog.load_calibration", return_value=dict(DEFAULT_CALIBRATION)), \
                 patch("tft_assistant.qt_ui.calibration_dialog.save_calibration", side_effect=lambda cfg: save_calibration(cfg, p)), \
                 patch("tft_assistant.qt_ui.calibration_dialog.reset_calibration", side_effect=lambda: reset_calibration(p)):
                dlg = QtCalibrationDialog(None, initial_image=sample_img)
                try:
                    self.qapp.processEvents()
                    self.assertIn("1280 × 720", dlg.res_label.text())
                    dlg._on_slider_changed("shop_dx", 15)
                    self.assertAlmostEqual(dlg.cfg["shop_dx"], 0.015)
                    dlg._save_and_apply()
                    self.assertAlmostEqual(load_calibration(p)["shop_dx"], 0.015)
                    dlg._reset_defaults()
                    self.assertEqual(dlg.cfg["shop_dx"], 0.0)
                finally:
                    dlg.close()
                    dlg.deleteLater()
                    self.qapp.processEvents()

    def test_overlay_augment_exit_reset_to_initial_and_auto_new_match(self):
        from tft_assistant.qt_ui.app import QtApp, is_new_match_transition

        # 1. Stage transition detector: new match vs normal progression
        self.assertTrue(is_new_match_transition({"stage": "5-2", "level": 8}, {"stage": "1-3", "level": 2}))
        self.assertTrue(is_new_match_transition({"stage": "4-1", "level": 7}, {"stage": "2-1", "level": 4}))
        self.assertFalse(is_new_match_transition({"stage": "3-5", "level": 6}, {"stage": "3-6", "level": 6}))
        self.assertFalse(is_new_match_transition({"stage": "2-5", "level": 5}, {"stage": "2-6", "level": 5}))
        self.assertFalse(is_new_match_transition({"stage": "4-2", "level": 8}, {"stage": None, "level": 8}))

        # 2. Live QtApp overlay augment exit + reset button + automatic new match reset
        with patch("tft_assistant.qt_ui.app.save_overlay_prefs", lambda *a, **k: None), \
             patch("tft_assistant.qt_ui.overlay.save_overlay_prefs", lambda *a, **k: None), \
             patch.object(QtApp, "save_strategy", lambda self: None):
            win = QtApp(start_hotkeys=False)
            try:
                cat = win.ranking_catalog or win.catalog
                aug_ids = list(cat.entities["augments"].keys())[:3]
                scan = {
                    "stage": "3-2", "level": 6, "gold": 40,
                    "traits": [], "equipped_items": [], "inventory_items": [],
                    "inventory_components": {}, "recap_units": [], "shop_units": [None] * 5,
                    "augment_choices": aug_ids, "elapsed_ms": 120.0,
                }
                win.overlay_enabled = True
                win.overlay_manual_show = True
                win._apply_board_scan(dict(scan), cat, restore=False, trigger="hotkey")
                self.qapp.processEvents()
                self.assertEqual(win.overlay._last_payload.get("mode"), "augments")
                self.assertIsNotNone(win.overlay.reset_btn)

                # Exiting augment view via button returns immediately to comp advice
                win.exit_augment_view()
                self.qapp.processEvents()
                self.assertNotEqual((win.overlay._last_payload or {}).get("mode"), "augments")

                # Re-enter augment view and pick an augment -> also exits augment view automatically
                win._apply_board_scan(dict(scan), cat, restore=False, trigger="hotkey")
                self.assertEqual(win.overlay._last_payload.get("mode"), "augments")
                win.record_owned_augment(aug_ids[0])
                self.qapp.processEvents()
                self.assertIn(aug_ids[0], win.owned_augments)
                self.assertNotEqual((win.overlay._last_payload or {}).get("mode"), "augments")

                # Entering next match (5-2 -> 1-2) auto-clears owned augments & locked target
                first_comp = cat.pack["comps"][0]["id"]
                win.set_target_comp(first_comp)
                win.last_board_scan["stage"] = "5-2"
                win.last_board_scan["level"] = 8
                win._apply_board_scan(
                    {
                        "stage": "1-2", "level": 2, "gold": 4,
                        "traits": [], "equipped_items": [], "inventory_items": [],
                        "inventory_components": {}, "recap_units": [], "shop_units": [None] * 5,
                        "elapsed_ms": 90.0,
                    },
                    cat, restore=False, trigger="auto",
                )
                self.qapp.processEvents()
                self.assertIsNone(win.state.target_comp)
                self.assertEqual(win.owned_augments, [])
                self.assertEqual(win.last_board_scan.get("stage"), "1-2")

                # Clicking overlay "重置" restores clean initial non-structured state & unpins popup
                win.overlay.detail_pinned = True
                win.reset_overlay_to_initial()
                self.qapp.processEvents()
                self.assertIsNone(win.last_board_scan)
                self.assertFalse(win.overlay.structured_mode)
                self.assertFalse(win.overlay.detail_pinned)
                self.assertTrue(win.overlay.visible)

                # Locking a comp BEFORE any F8 scan still highlights matching cards via quick shop scan
                from tft_assistant.calibration import TOCKERS_SHOP_DX
                target_comp = cat.pack["comps"][0]
                target_unit = target_comp["units"][0]
                win.set_target_comp(target_comp["id"])
                win.shop_scan_results.put((
                    [None, target_unit, None, target_unit, None],
                    ["", cat.name(target_unit), "", cat.name(target_unit), ""],
                    "tockers", 38.0, win.capture_generation, None,
                ))
                win.drain_shop_scan()
                self.assertEqual(win.detected_layout, "tockers")
                self.assertAlmostEqual(win._effective_calibration()["shop_dx"], TOCKERS_SHOP_DX)
                # Locking a comp suppresses cross-comp flexible slam recommendations
                win.last_board_scan["inventory_components"] = {"DA_Component_BFSword": 1, "DA_Component_NeedlesslyLargeRod": 1}
                payload = win._build_board_overlay_payload()
                self.assertEqual(payload["mode"], "locked")
                self.assertIsNone(payload["slam_line"])
                self.assertEqual(payload["detail"]["flexible_slams"], [])
                hit_slots = [s["slot"] for s in payload["shop_highlight_slots"]]
                self.assertEqual(hit_slots, [1, 3])
                # Unlocking target comp immediately clears bottom shop highlight frames
                win.set_target_comp(None)
                unlocked_payload = win._build_board_overlay_payload()
                self.assertEqual(unlocked_payload["mode"], "comps")
                self.assertEqual(unlocked_payload["shop_highlight_slots"], [])

                # Tempo plan (leveling/rolling milestones) + 2-1..2-3 Seraphine unlock reminder
                from tft_assistant.overlay_model import (
                    SERAPHINE_ID, build_comp_tempo_plan, seraphine_card_highlight, seraphine_unlock_alert,
                )
                p5 = build_comp_tempo_plan("5级赌狗", "", units=[SERAPHINE_ID], stage="2-2")
                self.assertIn("3-1", p5["roll_line"])
                self.assertIn("萨勒芬妮", p5["seraphine_alert"])
                self.assertIn("4 次", p5["seraphine_alert"])
                p8 = build_comp_tempo_plan("速8", "", units=["DA_19_Ahri"], stage="2-2")
                self.assertIn("4-1", p8["level_line"])
                self.assertIsNone(p8["seraphine_alert"])
                self.assertIsNone(seraphine_unlock_alert("2-5", [SERAPHINE_ID]))
                self.assertIn("最后机会", seraphine_unlock_alert("2-3", [SERAPHINE_ID]))
                # Compact overlay entry highlight: 2-1/2-2 gold, 2-3 rank #1 red, 2-3 non-#1 gold
                self.assertEqual(seraphine_card_highlight("2-1", [SERAPHINE_ID], is_rank_one=True)["tone"], "gold")
                self.assertEqual(seraphine_card_highlight("2-2", [SERAPHINE_ID], is_rank_one=False)["tone"], "gold")
                self.assertEqual(seraphine_card_highlight("2-3", [SERAPHINE_ID], is_rank_one=True)["tone"], "red")
                self.assertEqual(seraphine_card_highlight("2-3", [SERAPHINE_ID], is_rank_one=False)["tone"], "gold")
                self.assertIsNone(seraphine_card_highlight("2-4", [SERAPHINE_ID], is_rank_one=True))

                # SingleInstanceGuard blocks a second instance and re-allows after release
                import uuid
                from tft_assistant.single_instance import SingleInstanceGuard
                mname = f"Local\\TDE_Test_SingleInstance_{uuid.uuid4().hex}"
                g1, g2, g3 = SingleInstanceGuard(mname), SingleInstanceGuard(mname), SingleInstanceGuard(mname)
                try:
                    self.assertTrue(g1.acquire())
                    self.assertFalse(g2.acquire())
                    g1.release()
                    self.assertTrue(g3.acquire())
                finally:
                    g1.release()
                    g2.release()
                    g3.release()

                # BoardScanStabilizer preserves occluded items/units across combat VFX drops
                from tft_assistant.board_directions import BoardScanStabilizer, DirectionStabilizer
                stab = BoardScanStabilizer()
                f1 = stab.stabilize({
                    "stage": "3-5", "level": 6, "gold": 40,
                    "equipped_items": ["DA_InfinityEdge", "DA_GuinsoosRageblade"],
                    "recap_units": [{"id": "DA_Draven19", "name": "德莱文"}],
                    "traits": [{"id": "DA_Trickshot19", "name": "花式射手", "active": True},
                               {"id": "DA_Juggernaut19", "name": "主宰", "active": True}],
                }, now_ts=100.0)
                f2 = stab.stabilize({
                    "stage": None, "level": None, "gold": None,
                    "equipped_items": [], "recap_units": [], "traits": [],
                }, now_ts=105.0)
                self.assertEqual(f2["stage"], "3-5")
                self.assertEqual(len(f2["equipped_items"]), 2)
                self.assertEqual(len(f2["recap_units"]), 1)
                self.assertEqual(len(f2["traits"]), 2)

                # DirectionStabilizer holds #1 against narrow noise, switches on 2-frame confirm or >=4pt jump
                dstab = DirectionStabilizer(switch_margin=4.0, confirm_frames=2)
                c_a = {"id": "A", "name": "阵A", "score": 50.0}
                c_b_small = {"id": "B", "name": "阵B", "score": 52.0}
                c_b_big = {"id": "B", "name": "阵B", "score": 56.0}
                r0 = dstab.apply({"candidates": [c_a, {"id": "B", "name": "阵B", "score": 48.0}], "by_id": {"A": c_a}})
                self.assertEqual(r0["candidates"][0]["id"], "A")
                # Frame 1 narrow lead (+2pt < 4pt): holds A at #1
                r1 = dstab.apply({"candidates": [c_b_small, c_a], "by_id": {"A": c_a, "B": c_b_small}})
                self.assertEqual(r1["candidates"][0]["id"], "A")
                # Frame 2 consecutive lead: smoothly switches to B
                r2 = dstab.apply({"candidates": [c_b_small, c_a], "by_id": {"A": c_a, "B": c_b_small}})
                self.assertEqual(r2["candidates"][0]["id"], "B")
                # Reset & test immediate switch on clear >=4pt breakout
                dstab.reset()
                dstab.apply({"candidates": [c_a], "by_id": {"A": c_a}})
                r3 = dstab.apply({"candidates": [c_b_big, c_a], "by_id": {"A": c_a, "B": c_b_big}})
                self.assertEqual(r3["candidates"][0]["id"], "B")

                # 1) Early-game transition/item-holder shop highlights (Stages 1-3 cyan "early", auto-off at Stage 4+)
                from tft_assistant.comp_library import CompLibrary
                from tft_assistant.overlay_model import (
                    build_late_cap_and_emblem_hint, build_overlay_payload, gear_alternatives, resolve_early_board,
                )
                lib_mt = CompLibrary(cat, "metatft")
                early_cid = None
                early_only_uid = None
                final_uid = None
                for cid in lib_mt.comps:
                    det = lib_mt.details(cid)
                    eb = resolve_early_board(det, cat)
                    if not eb or not eb.get("early_units"):
                        continue
                    roster_ids = {u["id"] for u in det.get("units") or [] if u.get("id")}
                    non_final = [u["id"] for u in eb["early_units"] if u["id"] not in roster_ids]
                    if non_final and roster_ids:
                        early_cid = cid
                        early_only_uid = non_final[0]
                        final_uid = next(iter(roster_ids))
                        break
                self.assertIsNotNone(early_cid)
                p_stage2 = build_overlay_payload(
                    {"stage": "2-2", "shop_units": [early_only_uid, final_uid, None, None, None]},
                    cat, target_comp=early_cid, library=lib_mt,
                )
                self.assertEqual(p_stage2["mode"], "locked")
                by_slot2 = {s["slot"]: s for s in p_stage2["shop_highlight_slots"]}
                self.assertEqual(by_slot2[0]["style"], "early")
                self.assertIn(by_slot2[1]["style"], ("core", "priority"))
                self.assertIn("(打工)", p_stage2["shop_line"])
                p_stage4 = build_overlay_payload(
                    {"stage": "4-1", "shop_units": [early_only_uid, final_uid, None, None, None]},
                    cat, target_comp=early_cid, library=lib_mt,
                )
                by_slot4 = {s["slot"]: s for s in p_stage4["shop_highlight_slots"]}
                self.assertNotIn(0, by_slot4)
                self.assertIn(1, by_slot4)

                # 2) Core gear alternatives & Level-9/10 cap-out + emblem holder advice
                det_any = p_stage2["detail"]
                self.assertTrue(det_any["gear"])
                g0 = det_any["gear"][0]
                prim_ids = {it["id"] for it in g0["items"]}
                for alt in g0.get("alternatives") or []:
                    self.assertNotIn(alt["id"], prim_ids)
                self.assertIn("9人口补强", det_any["late_cap"]["cap_line"])
                self.assertIn("转职去向", det_any["late_cap"]["emblem_line"])

                # 3) Dark bought-out shop strip cleanly returns [None]*5 and preserves prefer_tockers layout
                from PIL import Image
                from tft_assistant.board_scanner import FastBoardScanner
                dark_strip = Image.new("RGB", (600, 120), (8, 10, 14))
                scanner = FastBoardScanner(cat)
                empty_res = scanner.scan_shop_strip(dark_strip, (2560, 1440), (0.23, 0.875, 0.84, 0.998), prefer_tockers=True)
                self.assertEqual(empty_res["shop_units"], [None, None, None, None, None])
                self.assertEqual(empty_res["layout"], "tockers")

                # 4) Dead game HWND triggers automatic window refresh in auto_tick even with auto_board_scan=False
                win.auto_board_scan = False
                win._last_window_refresh = 0.0
                with patch("tft_assistant.capture.is_alive", return_value=False), \
                     patch.object(win, "refresh_windows") as mock_refresh:
                    win.auto_tick()
                    mock_refresh.assert_called_once()

                # 5) Match-level equipped item persistence across >30s combat/carousel occlusion + carousel deduction
                from tft_assistant.overlay_model import craftable_and_carousel
                stab_eq = BoardScanStabilizer()
                ie_id = cat.resolve("无尽之刃", "items")
                shojin_id = cat.resolve("朔极之矛", "items")
                self.assertTrue(ie_id and shojin_id)
                stab_eq.stabilize({"stage": "3-5", "equipped_items": [ie_id, shojin_id]}, now_ts=100.0)
                # 45 seconds later during combat/carousel, raw scan sees 0 equipped items -> still retained!
                after_occ = stab_eq.stabilize({"stage": "3-6", "equipped_items": []}, now_ts=145.0)
                self.assertEqual(set(after_occ["equipped_items"]), {ie_id, shojin_id})
                # New match reset clears persisted equipped items cleanly
                stab_eq.reset()
                after_reset = stab_eq.stabilize({"stage": "1-2", "equipped_items": []}, now_ts=200.0)
                self.assertEqual(after_reset["equipped_items"], [])

                # Deducting owned IE + Shojin removes them from missing_items & updates carousel priorities + owned_items_line
                draven_cid = next((cid for cid, e in lib_mt._entries.items() if "德莱文" in e["name"]), None)
                if draven_cid:
                    draven_det = lib_mt.details(draven_cid)
                    h_empty = craftable_and_carousel({}, draven_det, cat)
                    h_owned = craftable_and_carousel({"equipped_items": [ie_id, shojin_id]}, draven_det, cat)
                    missing_ids_owned = [m["id"] for m in h_owned["missing_items"]]
                    self.assertNotIn(ie_id, missing_ids_owned)
                    self.assertNotIn(shojin_id, missing_ids_owned)
                    self.assertIn("无尽之刃", h_owned["owned_finished"])
                    self.assertIn("朔极之矛", h_owned["owned_finished"])
                    self.assertLess(len(h_owned["missing_items"]), len(h_empty["missing_items"]))
                    p_draven = build_overlay_payload(
                        {"stage": "3-5", "equipped_items": [ie_id, shojin_id]},
                        cat, target_comp=draven_cid, library=lib_mt,
                    )
                    self.assertNotIn("owned_items_line", p_draven)
                    self.assertNotIn("无尽之刃", p_draven["missing_gear_line"])
                    self.assertNotIn("朔极之矛", p_draven["missing_gear_line"])
                    self.assertTrue(p_draven["carousel_line"].startswith("选秀抢："))

                    # Stage 5-1+ switches carousel advice from raw components to completed items / emblems
                    p_stage5 = build_overlay_payload(
                        {"stage": "5-1", "equipped_items": [ie_id, shojin_id]},
                        cat, target_comp=draven_cid, library=lib_mt,
                    )
                    self.assertTrue(p_stage5["carousel_line"].startswith("选秀抢成装："))
                    self.assertNotIn("无尽之刃", p_stage5["carousel_line"])
                    self.assertNotIn("朔极之矛", p_stage5["carousel_line"])
                    self.assertEqual(p_stage5["detail"]["carousel_mode"], "completed")
                    for c_item in p_stage5["detail"]["carousel_components"]:
                        self.assertNotIn("Component_", c_item.get("id", ""))

                # 6) Default overlay position sits at upper-right of board with room on the right for DetailPopup
                from PySide6.QtCore import QRect
                from tft_assistant.qt_ui.overlay import (
                    DETAIL_POPUP_WIDTH, OVERLAY_RICH_WIDTH, _default_overlay_pos,
                )
                for sw, sh in ((1920, 1040), (2560, 1392)):
                    dx, dy = _default_overlay_pos(QRect(0, 0, sw, sh))
                    self.assertGreater(dx, sw * 0.5)
                    self.assertLessEqual(dx + OVERLAY_RICH_WIDTH + 10 + DETAIL_POPUP_WIDTH, sw - 8)
                    self.assertGreaterEqual(dy, 56)

                # 7) Progress-aware early transition taper (6-lv reroll off at 3-3+, formed board off, half-formed trims to holders)
                from tft_assistant.overlay_model import early_transition_policy
                sample_eb = {
                    "early_units": [{"id": "U_E1"}, {"id": "U_E2"}],
                    "item_holders": [{"id": "U_E1"}],
                }
                sample_units = [{"id": f"U_F{i}"} for i in range(8)]
                sample_det = {"traits": ["护卫", "电子舞曲", "心之钢", "法师"]}
                # 6-lv reroll: 2-2 shows early; 3-3 hides early automatically
                ids_22, tab_22 = early_transition_policy(
                    {"stage": "2-2", "level": 4}, sample_det,
                    units=sample_units, carry_id="U_F0", tank_id="U_F1",
                    early_board=sample_eb, pace_badge="6级赌狗",
                )
                self.assertEqual(ids_22, ["U_E1", "U_E2"])
                self.assertTrue(tab_22)
                ids_33, tab_33 = early_transition_policy(
                    {"stage": "3-3", "level": 6}, sample_det,
                    units=sample_units, carry_id="U_F0", tank_id="U_F1",
                    early_board=sample_eb, pace_badge="6级赌狗",
                )
                self.assertEqual(ids_33, [])
                self.assertFalse(tab_33)
                # Fast-8 at 3-2: half-formed (2 matched traits) trims to item holder only; formed (4 units or 3 traits) turns off
                ids_half, tab_half = early_transition_policy(
                    {"stage": "3-2", "level": 6, "traits": [{"name": "护卫", "active": True, "count": 2}, {"name": "法师", "active": True, "count": 2}]},
                    sample_det, units=sample_units, carry_id="U_F0", tank_id="U_F1",
                    early_board=sample_eb, pace_badge="速8",
                )
                self.assertEqual(ids_half, ["U_E1"])
                self.assertFalse(tab_half)
                ids_formed, tab_formed = early_transition_policy(
                    {"stage": "3-2", "level": 6, "recap_units": [{"id": "U_F0"}, {"id": "U_F1"}, {"id": "U_F2"}, {"id": "U_F3"}]},
                    sample_det, units=sample_units, carry_id="U_F0", tank_id="U_F1",
                    early_board=sample_eb, pace_badge="速8",
                )
                self.assertEqual(ids_formed, [])
                self.assertFalse(tab_formed)

                # 8) Combat phase never dims roster portraits; dimming only applies in prep phase
                from PIL import ImageDraw
                from tft_assistant.visual_attributes import has_enemy_healthbars
                from tft_assistant.qt_ui.widgets import ChampionPortrait
                prep_img = Image.new("RGB", (1280, 720), (30, 40, 55))
                self.assertFalse(has_enemy_healthbars(prep_img))
                combat_img = prep_img.copy()
                dr = ImageDraw.Draw(combat_img)
                # Dark frame + crimson enemy HP bar on board
                dr.rectangle([420, 220, 480, 230], fill=(15, 15, 18))
                dr.rectangle([422, 222, 478, 227], fill=(225, 35, 35))
                self.assertTrue(has_enemy_healthbars(combat_img))

                cstab = BoardScanStabilizer()
                cstab.stabilize({"stage": "3-5", "in_combat": False, "recap_units": [{"id": "U1"}, {"id": "U2"}]}, now_ts=10.0)
                mid_c = cstab.stabilize({"stage": "3-5", "in_combat": True, "recap_units": [{"id": "U1"}]}, now_ts=15.0)
                self.assertTrue(mid_c["in_combat"])
                self.assertEqual({u["id"] for u in mid_c["recap_units"]}, {"U1", "U2"})
                # Tail of same stage combat (enemies just died) stays latched in_combat=True
                tail_c = cstab.stabilize({"stage": "3-5", "in_combat": False, "recap_units": [{"id": "U1"}]}, now_ts=20.0)
                self.assertTrue(tail_c["in_combat"])
                # Next round (3-6) resets to prep cleanly
                next_prep = cstab.stabilize({"stage": "3-6", "in_combat": False, "recap_units": [{"id": "U1"}]}, now_ts=26.0)
                self.assertFalse(next_prep["in_combat"])

                # Locked overlay dims unowned units in prep, never dims during combat
                first_cid = next(iter(lib_mt.comps))
                first_u0 = lib_mt.details(first_cid)["units"][0]["id"]
                p_prep = build_overlay_payload(
                    {"stage": "3-5", "in_combat": False, "recap_units": [{"id": first_u0}]},
                    cat, target_comp=first_cid, library=lib_mt,
                )
                p_combat = build_overlay_payload(
                    {"stage": "3-5", "in_combat": True, "recap_units": [{"id": first_u0}]},
                    cat, target_comp=first_cid, library=lib_mt,
                )
                self.assertFalse(p_prep["in_combat"])
                self.assertTrue(p_combat["in_combat"])
                win._drain_timer.stop()
                win.overlay.update_structured(p_combat, True, catalog=cat)
                self.qapp.processEvents()
                combat_portraits = win.overlay.structured_container.findChildren(ChampionPortrait)
                self.assertTrue(combat_portraits)
                self.assertTrue(all(not cp.dim for cp in combat_portraits))
                win.overlay.update_structured(p_prep, True, catalog=cat)
                self.qapp.processEvents()
                prep_portraits = win.overlay.structured_container.findChildren(ChampionPortrait)
                self.assertTrue(any(cp.dim for cp in prep_portraits))
            finally:
                win.close()
                self.qapp.processEvents()


if __name__ == "__main__":
    unittest.main()
