import copy
import unittest

from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import Catalog
from test_core import catalog


def rich_catalog():
    pack = copy.deepcopy(catalog().pack)
    pack["entities"]["items"]["DA_Test_Emblem"] = {"name": "测试转职纹章"}
    pack["raw"] = {
        "unit_items": {"units": {"DA_19_Ahri": {"items": [
            {"itemName": "DA_Test_Emblem"}, {"itemName": "DA_InfinityEdge"}]}}},
        "comps": {"results": {"data": {"cluster_details": {"1": {
            "levelling": "Fast 8", "overall": {"count": 80, "avg": 3.8},
            "builds": [{"unit": "DA_19_Ahri", "buildName": ["DA_InfinityEdge", "DA_Test_Emblem"], "count": 21, "avg": 2.9}],
            "trends": [{"day": "2026-12-04T00:00:00.000Z", "count": 25, "avg": 4.1}],
        }}}}},
        "stats": {"results": [{"cluster": "1", "places": [150, 150, 125, 125, 100, 100, 125, 125, 1000]}]},
    }
    return Catalog(pack)


class CompLibraryTests(unittest.TestCase):
    def test_top_fifteen_is_not_limited_to_half_of_qualified_pool(self):
        c = catalog()
        base = c.pack["comps"][0]
        c.pack["comps"] = [{**base, "id": str(i), "count": 10000, "win": .3 - i * .005} for i in range(28)]
        library = CompLibrary(c)
        for goal in ("win", "placement"):
            self.assertEqual(len(library.entries(goal)), 15)
        self.assertEqual([row["id"] for row in library.entries()], [str(i) for i in range(15)])
        self.assertEqual(len(library.entries(query="阿狸")), 15)

    def test_reference_pool_does_not_need_player_state_and_excludes_bad_samples(self):
        c = catalog()
        base = c.pack["comps"][0]
        for identifier, changes in (("small", {"count": 999}), ("weak", {"avg": 6}), ("invalid", {"win": 2})):
            c.pack["comps"].append({**base, "id": identifier, **changes})
        self.assertEqual([row["id"] for row in CompLibrary(c).entries()], ["1"])

    def test_selected_goal_changes_sorting(self):
        c = catalog()
        base = c.pack["comps"][0]
        c.pack["comps"] = [{**base, "id": "win", "count": 10000, "avg": 4.2, "top4": .53, "win": .25},
                           {**base, "id": "stable", "count": 10000, "avg": 3.9, "top4": .65, "win": .14}]
        library = CompLibrary(c)
        self.assertEqual(library.entries("win")[0]["id"], "win")
        self.assertEqual(library.entries("placement")[0]["id"], "stable")

    def test_search_checks_champions_items_names_and_all_tokens(self):
        library = CompLibrary(rich_catalog())
        self.assertEqual(len(library.entries(query="阿狸 无尽")), 1)
        self.assertEqual(len(library.entries(query="测试阵容")), 1)
        self.assertEqual(library.entries(query="阿狸 不存在的棋子"), [])
        self.assertEqual(len(library.entries(query=" · 阿狸")), 1)
        c = rich_catalog()
        c.pack["entities"]["champions"]["DA_Garen19"]["name"] = "卡蜜尔"
        self.assertEqual(len(CompLibrary(Catalog(c.pack)).entries(query="卡密尔")), 1)

    def test_special_build_is_not_a_default_generic_item_choice(self):
        library = CompLibrary(rich_catalog())
        entry = library.entries()[0]
        self.assertEqual([item["id"] for item in entry["gear"][0]["summary"]], ["DA_InfinityEdge"])
        detail = library.details("1")
        self.assertTrue(detail["source_builds"][0]["conditional"])
        self.assertEqual(detail["source_builds"][0]["count"], 21)
        self.assertEqual(detail["stats"]["count"], 1000)
        self.assertEqual(detail["detail_count"], 80)
        self.assertEqual(detail["source_builds"][0]["items"][1]["condition"], "需要对应转职")

    def test_missing_raw_data_still_has_roster_gear_and_actual_recipe(self):
        detail = CompLibrary(catalog()).details("1")
        self.assertEqual(len(detail["units"]), 2)
        self.assertEqual([part["name"] for part in detail["gear"][0]["choices"][0]["components"]], ["暴风大剑", "拳套"])
        self.assertEqual(detail["places"], [])
        self.assertEqual(detail["levelling"], "")
        self.assertIsNone(detail["source_builds"][0]["avg"])

    def test_unknown_recipe_never_implies_uncraftable(self):
        library = CompLibrary(catalog())
        item = library.item("DA_Component_BFSword")
        self.assertEqual(item["condition"], "获取条件待核对")
        self.assertEqual(item["components"], [])

    def test_distribution_ignores_ninth_total_and_rejects_mismatched_window(self):
        c = rich_catalog()
        self.assertEqual(len(CompLibrary(c).details("1")["places"]), 8)
        c.pack["raw"]["stats"]["results"][0]["places"][0] = 1
        self.assertEqual(CompLibrary(c).details("1")["places"], [])

    def test_utc_trend_bucket_and_source_route_are_preserved(self):
        detail = CompLibrary(rich_catalog()).details("1")
        self.assertEqual(detail["trends"][0]["day"], "2026-12-04")
        self.assertEqual(detail["levelling"], "Fast 8")
        self.assertIn("升8", detail["guide_title"])
        self.assertNotIn("positions", detail)

    def test_related_only_uses_qualified_references(self):
        c = catalog()
        base = c.pack["comps"][0]
        c.pack["comps"].extend([{**base, "id": "2", "name": "同核心变体"},
                                {**base, "id": "bad", "avg": 7}])
        self.assertEqual([row["id"] for row in CompLibrary(c).details("1")["related"]], ["2"])

    def test_switching_season_does_not_reuse_previous_roster(self):
        pack = copy.deepcopy(catalog().pack)
        pack["season"] = 20
        pack["entities"]["champions"] = {"TFT20_New": {"name": "新赛季棋子", "cost": 2}}
        pack["comps"][0].update(units=["TFT20_New"], builds=[])
        library = CompLibrary(Catalog(pack))
        self.assertEqual([unit["name"] for unit in library.entries()[0]["units"]], ["新赛季棋子"])
        self.assertEqual(library.entries(query="阿狸"), [])


if __name__ == "__main__":
    unittest.main()
