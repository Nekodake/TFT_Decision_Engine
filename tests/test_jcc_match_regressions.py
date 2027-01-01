import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from tft_assistant import diagnostics
from tft_assistant.board_directions import BoardScanStabilizer
from tft_assistant.board_scanner import (
    FastBoardScanner, _find_player_hp_crops, _parse_trait, _read_shop_label, _text_crops,
)
from tft_assistant.data import DataStore
from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot, restore_cached_guides
from tft_assistant.overlay_model import (
    _infer_board_ids, _shop_highlight_slots, build_comp_unlock_hints,
    build_overlay_payload, build_sona_and_smeech_plan,
)
from tft_assistant.recap import RecapRecognizer
from tft_assistant.s19_mechanics import (
    SMEECH_ID, SONA_ID, compute_comp_smeech_helpers, evaluate_board_traits, load_s19_mechanics,
)
from tft_assistant.visual_attributes import pixel_box, read_recap_stars, scan_inventory, scan_unit_slots


class JccFrameRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = apply_jcc_snapshot(DataStore().load(), load_local_jcc_snapshot(19))
        cls.scanner = FastBoardScanner(cls.catalog)

    def test_trait_name_cleanup(self):
        for text, name, count in [
            ("主率", "主宰", 1), ("算者", "舞者", 1), ("合奏n", "合奏", 1),
            ("合奏V", "合奏", 1), ("2主唱/6", "主唱", 2),
        ]:
            row = _parse_trait(text, .93, self.catalog)
            self.assertEqual((row["name"], row["count"]), (name, count))
        self.assertIsNone(_parse_trait("未知V", .95, self.catalog))

    def test_shifted_breakpoints_retry_with_independent_count_badges(self):
        image = Image.new("RGB", (1280, 720))
        crops = {key: None for key in ("trait_0", "trait_1", "trait_2", "trait_3", "tcnt_0")}
        first = SimpleNamespace(txts=["°2/4/6", "3/5", "1/3/5/7", "护卫", "7"], scores=[.95]*5)
        for names, expected in [(["主唱", "合奏", "", "", "3"], [("主唱", 3), ("合奏", 1)]),
                                (["舞者", "", "", "", "2"], [("护卫", 1)])]:
            second = SimpleNamespace(txts=names, scores=[.95]*5)
            with patch("tft_assistant.board_scanner._trait_offset", return_value=.02), \
                    patch("tft_assistant.board_scanner._text_crops", return_value=crops), \
                    patch("tft_assistant.board_scanner._trait_crops", return_value=crops) as retry, \
                    patch.object(self.scanner, "_recognize", side_effect=[first, second]):
                result = self.scanner._read_text(image)
            self.assertEqual(retry.call_args.args[-1], 0)
            self.assertEqual([(r["name"], r["count"]) for r in result["traits"]], expected)

    def test_shop_confidence_requires_visible_card_and_specific_name(self):
        label = np.zeros((24, 60, 3), np.uint8)
        label[4:18, 5:13] = 220
        for raw, score, expected in [
            ("烟", .91, "DA_Jhin19"), ("烬", .50, "DA_Jhin19"), ("译丽：", .72, "DA_Zeri19"),
            ("荷尔。", .85, "DA_Rell19"), ("满尔", .84, "DA_Rell19"), ("史山奇", .576, "DA_Smeech19"),
            ("烟", .52, None), ("烬", .49, None), ("泽丽", .55, None), ("未知字", .56, None),
            ("1烬", .56, None), ("一", .56, None),
        ]:
            self.assertEqual(_read_shop_label(raw, score, label, self.catalog, "jcc"), expected, raw)
        for color in (0, 240):
            self.assertIsNone(_read_shop_label("烬", .55, np.full_like(label, color), self.catalog, "jcc"))
        self.assertIsNone(_read_shop_label("史山奇", .576, label, self.catalog, "tft"))

    def test_inventory_grid_recovers_both_neighbors_without_duplicates(self):
        image = Image.new("RGB", (1600, 1000))
        ImageDraw.Draw(image).rectangle((27, 234, 67, 274), outline="white", width=15)

        def identify(_, box):
            index = round(((box[1] + box[3]) / 2 - 204) / 50)
            if 0 <= index <= 2:
                return dict(status="matched", id=str(index), score=.91, margin=.35, bbox=box)
            return dict(status="unconfirmed", bbox=box)

        result = scan_inventory(image, SimpleNamespace(identify=identify), "jcc")
        self.assertEqual(result["items"], ["0", "1", "2"])

    def scan_frame(self, items=(), score=.84, margin=.25, **hud):
        image = Image.new("RGB", (1280, 720))
        text = dict(stage=None, traits=[], shop_units=[None]*5, hp=None, level=1, gold=1)
        text.update(hud)
        slots = [dict(location=loc, items=["DA_Component_Tear"]) for loc in ("board", "bench")]
        inv = dict(items=items, evidence=[dict(id=i, score=score, margin=margin) for i in items])
        with patch.object(self.scanner, "_read_text", return_value=text), \
                patch("tft_assistant.board_scanner.scan_unit_slots", return_value=slots), \
                patch("tft_assistant.board_scanner.scan_inventory", return_value=inv), \
                patch.object(self.scanner.recap, "read", return_value={"rows": []}):
            return self.scanner.scan(image)

    def test_opener_emblem_evidence(self):
        emblem = "DA_Mosher19_Emblem"
        for n, score, margin, keep in [(1, .84, .25, 1), (1, .839, .3, 0), (1, .86, .24, 0), (2, .83, .12, 2)]:
            scan = self.scan_frame([emblem]*n, score, margin, stage="1-2", gold=None)
            self.assertEqual(scan["inventory_items"], [emblem]*keep)

    def test_menu_hud_and_equipment_require_gameplay_evidence(self):
        scan = self.scan_frame()
        for key in ("level", "gold", "equipped_items", "bench_equipped_items"):
            self.assertFalse(scan[key])
        for hud in (dict(stage="2-1"), dict(hp=100), dict(shop_units=["DA_Jhin19"]),
                    dict(traits=[{"name": "主唱", "count": 2, "active": True}])):
            scan = self.scan_frame(**hud)
            self.assertEqual((scan["level"], scan["gold"]), (1, 1))
            self.assertTrue(scan["equipped_items"] and scan["bench_equipped_items"])

    def test_single_star_with_lower_glare_and_small_fragment(self):
        image = Image.new("RGB", (100, 130))
        draw = ImageDraw.Draw(image)
        for box in [(41, 22, 59, 40), (16, 30, 26, 39), (70, 33, 81, 43)]:
            draw.rectangle(box, fill=(190, 210, 250))
        self.assertEqual(read_recap_stars(image, [0, 36, 100, 90], client_mode="jcc"), 1)

    def test_multi_star_badges_during_row_motion(self):
        for stars, centers, color in [(2, [34, 66], (190, 210, 250)), (3, [20, 50, 80], (255, 190, 55))]:
            image = Image.new("RGB", (100, 130))
            draw = ImageDraw.Draw(image)
            for x in centers:
                draw.rectangle((x-6, 32, x+6, 42), fill=color)
            self.assertEqual(read_recap_stars(image, [0, 36, 100, 90], client_mode="jcc"), stars)

    def test_two_top_stars_with_widened_right_badge_and_lower_glare(self):
        image = Image.new("RGB", (55, 90))
        draw = ImageDraw.Draw(image)
        for box in [(13, 14, 22, 23), (27, 15, 42, 22), (5, 19, 11, 23)]:
            draw.rectangle(box, fill=(190, 210, 250))
        self.assertEqual(read_recap_stars(image, [0, 20, 55, 55], client_mode="jcc"), 2)

    def test_cached_guides_recompute_counts_and_preserve_error(self):
        snap = {"diagnostics": {"guides_error": "timeout", "guides_total": 0}}
        restore_cached_guides(snap, {"comps": [{"position_units": ["a"]}, {"early_units": ["b"]}]})
        self.assertEqual(snap["diagnostics"], dict(guides_error="timeout", guides_source="cached",
                                                 guides_total=2, guides_with_positions=1, guides_with_early=1))


