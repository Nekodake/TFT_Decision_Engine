"""Regression tests for the 7 match-audit fixes (augment capture, 4-2 burst econ, Classical link,
Verticality III OCR/tier reconciliation, Stage 5 false auto_new_match, scanner guards, and restart persistence)."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tft_assistant.augment_pillar import AugmentPillarRecognizer, classify_pillar_icon_tier
from tft_assistant.board_scanner import (
    FastBoardScanner,
    _extract_title_line,
    _reconcile_augment_round_tiers,
    _resolve_augment_ocr_detailed,
)
from tft_assistant.data import DataStore
from tft_assistant.lookup import _analyze_augment, compare_augments
from tft_assistant.overlay_model import build_overlay_payload, build_stage1_opener_guide
from tft_assistant.qt_ui.app import QtApp, is_new_match_transition


class MatchAuditRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = DataStore().load()

    def test_4_2_money_monsoon_beats_radiant_rascal_when_zero_econ_fast8_9(self):
        # 0 econ augments owned, locked Classical Thresh (fast8/9), Lv7 at 4-2 -> 摇钱树 should beat 光明无赖
        cmp_zero = compare_augments(
            self.catalog,
            ["DA_MoneyMonsoon", "DA_VerticalityIII", "DA_RadiantRascal"],
            "4-2",
            "431004",
            bridge_academy=True,
            scan={"stage": "4-2", "level": 7, "gold": 15},
            owned_augments=["DA_Classical19_CombatAugment", "DA_BigGrabBag"],
        )
        self.assertEqual(cmp_zero["best"]["id"], "DA_MoneyMonsoon")
        mm = next(c for c in cmp_zero["choices"] if c["id"] == "DA_MoneyMonsoon")
        self.assertGreater(mm["comp_delta"], 0.0)
        self.assertIn("启动金", mm.get("fit_summary") or "")

        # When player ALREADY owns a pure econ augment, 摇钱树 must still be penalized at 4-2
        cmp_has_econ = compare_augments(
            self.catalog,
            ["DA_MoneyMonsoon", "DA_RadiantRascal"],
            "4-2",
            "431004",
            bridge_academy=True,
            scan={"stage": "4-2", "level": 8, "gold": 30},
            owned_augments=["DA_HedgeFund"],
        )
        self.assertEqual(cmp_has_econ["best"]["id"], "DA_RadiantRascal")
        mm2 = next(c for c in cmp_has_econ["choices"] if c["id"] == "DA_MoneyMonsoon")
        self.assertLess(mm2["comp_delta"], 0.0)

    def test_2_1_classical_combat_augment_recognized_as_classical_exclusive(self):
        feat = _analyze_augment(self.catalog, "DA_Classical19_CombatAugment")
        self.assertIn("古典乐", feat["linked_traits"])
        self.assertTrue(feat["is_trait_specific"])

        # Locked Classical Thresh -> 在剧院中永生 beats generic 反响
        cmp_cls = compare_augments(
            self.catalog,
            ["DA_Classical19_CombatAugment", "DA_Replication", "DA_BirthdayReunion"],
            "2-1",
            "431004",
            bridge_academy=True,
        )
        self.assertEqual(cmp_cls["best"]["id"], "DA_Classical19_CombatAugment")

        # Locked Pentakill Mordekaiser (431001) -> 在剧院中永生 is penalized as off-trait
        cmp_other = compare_augments(
            self.catalog,
            ["DA_Classical19_CombatAugment", "DA_Replication"],
            "2-1",
            "431001",
            bridge_academy=True,
        )
        self.assertEqual(cmp_other["best"]["id"], "DA_Replication")
        cls_choice = next(c for c in cmp_other["choices"] if c["id"] == "DA_Classical19_CombatAugment")
        self.assertLess(cls_choice["comp_delta"], 0.0)

    def test_reconcile_augment_round_tiers_and_border_free_title_trim(self):
        raw_choices = {
            1: {"slot": 1, "id": "DA_InvestedPlusPlus", "name": "投资++", "confidence": 0.98},
            2: {"slot": 2, "id": "DA_VerticalityI", "name": "纵深", "confidence": 0.99},
            3: {"slot": 3, "id": "DA_RadiantRascal", "name": "光明无赖", "confidence": 0.99},
        }
        _reconcile_augment_round_tiers(raw_choices, self.catalog)
        self.assertEqual(raw_choices[2]["id"], "DA_VerticalityIII")
        self.assertEqual(raw_choices[2]["name"], "纵深 III")

        # Synthetic card patch with bright left/right borders + centered white title band
        patch_bgr = np.zeros((80, 400, 3), dtype=np.uint8)
        patch_bgr[:, :8] = 240  # left card border
        patch_bgr[:, -8:] = 240  # right card border
        patch_bgr[20:42, 140:260] = 250  # centered title text
        trimmed = _extract_title_line(patch_bgr)
        # Borders must be excluded so width is tight around the 120px title (< 200px, not 400px)
        self.assertLess(trimmed.shape[1], 200)
        self.assertGreaterEqual(trimmed.shape[1], 100)

    def test_scanner_recognize_handles_empty_and_degenerate_crops(self):
        class _DummyOCR:
            def __call__(self, inp):
                class _R:
                    txts = ["ok"] * len(inp.img)
                    scores = [0.99] * len(inp.img)
                return _R()

        sc = FastBoardScanner(self.catalog, ocr=_DummyOCR(), icons=object(), recap=object())
        empty_res = sc._recognize([])
        self.assertEqual(list(empty_res.txts), [])
        bad_res = sc._recognize([np.zeros((0, 0, 3), np.uint8), np.zeros((2, 2, 3), np.uint8)])
        self.assertEqual(len(bad_res.txts), 2)
        self.assertEqual(len(bad_res.scores), 2)

    def test_stage5_carousel_noise_does_not_trigger_auto_new_match(self):
        prev_late = {"stage": "5-6", "level": 9, "gold": 4}
        # Mid/late frame with equipped item or active traits -> rejected immediately
        noisy_with_items = {
            "stage": None, "level": 1, "gold": None,
            "equipped_items": ["DA_GuinsoosRageblade"], "traits": [],
        }
        self.assertFalse(is_new_match_transition(prev_late, noisy_with_items))
        # Real explicit Stage 1-1 -> immediately True
        real_s1 = {"stage": "1-1", "level": 1, "gold": 0, "equipped_items": [], "traits": []}
        self.assertTrue(is_new_match_transition(prev_late, real_s1))

    def test_qt_app_single_frame_debounce_hover_capture_and_restart_persistence(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "active_match_state.json"
            win = QtApp(start_hotkeys=False)
            try:
                win._active_match_state_path = lambda: state_file
                # 1. Single stage=None level=1 frame at Stage 5-6 must NOT wipe locked comp!
                win.state.target_comp = "431004"
                win._match_peak_stage = (5, 6)
                win._match_peak_level = 9
                win.last_board_scan = {"stage": "5-6", "level": 9, "gold": 4}
                win._apply_board_scan(
                    {"stage": None, "level": 1, "gold": None, "traits": [], "equipped_items": [],
                     "inventory_items": [], "shop_units": [None] * 5, "recap_units": [], "elapsed_ms": 10},
                    self.catalog, restore=False, trigger="auto",
                )
                self.assertEqual(win.state.target_comp, "431004")
                self.assertEqual(win._pending_new_match_streak, 1)

                # 2. Hover-at-close anti-cheat fallback auto-captures owned augment & persists to disk
                now = time.monotonic()
                win._active_aug_session = {
                    "choices": ["DA_MoneyMonsoon", "DA_VerticalityIII", "DA_RadiantRascal"],
                    "stage": "4-2",
                    "last_hover_slot": 0, "last_hover_ts": now - 0.3,
                    "hover_slot": 0, "hover_started_ts": now - 0.8,
                    "last_stable_slot": 0, "last_stable_ts": now - 0.3,
                    "clicked_slot": None, "clicked_ts": 0.0, "click_locked": False,
                    "last_reroll_click_ts": 0.0,
                }
                win._apply_board_scan(
                    {"stage": "4-2", "level": 8, "gold": 25, "traits": [], "equipped_items": [],
                     "inventory_items": [], "shop_units": [None] * 5, "recap_units": [], "elapsed_ms": 10},
                    self.catalog, restore=False, trigger="auto",
                )
                self.assertIn("DA_MoneyMonsoon", win.owned_augments)
                self.assertIsNone(win._pending_aug_pick)
                self.assertTrue(state_file.is_file())

                # 3. Verify persistence restore logic reads back owned augments
                win.owned_augments = []
                win.state.augments = []
                with patch.dict(os.environ, {"QT_QPA_PLATFORM": "windows"}):
                    win._restore_active_match_state()
                self.assertEqual(win.owned_augments, ["DA_MoneyMonsoon"])

                # 4. Resetting match clears persisted state file
                win._reset_match_progress(reason="user_new_match")
                self.assertEqual(win.owned_augments, [])
                self.assertFalse(state_file.exists())

                # 4b. Stage 1 hard invariant automatically clears stale restored augments from a prior match
                win.owned_augments = ["DA_18_FOURcing"]
                win.unlocked_champions = {"DA_Taliyah19"}
                win._match_peak_stage = None
                win._apply_board_scan(
                    {"stage": "1-2", "level": 2, "gold": 0, "traits": [], "equipped_items": [],
                     "inventory_items": [], "shop_units": [None] * 5, "recap_units": [], "elapsed_ms": 10},
                    self.catalog, restore=False, trigger="auto",
                )
                self.assertEqual(win.owned_augments, [])
                self.assertEqual(win.unlocked_champions, set())

                # 5. Verify custom sorting goal switcher (win / top4 / placement) syncs & validates cleanly
                from tft_assistant.board_directions import recommend_directions
                from tft_assistant.qt_ui.dialogs import QtSettingsDialog

                empty_scan = {"stage": "1-3", "level": 3, "gold": 5, "traits": [], "equipped_items": [],
                              "inventory_items": [], "shop_units": [None] * 5, "recap_units": []}
                rec_win = recommend_directions(empty_scan, self.catalog, source="metatft", goal="win", limit=5)
                rec_top4 = recommend_directions(empty_scan, self.catalog, source="metatft", goal="top4", limit=5)
                rec_bal = recommend_directions(empty_scan, self.catalog, source="metatft", goal="placement", limit=5)
                # Equal-fit candidates in Stage 1 empty board must obey each chosen goal metric!
                self.assertGreaterEqual(rec_win["candidates"][0]["win_rate"], rec_win["candidates"][1]["win_rate"] - 1e-6)
                self.assertGreaterEqual(rec_top4["candidates"][0]["top4_rate"], rec_top4["candidates"][1]["top4_rate"] - 1e-6)
                self.assertLessEqual(rec_bal["candidates"][0]["avg_placement"], rec_bal["candidates"][1]["avg_placement"] + 1e-6)

                orig_goal = win.state.comp_goal
                try:
                    for g in ("win", "top4", "placement"):
                        win.set_comp_goal(g)
                        self.assertEqual(win.state.comp_goal, g)
                        self.assertEqual(win.quick_lookup.goal(), g)
                        self.assertEqual(win.quick_lookup_overlay.panel.goal(), g)
                    sdlg = QtSettingsDialog(win)
                    self.assertEqual(sdlg.goal_pref_switch.value(), "placement")
                    sdlg.close()
                finally:
                    win.set_comp_goal(orig_goal)

                # 6. Verify Hide-Modal rollback & Left-Pillar 2D auto-sync
                win.owned_augments = ["DA_TheDrop"]
                win._last_auto_aug_round = {
                    "picked": "DA_TheDrop", "choices": ["DA_ItsMeBaby", "DA_TheDrop"],
                    "stage": "4-2", "ts": time.monotonic() - 3.0, "via": "hover_at_close",
                }
                win._active_aug_session = None
                win._apply_board_scan(
                    {"stage": "4-2", "level": 8, "gold": 20, "traits": [], "equipped_items": [],
                     "inventory_items": [], "shop_units": [None] * 5, "recap_units": [],
                     "augment_choices": ["DA_ItsMeBaby", "DA_TheDropGold", "DA_PandorasItemsIIPlusPlus"],
                     "elapsed_ms": 10},
                    self.catalog, restore=False, trigger="auto",
                )
                self.assertNotIn("DA_TheDrop", win.owned_augments)

                # Pillar 2-frame confirmation recovers missed 2-1 augment and upgrades wrong-tier Drop -> Drop II
                win.owned_augments = ["DA_TheDrop"]
                win._pillar_confirm_votes.clear()
                win._user_removed_augments.clear()
                win._recent_modal_choices.clear()
                win._sync_pillar_augments(["DA_Renegade19_HighRolling", "DA_TheDropGold"], self.catalog)
                self.assertNotIn("DA_Renegade19_HighRolling", win.owned_augments)  # 1st frame only
                win._sync_pillar_augments(["DA_Renegade19_HighRolling", "DA_TheDropGold"], self.catalog)
                self.assertIn("DA_Renegade19_HighRolling", win.owned_augments)
                self.assertIn("DA_TheDropGold", win.owned_augments)
                self.assertNotIn("DA_TheDrop", win.owned_augments)

                # Pillar confirming another choice from the same hover_at_close round replaces it in-place (no double-record!)
                win.owned_augments = ["DA_StatsOnStats"]
                win._recent_modal_choices = {"DA_LatentForge", "DA_StatsOnStats", "DA_Omelas"}
                win._last_auto_aug_round = {
                    "picked": "DA_StatsOnStats",
                    "choices": ["DA_LatentForge", "DA_StatsOnStats", "DA_Omelas"],
                    "stage": "2-1",
                    "ts": time.monotonic(),
                    "via": "hover_at_close",
                }
                win._pillar_confirm_votes.clear()
                win._sync_pillar_augments(["DA_LatentForge"], self.catalog)
                self.assertEqual(win.owned_augments, ["DA_LatentForge"])

                # 7. Verify QtQuickAddAugmentDialog finds Mars-text augment via normal Chinese query '掷骰'
                from tft_assistant.qt_ui.dialogs import QtQuickAddAugmentDialog
                qd = QtQuickAddAugmentDialog(self.catalog, owned_ids=[])
                qd._refresh("掷骰")
                found_ids = [qd.list_widget.item(i).data(0x0100) for i in range(qd.list_widget.count())]
                self.assertIn("DA_Renegade19_HighRolling", found_ids)
                qd.close()
            finally:
                win.close()
                app.processEvents()

    def test_mars_text_high_rolling_and_punctuation_ocr_safety(self):
        # Mars-text '丶掷骰犭王人灬' OCR'd as '掷骰王人' must resolve cleanly and rank #1 at 2-1!
        aid, q = _resolve_augment_ocr_detailed("掷骰王人", 0.998, self.catalog)
        self.assertEqual(aid, "DA_Renegade19_HighRolling")
        self.assertEqual(q, 3)

        # Pure punctuation noise must never raise IndexError: list index out of range!
        for noise in ("·", "—", "|", "?!", "丶灬", "   "):
            res_id, res_q = _resolve_augment_ocr_detailed(noise, 0.95, self.catalog)
            self.assertIsNone(res_id)
            self.assertEqual(res_q, 0)

        cmp21 = compare_augments(
            self.catalog,
            ["DA_Renegade19_HighRolling", "DA_Omelas", "DA_ClearMind"],
            "2-1",
            None,
            bridge_academy=True,
        )
        self.assertEqual(cmp21["best"]["id"], "DA_Renegade19_HighRolling")

    def test_stage1_compact_mode_and_capped_shop_highlights(self):
        scan_s1 = {
            "stage": "1-3", "level": 3, "gold": 4,
            "traits": [], "equipped_items": [], "inventory_items": [],
            "inventory_components": {},
            "shop_units": ["DA_Sett19", "DA_Sett19", "DA_Taric19", "DA_Lillia19", "DA_Gnar19"],
            "recap_units": [],
        }
        opener = build_stage1_opener_guide(scan_s1, self.catalog)
        self.assertIsNotNone(opener)
        self.assertLessEqual(len(opener["shop_slots"]), 2)
        payload = build_overlay_payload(scan_s1, self.catalog)
        self.assertTrue(payload.get("stage1_compact"))

        # Stage 2-1 expands full recommendations automatically
        scan_s21 = {**scan_s1, "stage": "2-1"}
        payload21 = build_overlay_payload(scan_s21, self.catalog)
        self.assertFalse(payload21.get("stage1_compact"))
        self.assertFalse(payload21.get("is_stage1"))

        # Stage 1 expanded (force_list=True) still flags is_stage1=True so "+ 补录" stays hidden & "返回极简" renders
        payload_exp = build_overlay_payload(scan_s1, self.catalog, force_list=True)
        self.assertTrue(payload_exp.get("is_stage1"))
        self.assertFalse(payload_exp.get("stage1_compact"))

    def test_audit3_gold_cashout_hover_safety_pillar_dedup_and_stage5_artifact_hide(self):
        # 1) Dynamic pure-gold cashout card ("获得21金币") resolves & compares cleanly
        aid, q = _resolve_augment_ocr_detailed("获得21金币", 1.0, self.catalog)
        self.assertEqual(aid, "SYNTH_GOLD_21")
        self.assertEqual(q, 3)
        self.assertEqual(self.catalog.name(aid), "获得21金币")
        cmp32 = compare_augments(self.catalog, ["SYNTH_GOLD_21", "DA_Omelas", "DA_ClearMind"], "3-2", None)
        self.assertTrue(cmp32["complete"])
        gold_row = next(r for r in cmp32["choices"] if r["id"] == "SYNTH_GOLD_21")
        self.assertEqual(gold_row["name"], "获得21金币")
        self.assertIsNotNone(gold_row["score"])

        # 2) Stage 5+ locked comp with all core items complete auto-hides artifact_line
        from tft_assistant.comp_library import CompLibrary
        mt = CompLibrary(self.catalog, "metatft")
        det = mt.details("431001")
        core_items = []
        for g in det["gear"][:2]:
            for it in g["summary"][:3]:
                core_items.append(it["id"])
        scan_s5 = {
            "stage": "5-3", "level": 9, "gold": 30, "traits": [],
            "equipped_items": core_items + ["DA_Artifact_WitsEnd"],
            "inventory_items": [], "inventory_components": {},
            "shop_units": [None] * 5, "recap_units": [],
        }
        p_s5 = build_overlay_payload(scan_s5, self.catalog, target_comp="431001", library=mt)
        self.assertEqual(p_s5["missing_gear_line"], "核心装备已齐")
        self.assertIsNone(p_s5["artifact_line"])
        self.assertIn("补副C/功能装", p_s5["carousel_line"] or "")
        self.assertNotIn("主坦优先", p_s5["carousel_line"] or "")

        # 2b) Supplemental S19 Manager Emblem resolves & produces concrete breakpoint + holder advice, plus 4-augment chip display
        self.assertEqual(self.catalog.name("DA_Manager19_Emblem"), "经纪人纹章")
        scan_emb = {
            "stage": "4-3", "level": 8, "gold": 33, "traits": [],
            "equipped_items": ["DA_Bodyguard19_Emblem", "DA_Manager19_Emblem"],
            "inventory_items": [], "inventory_components": {},
            "shop_units": [None] * 5, "recap_units": [],
        }
        p_emb_lk = build_overlay_payload(
            scan_emb, self.catalog, target_comp="431031", library=mt,
            owned_augments=["DA_CalculatedLoss", "DA_SpreadingRootsPlus", "DA_SoulAwakening", "DA_19_PyramidScheme"],
        )
        self.assertIn("经纪人纹章", p_emb_lk["emblem_line"] or "")
        self.assertIn("护卫纹章", p_emb_lk["emblem_line"] or "")
        self.assertIn("直开", p_emb_lk["emblem_line"] or "")
        self.assertEqual(len(p_emb_lk["owned_augment_chips"]), 4)

        # 3) Deleted-card hover popup guard & pillar-over-hover dedup
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay

        app = QApplication.instance() or QApplication([])
        ov = QtAdviceOverlay(lambda: None, on_toggle_list=lambda _v: None, on_add_augment=lambda: None)
        try:
            s1_scan = {"stage": "1-3", "level": 3, "gold": 4, "traits": [], "equipped_items": [],
                       "inventory_items": [], "inventory_components": {}, "shop_units": [None] * 5, "recap_units": []}
            p1 = build_overlay_payload(s1_scan, self.catalog, force_list=True)
            ov.update_structured(p1, True, catalog=self.catalog)
            # Queue a hover on a child card, then force a full layout rebuild (destroying the card)
            first_card = ov.structured_layout.itemAt(2).widget()
            ov._card_hover(first_card, p1["default_detail"], True)
            p2 = build_overlay_payload({**s1_scan, "stage": "2-1"}, self.catalog)
            ov.update_structured(p2, True, catalog=self.catalog)
            # Pending hover was cleared; even a forced _fire_hover_popup call must never crash
            self.assertIsNone(ov._pending_hover)
            ov._fire_hover_popup()
        finally:
            ov.close_overlay()
            app.processEvents()

    def test_match7_shop_trailing_dots_and_hover_augment_slot_preservation(self):
        from tft_assistant.board_scanner import _resolve_shop_champion

        # 1) Trailing punctuation speckles on shop labels must still resolve exact champions
        self.assertEqual(_resolve_shop_champion("奈德丽.. .", self.catalog), "DA_Nidalee19")
        self.assertEqual(_resolve_shop_champion("努努和威朗普.·", self.catalog), "DA_Nunu19")
        self.assertEqual(_resolve_shop_champion("努努和威朗普.", self.catalog), "DA_Nunu19")
        self.assertEqual(_resolve_shop_champion("泽丽.", self.catalog), "DA_Zeri19")
        self.assertEqual(_resolve_shop_champion("烈娜塔·戈拉斯克", self.catalog), "DA_RenataGlasc19")

        # 2) Compact augment header avoids clipping '4-2' beside the '刷新中' pill
        aug_payload = build_overlay_payload(
            {
                "stage": "4-2", "level": 7, "gold": 50,
                "augment_choices": ["DA_GainGold", "DA_DuoQueue", "DA_ArcaneViktory"],
                "augment_comparison": compare_augments(
                    self.catalog, ["DA_GainGold", "DA_DuoQueue", "DA_ArcaneViktory"], "4-2", "431007",
                ),
            },
            self.catalog,
        )
        self.assertEqual(aug_payload["hud_badge"], "海克斯 4-2")

        # 3) Transient blank slot from hovering an enlarged augment card preserves prior confirmed ID
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        win = QtApp(start_hotkeys=False)
        try:
            win._apply_board_scan(
                {
                    "stage": "4-2", "level": 7, "gold": 60, "traits": [], "equipped_items": [],
                    "inventory_items": [], "shop_units": [None] * 5, "recap_units": [],
                    "augment_choices": ["DA_GainGold", "DA_DuoQueue", "DA_ArcaneViktory"],
                    "elapsed_ms": 10,
                },
                self.catalog, restore=False, trigger="auto",
            )
            self.assertEqual(win._active_aug_session["choices"], ["DA_GainGold", "DA_DuoQueue", "DA_ArcaneViktory"])
            # Next scan: slot 3 occluded by hover -> must keep DA_ArcaneViktory instead of reverting to ''
            win._apply_board_scan(
                {
                    "stage": "4-2", "level": 7, "gold": 60, "traits": [], "equipped_items": [],
                    "inventory_items": [], "shop_units": [None] * 5, "recap_units": [],
                    "augment_choices": ["DA_GainGold", "DA_DuoQueue", ""],
                    "elapsed_ms": 10,
                },
                self.catalog, restore=False, trigger="auto",
            )
            self.assertEqual(win._active_aug_session["choices"], ["DA_GainGold", "DA_DuoQueue", "DA_ArcaneViktory"])
        finally:
            win.close()
            app.processEvents()

    def test_substitute_item_deduction_utility_equivalence_and_stage1_solo_pve(self):
        from tft_assistant.comp_library import CompLibrary
        from tft_assistant.overlay_model import craftable_and_carousel

        # 1) Cross-role Armor Sunder equivalence: building 薄暮法袍 (Evenshroud) must deduct 最后的轻语 (Last Whisper)!
        fake_det = {
            "id": "test:sunder",
            "name": "物理测试阵",
            "provider": "TFT Academy",
            "gear": [
                {
                    "unit": {"id": "DA_Vayne19", "name": "薇恩"},
                    "primary": True,
                    "summary": [
                        {"id": "DA_InfinityEdge", "name": "无尽之刃", "components": []},
                        {"id": "DA_LastWhisper", "name": "最后的轻语", "components": []},
                        {"id": "DA_Bloodthirster", "name": "饮血剑", "components": []},
                    ],
                    "choices": [],
                },
                {
                    "unit": {"id": "DA_Braum19", "name": "布隆"},
                    "summary": [
                        {"id": "DA_WarmogsArmor", "name": "狂徒铠甲", "components": [{"id": "DA_Component_GiantsBelt"}]},
                        {"id": "DA_GargoyleStoneplate", "name": "石像鬼石板甲", "components": [{"id": "DA_Component_ChainVest"}]},
                    ],
                    "choices": [],
                },
            ],
        }
        base_scan = {"stage": "3-5", "level": 7, "gold": 30, "equipped_items": [], "inventory_items": [], "inventory_components": {}}
        g0 = craftable_and_carousel(base_scan, fake_det, self.catalog)
        self.assertIn("DA_LastWhisper", [m["id"] for m in g0["missing_items"]])
        self.assertIn("DA_Bloodthirster", [m["id"] for m in g0["missing_items"]])

        # Equipped 薄暮法袍 (tank sunder) + 正义之手 (sustain strict sub) -> BOTH 最后的轻语 & 饮血剑 are deducted!
        sub_scan = {**base_scan, "equipped_items": ["DA_Evenshroud", "DA_HandOfJustice"]}
        g1 = craftable_and_carousel(sub_scan, fake_det, self.catalog)
        missing_ids_1 = [m["id"] for m in g1["missing_items"]]
        self.assertNotIn("DA_LastWhisper", missing_ids_1)
        self.assertNotIn("DA_Bloodthirster", missing_ids_1)
        self.assertIn("DA_InfinityEdge", missing_ids_1)

        # Cross-role MR Shred & Burn equivalence: 离子火花 -> 虚空之杖, 日炎斗篷 -> 莫雷洛秘典
        ap_det = {
            "id": "test:ap_util",
            "name": "法系测试阵",
            "provider": "TFT Academy",
            "gear": [
                {
                    "unit": {"id": "DA_Mel19", "name": "梅尔"},
                    "primary": True,
                    "summary": [
                        {"id": "DA_SpearOfShojin", "name": "朔极之矛", "components": []},
                        {"id": "DA_VoidStaff", "name": "虚空之杖", "components": []},
                        {"id": "DA_Morellonomicon", "name": "莫雷洛秘典", "components": []},
                    ],
                    "choices": [],
                },
            ],
        }
        g_ap = craftable_and_carousel(
            {**base_scan, "equipped_items": ["DA_IonicSpark", "DA_SunfireCape"]},
            ap_det,
            self.catalog,
        )
        ap_missing = [m["id"] for m in g_ap["missing_items"]]
        self.assertNotIn("DA_VoidStaff", ap_missing)
        self.assertNotIn("DA_Morellonomicon", ap_missing)
        self.assertIn("DA_SpearOfShojin", ap_missing)

        # 2) Stage 1 PvE solo creep 1-cost interest hint (奥拉夫/塔里克/莉莉娅/凯南)
        s1_scan = {
            "stage": "1-3", "level": 3, "gold": 4,
            "traits": [], "equipped_items": [], "inventory_items": [], "inventory_components": {},
            "shop_units": ["DA_Olaf19", "DA_Zoe19", "DA_Gnar19", "DA_Varus19", "DA_Elise19"],
            "recap_units": [],
        }
        opener = build_stage1_opener_guide(s1_scan, self.catalog)
        self.assertIsNotNone(opener)
        self.assertIn("单刷吃利息", opener["banner_line"])
        olaf_slot = next((s for s in opener["shop_slots"] if s["id"] == "DA_Olaf19"), None)
        self.assertIsNotNone(olaf_slot)
        self.assertEqual(olaf_slot["tag"], "单刷吃利息")


if __name__ == "__main__":
    unittest.main()
