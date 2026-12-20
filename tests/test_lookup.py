from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from test_academy import academy_catalog, payloads
from tft_assistant.academy import normalize
from tft_assistant.augment_ocr import AugmentOCRAdvisor, load_regions
from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import Catalog, atomic_json
from tft_assistant.lookup import component_plan, positioning, compare_augments, augment_search
from tft_assistant.models import GameState


def lookup_catalog():
    c = academy_catalog()
    c.entities["augments"]["DA_Tools"] = {"name": "工具强化", "description": "获得一件装备"}
    c.pack["academy"]["augment_tiers"]["2-1"].update({
        "DA_Combat": {"tier": "A", "provider": "TFT Academy"},
        "DA_Tools": {"tier": "C", "provider": "TFT Academy"}})
    return Catalog(c.pack)


class LocalLookupTests(unittest.TestCase):
    def test_duplicate_items_cost_duplicate_components_and_held_parts_are_subtracted_once(self):
        c = academy_catalog()
        identifier = c.pack["academy"]["comps"][0]["id"]
        plan = component_plan(c, identifier, {"DA_Component_BFSword": 1, "DA_Component_SparringGloves": 2})
        self.assertEqual(plan["required"], {"DA_Component_BFSword": 2, "DA_Component_SparringGloves": 2})
        self.assertEqual(plan["missing"], {"DA_Component_BFSword": 1})
        self.assertEqual(plan["items"]["DA_InfinityEdge"], 2)
        self.assertEqual(component_plan(c, identifier, carriers=[])["required"], {})

    def test_unknown_recipe_is_not_counted_as_free_or_guessed(self):
        c = academy_catalog()
        comp = c.pack["academy"]["comps"][0]
        c.pack["recipes"] = {}
        plan = component_plan(c, comp["id"])
        self.assertEqual(plan["required"], {})
        self.assertEqual(len(plan["unknown"]), 2)
        with self.assertRaises(ValueError):
            component_plan(c, comp["id"], {"DA_Component_BFSword": -1})

    def test_academy_recipe_overrides_old_recipe_without_cross_season_data(self):
        c = academy_catalog()
        c.pack["recipes"] = {}
        c.pack["academy"]["recipes"] = {"DA_InfinityEdge": ["DA_Component_BFSword", "DA_Component_SparringGloves"]}
        self.assertEqual(component_plan(c, c.pack["academy"]["comps"][0]["id"])["source"], "TFT Academy")

    def test_position_mapping_keeps_back_right_and_front_left_orientation(self):
        c = academy_catalog()
        comp = c.pack["academy"]["comps"][0]
        comp["position_units"] += [{"id": None, "source_id": "TFT19_Unknown", "board_index": 4, "items": []},
                                   {"id": "DA_Garen19", "board_index": 4}, {"id": "DA_Garen19", "board_index": 99}]
        board = positioning(c, comp["id"])
        ahri = next(unit for unit in board["cells"] if unit.get("id") == "DA_19_Ahri")
        self.assertEqual((ahri["row"], ahri["column"]), (3, 6))
        special = next(unit for unit in board["cells"] if unit.get("id") is None)
        self.assertEqual((special["row"], special["column"]), (0, 4))
        self.assertEqual(len(board["duplicates"]), 1)
        self.assertEqual(len(board["unplaced"]), 1)

    def test_source_assets_supply_only_current_season_resolved_component_pairs(self):
        c = academy_catalog()
        assets = {"items": [{"apiName": "DA_InfinityEdge", "set": 19,
                              "composition": ["DA_Component_BFSword", "DA_Component_SparringGloves"], "updated": "2026-12-07T00:00:00Z"},
                             {"apiName": "DA_Component_BFSword", "set": 20, "composition": ["DA_InfinityEdge", "DA_InfinityEdge"]}]}
        data = normalize(c, *payloads(), "19.1b", assets)
        self.assertEqual(data["recipes"], {"DA_InfinityEdge": ["DA_Component_BFSword", "DA_Component_SparringGloves"]})

    def test_search_finds_conditional_comps_outside_top_fifteen(self):
        c = academy_catalog()
        template = c.pack["academy"]["comps"][0]
        c.pack["academy"]["comps"] = [{**deepcopy(template), "id": str(i), "name": "参考" + str(i)} for i in range(18)]
        c.pack["academy"]["comps"][-1].update(name="目标条件阵容", tier="X")
        library = CompLibrary(c)
        self.assertEqual(len(library.entries()), 15)
        self.assertEqual(len(library.entries(all_comps=True)), 18)
        self.assertEqual([row["id"] for row in library.entries(query="目标条件阵容")], ["17"])

    def test_augment_comparison_uses_actual_options_stage_and_explains_target_relation(self):
        c = lookup_catalog()
        comp = c.pack["academy"]["comps"][0]
        comp["recommended_augments"] = ["DA_Combat"]
        rows = compare_augments(c, ["经济强化", "战斗强化", "工具强化"], "2-1", comp["id"])
        self.assertTrue(rows["fully_rated"])
        self.assertEqual(rows["best"]["id"], "DA_Combat")
        self.assertTrue(rows["choices"][1]["related"])
        self.assertIn("目标阵容", " ".join(rows["choices"][1]["reasons"]))
        later = compare_augments(c, ["经济强化", "战斗强化", "工具强化"], "4-2", comp["id"])
        self.assertEqual(later["best"]["id"], "DA_Economy")
        self.assertFalse(later["fully_rated"])

    def test_missing_duplicate_or_unrated_options_cannot_be_silently_filled(self):
        c = lookup_catalog()
        for choices in (["经济强化", "", "工具强化"], ["经济强化", "经济强化", "工具强化"], ["经济强华", "战斗强化", "工具强化"]):
            result = compare_augments(c, choices, "2-1")
            self.assertFalse(result["complete"])
            self.assertIn("已评级选项中", result["action"])
        result = compare_augments(c, ["经济强化", "战斗强化", "工具强化"], None)
        self.assertEqual(result["choices"][1]["rating"], {})

    def test_equal_scores_are_presented_as_ties(self):
        c = lookup_catalog()
        c.pack["academy"]["augment_tiers"]["2-1"]["DA_Combat"]["tier"] = "B"
        result = compare_augments(c, ["经济强化", "战斗强化", "工具强化"], "2-1")
        self.assertEqual(len(result["ties"]), 2)
        self.assertIn("并列", result["action"])

    def test_search_works_on_description_without_invoking_a_model(self):
        c = lookup_catalog()
        self.assertEqual(augment_search(c, "金币")[0]["id"], "DA_Economy")