class RecognitionTests(unittest.TestCase):
    def test_top_badge_layouts_and_clipped_last_portrait(self):
        silver = (193, 215, 255)
        for expected, color, centers in [
            (1, (184, 108, 65), [27]), (1, silver, [27]),
            (2, silver, [18, 35]), (3, (255, 194, 54), [11, 27, 44]),
            (None, silver, [18]), (None, silver, []),
        ]:
            with self.subTest(centers=centers):
                im = Image.new("RGB", (55, 80))
                draw = ImageDraw.Draw(im)
                for x in centers:
                    draw.polygon([(x, 13), (x+2, 16), (x+6, 17), (x+4, 20), (x+4, 23),
                                  (x, 22), (x-4, 23), (x-4, 20), (x-6, 17), (x-2, 16)], color)
                box = [0, 20, 55, 43]
                self.assertEqual(read_recap_stars(im, box, client_mode="jcc"), expected)
                self.assertIsNone(read_recap_stars(im, box))

    def test_recap_source_and_vayne_highlight(self):
        im = Image.new("RGB", (55, 80))
        for x in (18, 35):
            ImageDraw.Draw(im).ellipse((x-5, 13, x+5, 23), fill=(195, 216, 255))
        ImageDraw.Draw(im).rectangle((0, 19, 10, 26), fill=(180, 190, 230))
        recognizer = RecapRecognizer.__new__(RecapRecognizer)
        recognizer.client_mode = "jcc"
        recognizer.catalog = SimpleNamespace(season=19, snapshot="test", name=str)
        uid = "DA_Vayne19"
        box = [0, 20, 55, 55]
        row = {"id": uid, "bbox": box, "status": "matched"}
        with patch("tft_assistant.recap.portrait_rows", return_value=([box], None)), \
                patch.object(recognizer, "match", return_value=row):
            rows = recognizer.read(im)["rows"]
        self.assertEqual(rows[0]["stars_source"], "统计头像上方星标")
        self.assertEqual(rows[0]["stars"], 2)
        scan = {"shop_units": [uid], "recap_units": rows}
        self.assertEqual(_shop_highlight_slots(scan, [uid], [], recognizer.catalog), [])

    def test_split_bars_merge_across_interleaved_units_with_width_limit(self):
        icons = SimpleNamespace(catalog=SimpleNamespace(pack={"client_mode": "jcc"}),
                                identify=lambda *_: {"status": "unconfirmed"})
        frame = np.zeros((1000, 1600, 3), dtype=np.uint8)
        for x, y, w in [(400, 300, 15), (700, 300, 60), (455, 303, 15), (785, 303, 20),
                        (535, 500, 18), (500, 503, 24)]:
            frame[y:y+4, x:x+w] = (90, 220, 95)
        im = Image.fromarray(frame)
        bars = [pixel_box(s["healthbar"], im) for s in scan_unit_slots(im, icons)]
        self.assertEqual(len(bars), 4)
        self.assertEqual([(b[0], b[2]) for b in bars], [(400, 470), (700, 760), (785, 805), (500, 553)])

    def test_dim_hp_rail_abstains_and_bright_player_is_readable(self):
        frame = np.zeros((1000, 1600, 3), dtype=np.uint8)
        frame[180:200, 1484:1516] = 98
        self.assertEqual(_find_player_hp_crops(Image.fromarray(frame), "jcc"), [])
        frame[240:260, 1484:1516] = 240
        crops = _find_player_hp_crops(Image.fromarray(frame), "jcc")
        self.assertEqual(len(crops), 1)
        self.assertEqual(crops[0].max(), 240)

    def test_gold_crop_excludes_bezel_and_sparkle(self):
        frame = np.zeros((1440, 2560, 3), dtype=np.uint8)
        frame[1176:1194, 1394:1416] = 208
        frame[1159:1167, 1420:1426] = 255
        frame[1170:1208, 1440:1470] = 255
        crop = _text_crops(Image.fromarray(frame), client_mode="jcc")["gold"]
        self.assertEqual(crop.max(), 208)


