from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_core import catalog
from test_daily_update import stat_sources
from tft_assistant.academy import normalize, parse_page, reference, augment_rating
from tft_assistant.comp_library import CompLibrary
from tft_assistant.composition import meta_rankings
from tft_assistant.data import Catalog, DataStore
from tft_assistant.decisions import grounded_context, local_decisions
from tft_assistant.engine import rank_comps
from tft_assistant.models import GameState, Unit


def payloads():
    guides = {"guides": [{"set": 19, "isPublic": True, "tier": "A", "title": "Example " + str(index),
                          "compSlug": f"set-19-example-{index}", "displayIndex": index,
                          "mainChampion": {"apiName": "DA_Ahri19"}, "style": "4-Cost Fast 8",
                          "updated": "2026-12-07 00:00:00.000Z",
                          "finalComp": [{"apiName": "DA_19_Ahri", "items": ["DA_InfinityEdge", "DA_InfinityEdge"], "stars": 2, "boardIndex": 27},
                                        {"apiName": "DA_Garen19", "items": [], "stars": 2}],
                          "earlyComp": [], "augments": [], "carousel": []} for index in range(3)]}
    items = {"items_tierlists": [{"set": 19, "type": "craftables", "updated": "2026-12-07 00:00:00Z", "tier": {"A": ["DA_InfinityEdge"]}},
                                 {"set": 19, "type": "craftables", "updated": "2026-12-01 00:00:00Z", "tier": {"C": ["DA_InfinityEdge"]}}]}
    augments = {"augments_tierlists": [{"set": 19, "stage": stage, "augmenttier": 2,
                                       "updated": "2026-12-07 00:00:00Z", "tier": {tier: ["DA_Economy"]}}
                                      for stage, tier in (("2-1", "B"), ("4-2", "S"), ("All", "A"))]}
    return guides, items, augments


def academy_catalog():
    c = catalog()
    c.pack["academy"] = normalize(c, *payloads(), "19.1b")
    c.pack["academy"]["sources"] = {"comps": "https://tftacademy.com/tierlist/comps?set=19"}
    return c