class AugmentOCRTests(unittest.TestCase):
    def setUp(self):
        self.c = lookup_catalog()
        self.image = Image.new("RGB", (1920, 1080))
        self.ocr = Mock()
        self.ocr.read_text_boxes.return_value = {"stage": {"text": "2-1", "confidence": .99},
            **{f"choice_{i}": {"text": text, "confidence": .98} for i, text in enumerate(("经济强化", "战斗强化", "工具强化"), 1)}}

    def test_only_four_small_regions_are_read_once_without_model_or_legacy_board(self):
        with patch("tft_assistant.model_api.VisionClient.complete", side_effect=AssertionError("No API")):
            result = AugmentOCRAdvisor(self.ocr).analyze(self.image, self.c)
        self.assertEqual(self.ocr.read_text_boxes.call_count, 1)
        self.assertEqual(set(self.ocr.read_text_boxes.call_args.args[1]), {"stage", "choice_1", "choice_2", "choice_3"})
        self.assertEqual(result["request_count"], 0)
        self.assertEqual(result["state"]["choices"], ["DA_Economy", "DA_Combat", "DA_Tools"])
        self.assertEqual(result["state"]["board"], [])

    def test_partial_name_and_effect_text_are_never_promoted_to_visible_titles(self):
        self.ocr.read_text_boxes.return_value["choice_1"]["text"] = "经济强华"
        self.ocr.read_text_boxes.return_value["choice_2"]["text"] = "战斗强化获得生命值"
        result = AugmentOCRAdvisor(self.ocr).analyze(self.image, self.c)
        self.assertEqual(result["state"]["choices"], ["DA_Tools"])
        self.assertFalse(result["augment_comparison"]["complete"])
        self.assertIsNone(result["augment_readings"][0]["id"])
        self.assertTrue(result["augment_readings"][0]["suggestions"])

    def test_low_confidence_and_duplicate_titles_stay_unconfirmed(self):
        self.ocr.read_text_boxes.return_value["choice_1"]["confidence"] = .5
        self.ocr.read_text_boxes.return_value["choice_3"]["text"] = "战斗强化"
        result = AugmentOCRAdvisor(self.ocr).analyze(self.image, self.c)
        self.assertNotIn("choices", result["state"]["known_fields"])
        self.assertEqual(result["state"]["choices"], ["DA_Combat"])

    def test_stage_is_fresh_and_only_explicit_override_can_reuse_a_manual_stage(self):
        self.ocr.read_text_boxes.return_value["stage"] = {"text": "", "confidence": 0}
        previous = GameState(stage="4-2", target_comp=self.c.pack["academy"]["comps"][0]["id"])
        result = AugmentOCRAdvisor(self.ocr).analyze(self.image, self.c, previous)
        self.assertIsNone(result["state"]["stage"])
        self.assertEqual(result["state"]["target_comp"], previous.target_comp)
        result = AugmentOCRAdvisor(self.ocr).analyze(self.image, self.c, previous, stage_override="2-1")
        self.assertEqual(result["state"]["stage"], "2-1")

    def test_calibration_is_validated_and_not_reused_for_a_different_aspect_ratio(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"regions.json"
            atomic_json(path, {"aspect": 16/9, "regions": {"choice_1": [.1, .2, .2, .1], "choice_2": [-1, 0, 3, 4]}})
            calibrated = load_regions((1920,1080), path)
            self.assertEqual(calibrated["choice_1"], [.1, .2, .2, .1])
            self.assertNotEqual(calibrated["choice_2"], [-1, 0, 3, 4])
            self.assertNotEqual(load_regions((1024,768), path)["choice_1"], calibrated["choice_1"])


if __name__ == "__main__":
    unittest.main()
