from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import onnxruntime as ort
from PIL import Image
from rapidocr.ch_ppocr_rec import TextRecInput

from test_academy import academy_catalog
from test_core import catalog
from tft_assistant.board_scanner import FastBoardScanner, _parse_hud_number, _parse_trait, recommend_directions
from tft_assistant.data import Catalog, DATA, DataStore


AHRI, GAREN = "DA_19_Ahri", "DA_Garen19"
SWORD, GLOVE, IE = "DA_Component_BFSword", "DA_Component_SparringGloves", "DA_InfinityEdge"


class ScannerTests(unittest.TestCase):
    def setUp(self):
        pack = catalog().pack
        pack["entities"]["traits"] = {"rock": {"name": "摇滚恶魔"}, "heart": {"name": "心之钢"},
                                      "music": {"name": "大触打击乐"}, "bit": {"name": "8比特音乐"}}
        self.data = Catalog(pack)

    def test_trait_count_is_separate_from_name_and_progress(self):
        self.assertEqual(_parse_trait(" 3 摇滚恶魔", .95, self.data),
                         {"id": "rock", "name": "摇滚恶魔", "count": 3, "active": True})
        self.assertEqual(_parse_trait("心之钢", .95, self.data),
                         {"id": "heart", "name": "心之钢", "count": 0, "active": False})
        self.assertFalse(_parse_trait("8比特音乐", .96, self.data)["active"])
        self.assertEqual(_parse_trait("1 8比特音乐", .96, self.data)["count"], 1)
        self.assertIsNone(_parse_trait("2/3", .99, self.data))

    def test_fuzzy_trait_needs_long_unique_label_and_confidence(self):
        self.assertEqual(_parse_trait("大触打山乐", .85, self.data)["name"], "大触打击乐")
        self.assertEqual(_parse_trait("2大触打乐", .93, self.data)["name"], "大触打击乐")
        self.assertIsNone(_parse_trait("大触山乐", .99, self.data))
        self.assertIsNone(_parse_trait("大触打山乐", .84, self.data))
        self.assertIsNone(_parse_trait("心之刚", .99, self.data))
        self.assertIsNone(_parse_trait("舞者", .99, self.data))
        self.data.entities["traits"]["other"] = {"name": "大触打响乐"}
        self.assertIsNone(_parse_trait("大触打山乐", .99, self.data))

    def test_one_batch_empty_panel_zero_gold_and_separate_slots(self):
        ocr = Mock(return_value=SimpleNamespace(txts=["4-1", "7级", "0", "盖伦", "", "未知", "阿狸", "盖伦"],
                                               scores=[.99] * 7 + [.2]))
        scanner = FastBoardScanner(self.data, ocr=ocr, icons=Mock())
        inventory = {"items": [SWORD, SWORD, "DA_Reforger", "DA_Consumable_ItemRemover", IE]}
        slots = [{"location": "board", "items": [IE, "DA_Consumable_ChampionDuplicator"]},
                 {"location": "bench", "items": [SWORD]}]
        with patch("tft_assistant.board_scanner.scan_inventory", return_value=inventory), \
             patch("tft_assistant.board_scanner.scan_unit_slots", return_value=slots):
            scan = scanner.scan(Image.new("RGB", (1280, 720)))
        ocr.assert_called_once()
        request = ocr.call_args.args[0]
        self.assertIsInstance(request, TextRecInput)
        self.assertEqual(len(request.img), 8)
        self.assertEqual(scan["shop_units"], [GAREN, None, None, AHRI, None])
        self.assertEqual(scan["inventory_items"], [SWORD, SWORD, IE])
        self.assertEqual(scan["inventory_components"], {SWORD: 2})
        self.assertEqual(scan["equipped_items"], [IE])
        self.assertEqual(scan["recap_units"], [])
        self.assertEqual(scan["traits"], [])
        self.assertEqual(scan["gold"], 0)
        self.assertIn("0金币", scan["summary"])

    def test_hud_number_parser_strips_coin_noise_and_rejects_xp_fractions(self):
        self.assertEqual(_parse_hud_number("●33", "gold"), 33)
        self.assertEqual(_parse_hud_number("• 74", "gold"), 74)
        self.assertEqual(_parse_hud_number("0", "gold"), 0)
        self.assertEqual(_parse_hud_number("Lv.8", "level"), 8)
        self.assertEqual(_parse_hud_number("●6级", "level"), 6)
        self.assertIsNone(_parse_hud_number("4/10", "level"))
        self.assertIsNone(_parse_hud_number("12", "level"))