class AcademyReferenceTests(unittest.TestCase):
    def test_editorial_tiers_have_no_fabricated_stats_and_replace_statistics_order(self):
        c = academy_catalog()
        c.pack["comps"][0].update(avg=1., win=.9, top4=.95, count=100000)
        library = CompLibrary(c)
        self.assertEqual([row["id"] for row in library.entries("win")], [row["id"] for row in library.entries("placement")])
        self.assertEqual(library.scope["provider"], "TFT Academy")
        detail = library.details(library.entries()[0]["id"])
        self.assertEqual(detail["stats"], dict.fromkeys(("count", "avg", "top4", "win")))
        self.assertEqual(detail["source_patch"], "19.1b")
        self.assertEqual(detail["tier"], "A")
        self.assertEqual(meta_rankings(c)[0]["provider"], "TFT Academy")

    def test_private_and_other_season_guides_are_never_used(self):
        g, i, a = payloads()
        private, wrong = deepcopy(g["guides"][0]), deepcopy(g["guides"][0])
        private.update(isPublic=False, compSlug="set-19-private")
        wrong.update(set=20, compSlug="set-20-next-season")
        g["guides"] += [private, wrong]
        self.assertEqual(len(normalize(catalog(), g, i, a, "19.1b")["comps"]), 3)

    def test_hotfix_recorded_but_other_patch_or_season_never_reused(self):
        c = academy_catalog()
        self.assertTrue(reference(c))
        self.assertFalse(reference(Catalog({**c.pack, "season": 20})))
        self.assertFalse(reference(Catalog({**c.pack, "patch": "19.2"})))
        with self.assertRaises(ValueError):
            normalize(c, *payloads(), "19.2")

    def test_stage_specific_augment_ratings_do_not_leak_between_rounds(self):
        c = academy_catalog()
        self.assertEqual(augment_rating(c, "DA_Economy", "2-1")["tier"], "B")
        self.assertEqual(augment_rating(c, "DA_Economy", "4-2")["tier"], "S")
        self.assertEqual(augment_rating(c, "DA_Economy", None)["stage"], "All")
        self.assertEqual(augment_rating(c, "DA_Combat", "4-2"), {})
        c.pack["academy"]["augment_tiers"].pop("All")
        self.assertEqual(augment_rating(c, "DA_Economy", None), {})

    def test_latest_item_rating_is_selected_and_source_build_keeps_duplicates(self):
        c = academy_catalog()
        c.pack["raw"] = {"unit_items": {"units": {"DA_19_Ahri": {"items": [{"itemName": "DA_Component_BFSword"}]}}}}
        library = CompLibrary(c)
        d = library.details(library.entries()[0]["id"])
        self.assertEqual([row["id"] for row in d["gear"][0]["choices"]], ["DA_InfinityEdge"])
        self.assertEqual([row["id"] for row in d["source_builds"][0]["items"]], ["DA_InfinityEdge", "DA_InfinityEdge"])
        self.assertEqual(library.item("DA_InfinityEdge")["rating"]["tier"], "A")

    def test_unknown_special_unit_remains_explicit_and_cannot_become_a_champion(self):
        g, i, a = payloads()
        g["guides"][0]["finalComp"].append({"apiName": "TFT19_UnknownSummon", "items": []})
        c = catalog()
        data = normalize(c, g, i, a, "19.1b")
        self.assertEqual(data["comps"][0]["unresolved_units"], ["TFT19_UnknownSummon"])
        self.assertNotIn("TFT19_UnknownSummon", data["comps"][0]["units"])

    def test_special_augment_requirements_gate_direction_but_remain_browsable(self):
        c = academy_catalog()
        c.pack["academy"]["comps"][0].update(required_augments=["DA_Economy"])
        state = GameState(stage="4-1", board=[Unit("DA_19_Ahri", 2), Unit("DA_Garen19", 2)])
        identifier = c.pack["academy"]["comps"][0]["id"]
        self.assertNotIn(identifier, [row.evidence["comp"]["id"] for row in rank_comps(state, c)])
        self.assertIn(identifier, [row["id"] for row in CompLibrary(c).entries()])
        state.augments = ["DA_Economy"]
        self.assertIn(identifier, [row.evidence["comp"]["id"] for row in rank_comps(state, c)])

    def test_required_item_must_be_owned_before_direction_is_adopted(self):
        c = academy_catalog()
        comp = c.pack["academy"]["comps"][0]
        comp.update(required_items=["DA_InfinityEdge"])
        state = GameState(stage="4-1", board=[Unit("DA_19_Ahri", 2)])
        self.assertNotIn(comp["id"], [row.evidence["comp"]["id"] for row in rank_comps(state, c)])
        state.board[0].items = ["DA_InfinityEdge"]
        self.assertIn(comp["id"], [row.evidence["comp"]["id"] for row in rank_comps(state, c)])

    def test_grounded_decisions_explain_expert_basis_without_numeric_win_rate(self):
        c = academy_catalog()
        state = GameState(stage="4-2", scene="augment", gold=30, hp=40, level=8,
                          board=[Unit("DA_19_Ahri", 2)], choices=["DA_Economy", "DA_Combat"])
        context = grounded_context(state, c)
        self.assertEqual(context["candidates"][0]["stats"]["win"], None)
        decisions = local_decisions(state, c, context)
        self.assertIn("TFT Academy", " ".join(decisions["阵容方向"].why))
        self.assertIn("TFT Academy", " ".join(decisions["海克斯"].why))
        self.assertIn("4-2", " ".join(decisions["海克斯"].why))

    def test_html_is_parsed_as_data_without_evaluating_javascript(self):
        g, _, _ = payloads()
        wrapped = json.dumps({"status": 200, "body": json.dumps(g)})
        html = '<script type="application/json" data-sveltekit-fetched data-url="/api/tierlist/comps?set=19">' + wrapped + '</script><script>data:{patch:"19.1b"}; throw Error("must not run")</script>'
        self.assertEqual(parse_page(html), (g, "19.1b"))
        with self.assertRaises(ValueError):
            parse_page("<html>structure changed</html>")


class AcademyRefreshTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = DataStore(Path(self.folder.name))
        self.c = academy_catalog()
        self.c.pack["raw"] = stat_sources(1000)
        self.old = self.store._publish(self.c.pack)

    def test_academy_refresh_succeeds_when_supplementary_statistics_are_offline(self):
        updated = deepcopy(self.old.pack["academy"])
        updated["updated_at"] = "2026-12-07T01:00:00+00:00"
        with patch("tft_assistant.academy.fetch", return_value=updated), patch("tft_assistant.data.get_json", side_effect=OSError("offline")):
            fresh = self.store.refresh_comps(self.old)
        self.assertEqual(fresh.pack["comps"], self.old.pack["comps"])
        self.assertEqual(fresh.pack["academy"], updated)
        self.assertIn("statistics", fresh.pack["warnings"])

    def test_primary_failure_and_time_regression_never_replace_last_good_snapshot(self):
        with patch("tft_assistant.academy.fetch", side_effect=ValueError("wrong patch")), patch("tft_assistant.data.get_json", return_value={}):
            with self.assertRaises(ValueError):
                self.store.refresh_comps(self.old)
        self.assertEqual(self.store.load().snapshot, self.old.snapshot)
        updated = deepcopy(self.old.pack["academy"])
        updated["updated_at"] = "2026-12-01T00:00:00+00:00"
        with patch("tft_assistant.academy.fetch", return_value=updated), patch("tft_assistant.data.get_json", side_effect=OSError("offline")):
            with self.assertRaises(ValueError):
                self.store.refresh_comps(self.old)
        self.assertEqual(self.store.load().snapshot, self.old.snapshot)


if __name__ == "__main__":
    unittest.main()
