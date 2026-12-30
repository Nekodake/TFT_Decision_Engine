"""Unit tests for match history archive, raw OCR counters, CLI analyzer, i18n guards, and QtTimelineDialog."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tft_assistant.i18n import get_language, set_language, ui_text
from tft_assistant.match_history import (
    MatchHistoryStore,
    MatchSessionRecorder,
    compute_ocr_rates,
    summarize_history,
)
from tft_assistant.match_timeline import MatchTimeline


def _make_dir_result(cands: list[tuple[str, float, int, float]]):
    rows = [
        {"id": cid, "name": cid, "score": sc, "fit_pct": fp, "strength": st, "avg_placement": 4.2}
        for cid, sc, fp, st in cands
    ]
    return {
        "candidates": rows[:5],
        "deduped_ids": [r["id"] for r in rows],
        "by_id": {r["id"]: r for r in rows},
    }


def _make_aug_comp(stage: str, choices: list[tuple[str, str, float, str | None]], best_id: str):
    return {
        "stage": stage,
        "best": {"id": best_id},
        "choices": [
            {"id": aid, "rating": {"tier": tier}, "score": sc, "comp_delta": 0.25, "fit_tag": tag}
            for aid, tier, sc, tag in choices
        ],
    }


class MatchHistoryCoreTests(unittest.TestCase):
    def test_milestone_overwrite_post_rolldown_and_rank6_lock_capture(self):
        rec = MatchSessionRecorder(client_mode="tft", season=19, patch="19.2")
        # 1) Pre-rolldown 4-2 snapshot at 50g
        scan_pre = {
            "stage": "4-2", "level": 7, "gold": 50, "hp": 58, "in_combat": False,
            "equipped_items": ["DA_GuinsoosRageblade"], "inventory_components": {"DA_Component_BFSword": 3},
            "shop_units": ["DA_Yasuo19"], "recap_units": [{"id": "DA_Yasuo19"}],
        }
        dr_pre = _make_dir_result([
            ("c1", 70.0, 70, 0.8), ("c2", 68.0, 68, 0.7), ("c3", 66.0, 66, 0.6),
            ("c4", 64.0, 64, 0.5), ("c5", 62.0, 62, 0.5), ("c6", 59.0, 59, 0.9),
        ])
        rec.observe_scan(scan_pre, scan_pre, dr_pre)

        # 2) Post-rolldown 4-2 snapshot at 12g, Lv8 -> must overwrite milestone in-place
        scan_post = {
            "stage": "4-2", "level": 8, "gold": 12, "hp": 58, "in_combat": False,
            "equipped_items": ["DA_GuinsoosRageblade", "DA_InfinityEdge"],
            "inventory_components": {"DA_Component_BFSword": 1},
            "shop_units": ["DA_Yasuo19"], "recap_units": [{"id": "DA_Yasuo19"}],
        }
        rec.observe_scan(scan_post, scan_post, dr_pre)

        ms_42 = [e for e in rec.direction_events if e["kind"] == "milestone" and e["stage"] == "4-2"]
        self.assertEqual(len(ms_42), 1)
        self.assertEqual(ms_42[0]["lv"], 8)
        self.assertEqual(ms_42[0]["gold"], 12)
        self.assertEqual(ms_42[0]["eq"], 2)
        self.assertEqual(ms_42[0]["parts"], 1)

        # 3) Lock comp ranked #6 (outside Top-5) -> must still be captured from by_id with rank=6
        rec.observe_target_change("c6", "冷门阵容", "4-2", scan_post, dr_pre, excluded_comps={"c1"})
        self.assertEqual(rec.lock_rank, 6)
        lock_ev = next(e for e in rec.direction_events if e["kind"] == "lock")
        self.assertTrue(lock_ev["contested_pivot"])
        self.assertTrue(any(c["id"] == "c6" and c.get("rank") == 6 for c in lock_ev["top"]))

        # Compact record size check
        payload = rec.build_record(end_reason="auto_new_match")
        self.assertLess(len(json.dumps(payload, ensure_ascii=False)), 6000)

    def test_raw_ocr_counters_ignore_stabilizer_backfill_and_closed_recap(self):
        rec = MatchSessionRecorder(client_mode="tft")
        raw = {"stage": "3-2", "level": 6, "gold": 32, "hp": 74, "shop_units": ["DA_Yasuo19"], "recap_units": []}
        stab = {"stage": "3-2", "level": 6, "gold": 32, "hp": 74, "in_combat": False, "shop_units": ["DA_Yasuo19"]}
        rec.observe_scan(raw, stab)
        # Second frame: raw missing level/gold/hp, stabilized backfilled -> raw counters must NOT increment!
        raw_miss = {"stage": "3-2", "level": None, "gold": None, "hp": None, "shop_units": [], "recap_units": []}
        stab_fill = {"stage": "3-2", "level": 6, "gold": 32, "hp": 74, "in_combat": True, "shop_units": []}
        rec.observe_scan(raw_miss, stab_fill)

        rates = compute_ocr_rates(rec.ocr)
        self.assertEqual(rates["stage_rate"], 1.0)
        self.assertEqual(rates["level_rate"], 0.5)
        self.assertEqual(rates["recap_rate"], 0.0)
        # shop_ok only measures prep frames (1/1 = 1.0)
        self.assertEqual(rates["shop_rate"], 1.0)
        # overall_rate must NOT drop because recap panel is closed
        self.assertAlmostEqual(rates["overall_rate"], (1.0 + 0.5 + 0.5 + 0.5) / 4, places=3)

    def test_augment_reroll_merging_and_sync_rollback(self):
        rec = MatchSessionRecorder(client_mode="tft")
        rec.observe_augment_choices(
            _make_aug_comp("3-2", [("a1", "S", 4.5, "极配阵容"), ("a2", "A", 3.6, None), ("a3", "B", 2.2, None)], "a1"),
            stage="3-2", hp=70,
        )
        # Single-slot reroll replaces a1 -> a4 within the same 3-2 stage
        rec.observe_augment_choices(
            _make_aug_comp("3-2", [("a4", "S", 4.3, "补经济"), ("a2", "A", 3.6, None), ("a3", "B", 2.2, None)], "a4"),
            stage="3-2", hp=70,
        )
        self.assertEqual(len(rec.augment_rounds), 1)
        rnd = rec.augment_rounds[0]
        self.assertTrue(rnd["rerolled_recommended"])
        self.assertEqual(rnd["recommended"], "a4")

        rec.sync_owned_augments(["a2"])
        self.assertEqual(rnd["picked"], "a2")
        # User removes a2 -> picked rolls back cleanly
        rec.sync_owned_augments([])
        self.assertIsNone(rnd["picked"])

    def test_restart_continuity_and_econ_trait_bleed_annotation(self):
        rec = MatchSessionRecorder(match_id="m-keep-1", client_mode="tft", season=19, patch="19.2")
        td_traits = [{"id": "DA_TrueDamage19", "name": "真实伤害", "count": 3, "active": True}]
        for st, hp in (("2-1", 100), ("3-2", 72), ("4-2", 34)):
            sc = {"stage": st, "level": 6, "gold": 40, "hp": hp, "in_combat": False, "traits": td_traits}
            rec.observe_scan(sc, sc)
            rec.observe_scan(sc, sc)
        self.assertTrue(rec.has_meaningful_data())
        saved = rec.export_active_state()

        rec2 = MatchSessionRecorder()
        self.assertTrue(rec2.restore_active_state(saved))
        self.assertEqual(rec2.match_id, "m-keep-1")
        wb = rec2.compute_worst_bleed()
        self.assertIsNotNone(wb)
        self.assertEqual((wb["from_stage"], wb["to_stage"], wb["drop"]), ("3-2", "4-2", 38))
        self.assertTrue(wb["econ_trait_active"])

        # S19 Heartsteel is a combat/Bias trait rather than a loss-streak econ trait
        rec_hs = MatchSessionRecorder(match_id="m-hs-1", client_mode="tft", season=19, patch="19.2")
        hs_traits = [{"id": "DA_Heartsteel19", "name": "心之钢", "count": 3, "active": True}]
        for st, hp in (("2-1", 100), ("3-2", 72), ("4-2", 34)):
            sc = {"stage": st, "level": 6, "gold": 40, "hp": hp, "in_combat": False, "traits": hs_traits}
            rec_hs.observe_scan(sc, sc)
            rec_hs.observe_scan(sc, sc)
        wb_hs = rec_hs.compute_worst_bleed()
        self.assertIsNotNone(wb_hs)
        self.assertFalse(wb_hs["econ_trait_active"])

    def test_quality_floor_blocks_short_lobby_sessions(self):
        rec = MatchSessionRecorder(client_mode="tft")
        for _ in range(3):
            sc = {"stage": "1-2", "level": 2, "gold": 4, "hp": 100, "in_combat": False}
            rec.observe_scan(sc, sc)
        self.assertFalse(rec.has_meaningful_data())


class MatchHistoryStoreAndCLITests(unittest.TestCase):
    def test_store_dedup_cap_corrupt_tolerance_isolation_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "matches.jsonl"
            p.write_text("{bad json line\n", encoding="utf-8")
            store = MatchHistoryStore(p, max_matches=12)

            for i in range(15):
                cm = "jcc" if i % 3 == 0 else "tft"
                rec = MatchSessionRecorder(match_id=f"m{i}", client_mode=cm, season=19, patch="19.2")
                for st, hp in (("2-1", 100), ("3-2", 80), ("4-2", 55)):
                    sc = {"stage": st, "level": 7, "gold": 30, "hp": hp, "in_combat": False}
                    rec.observe_scan(sc, sc)
                    rec.observe_scan(sc, sc)
                rec.observe_augment_choices(
                    _make_aug_comp("2-1", [("aug_a", "S", 4.1, "经济"), ("aug_b", "A", 3.9, "战力"), ("aug_c", "D", 1.0, None)], "aug_a"),
                    stage="2-1", hp=100,
                )
                rec.sync_owned_augments(["aug_a" if i % 2 == 0 else "aug_b"])
                built = rec.build_record()
                built["summoner_name"] = "SHOULD_NOT_EXPORT"
                store.upsert(built)

            # Bounded to 12 matches
            all_rows = store.list_matches(limit=200)
            self.assertEqual(len(all_rows), 12)
            # Tag placement and verify upsert preserves it
            self.assertTrue(store.set_placement("m14", 2))
            self.assertTrue(store.set_placement("m13", 7))
            self.assertEqual(store.get_match("m14")["placement"], 2)
            self.assertTrue(store.set_excluded("m12", True))
            self.assertTrue(store.delete_match("m11"))

            # Export JSON & CSV allowlist check
            json_out = store.export_sanitized(Path(tmp) / "out.json", client_mode="tft", fmt="json")
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertNotIn("SHOULD_NOT_EXPORT", json_out.read_text(encoding="utf-8"))
            self.assertTrue(all(r["client_mode"] == "tft" for r in data["matches"]))

            csv_out = store.export_sanitized(Path(tmp) / "out.csv", client_mode="tft", fmt="csv")
            with csv_out.open("r", encoding="utf-8-sig") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), len(data["matches"]))

            # CLI smoke
            proc = subprocess.run(
                [sys.executable, str(Path("scripts") / "analyze_matches.py"), "--client", "tft", "--history", str(p), "--json"],
                capture_output=True, text=True, check=True,
            )
            cli_out = json.loads(proc.stdout)
            self.assertEqual(cli_out["client_mode"], "tft")
            self.assertIn("ocr_health", cli_out["summary"])

    def test_close_margin_trap_filter_excludes_forced_picks(self):
        rec_forced = MatchSessionRecorder(match_id="forced", client_mode="tft")
        for _ in range(5):
            sc = {"stage": "3-2", "level": 6, "gold": 30, "hp": 70, "in_combat": False}
            rec_forced.observe_scan(sc, sc)
        # Huge margin (4.5 vs 1.2 = 3.3 > 1.2): going 8th must NOT register as an augment trap clue!
        rec_forced.observe_augment_choices(
            _make_aug_comp("3-2", [("aug_s", "S", 4.5, "经济"), ("aug_d", "D", 1.2, None), ("aug_d2", "D", 0.5, None)], "aug_s"),
            stage="3-2", hp=70,
        )
        rec_forced.sync_owned_augments(["aug_s"])
        m = rec_forced.build_record()
        m["placement"] = 8
        sm = summarize_history([m], client_mode="tft")
        self.assertEqual(sm["clues"]["aug_trap_bot4"], [])

    def test_augment_unknown_stage_merges_by_round_slot_without_cross_round_collision(self):
        rec = MatchSessionRecorder(match_id="slot-dedup", client_mode="tft")
        for _ in range(5):
            sc = {"stage": "4-1", "level": 7, "gold": 40, "hp": 52, "in_combat": False}
            rec.observe_scan(sc, sc)
        # Replay real dimmed-modal sequence: 1-4 -> unknown (round 0) -> 3-1 -> unknown (round 2) -> 4-1
        r0 = _make_aug_comp("1-4", [("a1", "A", 3.0, None), ("a2", "A", 3.0, None), ("a3", "B", 2.0, None)], "a1")
        r1 = _make_aug_comp("3-1", [("b1", "S", 4.0, None), ("b2", "A", 3.0, None), ("b3", "A", 2.4, None)], "b1")
        r2 = _make_aug_comp("4-1", [("c1", "A", 3.55, "适配阵容"), ("c2", "A", 3.3, "适配阵容"), ("c3", "A", 3.0, None)], "c1")
        rec.observe_augment_choices(r0, stage="1-4", hp=100, owned_augments=[])
        rec.observe_augment_choices(r0, stage="unknown", hp=100, owned_augments=[])
        rec.sync_owned_augments(["a1"])
        rec.observe_augment_choices(r1, stage="3-1", hp=82, owned_augments=["a1"])
        rec.sync_owned_augments(["a1", "b1"])
        rec.observe_augment_choices(r2, stage="unknown", hp=41, owned_augments=["a1", "b1"])
        rec.observe_augment_choices(r2, stage="4-1", hp=41, owned_augments=["a1", "b1"])
        rec.sync_owned_augments(["a1", "b1", "c1"])

        self.assertEqual(len(rec.augment_rounds), 3)
        self.assertEqual([r["stage"] for r in rec.augment_rounds], ["1-4", "3-1", "4-1"])
        self.assertFalse(any(r["rerolled_recommended"] for r in rec.augment_rounds))

        # Legacy duplicate-picked records in stored JSONL must also collapse to 3 rounds / count=1
        legacy = rec.build_record()
        legacy["placement"] = 6
        dup_round = dict(legacy["augment_rounds"][2], stage="unknown")
        legacy["augment_rounds"].insert(1, dup_round)
        sm = summarize_history([legacy], client_mode="tft")
        self.assertEqual(sm["aug_rounds_total"], 3)
        self.assertEqual(dict(sm["clues"]["aug_trap_bot4"]), {"a1": 1, "b1": 1, "c1": 1})


class MatchAnalyticsI18nAndUITests(unittest.TestCase):
    def test_jcc_name_not_corrupted_to_spatula_in_tw_modes(self):
        orig = get_language()
        try:
            for lang in ("zh_TW", "zh_MY"):
                set_language(lang, persist=False)
                out = ui_text("云顶之弈 | 金铲铲之战 · 金铲铲推荐 · 复盘 · 名次后")
                self.assertNotIn("鍋鏟", out, lang)
                self.assertNotIn("锅铲", out, lang)
                if lang == "zh_TW":
                    self.assertIn("金鏟鏟之戰", out)
                    self.assertIn("金鏟鏟推薦", out)
                    self.assertIn("覆盤", out)
                    self.assertIn("名次後", out)
                else:
                    self.assertIn("金铲铲之战", out)
                    self.assertIn("金铲铲推荐", out)
            # Bare item name 金铲铲 still translates cleanly to TW item term
            set_language("zh_TW", persist=False)
            self.assertEqual(ui_text("金铲铲"), "鍋鏟")
        finally:
            set_language(orig, persist=False)

    def test_timeline_dialog_backwards_compat_tabs_and_i18n(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.dialogs import QtTimelineDialog

        _ = QApplication.instance() or QApplication([])
        tl = MatchTimeline()

        # 1) Backwards-compatible 1-arg call (no history store)
        dlg_legacy = QtTimelineDialog(tl)
        self.assertIsNone(dlg_legacy.tabs)
        dlg_legacy.close()

        # 2) Full 2-tab dialog auto-opens Tab 2 when Tab 1 is empty and history exists
        with tempfile.TemporaryDirectory() as tmp:
            store = MatchHistoryStore(Path(tmp) / "matches.jsonl")
            rec = MatchSessionRecorder(match_id="ui-m1", client_mode="tft", season=19, patch="19.2")
            for _ in range(5):
                sc = {"stage": "3-2", "level": 6, "gold": 40, "hp": 76, "in_combat": False}
                rec.observe_scan(sc, sc)
            rec.final_comp = "431005"
            rec.final_comp_name = "护卫 · 贾克斯"
            store.upsert(rec.build_record())

            orig = get_language()
            try:
                set_language("zh_CN", persist=False)
                class _StubCatalog:
                    def name(self, eid):
                        return {"DA_ThreeFourTime": "四分之三拍"}.get(eid, eid)

                rec_clue = MatchSessionRecorder(match_id="ui-m2", client_mode="tft", season=19, patch="19.2")
                for _ in range(5):
                    sc = {"stage": "2-1", "level": 3, "gold": 4, "hp": 100, "in_combat": False}
                    rec_clue.observe_scan(sc, sc)
                rec_clue.observe_augment_choices(
                    _make_aug_comp("2-1", [("DA_ThreeFourTime", "A", 3.0, None), ("a2", "A", 3.0, None)], "DA_ThreeFourTime"),
                    stage="2-1", hp=100,
                )
                rec_clue.sync_owned_augments(["DA_ThreeFourTime"])
                built_clue = rec_clue.build_record()
                built_clue["placement"] = 6
                store.upsert(built_clue)

                dlg = QtTimelineDialog(tl, history_store=store, client_mode="tft")
                dlg.analytics_tab._catalog_getter = lambda: _StubCatalog()
                dlg.analytics_tab._clues_expanded = True
                dlg.analytics_tab.refresh()
                from PySide6.QtWidgets import QLabel as _QL
                clue_texts = [lbl.text() for lbl in dlg.analytics_tab.findChildren(_QL)]
                self.assertTrue(any("四分之三拍×1" in t for t in clue_texts))
                self.assertFalse(any("DA_ThreeFourTime" in t for t in clue_texts))
                self.assertIsNotNone(dlg.tabs)
                self.assertEqual(dlg.tabs.currentIndex(), 1)
                self.assertEqual(dlg.tabs.tabText(0), "本局复盘")
                self.assertEqual(dlg.tabs.tabText(1), "历史战绩与诊断")

                # Placement update + 2-click delete
                dlg.analytics_tab._set_placement("ui-m1", 3)
                self.assertEqual(store.get_match("ui-m1")["placement"], 3)
                dlg.analytics_tab._delete_clicked("ui-m1")
                self.assertIsNotNone(store.get_match("ui-m1"))  # first click arms confirm
                dlg.analytics_tab._delete_clicked("ui-m1")
                self.assertIsNone(store.get_match("ui-m1"))  # second click deletes

                # Live i18n switch updates tab titles
                set_language("zh_TW", persist=False)
                dlg.refresh_i18n()
                self.assertEqual(dlg.tabs.tabText(0), "本局覆盤")
                self.assertIn("診斷", dlg.tabs.tabText(1))
                dlg.close()
            finally:
                set_language(orig, persist=False)


if __name__ == "__main__":
    unittest.main()
