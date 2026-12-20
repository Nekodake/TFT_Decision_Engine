from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from tft_assistant.data import DataStore, DATA
from tft_assistant.decisions import grounded_context, local_decisions
from tft_assistant.hybrid import HybridAdvisor, merge_supplement
from tft_assistant.model_api import ModelError, ModelSettings
from tft_assistant.models import GameState
from tft_assistant.visual_attributes import ItemIcons, item_directory, scan_inventory, scan_unit_slots
from test_core import catalog
from test_strategy import MockModelServer


def local_visual():
    return {"inventory": {"visible": True, "complete": True, "items": ["DA_Component_BFSword", "DA_Component_SparringGloves"], "evidence": []},
            "slots": [{"slot": 0, "location": "board", "bbox": [200, 300, 340, 600], "healthbar": [210, 330, 300, 340],
                       "items": ["DA_InfinityEdge"], "item_count": 1, "item_evidence": []}]}


def base_state():
    return GameState(stage="4-1", gold=48, level=7, items=["DA_Component_BFSword", "DA_Component_SparringGloves"], known_fields=["stage", "gold", "level", "items"],
                     equipment_slots=deepcopy(local_visual()["slots"]), combat_recap={"side": "self", "snapshot": None,
                     "observed_at": datetime.now(timezone.utc).isoformat(), "rows": [{"id": "DA_19_Ahri", "name": "阿狸", "kind": "champion", "status": "matched",
                         "bbox": [920, 180, 40, 40], "stars": 2, "stars_known": True}], "warnings": [], "elapsed_ms": 1, "notice": "上场统计"})


def answer(**changes):
    result = {"scene": "board", "view": "self", "recap_side": "self", "hp": 26,
              "hp_evidence": {"owner_name_bbox": [910, 80, 990, 120], "local_name_bbox": [200, 400, 300, 440]},
              "assignments": [{"slot": 0, "id": "DA_19_Ahri", "stars": 2, "confidence": .97}],
              "choices": None, "augments": None, "carousel": None, "confidence": {"view": .98, "hp": .98}}
    result.update(changes)
    return result


def fake_ocr():
    ocr = Mock()
    ocr.read_text_boxes.return_value = {"owner_name": {"text": "本人", "confidence": .99}, "local_name": {"text": "本人", "confidence": .99},
                                        "hp": {"text": "26", "confidence": .99}}
    ocr.find_arena_name.return_value = {"matched": True, "confidence": .99}
    ocr.read.return_value = {"readings": [{"field": "stage", "value": "4-1", "confidence": .99, "raw": "4-1"},
                                        {"field": "gold", "value": 48, "confidence": .99, "raw": "48"},
                                        {"field": "level", "value": 7, "confidence": .99, "raw": "7级"},
                                        {"field": "xp", "value": 4, "confidence": .99, "raw": "4/60"}]}
    return ocr


