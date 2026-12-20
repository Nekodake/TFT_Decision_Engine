import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tft_assistant.bridge import EventBridge, apply_info
from tft_assistant.data import Catalog, DataStore, atomic_json
from tft_assistant.engine import recommend
from tft_assistant.models import GameState, Unit
from tft_assistant.vision import parse_number


def catalog():
    return Catalog({
        "season": 19, "patch": "19.1", "version": "16.23.1", "fetched_at": "2026-12-02T00:00:00Z",
        "entities": {
            "champions": {"DA_19_Ahri": {"name": "阿狸", "cost": 4}, "DA_Garen19": {"name": "盖伦", "cost": 1}},
            "items": {"DA_InfinityEdge": {"name": "无尽之刃"}, "DA_Component_BFSword": {"name": "暴风大剑"}, "DA_Component_SparringGloves": {"name": "拳套"}},
            "augments": {"DA_Economy": {"name": "经济强化", "description": "在3回合后获得20金币"}, "DA_Combat": {"name": "战斗强化", "description": "你的队伍获得生命值"}},
            "traits": {},
        },
        "comps": [{"id": "1", "name": "测试阵容", "units": ["DA_19_Ahri", "DA_Garen19"],
                   "builds": [{"unit": "DA_19_Ahri", "items": ["DA_InfinityEdge"], "count": 100}],
                   "count": 1000, "avg": 4.2, "top4": 0.55, "win": 0.15}],
        "tiers": {"DA_Economy": "A", "DA_Combat": "B"},
        "recipes": {"DA_InfinityEdge": ["DA_Component_BFSword", "DA_Component_SparringGloves"]},
    })


class StateAndAdviceTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog()

    def test_alias_maps_current_champion_formats(self):
        self.assertEqual(self.catalog.resolve("DA_Ahri19", "champions"), "DA_19_Ahri")
        self.assertEqual(self.catalog.resolve("阿狸", "champions"), "DA_19_Ahri")
        self.assertIsNone(self.catalog.resolve("DA_Ahri18", "champions"))
        self.assertIsNone(self.catalog.resolve("TFT18_Ahri", "champions"))

    def test_ambiguous_name_is_unknown(self):
        pack = catalog().pack
        pack["entities"]["champions"]["DA_OtherAhri19"] = {"name": "阿狸", "cost": 5}
        self.assertIsNone(Catalog(pack).match_ocr("阿狸", "champions"))

    def test_zero_and_unknown_are_distinct(self):
        self.assertEqual(parse_number("金币 0", "gold"), 0)
        self.assertIsNone(parse_number("", "gold"))
        self.assertIsNone(parse_number("13", "level"))
        self.assertIsNone(parse_number("47 64", "hp"))

    def test_stage_and_xp(self):
        self.assertEqual(parse_number("4—1", "stage"), "4-1")
        self.assertEqual(parse_number("12/60", "xp"), 12)
        self.assertIsNone(parse_number("61/60", "xp"))

    def test_invalid_state_rejected(self):
        with self.assertRaises(ValueError):
            GameState(level=0).validate()
        with self.assertRaises(ValueError):
            GameState(shop=[]).validate()

    def test_wrong_version_rejected(self):
        with self.assertRaises(ValueError):
            recommend(GameState(season=18), self.catalog)

    def test_all_four_recommendation_modules(self):
        state = GameState(stage="4-1", level=7, gold=58, hp=47, board=[Unit("DA_19_Ahri")],
                          choices=["DA_Economy", "DA_Combat"], items=["DA_Component_BFSword", "DA_Component_SparringGloves"])
        output = recommend(state, self.catalog)
        self.assertEqual(set(output), {"阵容", "海克斯", "装备", "搜牌与经济"})
        self.assertTrue(all(output.values()))
        self.assertEqual(output["装备"][0].evidence["recipe"], state.items)

    def test_missing_component_does_not_create_item(self):
        state = GameState(items=["DA_Component_BFSword"])
        output = recommend(state, self.catalog)
        self.assertFalse(any(entry.evidence.get("recipe") for entry in output["装备"]))

    def test_full_item_slots_do_not_get_fourth_item(self):
        state = GameState(board=[Unit("DA_19_Ahri", items=["DA_InfinityEdge"] * 3)], items=["DA_InfinityEdge"])
        output = recommend(state, self.catalog)
        self.assertFalse(any(entry.evidence.get("target") == "DA_19_Ahri" for entry in output["装备"]))

    def test_unknown_economy_is_not_zero_budget(self):
        output = recommend(GameState(), self.catalog)
        self.assertEqual(output["搜牌与经济"][0].title, "先确认金币与等级")

    def test_bench_duplicate_does_not_hide_two_star_carry(self):
        state = GameState(gold=58, level=7, hp=50, board=[Unit("DA_19_Ahri", 2)], bench=[Unit("DA_19_Ahri", 1)])
        output = recommend(state, self.catalog)
        roll = next(advice for advice in output["搜牌与经济"] if advice.title == "现在搜牌")
        self.assertNotIn("阿狸", roll.reasons[0])

    def test_snapshot_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            state = GameState(board=[Unit("DA_19_Ahri", 2, ["DA_InfinityEdge"])], gold=0)
            atomic_json(path, state.to_dict())
            restored = GameState.from_dict(json.loads(path.read_text(encoding="utf-8")))
            self.assertEqual(restored, state)