class DirectionTests(unittest.TestCase):
    def setUp(self):
        self.data = academy_catalog()
        self.data.pack["comps"][0]["traits"] = ["舞者"]
        self.scan = {"stage": "3-5", "equipped_items": [IE], "inventory_components": {SWORD: 1, GLOVE: 1},
                     "traits": [{"name": "舞者", "active": True}], "recap_units": [{"id": AHRI}],
                     "shop_units": [GAREN, GAREN, None, None, None]}

    def test_matches_and_explanations_keep_shop_separate_from_recap(self):
        result = recommend_directions(self.scan, self.data)
        self.assertEqual(result["stage_phase"], "mid_late")
        top = result["candidates"][0]
        self.assertEqual(top, result["by_id"]["1"])
        self.assertIn(top["name"], result["headline"])
        self.assertEqual(top["matched_items"], [IE])
        self.assertEqual(top["craftable_items"], [IE])
        self.assertEqual(top["matched_traits"], ["舞者"])
        self.assertEqual(top["matched_units"], [AHRI])
        self.assertEqual(top["shop_hits"], [GAREN])
        self.assertEqual(top["missing_units"], [GAREN])
        self.assertEqual(top["badge"], "1成装·1羁绊·1英雄")
        self.assertIsInstance(top["fit_pct"], int)
        self.assertIn(top["fit_pct"], range(101))
        for term in ("无尽之刃", "舞者", "主C", "商店", "MetaTFT"):
            self.assertIn(term, " ".join(top["reasons"]))

    def test_active_traits_carry_shop_and_item_fit_change_ranking_score(self):
        def score(**changes):
            return recommend_directions({**self.scan, **changes}, self.data)["by_id"]["1"]["score"]

        base = score()
        self.assertGreater(base, score(traits=[{"name": "舞者", "active": False}]))
        self.assertGreater(base, score(recap_units=[{"id": GAREN}]))
        self.assertGreater(base, score(shop_units=[]))
        self.assertGreater(base, score(equipped_items=[]))
        self.assertGreater(base, score(inventory_components={SWORD: 1}))
        self.assertGreater(score(inventory_components={SWORD: 1}), score(inventory_components={}))
        self.data.pack["recipes"][IE] = [SWORD, SWORD]
        self.assertEqual(recommend_directions(self.scan, self.data)["by_id"]["1"]["craftable_items"], [])

    def test_compare_all_qualified_comps_before_applying_limit(self):
        comps = self.data.pack["comps"]
        for i in range(20):
            comps.append(dict(comps[0], id=f"other{i}", units=[GAREN], builds=[], traits=[], win=.22))
        comps.append(dict(comps[0], id="low-sample", count=999))
        result = recommend_directions(self.scan, self.data, limit=1)
        self.assertEqual([entry["id"] for entry in result["candidates"]], ["1"])
        self.assertEqual(len(result["by_id"]), 21)
        self.assertNotIn("low-sample", result["by_id"])

    def test_statistical_goal_and_academy_rating_break_equal_fits(self):
        comps = self.data.pack["comps"]
        comps.append(dict(comps[0], id="2", win=.24, top4=.5))
        self.assertEqual(recommend_directions(self.scan, self.data)["candidates"][0]["id"], "2")
        self.assertEqual(recommend_directions(self.scan, self.data, goal="top4")["candidates"][0]["id"], "1")
        guides = self.data.pack["academy"]["comps"]
        guides[-1]["tier"] = "S"
        top = recommend_directions(self.scan, self.data, source="academy")["candidates"][0]
        self.assertEqual(top["id"], guides[-1]["id"])
        self.assertIn("Academy", " ".join(top["reasons"]))

    def test_x_guide_and_corresponding_meta_cluster_require_owned_augment(self):
        guide = self.data.pack["academy"]["comps"][0]
        guide.update(tier="X", required_augments=["DA_Economy"])
        for source, key in (("academy", guide["id"]), ("metatft", "1")):
            with self.subTest(source=source):
                for augments in (None, ["DA_Combat"]):
                    self.assertNotIn(key, recommend_directions(self.scan, self.data, source,
                                                              owned_augments=augments)["by_id"])
                for augments in (["DA_Economy"], ["经济强化"]):
                    self.assertIn(key, recommend_directions(self.scan, self.data, source,
                                                           owned_augments=augments)["by_id"])

    def test_special_item_must_be_owned_and_unknown_requirement_stays_hidden(self):
        guide = self.data.pack["academy"]["comps"][0]
        guide.update(tier="X", required_items=[IE])
        scan = dict(self.scan, equipped_items=[])
        # A possible craft alone cannot unlock a special reference.
        self.assertNotIn("1", recommend_directions(scan, self.data)["by_id"])
        self.assertIn("1", recommend_directions(self.scan, self.data)["by_id"])
        scan["inventory_items"] = [IE]
        self.assertIn("1", recommend_directions(scan, self.data)["by_id"])
        guide.update(required_items=[])
        self.assertNotIn("1", recommend_directions(scan, self.data)["by_id"])

    def test_special_condition_allows_either_verified_route(self):
        guide = self.data.pack["academy"]["comps"][0]
        guide.update(tier="X", required_augments=["DA_Combat"], required_items=[IE])
        no_item = dict(self.scan, equipped_items=[])
        for source, key in (("academy", guide["id"]), ("metatft", "1")):
            with self.subTest(source=source):
                self.assertNotIn(key, recommend_directions(no_item, self.data, source)["by_id"])
                self.assertIn(key, recommend_directions(self.scan, self.data, source)["by_id"])
                unlocked = recommend_directions(no_item, self.data, source, owned_augments=["DA_Combat"])
                self.assertIn(key, unlocked["by_id"])

    def test_early_and_sparse_boards_keep_transition_advice(self):
        for scan in (dict(self.scan, stage="1-3"), dict(self.scan, stage="2-6"), {"stage": "4-1"}):
            result = recommend_directions(scan, self.data)
            self.assertEqual(result["stage_phase"], "early")
            self.assertIn("前期过渡", result["headline"])
            self.assertIn("暂不锁阵", result["headline"])