class AttributeMergeTests(unittest.TestCase):
    def merge(self, raw=None, ocr=None):
        return merge_supplement(base_state(), raw or answer(), catalog(), Image.new("RGB", (1000, 600)), deepcopy(local_visual()), ocr or fake_ocr())

    def test_verified_hp_inventory_stars_and_equipment_are_distinct(self):
        raw, ocr = answer(), fake_ocr()
        raw["assignments"][0]["name_bbox"] = [220, 380, 290, 410]
        ocr.read_text_boxes.return_value["unit:0"] = {"text": "阿狸", "confidence": .99}
        state, evidence = self.merge(raw, ocr)
        self.assertEqual(state.hp, 26)
        self.assertTrue(evidence["hp"]["accepted"])
        self.assertEqual(state.items, ["DA_Component_BFSword", "DA_Component_SparringGloves"])
        self.assertEqual(state.board[0].items, ["DA_InfinityEdge"])
        self.assertEqual(state.board[0].stars, 2)
        self.assertTrue(state.board[0].stars_known)
        self.assertNotIn("board", state.known_fields)
        self.assertEqual(state.unit_observations[0]["status"], "supported")
        self.assertEqual(local_decisions(state, catalog())["D牌时机"].status, "conditional")

    def test_enemy_or_unknown_view_never_binds_current_units_or_hp(self):
        for view in ("opponent", "unknown"):
            state, _ = self.merge(answer(view=view))
            self.assertEqual(state.board, [])
            self.assertIsNone(state.hp)
            self.assertEqual(state.combat_recap["side"], "unknown")

    def test_wrong_player_and_wrong_number_fail_hp_verification(self):
        for field, replacement in (("local_name", {"text": "对手", "confidence": .99}), ("hp", {"text": "62", "confidence": .99})):
            ocr = fake_ocr()
            ocr.read_text_boxes.return_value[field] = replacement
            state, evidence = self.merge(ocr=ocr)
            self.assertIsNone(state.hp)
            self.assertFalse(evidence["hp"]["accepted"])

    def test_same_frame_roster_and_local_slot_are_required(self):
        for change in ({"id": "DA_Garen19"}, {"slot": 999}, {"confidence": .7}):
            raw = answer()
            raw["assignments"][0].update(change)
            state, _ = self.merge(raw)
            self.assertEqual(state.board, [])

    def test_name_text_from_another_area_cannot_confirm_a_slot(self):
        raw, ocr = answer(), fake_ocr()
        raw["assignments"][0]["name_bbox"] = [300, 900, 400, 980]
        ocr.read_text_boxes.return_value["unit:0"] = {"text": "阿狸", "confidence": .99}
        state, _ = self.merge(raw, ocr)
        self.assertEqual(state.board, [])

    def test_duplicate_assignments_and_star_disagreement_are_not_silently_adopted(self):
        raw = answer()
        raw["assignments"][0]["stars"] = 3
        raw["assignments"].append(deepcopy(raw["assignments"][0]))
        state, evidence = self.merge(raw)
        self.assertEqual(state.board, [])
        self.assertEqual(len(evidence["assignments"]), 1)
        self.assertIsNone(state.equipment_slots[0]["proposed_stars"])

    def test_legacy_fabricated_names_and_boxes_cannot_create_equipment(self):
        raw = answer(assignments=[])
        raw["unit_states"] = [{"id": "DA_19_Ahri", "identity_basis": "readable_name", "name_bbox": [300, 900, 400, 980], "item_icons": [{"name": "无尽之刃", "bbox": [300, 900, 400, 980]}]}]
        raw["inventory_icons"] = [{"name": "无尽之刃", "bbox": [30, 250, 50, 280]}]
        state, _ = self.merge(raw)
        self.assertEqual(state.board, [])
        self.assertEqual(state.items, base_state().items)

    def test_model_mapping_without_readable_name_is_only_a_proposal(self):
        state, _ = self.merge()
        self.assertEqual(state.board, [])
        self.assertEqual(state.equipment_slots[0]["proposed_id"], "DA_19_Ahri")
        self.assertEqual(state.unit_observations[0]["status"], "unconfirmed")
        self.assertNotIn("board", state.known_fields)


class HybridPipelineTests(unittest.TestCase):
    def run_pipeline(self, settings, on_progress=None, **kwargs):
        matcher = Mock()
        matcher.read.return_value = deepcopy(base_state().combat_recap)
        with patch("tft_assistant.hybrid.scan_inventory", return_value=deepcopy(local_visual()["inventory"])), \
             patch("tft_assistant.hybrid.scan_unit_slots", return_value=deepcopy(local_visual()["slots"])):
            return HybridAdvisor(settings, matcher, fake_ocr(), Mock(), on_progress=on_progress, **kwargs).analyze(Image.new("RGB", (1000, 600)), catalog())

    def test_one_real_http_request_and_local_progress_before_final_merge(self):
        server = MockModelServer([answer()])
        self.addCleanup(server.close)
        progress = []
        result = self.run_pipeline(server.settings, progress.append)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(result["request_count"], 1)
        self.assertEqual(result["state"]["hp"], 26)
        self.assertEqual(result["state"]["xp_max"], 60)
        self.assertEqual(result["state"]["board"], [])
        self.assertEqual(result["state"]["equipment_slots"][0]["items"], ["DA_InfinityEdge"])
        self.assertEqual(result["state"]["equipment_slots"][0]["proposed_id"], "DA_19_Ahri")
        self.assertEqual(result["usage"][0]["total_tokens"], 123)
        self.assertTrue(progress and progress[0]["partial"])
        self.assertEqual(len(server.requests[0]["messages"][1]["content"]), 4)
        self.assertEqual(server.requests[0]["max_tokens"], 1000)

    def test_no_key_or_consent_keeps_local_attributes_without_calling(self):
        client = Mock(calls=0, usage=[])
        result = self.run_pipeline(ModelSettings(), client=client)
        client.complete.assert_not_called()
        self.assertEqual(result["request_count"], 0)
        self.assertEqual(result["state"]["hp"], 26)
        self.assertEqual(len(result["state"]["equipment_slots"]), 1)
        self.assertIn("supplement_error", result)

    def test_failed_request_is_not_retried_and_local_state_survives(self):
        server = MockModelServer([], status=429)
        self.addCleanup(server.close)
        result = self.run_pipeline(server.settings)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(result["state"]["gold"], 48)
        self.assertIn("supplement_error", result)

    def test_cancelled_analysis_never_starts_a_request(self):
        client = Mock(calls=0, usage=[])
        with self.assertRaisesRegex(ModelError, "取消"):
            self.run_pipeline(ModelSettings(), client=client, cancelled=lambda: True)
        client.complete.assert_not_called()


