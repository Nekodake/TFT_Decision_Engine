from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest

from tft_assistant.composition import comp_metrics, meta_rankings, strength_table
from tft_assistant.decisions import grounded_context
from tft_assistant.engine import rank_comps, recommend
from tft_assistant.models import GameState, Unit
from tft_assistant.data import DataStore
from tft_assistant.snapshot import parse_observation
from test_core import catalog


def with_comps(*entries):
    data = catalog()
    prototype = data.pack["comps"][0]
    data.pack["comps"] = []
    for identifier, avg, top4, win, count, core in entries:
        comp = deepcopy(prototype)
        comp.update(id=identifier, name=identifier, avg=avg, top4=top4, win=win, count=count)
        comp["builds"][0]["unit"] = core
        data.pack["comps"].append(comp)
    return data


class CompositionRankingTests(unittest.TestCase):
    def opening_data(self):
        data = catalog()
        data.entities["champions"]["Unrelated"] = {"name": "其他来牌", "cost": 1}
        return data

    def test_two_unrelated_opening_units_do_not_anchor_a_final_composition(self):
        data = self.opening_data()
        state = GameState(stage="1-4", gold=4, level=3, combat_recap={
            "side": "self", "snapshot": data.snapshot, "observed_at": datetime.now(timezone.utc).isoformat(),
            "rows": [{"id": identifier, "kind": "champion", "status": "matched"} for identifier in ("DA_19_Ahri", "Unrelated")]})
        context = grounded_context(state, data)
        self.assertEqual(context["candidates"], [])
        from tft_assistant.decisions import local_decisions
        action = local_decisions(state, data, context)["阵容方向"].action
        self.assertIn("过渡", action)
        self.assertNotIn("测试阵容", action)
        self.assertEqual(state.board, [])

    def test_opening_can_consider_confirmed_upgraded_primary(self):
        data = self.opening_data()
        state = GameState(stage="1-4", board=[Unit("DA_19_Ahri", 2), Unit("Unrelated")])
        self.assertTrue(rank_comps(state, data))
        state.board[0].stars_known = False
        self.assertEqual(rank_comps(state, data), [])

    def test_opening_can_consider_multiple_lineup_units(self):
        data = self.opening_data()
        state = GameState(stage="1-4", board=[Unit("DA_19_Ahri", stars_known=False), Unit("DA_Garen19", stars_known=False)])
        self.assertTrue(rank_comps(state, data))

    def test_opening_can_consider_observed_equipment_support(self):
        data = self.opening_data()
        state = GameState(stage="1-4", board=[Unit("DA_19_Ahri", stars_known=False), Unit("Unrelated")], items=["DA_InfinityEdge"])
        self.assertTrue(rank_comps(state, data))

    def test_unknown_stage_waits_for_support_before_naming_single_anchor(self):
        data = self.opening_data()
        self.assertEqual(rank_comps(GameState(board=[Unit("DA_19_Ahri", stars_known=False), Unit("Unrelated")]), data), [])

    def test_opening_specific_augment_can_support_single_primary(self):
        data = self.opening_data()
        data.entities["augments"]["DA_Combat"]["description"] = "测试阵容的单位获得生命值"
        state = GameState(stage="1-4", board=[Unit("DA_19_Ahri", stars_known=False)], augments=["DA_Combat"])
        self.assertTrue(rank_comps(state, data))

    def test_existing_lineup_can_rank_first_outside_global_top_half(self):
        data = catalog()
        for identifier in ("SupportA", "SupportB", "Filler", "Missing"):
            data.entities["champions"][identifier] = {"name": identifier, "cost": 3}
        prototype = deepcopy(data.pack["comps"][0])
        current = {**prototype, "id": "current", "name": "已有主轴方向", "count": 50000,
                   "avg": 4.4, "top4": .49, "win": .18,
                   "units": ["DA_19_Ahri", "SupportA", "SupportB", "Missing"],
                   "builds": [{"unit": "DA_19_Ahri", "items": ["DA_InfinityEdge"]},
                              {"unit": "SupportA", "items": ["DA_InfinityEdge"]}]}
        alternatives = [{**prototype, "id": str(i), "name": "全局高排名方向" + str(i), "count": 50000,
                         "avg": 3.8 + i * .01, "top4": .65 - i * .005, "win": .16 - i * .001,
                         "units": ["DA_Garen19", "SupportA", "SupportB", "Missing"],
                         "builds": [{"unit": "DA_Garen19", "items": ["DA_InfinityEdge"]},
                                    {"unit": "SupportA", "items": ["DA_InfinityEdge"]}]} for i in range(8)]
        data.pack["comps"] = [*alternatives, current]
        self.assertFalse(next(row for row in strength_table(data) if row["comp"]["id"] == "current")["in_pool"])
        state = GameState(stage="4-2", board=[Unit(identifier) for identifier in ("DA_19_Ahri", "SupportA", "SupportB", "Filler")])
        ranked = rank_comps(state, data)
        self.assertEqual(ranked[0].evidence["comp"]["id"], "current")
        self.assertTrue(ranked[0].evidence["primary_matched"])
        self.assertNotIn("current", [row["id"] for row in meta_rankings(data)])

    def test_single_secondary_item_holder_does_not_anchor_a_new_direction(self):
        data = catalog()
        data.pack["comps"][0]["builds"] = [{"unit": "DA_Garen19", "items": ["DA_InfinityEdge"]},
                                           {"unit": "DA_19_Ahri", "items": ["DA_InfinityEdge"]}]
        self.assertEqual(rank_comps(GameState(stage="4-2", board=[Unit("DA_19_Ahri", 2)]), data), [])

    def test_unknown_stars_do_not_imply_free_transition_or_extra_copies(self):
        data = catalog()
        advice = rank_comps(GameState(stage="4-2", board=[Unit("DA_19_Ahri", 3, stars_known=False)]), data)[0]
        reference = rank_comps(GameState(stage="4-2", board=[Unit("DA_19_Ahri", 1, stars_known=False)]), data)[0]
        self.assertIsNone(advice.evidence["switch_cost"])
        self.assertEqual(advice.score, reference.score)

    def test_goal_still_distinguishes_equally_supported_lineups(self):
        data = with_comps(("stable", 3.5, .70, .13, 30000, "DA_19_Ahri"),
                          ("win", 4.3, .52, .24, 30000, "DA_Garen19"))
        state = GameState(stage="4-2", board=[Unit("DA_19_Ahri", 2), Unit("DA_Garen19", 2)])
        self.assertEqual(rank_comps(state, data)[0].title, "stable")
        state.comp_goal = "win"
        self.assertEqual(rank_comps(state, data)[0].title, "win")

    def test_weak_high_overlap_comp_is_excluded_even_if_selected_target(self):
        data = with_comps(("weak", 5.2, .35, .08, 100000, "DA_19_Ahri"),
                          ("strong", 3.8, .64, .18, 50000, "DA_Garen19"))
        state = GameState(stage="4-1", board=[Unit("DA_19_Ahri", 3), Unit("DA_Garen19", 2)], target_comp="weak")
        ranked = rank_comps(state, data)
        self.assertEqual([entry.title for entry in ranked], ["strong"])

    def test_small_sample_perfect_win_record_cannot_enter_strong_pool(self):
        data = with_comps(("tiny", 1.1, 1.0, .9, 20, "DA_19_Ahri"),
                          ("reliable", 4.0, .59, .17, 50000, "DA_Garen19"))
        self.assertEqual([row["name"] for row in meta_rankings(data, "win")], ["reliable"])

    def test_win_goal_and_placement_goal_are_distinct_and_reject_bad_average(self):
        data = with_comps(("stable", 3.5, .70, .13, 30000, "DA_19_Ahri"),
                          ("win", 4.3, .52, .24, 30000, "DA_Garen19"),
                          ("high_variance_bad", 5.2, .30, .26, 30000, "DA_Garen19"))
        self.assertEqual(meta_rankings(data, "placement")[0]["name"], "stable")
        self.assertEqual(meta_rankings(data, "win")[0]["name"], "win")
        self.assertNotIn("high_variance_bad", [row["name"] for row in meta_rankings(data, "win")])

    def test_global_meta_does_not_become_a_recommendation_without_owned_resources(self):
        data = catalog()
        state = GameState()
        context = grounded_context(state, data)
        self.assertTrue(context["meta"]["strong"])
        self.assertEqual(context["candidates"], [])
        self.assertEqual(recommend(state, data)["阵容"], [])

    def test_unknown_items_are_not_reported_as_zero_equipment(self):
        ranked = rank_comps(GameState(board=[Unit("DA_19_Ahri", 2)]), catalog())
        self.assertIn("装备未读取", ranked[0].reasons[0])

    def test_invalid_or_impossible_stats_are_not_ranked(self):
        for changed in ({"win": .8, "top4": .5}, {"avg": float("nan")}, {"count": 0}):
            comp = dict(catalog().pack["comps"][0], **changed)
            self.assertIsNone(comp_metrics(comp))

    def test_same_carry_variants_do_not_fill_all_alternative_slots(self):
        data = with_comps(("a1", 3.8, .65, .17, 50000, "DA_19_Ahri"),
                          ("a2", 3.9, .64, .16, 50000, "DA_19_Ahri"),
                          ("g1", 4.0, .63, .15, 50000, "DA_Garen19"))
        state = GameState(stage="4-1", board=[Unit("DA_19_Ahri", 2), Unit("DA_Garen19", 2)])
        candidates = grounded_context(state, data)["candidates"]
        self.assertEqual(len(candidates), 2)

    def test_goal_is_preserved_by_new_screenshot(self):
        state = parse_observation({"scene": "unknown"}, catalog(), GameState(comp_goal="win"))
        self.assertEqual(state.comp_goal, "win")