PACK = DATA / "packs/s19_2026-12-04T09-17-33+00-00_44346c/catalog.json"
FRAMES = DATA / "history/recognition-cases"
ORIGINAL = FRAMES / "live-output-statistics-20261203.png"
HOLDOUT = FRAMES / "live-output-statistics-holdout-20261203.png"


@unittest.skipUnless(all(path.exists() for path in (PACK, ORIGINAL, HOLDOUT)), "requires local S19 replays")
class BoardReplayTests(unittest.TestCase):
    def test_real_scans_are_local_rec_only_and_use_one_forward_per_frame(self):
        data = DataStore().load(PACK)
        with patch("tft_assistant.model_api.VisionClient.complete", side_effect=AssertionError("model API")), \
             patch("socket.socket.connect", side_effect=AssertionError("network")), \
             patch.object(ort.InferenceSession, "__init__", autospec=True,
                          side_effect=ort.InferenceSession.__init__) as sessions:
            scanner = FastBoardScanner(data)
            scanner.warmup()
            for path in (ORIGINAL, HOLDOUT):
                with self.subTest(frame=path.name), Image.open(path) as image:
                    image.load()
                    session = scanner.ocr.session.session
                    with patch.object(session, "run", wraps=session.run) as forward:
                        start = perf_counter()
                        scan = scanner.scan(image)
                        elapsed = (perf_counter() - start) * 1000
                    forward.assert_called_once()
                    batch = next(iter(forward.call_args.args[1].values()))
                    self.assertGreaterEqual(batch.shape[0], 8 + len(scan["traits"]))
                    self.assertLess(elapsed, 1500)
                    self.assertLess(scan["elapsed_ms"], 1500)
                    self.assertEqual(scan["api_calls"], 0)
                    self.assertIn("ocr_ms", scan["timings"])
                    self.assertNotIn("\n", scan["summary"])
                    self.check_frame(path, scan, data)
                    directions = recommend_directions(scan, data)
                    self.assertTrue(directions["candidates"])
                    self.assertEqual(directions["stage_phase"], "early" if path == ORIGINAL else "mid_late")
            sessions.assert_called_once()
            self.assertIn("_rec_", sessions.call_args.args[1])

    def check_frame(self, path, scan, data):
        hud = (scan["stage"], scan["level"], scan["gold"])
        traits = {t["name"]: (t["count"], t["active"]) for t in scan["traits"]}
        shop = [data.name(key) if key else None for key in scan["shop_units"]]
        champions = [unit["name"] for unit in scan["recap_units"]]
        self.assertEqual([s["name"] for s in scan["recap_specials"]], ["恶魔偶像"])
        self.assertEqual(traits["摇滚恶魔"], (3, True))
        self.assertEqual(traits["五杀乐队"], (0, False))
        self.assertIn("DA_GuinsoosRageblade", scan["equipped_items"])
        if path == ORIGINAL:
            self.assertEqual(hud, ("2-6", 4, 33))
            self.assertEqual(shop, ["莉莉娅", "伊莉丝", "莉莉娅", None, None])
            self.assertEqual(traits["舞者"], (0, False))
            self.assertEqual(scan["inventory_items"], ["DA_Component_TearOfTheGoddess"])
            self.assertEqual(scan["inventory_components"], {"DA_Component_TearOfTheGoddess": 1})
            self.assertEqual(champions, ["韦鲁斯", "卡蜜尔", "纳尔", "奥拉夫"])
            self.assertFalse(scan["recap_units"][0]["stars_known"])
        else:
            self.assertEqual(hud, ("3-5", 6, 74))
            self.assertEqual(shop, ["雷克顿", "贾克斯", "安妮", "贾克斯", "纳尔"])
            self.assertEqual(traits["主宰"], (2, True))
            self.assertEqual(traits["舞者"], (2, True))
            self.assertEqual(traits["心之钢"], (1, True))
            self.assertEqual(traits["大触打击乐"], (0, False))
            self.assertEqual(scan["inventory_items"], [])
            self.assertEqual(scan["inventory_components"], {})
            self.assertTrue({IE, "DA_SunfireCape"} <= set(scan["equipped_items"]))
            self.assertEqual(champions, ["韦鲁斯", "卡蜜尔", "凯隐", "纳尔", "奥拉夫", "布隆"])
            self.assertEqual([row["stars"] for row in scan["recap_units"]], [2, 2, 1, 2, 2, 1])
            self.assertTrue(all(row["stars_known"] for row in scan["recap_units"]))
        self.assertEqual(scan["augment_choices"], [])