class TrackingTests(unittest.TestCase):
    def test_partial_board_does_not_count_as_clean_prep(self):
        items = ["DA_WarmogsArmor", "DA_Artifact_MogulsMail", "DA_GargoyleStoneplate", "DA_SpearOfShojin"]
        for flag in (None, "has_reforger", "has_salvager", "gwen_salvage_encounter"):
            stab = BoardScanStabilizer()
            stab.stabilize(dict(stage="4-1", equipped_items=items), now_ts=1)
            for t in (2, 3):
                scan = dict(stage=f"4-{t}", equipped_items=items[-1:], prep_confirmed=True)
                if flag:
                    scan[flag] = True
                result = stab.stabilize(scan, now_ts=t)
            self.assertCountEqual(result["equipped_items"], items[-1:] if flag else items)

    def test_radiant_sibling_preserves_location_and_real_second_copy(self):
        normal = "DA_GargoyleStoneplate"
        radiant = normal + "_Radiant"
        stab = BoardScanStabilizer()
        stab.stabilize(dict(equipped_items=[radiant]), now_ts=1)
        result = stab.stabilize(dict(equipped_items=[normal]), now_ts=2)
        self.assertEqual(result["equipped_items"], [radiant])
        result = stab.stabilize(dict(equipped_items=[], bench_equipped_items=[normal]), now_ts=3)
        self.assertEqual(result["bench_equipped_items"], [radiant])
        self.assertEqual(result["equipped_items"], [])
        result = stab.stabilize(dict(equipped_items=[radiant, normal]), now_ts=4)
        self.assertCountEqual(result["equipped_items"], [radiant, normal])

    def test_shop_last_one_or_two_and_rollback(self):
        from tft_assistant.qt_ui.app import QtApp
        for count in (1, 2):
            tracker = SimpleNamespace(match_bought_counts={"a": 2}, inferred_unit_stars={})
            track = lambda cards: QtApp._track_match_shop_purchases(tracker, cards, [True]*5)
            cards = ["a", "b"][:count] + [None]*(5-count)
            track(cards)
            self.assertTrue(track([None]*5))
            self.assertEqual(tracker.inferred_unit_stars, {"a": 2})
            track([None]*5)
            self.assertEqual(sum(tracker.match_bought_counts.values()), 2+count)
            track(cards)
            self.assertEqual(tracker.match_bought_counts, {"a": 2})
            self.assertEqual(tracker.inferred_unit_stars, {})

    def test_shop_modal_roll_and_last_card_after_four_purchases(self):
        from tft_assistant.qt_ui.app import QtApp
        tracker = SimpleNamespace(match_bought_counts={}, inferred_unit_stars={})
        track = lambda cards: QtApp._track_match_shop_purchases(tracker, cards)
        track(list("abcde"))
        track([None]*5)
        track(list("fghij"))
        self.assertFalse(tracker.match_bought_counts)
        for n in range(1, 6):
            track([None]*n + list("fghij")[n:])
        self.assertEqual(tracker.match_bought_counts, dict.fromkeys("fghij", 1))

    def test_duplicate_last_cards_can_reappear_independently(self):
        from tft_assistant.qt_ui.app import QtApp
        tracker = SimpleNamespace(match_bought_counts={"a": 2}, inferred_unit_stars={})
        for cards, stars in [(["a", "a"], {}), ([None, None], {"a": 2}),
                             (["a", None], {"a": 2}), (["a", "a"], {})]:
            QtApp._track_match_shop_purchases(tracker, cards + [None]*3)
            self.assertEqual(tracker.inferred_unit_stars, stars)

    def test_gold_jump_requires_consecutive_observations_and_reset(self):
        stab = BoardScanStabilizer()
        def read(value, stage="6-1"):
            return stab.stabilize({"gold": value, "stage": stage}).get("gold")
        self.assertEqual([read(v) for v in (35, 357, None, 357, 100, 115)], [35, 35, 35, 35, 35, 115])
        stab.reset()
        self.assertIsNone(read(134, "2-1"))
        self.assertEqual(read(13, "2-1"), 13)
        self.assertEqual(read(73, "2-2"), 73)
        self.assertEqual(read(81, "2-3"), 73)
        self.assertEqual(read(82, "2-3"), 82)
        self.assertEqual(read(92, "2-4"), 92)
        stab.reset()
        self.assertIsNone(read(90, "1-4"))

    def test_augment_hp_and_match_id_on_start_reset_and_restore(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.app import QtApp
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            log = diagnostics.DiagnosticLog(Path(folder))
            path = Path(folder) / "active_match_state.json"
            with patch.object(diagnostics, "_current", log), patch.object(QtApp, "_active_match_state_path", return_value=path):
                win = QtApp(start_hotkeys=False)
                try:
                    initial = log.match_id
                    self.assertEqual(win.match_recorder.match_id, initial)
                    with patch.object(win, "save_strategy"):
                        win._reset_match_progress()
                    self.assertNotEqual(log.match_id, initial)
                    win.scan_stabilizer.stabilize({"stage": "4-1", "hp": 73})
                    scan = {"stage": "4-2", "hp": 28, "augment_choices": ["DA_MoneyMonsoon"]}
                    with patch.object(win.match_recorder, "observe_augment_choices") as record:
                        win._apply_board_scan(scan, win.catalog, restore=False, trigger="auto")
                        self.assertEqual(record.call_args.kwargs["hp"], 73)
                    win.owned_augments = ["DA_MoneyMonsoon"]
                    win._save_active_match_state()
                    saved = json.loads(path.read_text(encoding="utf-8"))["match_recorder"]["match_id"]
                    log.handler.flush()
                    events = (Path(folder) / "global.jsonl").read_text(encoding="utf-8").splitlines()
                    self.assertEqual(json.loads(events[-1])["match"], saved)
                    log.new_match("restart")
                    win._restore_active_match_state()
                    self.assertEqual(log.match_id, saved)
                finally:
                    win.close()
                    log.close()

    def test_switch_auto_augment_blocks_pillar_resurrection_and_enforces_3_cap(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.overlay_model import pacing_advice

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "active_match_state.json"
            with patch.object(QtApp, "_active_match_state_path", return_value=path):
                win = QtApp(start_hotkeys=False)
                try:
                    win.last_board_scan = {"stage": "4-5", "level": 8}
                    win.owned_augments = ["DA_BandOfThieves", "DA_TradeSectorPlus", "DA_CommerceCore"]
                    win._recent_modal_choices = {"DA_MadScience", "DA_SweetTreats", "DA_CommerceCore"}
                    win._last_auto_aug_round = {
                        "picked": "DA_CommerceCore",
                        "choices": ["DA_MadScience", "DA_SweetTreats", "DA_CommerceCore"],
                        "via": "pillar",
                    }
                    # User manually corrects 4-2 augment from CommerceCore -> MadScience
                    win.switch_auto_augment("DA_CommerceCore", "DA_MadScience")
                    self.assertEqual(win.owned_augments, ["DA_BandOfThieves", "DA_TradeSectorPlus", "DA_MadScience"])
                    self.assertIn("DA_CommerceCore", win._user_removed_augments)
                    # Subsequent pillar sync seeing CommerceCore or SweetTreats must NEVER resurrect it or exceed 3 augments!
                    for _ in range(3):
                        win._sync_pillar_augments(["DA_BandOfThieves", "DA_TradeSectorPlus", "DA_CommerceCore", "DA_SweetTreats"], win.catalog, in_combat=False)
                    self.assertEqual(win.owned_augments, ["DA_BandOfThieves", "DA_TradeSectorPlus", "DA_MadScience"])
                finally:
                    win.close()

        hs_tip = pacing_advice("5-3", 10, 5, guide_title="琴女·3心钢95（瑟提奎桑提+琴女心钢天选）", units=["DA_Sona19"])
        self.assertIn("心之钢天选", hs_tip)
        self.assertNotIn("客串优先K/DA", hs_tip)
        kda_tip = pacing_advice("5-3", 10, 5, guide_title="琴女17", units=["DA_Sona19"])
        self.assertIn("客串优先K/DA", kda_tip)
        app.processEvents()


class RosterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = apply_jcc_snapshot(DataStore().load(), load_local_jcc_snapshot(19))

    def test_transition_hints_expire_by_stage_or_level(self):
        final, early, mid = "DA_Kayle19", "DA_Evelynn19", "DA_Alistar19"
        board = {"early_units": [early, mid, final], "mid_units": [{"id": mid}]}
        for stage, level, expected in [
            (None, None, {final, early, mid}), ("3-1", 5, {final, mid}), ("2-6", 6, {final, mid}),
            ("4-1", 7, {final}), ("3-5", 8, {final}),
        ]:
            hints = build_comp_unlock_hints([{"id": final}], self.catalog, early_board=board, stage=stage, level=level)
            self.assertEqual({h["id"] for h in hints}, expected)

    def test_overflow_partial_and_absent_trait_evidence(self):
        uid = "DA_TwistedFate19"
        trait = load_s19_mechanics()["champions"][uid]["traits"][0]
        with patch("tft_assistant.overlay_model.infer_board_units_from_traits",
                   return_value={"mode": "exact", "inferred": ["DA_Mel19"]}):
            for ids, keep in [([trait], True), (["DA_Collab19"], False), (list("abcdefgh"), True)]:
                scan = {"recap_units": [{"id": uid}], "traits": [{"id": t} for t in ids]}
                self.assertEqual(uid in _infer_board_ids(scan), keep)

    def test_minimal_helper_search_and_constraints(self):
        traits = {str(n): {"min_units": 1, "counts_for_smeech": True} for n in range(9)}
        traits["8"]["min_units"] = 2
        traits["ignored"] = {"min_units": 1, "counts_for_smeech": False}
        champions = {"base": {"traits": list(traits)[:8] + ["ignored"]}}
        for uid, cost in [("a", 1), ("b", 2), ("c", 3), ("d", 5), ("expensive", 6),
                          ("locked", 1), (SONA_ID, 1), (SMEECH_ID, 1)]:
            champions[uid] = {"cost": cost, "traits": ["8"], "unlock": uid == "locked"}
        mech = {"champions": champions, "traits": traits}
        roster = ["base", SMEECH_ID]
        self.assertIsNone(compute_comp_smeech_helpers(roster, mechanics=mech, max_add=1)["needed"])
        result = compute_comp_smeech_helpers(roster, mechanics=mech)
        self.assertEqual(result, {"needed": 2, "options": [("a", "b"), ("a", "c"), ("b", "c")]})
        self.assertEqual(compute_comp_smeech_helpers(roster+["a"], mechanics=mech)["options"],
                         [("b",), ("c",), ("d",)])
        self.assertEqual(compute_comp_smeech_helpers(roster+["a", "b"], mechanics=mech),
                         {"needed": 0, "options": []})

    def test_kami_helpers_at_levels_eight_and_nine_and_after_unlock(self):
        helpers = ["DA_Kayn19", "DA_Yone19"]
        for stage, level in [("4-6", 8), ("5-3", 9), ("5-7", 9)]:
            scan = {"stage": stage, "level": level, "shop_units": helpers}
            payload = build_overlay_payload(scan, self.catalog, source="metatft", target_comp="jcc_161")
            self.assertNotIn("可酷伯", payload["unlock_line"] or "")
            self.assertNotIn("史密奇", payload["unlock_line"] or "")
            self.assertTrue(payload["smeech_live"]["show_on_card"])
            self.assertIn("凯隐(1费)/永恩(4费)", payload["smeech_live"]["summary"])
            for uid in helpers:
                style, tag = payload["smeech_live"]["shop_tags"][uid]
                self.assertEqual(style, "smeech_key")
                self.assertTrue(tag.startswith("🔓 解史密奇"))
            self.assertEqual([s["id"] for s in payload["shop_highlight_slots"]], helpers)
        scan["unlocked_units"] = [SMEECH_ID]
        payload = build_overlay_payload(scan, self.catalog, source="metatft", target_comp="jcc_161")
        self.assertTrue(payload["smeech_live"]["unlocked"])
        self.assertFalse(payload["smeech_live"]["show_on_card"])
        self.assertFalse(payload["smeech_live"]["shop_tags"])
        self.assertFalse(payload["shop_highlight_slots"])

    def test_helper_timing_ownership_live_gain_and_snapshot(self):
        kayn, yone = "DA_Kayn19", "DA_Yone19"
        roster = [SMEECH_ID, "DA_TwistedFate19", "DA_Mel19", "DA_Yorick19", "DA_Vayne19",
                  "DA_Viego19", "DA_Galio19", "DA_Swain19", "DA_Olaf19"]
        scan = {"stage": "3-2", "level": 6, "shop_units": [kayn, yone]}

        def plan(**kwargs):
            return build_sona_and_smeech_plan(scan, {"name": "卡密95"}, [{"id": u} for u in roster],
                                              self.catalog, **kwargs)[1]

        self.assertNotIn(kayn, plan()["shop_tags"])
        self.assertIn(kayn, plan(phase_override="smeech")["shop_tags"])
        scan["level"] = 7
        self.assertNotIn(kayn, plan(board_ids={kayn})["shop_tags"])
        self.assertIn(yone, plan(board_ids={kayn})["shop_tags"])
        self.assertNotIn("卡密95", plan(smeech_snapshot_units=roster[1:])["summary"])
        scan.update(level=9, recap_units=[{"id": u} for u in roster[1:]])
        self.assertIn("+2羁绊", plan()["shop_tags"][kayn][1])
        scan["recap_units"].append({"id": kayn})
        self.assertGreaterEqual(plan()["count"], 9)
        self.assertEqual(plan()["shop_tags"], {})

    def test_augment_suffix_and_tier1_resolution_avoids_big_grab_bag(self):
        from tft_assistant.board_scanner import _resolve_augment_ocr_detailed
        # '蘑菇大礼包' (in-game name) must resolve to DA_BundleOShrooms ('蘑菇大礼包 II'), never DA_BigGrabBag ('大百宝袋').
        self.assertEqual(self.catalog.resolve("蘑菇大礼包", "augments"), "DA_BundleOShrooms")
        self.assertEqual(_resolve_augment_ocr_detailed("蘑菇大礼包", 0.95, self.catalog)[0], "DA_BundleOShrooms")
        self.assertEqual(_resolve_augment_ocr_detailed("大百宝袋", 0.95, self.catalog)[0], "DA_BigGrabBag")
        self.assertEqual(_resolve_augment_ocr_detailed("大禮包", 0.95, self.catalog)[0], "DA_BigGrabBag")
        # Unique '+' suffix augments and explicit Tier-I Roman suffixes ('拥抱Ⅰ', '纵深Ⅰ', 'DropⅠ') must resolve cleanly.
        self.assertEqual(self.catalog.resolve("暴击符文", "augments"), "DA_CritQuintessence")
        self.assertEqual(self.catalog.resolve("手气不错", "augments"), "DA_FeelingLucky")
        self.assertEqual(_resolve_augment_ocr_detailed("拥抱Ⅰ", 0.84, self.catalog)[0], "DA_GroupHugI")
        self.assertEqual(_resolve_augment_ocr_detailed("拥抱 II", 0.92, self.catalog)[0], "DA_GroupHugII")
        self.assertEqual(_resolve_augment_ocr_detailed("纵深Ⅰ", 0.90, self.catalog)[0], "DA_VerticalityI")
        self.assertEqual(_resolve_augment_ocr_detailed("DropⅠ", 0.90, self.catalog)[0], "DA_TheDrop")
        self.assertEqual(_resolve_augment_ocr_detailed("盲盒Ⅰ", 0.90, self.catalog)[0], "DA_VIPAccess")

    def test_sona_collab_local_test_route_button_and_custom_overlay_isolation(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QPushButton
        from tft_assistant.s19_mechanics import SONA_TEST_ROUTE_BY_GROUP, recommended_sona_test_comp_id
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog

        # All 40 official collab pools map cleanly to one of the 5 custom:sona_* test comp IDs.
        self.assertEqual(set(SONA_TEST_ROUTE_BY_GROUP.keys()), set(range(1, 41)))
        self.assertEqual(recommended_sona_test_comp_id(14), "custom:sona_ionic7")
        self.assertEqual(recommended_sona_test_comp_id(21), "custom:sona_pentakill7")
        self.assertEqual(recommended_sona_test_comp_id(1), "custom:sona_truedamage5")
        self.assertEqual(recommended_sona_test_comp_id(30), "custom:sona_heartsteel95")
        self.assertEqual(recommended_sona_test_comp_id(19), "custom:sona_kda_smeech17")

        app = QApplication.instance() or QApplication([])
        captured = []

        # 1. Ordinary user (no local custom:sona_*): secondary test button must NOT appear.
        with patch("tft_assistant.qt_ui.s19_tools.load_custom_comps", return_value=[]):
            dlg = QtS19ToolsDialog(
                self.catalog,
                on_activate_sona_plan=lambda u, g, cid=None: captured.append((u, g, cid)),
                initial_tab="collab",
            )
            dlg._select_collab_group(14)
            btn_texts = [b.text() for b in dlg.findChildren(QPushButton)]
            self.assertIn("★ 一键锁琴女并同步悬浮窗", btn_texts)
            self.assertFalse(any("测试锁阵" in t for t in btn_texts))
            dlg.close()

        # 2. Local tester with custom:sona_ionic7: both normal Sona 17 and test button appear; clicking test locks custom ID.
        fake_custom = [{
            "id": "custom:sona_ionic7",
            "season": 19,
            "name": "琴女·7离子95（踢伊莉丝上努努）",
            "tempo_note": "适用合奏池 #14/#18/#31/#37",
            "units": ["DA_Shyvana19", "DA_Nunu19", "DA_Leona19", "DA_Annie19", "DA_Briar19", "DA_Gwen19", "DA_Lux19", "DA_Aurora19", "DA_Jinx19", "DA_Sona19"],
            "early_units": [
                {"id": "DA_Elise19", "board_index": 1, "stars": 2, "items": []},
                {"id": "DA_Yunara19", "board_index": 26, "stars": 2, "items": []},
            ],
        }]
        with patch("tft_assistant.qt_ui.s19_tools.load_custom_comps", return_value=fake_custom):
            dlg2 = QtS19ToolsDialog(
                self.catalog,
                on_activate_sona_plan=lambda u, g, cid=None: captured.append((u, g, cid)),
                initial_tab="collab",
            )
            dlg2._select_collab_group(14)
            test_btns = [b for b in dlg2.findChildren(QPushButton) if b.text().startswith("测试锁阵：")]
            self.assertEqual(len(test_btns), 1)
            self.assertEqual(test_btns[0].text(), "测试锁阵：7离子95")
            test_btns[0].click()
            self.assertEqual(captured[-1][1], 14)
            self.assertEqual(captured[-1][2], "custom:sona_ionic7")
            dlg2.close()

        # 3. Locking a non-Smeech custom Sona comp preserves its own 6/8-level boards and does not force Smeech-17 4-phase override.
        fake_custom[0]["early_units"] = [
            {"id": "DA_Elise19", "board_index": 1, "stars": 2, "items": []},
            {"id": "DA_Gragas19", "board_index": 2, "stars": 2, "items": []},
            {"id": "DA_Taric19", "board_index": 4, "stars": 2, "items": []},
            {"id": "DA_Briar19", "board_index": 5, "stars": 2, "items": []},
            {"id": "DA_Lux19", "board_index": 21, "stars": 2, "items": []},
            {"id": "DA_Yunara19", "board_index": 26, "stars": 2, "items": []},
        ]
        fake_custom[0]["mid_units"] = [
            {"id": "DA_Annie19", "board_index": 1, "stars": 2, "items": []},
            {"id": "DA_Shyvana19", "board_index": 2, "stars": 2, "items": []},
            {"id": "DA_Leona19", "board_index": 4, "stars": 2, "items": []},
            {"id": "DA_Briar19", "board_index": 5, "stars": 2, "items": []},
            {"id": "DA_Gwen19", "board_index": 8, "stars": 2, "items": []},
            {"id": "DA_Lux19", "board_index": 21, "stars": 2, "items": []},
            {"id": "DA_Aurora19", "board_index": 22, "stars": 2, "items": []},
            {"id": "DA_Jinx19", "board_index": 26, "stars": 2, "items": []},
        ]
        with patch("tft_assistant.lookup.load_custom_comps", return_value=fake_custom), patch(
            "tft_assistant.overlay_model.load_custom_comps", return_value=fake_custom
        ), patch("tft_assistant.comp_library.load_custom_comps", return_value=fake_custom):
            p_lv6 = build_overlay_payload(
                {"stage": "3-2", "level": 6, "recap_units": [{"id": "DA_Yunara19"}]},
                self.catalog,
                target_comp="custom:sona_ionic7",
                collab_units=["DA_Elise19", "DA_Gnar19", "DA_Jinx19"],
            )
            p_lv8 = build_overlay_payload(
                {"stage": "4-2", "level": 8, "recap_units": [{"id": "DA_Jinx19"}]},
                self.catalog,
                target_comp="custom:sona_ionic7",
                collab_units=["DA_Elise19", "DA_Gnar19", "DA_Jinx19"],
            )
            p_lv9 = build_overlay_payload(
                {"stage": "5-1", "level": 9, "recap_units": [{"id": "DA_Sona19"}]},
                self.catalog,
                target_comp="custom:sona_ionic7",
                collab_units=["DA_Elise19", "DA_Gnar19", "DA_Jinx19"],
            )
        self.assertIsNone(p_lv6.get("sona_plan"))
        eb = (p_lv6.get("detail") or {}).get("early_board") or {}
        self.assertEqual(eb.get("early_tab_label"), "6级过渡")
        self.assertEqual(eb.get("mid_tab_label"), "8级稳血")
        # <Lv7 -> 5 fixed slots (3 Collab + 2 coupled optimal slots w/ trait notes) + 1 flex recommendation line
        self.assertEqual(len(p_lv6.get("roster") or []), 5)
        self.assertIn("6级过渡", p_lv6.get("roster_progress_line") or "")
        self.assertEqual((p_lv6.get("detail") or {}).get("default_board_tab"), "early")
        self.assertEqual(len({"DA_Elise19", "DA_Gnar19", "DA_Jinx19"} & {u["id"] for u in p_lv6["roster"]}), 3)
        self.assertTrue(any("合奏" in t for t in (eb.get("early_traits") or [])))
        self.assertTrue(bool(p_lv6["roster"][3].get("slot_note")))
        self.assertTrue(bool(p_lv6["roster"][4].get("slot_note")))
        self.assertIn("自由位（推荐：", p_lv6.get("phase_footer_line") or "")
        # Lv7-8 -> 8-unit common Lv8 transition board with [Carry, Tank] first + viable-carry note
        self.assertEqual(len(p_lv8.get("roster") or []), 8)
        self.assertIn("8级稳血", p_lv8.get("roster_progress_line") or "")
        self.assertEqual((p_lv8.get("detail") or {}).get("default_board_tab"), "mid")
        self.assertEqual(p_lv8["roster"][0]["id"], "DA_Jinx19")
        self.assertEqual(p_lv8["roster"][0].get("slot_note"), "主C")
        self.assertEqual(p_lv8["roster"][1]["id"], "DA_Shyvana19")
        self.assertEqual(p_lv8["roster"][1].get("slot_note"), "主T")
        self.assertIn("可主C：", p_lv8.get("phase_footer_line") or "")
        self.assertNotIn("DA_Sona19", {u["id"] for u in p_lv8["roster"]})
        # Lv9-10 -> 10-unit final roster + final default tab
        self.assertEqual(len(p_lv9.get("roster") or []), 10)
        self.assertIn("成型", p_lv9.get("roster_progress_line") or "")
        self.assertEqual((p_lv9.get("detail") or {}).get("default_board_tab"), "final")
        self.assertIn("DA_Sona19", {u["id"] for u in p_lv9["roster"]})
        # All 40 official collab pools produce valid 5-unit Lv6 (3 Collab + 2 coupled w/ notes + 2 flex) & 8-unit Lv8 ([Carry, Tank] first)
        from tft_assistant.s19_mechanics import build_sona_route_lv68_boards
        mech_all = load_s19_mechanics()
        for grp in mech_all["collab_groups"]:
            pool_u = grp["units"]
            dyn = build_sona_route_lv68_boards(recommended_sona_test_comp_id(grp["id"]), pool_u, mechanics=mech_all)
            self.assertEqual(len(dyn["early_units"]), 5)
            self.assertEqual(len(dyn["mid_units"]), 8)
            self.assertEqual(len(dyn["flex_units"]), 2)
            self.assertGreaterEqual(len(set(pool_u) & {u["id"] for u in dyn["early_units"]}), 3)
            self.assertTrue(bool(dyn["early_units"][3].get("slot_note")))
            self.assertTrue(bool(dyn["early_units"][4].get("slot_note")))
            self.assertEqual(dyn["mid_units"][0].get("slot_note"), "主C")
            self.assertEqual(dyn["mid_units"][1].get("slot_note"), "主T")
            self.assertIn("自由位（推荐：", dyn.get("lv6_flex_line") or "")
            self.assertIn("可主C：", dyn.get("lv8_note") or "")
        app.processEvents()

    def test_shop_hl_smeech_toggle_and_bought_helper_solution_pruning(self):
        # 1. shop_hl_smeech=False hides all Smeech helper shop highlights while keeping core cards highlighted.
        scan = {
            "stage": "5-1",
            "level": 9,
            "shop_units": ["DA_Mel19", "DA_Kayn19", "DA_Yone19", None, None],
        }
        p_on = build_overlay_payload(scan, self.catalog, source="metatft", target_comp="jcc_161", prefs={"shop_hl_smeech": True})
        p_off = build_overlay_payload(scan, self.catalog, source="metatft", target_comp="jcc_161", prefs={"shop_hl_smeech": False})
        ids_on = [s["id"] for s in (p_on.get("shop_highlight_slots") or [])]
        ids_off = [s["id"] for s in (p_off.get("shop_highlight_slots") or [])]
        self.assertIn("DA_Mel19", ids_on)
        self.assertIn("DA_Kayn19", ids_on)
        self.assertEqual(ids_off, ["DA_Mel19"])

        # 2. Buying Yuumi from multi-pair solutions [(Katarina,Yuumi), (Swain,Viego), (K'Sante,Yuumi)]
        #    prunes incompatible (Swain,Viego) and highlights ONLY Katarina & K'Sante (not Swain/Viego/Yuumi).
        fake_sol_res = {
            "base": {"smeech_count": 7, "unique_active": []},
            "min_add_count": 2,
            "solutions": [
                {"add_units": ["DA_Katarina19", "DA_Yuumi19"], "drop_units": ["DA_Elise19"], "add_count": 2, "swap_count": 1, "gold_cost": 5, "shop_hits": 1, "new_traits": ["大触打击乐", "安可"]},
                {"add_units": ["DA_Swain19", "DA_Viego19"], "drop_units": ["DA_Illaoi19"], "add_count": 2, "swap_count": 1, "gold_cost": 6, "shop_hits": 2, "new_traits": ["法师", "编舞师"]},
                {"add_units": ["DA_KSante19", "DA_Yuumi19"], "drop_units": ["DA_Kayn19"], "add_count": 2, "swap_count": 1, "gold_cost": 7, "shop_hits": 1, "new_traits": ["大触打击乐", "护卫"]},
            ],
        }
        scan_bought = {
            "stage": "4-5",
            "level": 9,
            "recap_units": [{"id": "DA_DrMundo19"}, {"id": "DA_Leona19"}, {"id": "DA_Nunu19"}, {"id": "DA_Vi19"}, {"id": "DA_Galio19"}, {"id": "DA_Bard19"}, {"id": "DA_Jax19"}],
            "shop_units": ["DA_Katarina19", "DA_Swain19", "DA_Viego19", "DA_KSante19", "DA_Yuumi19"],
            "recent_bought_units": ["DA_Yuumi19"],
        }
        with patch("tft_assistant.overlay_model.solve_smeech_unlock", return_value=fake_sol_res):
            p_pruned = build_overlay_payload(
                scan_bought,
                self.catalog,
                source="metatft",
                target_comp="jcc_150",
                sona_phase_override="smeech",
            )
        sl = p_pruned.get("smeech_live") or {}
        kept_add_sets = [{u["id"] for u in s["add_units"]} for s in (sl.get("solutions") or [])]
        self.assertEqual(len(kept_add_sets), 2)
        self.assertNotIn({"DA_Swain19", "DA_Viego19"}, kept_add_sets)
        hl_ids = [s["id"] for s in (p_pruned.get("shop_highlight_slots") or [])]
        self.assertIn("DA_Katarina19", hl_ids)
        self.assertIn("DA_KSante19", hl_ids)
        self.assertNotIn("DA_Swain19", hl_ids)
        self.assertNotIn("DA_Viego19", hl_ids)
        self.assertNotIn("DA_Yuumi19", hl_ids)
        self.assertIn("配悠米", (sl.get("shop_tags") or {}).get("DA_Katarina19", ("", ""))[1])

    def test_best_pair_is_tagged_for_other_rosters(self):
        roster = [SMEECH_ID, "DA_TwistedFate19", "DA_Mel19", "DA_Yorick19", "DA_Vayne19",
                  "DA_Viego19", "DA_Galio19", "DA_Swain19"]
        result = compute_comp_smeech_helpers(roster)
        self.assertEqual(result["needed"], 2)
        pair = result["options"][0]
        self.assertTrue(evaluate_board_traits(roster[1:]+list(pair))["smeech_ready"])
        plan = build_sona_and_smeech_plan({"stage": "4-1"}, {"name": "test"}, [{"id": u} for u in roster],
                                          self.catalog)[1]
        self.assertEqual(set(plan["shop_tags"]), set(pair))

    def test_carousel_prioritizes_main_carry_essential_items_early_and_late(self):
        from tft_assistant.overlay_model import craftable_and_carousel
        recipes = (self.catalog.pack.get("academy") or {}).get("recipes") or self.catalog.pack.get("recipes", {})

        def _mk(iid: str, nm: str) -> dict:
            return {
                "id": iid,
                "name": nm,
                "components": [{"id": c, "name": self.catalog.name(c)} for c in (recipes.get(iid) or ())],
            }

        details = {
            "id": "synthetic_carry_essential_carousel",
            "name": "主C刚需选秀测试阵",
            "reference": {"carousel_priority": ["DA_WarmogsArmor"]},
            "gear": [
                {
                    "primary": True,
                    "unit": {"id": "DA_Kayle19", "name": "凯尔"},
                    "summary": [
                        _mk("DA_GuinsoosRageblade", "鬼索的狂暴之刃"),
                        _mk("DA_JeweledGauntlet", "珠光护手"),
                        _mk("DA_HextechGunblade", "海克斯科技枪刃"),
                    ],
                },
                {
                    "unit": {"id": "DA_Yorick19", "name": "约里克"},
                    "summary": [
                        _mk("DA_WarmogsArmor", "狂徒铠甲"),
                        _mk("DA_BrambleVest", "棘刺背心"),
                        _mk("DA_GargoyleStoneplate", "石像鬼石板甲"),
                    ],
                },
            ],
        }
        # Stage 2-4 with 1 Rod on bench: Bow instantly completes 主C #1 essential Guinsoo -> MUST rank #1 over Belt/Vest!
        hints_early = craftable_and_carousel(
            {"stage": "2-4", "level": 4, "inventory_components": {"DA_Component_NeedlesslyLargeRod": 1}},
            details,
            self.catalog,
        )
        self.assertEqual(hints_early["carousel_components"][0]["id"], "DA_Component_RecurveBow")
        self.assertEqual(hints_early["carousel_components"][0]["instant_item"], "鬼索的狂暴之刃")

        # Stage 5-4 completed-item carousel: 主C #1 essential Guinsoo MUST rank #1 ahead of Tank Warmogs!
        hints_late = craftable_and_carousel(
            {"stage": "5-4", "level": 8, "inventory_components": {}},
            details,
            self.catalog,
        )
        self.assertEqual(hints_late["carousel_mode"], "completed")
        self.assertEqual(hints_late["carousel_components"][0]["id"], "DA_GuinsoosRageblade")

    def test_smeech_progress_never_inflates_from_bench_owned_units_or_obscured_plan(self):
        from tft_assistant.s19_mechanics import load_s19_mechanics

        mech = load_s19_mechanics()
        g2_units = next(g["units"] for g in mech["collab_groups"] if g["id"] == 2)
        # Real Lv7 prep frame: left rail has 4 active non-unique traits, recap is closed/empty,
        # while owned_units contains 15 board+bench+bought champions whose combined union would trigger 12/9!
        bench_polluted_owned = [
            "DA_Gnar19", "DA_Camille19", "DA_Nasus19", "DA_Lillia19", "DA_Gragas19",
            "DA_Olaf19", "DA_Karthus19", "DA_Swain19", "DA_KSante19", "DA_Galio19",
            "DA_Bard19", "DA_Jax19", "DA_Vi19", "DA_Annie19", "DA_Mel19",
        ]
        scan_4_of_9 = {
            "stage": "3-6",
            "level": 7,
            "gold": 44,
            "traits": [
                {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 3, "active": True},
                {"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True},
                {"id": "DA_Jazz19", "name": "爵士乐", "count": 2, "active": True},
                {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
            ],
            "owned_units": bench_polluted_owned,
            "recap_units": [],
            "shop_units": ["DA_Mel19", "DA_Annie19", None, None, None],
        }
        pl = build_overlay_payload(
            scan_4_of_9,
            self.catalog,
            target_comp="jcc_150",
            collab_units=g2_units,
            collab_group_id=2,
        )
        sl = pl.get("smeech_live") or {}
        self.assertEqual(sl.get("count"), 4)
        # Must NOT wipe Smeech shop highlights due to bogus >=9 inflation
        hl_ids = {s["id"] for s in (pl.get("shop_highlight_slots") or [])}
        self.assertIn("DA_Mel19", hl_ids)
        self.assertIn("DA_Annie19", hl_ids)

        # When left rail is obscured (traits=[]) and recap is empty, fallback to lv8_plan must NOT display fake 8/9!
        scan_obscured = {
            "stage": "4-1",
            "level": 7,
            "gold": 30,
            "traits": [],
            "owned_units": [],
            "recap_units": [],
            "shop_units": [None, None, None, None, None],
        }
        pl_obs = build_overlay_payload(
            scan_obscured,
            self.catalog,
            target_comp="jcc_150",
            collab_units=g2_units,
            collab_group_id=2,
        )
        self.assertEqual((pl_obs.get("smeech_live") or {}).get("count"), 0)

    def test_shop_curly_quote_cleanup_blind_box_tag_and_no_stale_owned_pruning(self):
        from tft_assistant.board_scanner import _resolve_shop_champion
        from tft_assistant.s19_mechanics import load_s19_mechanics

        # 1) Chinese curly quotes / commas in shop OCR resolve cleanly (e.g. '芮尔，‘·，' -> DA_Rell19)
        self.assertEqual(_resolve_shop_champion("芮尔，‘·，", self.catalog), "DA_Rell19")

        # 2) Transform-on-pick Blind Box (DA_VIPAccessPlus) shows '随机换符文' instead of bare '无评级'
        pl_aug = build_overlay_payload(
            {
                "stage": "3-2",
                "level": 6,
                "augment_choices": ["DA_VIPAccessPlus", "DA_ChampDeliveryPlus", "DA_Kingslayer"],
            },
            self.catalog,
            target_comp="jcc_150",
        )
        blind_item = next((it for it in (pl_aug.get("items") or []) if it.get("id") == "DA_VIPAccessPlus"), None)
        self.assertIsNotNone(blind_item)
        self.assertIn("随机换符文", blind_item.get("tags") or [])
        self.assertNotIn("无评级", blind_item.get("tags") or [])

        # 3) At 8/9 without Output Stats recap, stale owned_units must NOT trigger bogus pruned '只找 ... 即凑 9/9'
        mech = load_s19_mechanics()
        g26 = next(g["units"] for g in mech["collab_groups"] if g["id"] == 26)
        scan_8_no_recap = {
            "stage": "4-5",
            "level": 9,
            "traits": [
                {"id": "DA_EDM19", "name": "电子舞曲", "count": 2, "active": True},
                {"id": "DA_Arcanist19", "name": "法师", "count": 3, "active": True},
                {"id": "DA_Juggernaut19", "name": "主宰", "count": 2, "active": True},
                {"id": "DA_Swiftstriker19", "name": "迅击鼓手", "count": 2, "active": True},
                {"id": "DA_Jazz19", "name": "爵士乐", "count": 2, "active": True},
                {"id": "DA_Frontman19", "name": "主唱", "count": 2, "active": True},
                {"id": "DA_Heartsteel19", "name": "心之钢", "count": 1, "active": True},
                {"id": "DA_RnB19", "name": "R&B", "count": 1, "active": True},
            ],
            "owned_units": ["DA_Lillia19", "DA_Lux19", "DA_Tibbers19", "DA_Annie19", "DA_Mel19", "DA_Bard19", "DA_Jax19", "DA_Vi19", "DA_Galio19"],
            "recent_bought_units": ["DA_Leona19"],
            "recap_units": [],
            "shop_units": [None, None, None, None, None],
        }
        pl_8 = build_overlay_payload(scan_8_no_recap, self.catalog, target_comp="jcc_150", collab_units=g26, collab_group_id=26)
        sm_sum = str((pl_8.get("smeech_live") or {}).get("summary") or "")
        self.assertIn("8/9", sm_sum)
        self.assertNotIn("只找", sm_sum)

    def test_smeech_calculator_live_import_never_leaks_sold_or_guessed_units(self):
        from types import SimpleNamespace
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog

        # 1) When Output Stats is closed (recap_units empty) and no snapshot exists,
        #    _get_live_board_for_tools must NEVER inject sold match_bought_counts / owned_units / trait guesses.
        dummy_no_recap = SimpleNamespace(
            last_board_scan={
                "stage": "4-2",
                "level": 8,
                "traits": [
                    {"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True},
                    {"id": "DA_Arcanist19", "name": "法师", "count": 2, "active": True},
                ],
                "owned_units": ["DA_Kennen19", "DA_Lux19", "DA_Gnar19"],
                "match_bought_counts": {"DA_Kennen19": 3, "DA_Lux19": 2, "DA_Gnar19": 1},
                "recap_units": [],
            },
            smeech_snapshot_units=[],
        )
        res_empty = QtApp._get_live_board_for_tools(dummy_no_recap)
        self.assertEqual(res_empty["units"], [])
        self.assertEqual(res_empty["source"], "no_recap")
        self.assertFalse(res_empty["has_recap"])

        # 2) When user already has a verified overlay snapshot, fallback uses snapshot cleanly.
        dummy_snap = SimpleNamespace(
            last_board_scan={"stage": "4-5", "level": 9, "recap_units": [], "owned_units": ["DA_Kennen19"]},
            smeech_snapshot_units=["DA_Leona19", "DA_Vi19", "DA_Galio19"],
        )
        res_snap = QtApp._get_live_board_for_tools(dummy_snap)
        self.assertEqual(res_snap["units"], ["DA_Leona19", "DA_Vi19", "DA_Galio19"])
        self.assertEqual(res_snap["source"], "snapshot")

        # 3) Clicking load_from_live_board with no recap preserves existing board and displays warning hint.
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        _qt_app = QApplication.instance() or QApplication([])
        dlg = QtS19ToolsDialog(
            self.catalog,
            get_live_board=lambda: res_empty,
            initial_tab="smeech",
        )
        self.addCleanup(dlg.close)
        dlg.smeech_board = ["DA_Leona19"]
        dlg.load_from_live_board(manual=True)
        self.assertEqual(dlg.smeech_board, ["DA_Leona19"])
        self.assertFalse(dlg.sync_live_hint.isHidden())
        self.assertIn("输出统计", dlg.sync_live_hint.text())

    def test_smeech_3plus_suppress_and_2card_sticky_lock(self):
        # Smeech >=3-card gap suppresses noisy 3-card solution list
        fake_3 = {
            "base": {"smeech_count": 5, "unique_active": []},
            "min_add_count": 3,
            "solutions": [
                {"add_units": ["DA_Katarina19", "DA_Yuumi19", "DA_Swain19"], "drop_units": [], "add_count": 3, "swap_count": 0, "gold_cost": 8, "shop_hits": 2, "new_traits": ["大触", "护卫", "法师"]},
            ],
        }
        scan3 = {"stage": "4-5", "level": 8, "recap_units": [{"id": "DA_DrMundo19"}, {"id": "DA_Leona19"}, {"id": "DA_Nunu19"}], "shop_units": ["DA_Katarina19", "DA_Yuumi19", None, None, None]}
        with patch("tft_assistant.overlay_model.solve_smeech_unlock", return_value=fake_3):
            p3 = build_overlay_payload(scan3, self.catalog, source="metatft", target_comp="jcc_161")
        sl3 = p3.get("smeech_live") or {}
        self.assertEqual(sl3.get("solutions"), [])
        self.assertEqual(sl3.get("add_units"), [])

        # Smeech 2-card gap locks sticky plan across shop rolls
        fake_2 = {
            "base": {"smeech_count": 7, "unique_active": []},
            "min_add_count": 2,
            "solutions": [
                {"add_units": ["DA_Swain19", "DA_Viego19"], "drop_units": [], "add_count": 2, "swap_count": 0, "gold_cost": 6, "shop_hits": 2, "new_traits": ["法师", "编舞师"]},
                {"add_units": ["DA_Katarina19", "DA_Yuumi19"], "drop_units": [], "add_count": 2, "swap_count": 0, "gold_cost": 5, "shop_hits": 0, "new_traits": ["大触", "安可"]},
            ],
        }
        scan2_a = {"stage": "5-1", "level": 9, "recap_units": [{"id": "DA_DrMundo19"}, {"id": "DA_Leona19"}, {"id": "DA_Nunu19"}, {"id": "DA_Vi19"}, {"id": "DA_Galio19"}], "shop_units": ["DA_Swain19", "DA_Viego19", None, None, None]}
        with patch("tft_assistant.overlay_model.solve_smeech_unlock", return_value=fake_2):
            p2a = build_overlay_payload(scan2_a, self.catalog, source="metatft", target_comp="jcc_161")
        sticky = (p2a.get("smeech_live") or {}).get("sticky_plan")
        self.assertIsNotNone(sticky)
        self.assertEqual(set(sticky["add_units"]), {"DA_Katarina19", "DA_Yuumi19"})
        scan2_b = dict(scan2_a, shop_units=["DA_Swain19", "DA_Viego19", "DA_Swain19", None, None], _sticky_smeech_plan=sticky)
        with patch("tft_assistant.overlay_model.solve_smeech_unlock", return_value=fake_2):
            p2b = build_overlay_payload(scan2_b, self.catalog, source="metatft", target_comp="jcc_161")
        self.assertEqual(set((p2b.get("smeech_live") or {}).get("add_units") or ()), {"DA_Katarina19", "DA_Yuumi19"})

    def test_jcc_empty_bench_trait_shift_and_shop_ocr_edge_cases(self):
        import numpy as np
        from PIL import Image, ImageDraw
        from tft_assistant.board_scanner import _read_shop_label, _resolve_shop_champion, _trait_x_shift_h
        from tft_assistant.calibration import get_geometry

        g = get_geometry("jcc")
        h, w = 1000, 1880
        im = Image.new("RGB", (w, h), (190, 180, 210))
        dr = ImageDraw.Draw(im)
        for ri in range(6):
            cy = round((g["trait_y0"] + g["trait_step_y"] * ri + 0.001) * h)
            dr.rectangle((round(0.065 * h), cy - 16, round(0.165 * h), cy + 16), fill=(24, 26, 36))
        self.assertAlmostEqual(_trait_x_shift_h(im, g, 0.0, "jcc"), -0.070, places=3)

        im_std = Image.new("RGB", (w, h), (190, 180, 210))
        dr2 = ImageDraw.Draw(im_std)
        for ri in range(6):
            cy = round((g["trait_y0"] + g["trait_step_y"] * ri + 0.001) * h)
            dr2.rectangle((round(0.138 * h), cy - 16, round(0.240 * h), cy + 16), fill=(24, 26, 36))
        self.assertEqual(_trait_x_shift_h(im_std, g, 0.0, "jcc"), 0.0)

        self.assertEqual(_resolve_shop_champion("金克丝二", self.catalog), "DA_Jinx19")
        self.assertEqual(_resolve_shop_champion("聘德和i眼朗尊", self.catalog), "DA_Nunu19")
        dark_lbl = np.full((24, 80, 3), 25, dtype=np.uint8)
        dark_lbl[6:18, 10:25, :] = 220
        self.assertEqual(_read_shop_label("烟", 0.90, dark_lbl, self.catalog, "jcc"), "DA_Jhin19")
        self.assertIsNone(_read_shop_label("烟", 0.52, dark_lbl, self.catalog, "jcc"))