class EventTests(unittest.TestCase):
    def test_multiplayer_items_without_identity_preserve_inventory(self):
        state = GameState(items=["DA_InfinityEdge"])
        info = {"bench": {"item_bench": [{"summoner": "other", "bench_items": [{"name": "DA_Component_BFSword", "count": 2}]}]}}
        result, warnings = apply_info(state, info, catalog())
        self.assertEqual(result.items, state.items)
        self.assertTrue(warnings)

    def test_local_inventory_and_duplicate_components(self):
        state, _ = apply_info(GameState(), {"me": {"summoner_name": "myname#CN1"}}, catalog())
        inventory = [{"summoner": "other", "tag_line": "CN1", "bench_items": [{"name": "DA_InfinityEdge", "count": 1}]},
                     {"summoner": "myname", "tag_line": "CN1", "bench_items": [{"name": "DA_Component_BFSword", "count": 2}]}]
        result, warnings = apply_info(state, {"bench": {"item_bench": json.dumps(inventory)}}, catalog())
        self.assertEqual(result.items, ["DA_Component_BFSword"] * 2)
        self.assertEqual(warnings, [])

    def test_ambiguous_local_name_does_not_select_another_player(self):
        state = GameState(local_player="same-name", items=["DA_InfinityEdge"])
        inventory = [{"summoner": "same-name", "tag_line": tag, "bench_items": []} for tag in ("A", "B")]
        result, warnings = apply_info(state, {"bench": {"item_bench": inventory}}, catalog())
        self.assertEqual(result.items, state.items)
        self.assertTrue(warnings)

    def test_unknown_inventory_item_preserves_known_items(self):
        state = GameState(items=["DA_InfinityEdge"])
        result, warnings = apply_info(state, {"bench": {"item_bench": [{"name": "unknown", "count": 1}]}}, catalog())
        self.assertEqual(result.items, state.items)
        self.assertTrue(warnings)

    def test_empty_local_inventory_clears_old_items(self):
        state = GameState(local_player="me", items=["DA_InfinityEdge"])
        result, warnings = apply_info(state, {"bench": {"item_bench": [{"summoner": "me", "bench_items": []}]}}, catalog())
        self.assertEqual(result.items, [])
        self.assertEqual(warnings, [])

    def test_partial_event_preserves_other_fields(self):
        state = GameState(board=[Unit("DA_Garen19")], gold=20)
        result, warnings = apply_info(state, {"me": {"gold": "0"}}, catalog())
        self.assertEqual(result.gold, 0)
        self.assertEqual(result.board, state.board)
        self.assertEqual(state.gold, 20)
        self.assertEqual(warnings, [])

    def test_board_and_stars_and_equipment(self):
        info = {"board": {"board_pieces": json.dumps({"cell_1": {"name": "DA_Ahri19", "level": "2", "item_1": "DA_InfinityEdge"}})}}
        state, warnings = apply_info(GameState(), info, catalog())
        self.assertEqual(state.board, [Unit("DA_19_Ahri", 2, ["DA_InfinityEdge"])])
        self.assertEqual(warnings, [])

    def test_unknown_entity_does_not_replace_known_board(self):
        state = GameState(board=[Unit("DA_Garen19")])
        result, warnings = apply_info(state, {"board": {"board_pieces": {"cell_1": {"name": "not-a-champion"}}}}, catalog())
        self.assertEqual(result.board, state.board)
        self.assertTrue(warnings)

    def test_empty_board_event_clears_board(self):
        state = GameState(board=[Unit("DA_Garen19")])
        result, _ = apply_info(state, {"board": {"board_pieces": "{}"}}, catalog())
        self.assertEqual(result.board, [])

    def test_bridge_requires_token(self):
        bridge = EventBridge()
        try:
            url = bridge.url.split("/#")[0] + "/events"
            body = json.dumps({"info": {"me": {"gold": "58"}}}).encode()
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=3)
            self.assertEqual(error.exception.code, 403)
            request = Request(url, data=body, headers={"Content-Type": "application/json", "X-TFT-Token": bridge.token})
            with urlopen(request, timeout=3) as response:
                self.assertEqual(response.status, 200)
            self.assertEqual(bridge.events.get(timeout=1)["info"]["me"]["gold"], "58")
        finally:
            bridge.close()


if __name__ == "__main__":
    unittest.main()