class AugmentAutoRecommendTests(unittest.TestCase):
    def test_metatft_target_bridges_academy_augments_and_marks_hero_augment_unlock(self):
        from tft_assistant.lookup import compare_augments
        c = academy_catalog()
        guides = c.pack["academy"]["comps"]
        guides[0]["recommended_augments"] = ["DA_Economy"]
        guides[1].update(tier="X", required_augments=["DA_Combat"], required_items=[])
        comp = compare_augments(c, ["DA_Economy", "DA_Combat"], "2-1", target="1", bridge_academy=True)
        by_id = {row["id"]: row for row in comp["choices"]}
        self.assertTrue(by_id["DA_Economy"]["related"])
        self.assertIsNotNone(by_id["DA_Combat"]["unlocks_comp"])
        self.assertEqual(by_id["DA_Combat"]["unlocks_comp"]["unit"], "阿狸")
        self.assertIn("英雄专属强化", " ".join(by_id["DA_Combat"]["reasons"]))

    @unittest.skipUnless((DATA / "research/augment-ocr-validation/generated-titles-2560.png").exists()
                         and (DATA / "current.json").exists(),
                         "requires local augment validation image and current pack")
    def test_fast_scanner_detects_augment_screen_in_one_rec_batch(self):
        from tft_assistant.lookup import compare_augments
        catalog = DataStore().load()
        scanner = FastBoardScanner(catalog)
        scanner.warmup()
        for name in ("generated-titles-1920.png", "generated-titles-2560.png"):
            with self.subTest(name=name), Image.open(DATA / "research/augment-ocr-validation" / name) as img:
                scan = scanner.scan(img)
            self.assertEqual(scan["api_calls"], 0)
            self.assertLess(scan["elapsed_ms"], 800)
            self.assertEqual(scan["stage"], "2-1")
            self.assertEqual([catalog.name(cid) for cid in scan["augment_choices"]],
                             ["利落保镖", "巨星能量", "游神的眷顾"])
            comp = compare_augments(catalog, scan["augment_choices"], scan["stage"], bridge_academy=True)
            self.assertTrue(comp["complete"])
            self.assertIsNotNone(comp["best"])