class ItemIconEvidenceTests(unittest.TestCase):
    def test_item_identity_is_independent_of_model_name(self):
        data = catalog()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = item_directory(data, root)
            target.mkdir(parents=True)
            pixels = np.random.default_rng(32).integers(0, 256, (32, 32, 3), dtype=np.uint8)
            icon = Image.fromarray(pixels)
            icon.resize((96, 96)).save(target / (hashlib.sha256(b"DA_InfinityEdge").hexdigest()[:20]+".png"))
            frame = Image.new("RGB", (1000, 600))
            frame.paste(icon, (20, 180))
            result = ItemIcons(data, root).identify(frame, [20, 300, 52, 353.3333])
            self.assertEqual(result["status"], "matched")
            self.assertEqual(result["id"], "DA_InfinityEdge")


PACK = DATA / "packs/s19_2026-12-04T09-17-33+00-00_44346c/catalog.json"
FRAME = DATA / "history/recognition-cases/live-output-statistics-holdout-20261203.png"


@unittest.skipUnless(PACK.exists() and FRAME.exists(), "requires local S19 icon fixtures")
class RealLocalAttributesTests(unittest.TestCase):
    def test_recorded_wrong_owner_response_cannot_enter_owned_units(self):
        from tft_assistant.recap import RecapRecognizer
        data = DataStore().load(PACK)
        icons = ItemIcons(data)
        if not icons.templates:
            self.skipTest("requires cached item icons")
        image = Image.open(FRAME).convert("RGB")
        visual = {"inventory": scan_inventory(image, icons), "slots": scan_unit_slots(image, icons)}
        recap = RecapRecognizer(data).read(image, side="self")
        raw = json.loads((Path(__file__).parent/"fixtures/supplement-wrong-owner-20261204.json").read_text(encoding="utf-8"))
        ocr = fake_ocr()
        ocr.read_text_boxes.return_value["hp"] = {"text": "85", "confidence": .99}
        base = GameState(stage="3-5", gold=74, level=6, combat_recap=recap, equipment_slots=visual["slots"])
        state, _ = merge_supplement(base, raw, data, image, visual, ocr)
        self.assertEqual(state.board, [])
        self.assertTrue(any(slot.get("proposed_id") for slot in state.equipment_slots))
        self.assertEqual({item for slot in state.equipment_slots for item in slot["items"]},
                         {item for slot in visual["slots"] for item in slot["items"]})

    def test_recap_star_marks_and_occlusion_are_read_independently_of_identity(self):
        from tft_assistant.recap import RecapRecognizer
        data = DataStore().load(PACK)
        matcher = RecapRecognizer(data)
        if not matcher.templates:
            self.skipTest("requires cached portraits")
        result = matcher.read(Image.open(FRAME), side="self")
        self.assertEqual([row.get("stars") for row in result["rows"] if row.get("kind") == "champion"], [2, 2, 1, 2, 2, 1])
        original = matcher.read(Image.open(DATA/"history/recognition-cases/live-output-statistics-20261203.png"), side="self")
        varus = next(row for row in original["rows"] if row.get("name") == "韦鲁斯")
        self.assertFalse(varus["stars_known"], "Cursor-covered stars must not become a guessed gold one-star mark")

    def test_inventory_and_equipped_icons_are_not_conflated(self):
        data = DataStore().load(PACK)
        icons = ItemIcons(data)
        if not icons.templates:
            self.skipTest("requires the official item cache")
        image = Image.open(FRAME).convert("RGB")
        inventory = scan_inventory(image, icons)
        self.assertEqual(set(inventory["items"]), {"DA_Consumable_ItemRemover", "DA_Reforger"})
        slots = scan_unit_slots(image, icons)
        equipped = {item for slot in slots for item in slot["items"]}
        self.assertTrue({"DA_InfinityEdge", "DA_GuinsoosRageblade", "DA_SunfireCape"} <= equipped)
        self.assertFalse(slots[6]["items"], "A blue character model must not become a Tear icon")


if __name__ == "__main__":
    unittest.main()
