import hashlib
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from tft_assistant.decisions import grounded_context, local_decisions, validate_decisions
from tft_assistant.models import GameState, Unit
from tft_assistant.snapshot import parse_observation
from tft_assistant.unit_identity import reference_atlas, reference_directory, reconcile_identities, unit_regions
from test_core import catalog


def identity_case(first="莫德凯撒", second="德莱文", **changes):
    data = catalog()
    data.entities["champions"].update({"DA_Draven19": {"name": "德莱文", "cost": 3},
                                       "DA_Mordekaiser19": {"name": "莫德凯撒", "cost": 5}})
    data = type(data)(data.pack)  # Rebuild name aliases.
    raw = {"scene": "combat", "view": "self", "stage": "1-2", "board": [
        {"name": first, "stars": 1, "items": [], "confidence": 0.95, "bbox": [200, 400, 300, 650]}],
        "confidence": {"board": 0.95, "stage": 0.98}}
    entry = {"slot": "board:0", "name": second, "kind": "champion", "side": "self", "basis": "reference_match",
             "visible_text": None, "details": "双斧、头盔等可见区别特征与头像比较", "confidence": 0.96,
             "stars": 1, "stars_confidence": 0.96}
    entry.update(changes)
    regions, crops = unit_regions(raw, Image.new("RGB", (2560, 1369)))
    checked = reconcile_identities(raw, {"units": [entry]}, regions, data, {"DA_Draven19", "DA_Mordekaiser19"})
    return data, raw, checked, crops


class UnitIdentityTests(unittest.TestCase):
    def test_reported_draven_mordekaiser_conflict_is_not_used_for_comp(self):
        data, raw, checked, _ = identity_case()
        state = parse_observation(raw, data, identity_review=checked)
        self.assertEqual(state.board, [])
        self.assertNotIn("board", state.known_fields)
        self.assertEqual(state.unit_observations[0]["name"], "莫德凯撒")
        self.assertEqual(state.unit_observations[0]["review_name"], "德莱文")
        context = grounded_context(state, data)
        self.assertEqual(context["candidates"], [])
        self.assertNotIn("name", context["state"]["unit_observations"][0])
        fallback = local_decisions(state, data, context)
        suggestions, warnings = validate_decisions({"decisions": [{"topic": "阵容方向", "action": "追莫德凯撒二星",
            "why": ["场上有莫德凯撒"], "target": "1", "status": "ready"}]}, state, data, fallback, context)
        self.assertEqual(suggestions["阵容方向"].status, "blocked")
        self.assertNotIn("莫德凯撒", suggestions["阵容方向"].action)
        self.assertTrue(warnings)

    def test_same_name_and_current_reference_supports_draven(self):
        data, raw, checked, crops = identity_case("德莱文", "德莱文")
        state = parse_observation(raw, data, identity_review=checked)
        self.assertEqual(state.board, [Unit("DA_Draven19")])
        self.assertEqual(crops.size, (256, 284))
        self.assertIn("board", state.known_fields)

    def test_high_cost_is_not_rejected_by_stage_alone(self):
        data, raw, checked, _ = identity_case("莫德凯撒", "莫德凯撒")
        state = parse_observation(raw, data, identity_review=checked)
        self.assertEqual(state.board, [Unit("DA_Mordekaiser19")])

    def test_single_opening_unit_does_not_force_final_comp_even_if_review_agrees(self):
        data, raw, checked, _ = identity_case("德莱文", "德莱文")
        state = parse_observation(raw, data, identity_review=checked)
        context = grounded_context(state, data)
        self.assertEqual(context["candidates"], [])
        decision = local_decisions(state, data, context)["阵容方向"]
        self.assertIsNone(decision.target)
        self.assertIn("过渡", decision.action)

    def test_identity_can_be_kept_when_star_count_is_unconfirmed(self):
        data, raw, checked, _ = identity_case("德莱文", "德莱文", stars=3)
        state = parse_observation(raw, data, identity_review=checked)
        self.assertEqual(state.board[0].id, "DA_Draven19")
        self.assertFalse(state.board[0].stars_known)
        self.assertNotIn("board", state.known_fields)
        self.assertTrue(any("星级未确认" in warning for warning in state.uncertain))

    def test_champion_trait_and_special_unit_are_separate(self):
        data, raw, checked, _ = identity_case("德莱文", "德莱文")
        data.entities["traits"]["DA_Demon"] = {"name": "摇滚恶魔"}
        data = type(data)(data.pack)
        raw["board"].append({"name": "摇滚恶魔", "stars": 3, "items": [], "confidence": 0.99})
        raw["traits"] = ["摇滚恶魔"]
        raw["special_units"] = [{"name": "摇滚恶魔", "kind": "unknown", "bbox": [500, 400, 600, 650]}]
        state = parse_observation(raw, data, identity_review=checked)
        self.assertEqual([unit.id for unit in state.board], ["DA_Draven19"])
        self.assertEqual(state.traits, ["DA_Demon"])
        self.assertEqual(state.special_units[0]["name"], "摇滚恶魔")

    def test_reference_match_without_reference_is_not_accepted(self):
        data, raw, _, _ = identity_case("德莱文", "德莱文")
        regions, _ = unit_regions(raw, Image.new("RGB", (640, 360)))
        answer = {"units": [{"slot": "board:0", "name": "德莱文", "kind": "champion", "side": "self",
                             "basis": "reference_match", "details": "双斧", "confidence": 0.99}]}
        checked = reconcile_identities(raw, answer, regions, data, set())
        self.assertEqual(parse_observation(raw, data, identity_review=checked).board, [])

    def test_enemy_and_npc_are_not_adopted_even_with_high_confidence(self):
        for change in ({"side": "opponent"}, {"kind": "npc"}, {"kind": "little_legend"}, {"basis": "uncertain"}, {"details": ""}):
            with self.subTest(change=change):
                data, raw, checked, _ = identity_case("德莱文", "德莱文", **change)
                self.assertEqual(parse_observation(raw, data, identity_review=checked).board, [])

    def test_missing_invalid_or_huge_box_cannot_claim_local_review(self):
        data, raw, _, _ = identity_case()
        for box in (None, [0, 0, 1000, 1000], [300, 400, 200, 600], [-1, 2, 30, 90], [2, float("nan"), 30, 90]):
            raw["board"][0]["bbox"] = box
            self.assertEqual(unit_regions(raw, Image.new("RGB", (640, 360))), ([], None))

    def test_portraits_are_isolated_by_season_version_and_entity_mapping(self):
        data = catalog()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = reference_directory(data, root)
            directory.mkdir()
            Image.new("RGB", (128, 128), "red").save(directory / (hashlib.sha256(b"DA_19_Ahri").hexdigest()[:20] + ".png"))
            atlas, names = reference_atlas(data, root)
            self.assertIsNotNone(atlas)
            self.assertEqual(names, {"DA_19_Ahri"})
            data.version = "17.1.1"
            self.assertEqual(reference_atlas(data, root), (None, set()))
            data.version = "16.23.1"
            data.season = 20
            self.assertEqual(reference_atlas(data, root), (None, set()))


if __name__ == "__main__":
    unittest.main()