class TaiwanOcrAndGlossaryTests(unittest.TestCase):
    @unittest.skipUnless((DATA / "current.json").exists(), "requires local current S19 data pack")
    def test_tw_shop_ocr_aliases_and_punctuation(self):
        from tft_assistant.board_scanner import _resolve_shop_champion
        catalog = DataStore().load()
        for variant in ("犽凝", "狂凝", "冴凝", "牙凝"):
            with self.subTest(variant=variant):
                self.assertEqual(_resolve_shop_champion(variant, catalog), "DA_Yone19")
        for variant in ("犽宿", "狂宿", "冴宿", "牙宿"):
            with self.subTest(variant=variant):
                self.assertEqual(_resolve_shop_champion(variant, catalog), "DA_Yasuo19")
        for variant in ("睿娜妲·格萊斯克", "睿娜妲．格萊斯克", "睿娜妲格萊斯克", "睿娜妲·格莱斯克"):
            with self.subTest(variant=variant):
                self.assertEqual(_resolve_shop_champion(variant, catalog), "DA_RenataGlasc19")
        self.assertEqual(_resolve_shop_champion("阿卡莉", catalog), "DA_AkaliKDA19")
        self.assertEqual(_resolve_shop_champion("阿卡丽", catalog), "DA_AkaliKDA19")

    @unittest.skipUnless((DATA / "current.json").exists(), "requires local current S19 data pack")
    def test_tw_full_glossary_roundtrip_and_homonym_disambiguation(self):
        import json
        from tft_assistant.board_scanner import (
            _reconcile_augment_round_tiers,
            _resolve_augment_ocr_detailed,
            _resolve_shop_champion,
        )
        from tft_assistant.data import ASSETS

        catalog = DataStore().load()
        tw_names = json.loads((ASSETS / "zh_TW.json").read_text(encoding="utf-8"))["names"]

        # 1. Champions (all 94 resolve cleanly via shop resolver; dual-form Akali shares one shop title)
        for cid, vals in tw_names["champions"].items():
            if cid not in catalog.entities["champions"]:
                continue
            first = vals[0]
            got = _resolve_shop_champion(first, catalog)
            if cid in ("DA_AkaliKDA19", "DA_Akali_TrueDamage19"):
                self.assertIn(got, ("DA_AkaliKDA19", "DA_Akali_TrueDamage19"))
            else:
                self.assertEqual(got, cid, f"champion TW roundtrip failed for {cid} ({first})")

        # 2. Items & traits (100% exact roundtrip)
        for kind in ("items", "traits"):
            for eid, vals in tw_names[kind].items():
                if eid not in catalog.entities[kind]:
                    continue
                self.assertEqual(catalog.resolve(vals[0], kind), eid, f"{kind} TW roundtrip failed for {eid} ({vals[0]})")

        # 3. Augments (all 346 resolve without returning None; unique TW titles map 1-to-1)
        by_tw_first: dict[str, set[str]] = {}
        for aid, vals in tw_names["augments"].items():
            if aid in catalog.entities["augments"]:
                by_tw_first.setdefault(vals[0], set()).add(aid)

        for aid, vals in tw_names["augments"].items():
            if aid not in catalog.entities["augments"]:
                continue
            first = vals[0]
            got, quality = _resolve_augment_ocr_detailed(first, 0.99, catalog)
            self.assertIsNotNone(got, f"augment TW OCR returned None for {aid} ({first})")
            self.assertIn(got, by_tw_first[first], f"augment TW OCR mismatch for {aid} ({first}) -> {got}")
            if len(by_tw_first[first]) == 1:
                self.assertEqual(got, aid)
                self.assertGreaterEqual(quality, 2)

        # 4. Simplified CN exclamation mark distinction stays intact
        self.assertEqual(_resolve_augment_ocr_detailed("成吨的属性", 0.99, catalog)[0], "DA_TonsOfStatsI")
        self.assertEqual(_resolve_augment_ocr_detailed("成吨的属性！", 0.99, catalog)[0], "DA_TonsOfStatsII")

        # 5. Riot zh_TW exact homonyms disambiguate cleanly via unanimous round tier (Gold vs Prismatic)
        gold_ids = [aid for aid in catalog.entities["augments"] if aid not in ("DA_Replication", "DA_TonsOfStatsI") and catalog.pack.get("tiers", {}).get(aid) and _resolve_augment_ocr_detailed(catalog.name(aid), 0.99, catalog)[0] == aid]
        from tft_assistant.board_scanner import _infer_augment_category
        gold_peers = [a for a in gold_ids if _infer_augment_category(catalog, a) == 2][:2]
        pris_peers = [a for a in gold_ids if _infer_augment_category(catalog, a) == 3][:2]
        self.assertEqual(len(gold_peers), 2)
        self.assertEqual(len(pris_peers), 2)

        for tw_title, gold_expected, pris_expected in (
            ("複製", "DA_Replication", "DA_Cloning"),
            ("能力值大補包", "DA_TonsOfStatsI", "DA_TonsOfStatsII"),
        ):
            base_id, _ = _resolve_augment_ocr_detailed(tw_title, 0.99, catalog)
            gold_choices = {
                1: {"id": base_id, "name": catalog.name(base_id)},
                2: {"id": gold_peers[0], "name": catalog.name(gold_peers[0])},
                3: {"id": gold_peers[1], "name": catalog.name(gold_peers[1])},
            }
            _reconcile_augment_round_tiers(gold_choices, catalog)
            self.assertEqual(gold_choices[1]["id"], gold_expected)

            pris_choices = {
                1: {"id": base_id, "name": catalog.name(base_id)},
                2: {"id": pris_peers[0], "name": catalog.name(pris_peers[0])},
                3: {"id": pris_peers[1], "name": catalog.name(pris_peers[1])},
            }
            _reconcile_augment_round_tiers(pris_choices, catalog)
            self.assertEqual(pris_choices[1]["id"], pris_expected)


if __name__ == "__main__":
    unittest.main()