FIXTURE = json.loads((Path(__file__).parent / "fixtures/xayah-direction-20261204.json").read_text(encoding="utf-8"))
PACK = Path(__file__).resolve().parent.parent / "data/packs" / FIXTURE["catalog_snapshot"] / "catalog.json"


@unittest.skipUnless(PACK.exists(), "requires the recorded S19 statistics snapshot")
class RecordedCompositionInputTests(unittest.TestCase):
    def test_recorded_one_four_opening_remains_flexible(self):
        data = DataStore().load(PACK)
        state = GameState(stage="1-4", gold=4, level=3, combat_recap={
            "side": "self", "snapshot": data.snapshot, "observed_at": datetime.now(timezone.utc).isoformat(),
            "rows": [{"id": identifier, "kind": "champion", "status": "matched"}
                     for identifier in ("DA_Yunara19", "DA_Malzahar19")]})
        context = grounded_context(state, data)
        self.assertEqual(context["candidates"], [])

    def test_xayah_direction_is_retrieved_with_placement_goal(self):
        # Replays recorded structured observations, not the unsaved screenshot.
        data = DataStore().load(PACK)
        state = GameState(stage=FIXTURE["stage"], comp_goal="placement", combat_recap={
            "side": "self", "snapshot": data.snapshot, "observed_at": datetime.now(timezone.utc).isoformat(),
            "rows": [{"id": identifier, "kind": "champion", "status": "matched"} for identifier in FIXTURE["accepted_ids"]]})
        context = grounded_context(state, data)
        self.assertEqual(context["candidates"][0]["id"], FIXTURE["expected_preferred_comp"])
        self.assertTrue(context["candidates"][0]["primary_matched"])
        self.assertEqual(state.board, [], "Recap references must not overwrite the current board")
