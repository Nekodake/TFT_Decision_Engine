import ctypes
from ctypes import wintypes
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from test_academy import academy_catalog, payloads
from test_comp_library import rich_catalog
from test_core import catalog
from tft_assistant import capture, hotkeys
from tft_assistant.academy import normalize
from tft_assistant.comp_library import CompLibrary
from tft_assistant.composition import data_scope, strength_table
from tft_assistant.data import Catalog
from tft_assistant.lookup import augment_search, comp_choices, find_comp


class QuickLookupTests(unittest.TestCase):
    def test_forced_statistics_preserve_real_rates_and_sort_by_smoothed_goal(self):
        c = academy_catalog()
        base = dict(c.pack["comps"][0], count=30000)
        c.pack["comps"] = [
            dict(base, id="win", avg=4.36, top4=.52, win=.24),
            dict(base, id="stable", avg=3.55, top4=.63, win=.16),
            dict(base, id="top", avg=4.02, top4=.66, win=.13),
            # Highest raw top-four rate, but only .63 after smoothing.
            dict(base, id="small", count=1000, avg=4.31, top4=.76, win=.14),
        ]
        self.assertEqual(CompLibrary(c).scope["provider"], "TFT Academy")
        self.assertEqual(data_scope(c, source="metatft")["provider"], "MetaTFT")
        library = CompLibrary(c, source="metatft")
        self.assertCountEqual(library.available_sources, ("metatft", "academy"))
        for goal, expected in (("win", "win"), ("top4", "top"), ("placement", "stable")):
            with self.subTest(goal=goal):
                table = strength_table(c, goal, source="metatft")
                self.assertEqual(max(table, key=lambda row: row["strength"])["comp"]["id"], expected)
                self.assertEqual(library.entries(goal)[0]["id"], expected)
        for row in (library.entries("top4")[0], library.details("top")):
            self.assertEqual(row["provider"], "MetaTFT")
            self.assertEqual(row["stats"], dict(avg=4.02, win=.13, top4=.66, count=30000))
            self.assertIsNone(row["tier"])

    def test_unavailable_source_never_falls_back_to_other_provider(self):
        c = academy_catalog()
        c.pack["comps"][0]["count"] = 999
        library = CompLibrary(c, source="metatft")
        self.assertFalse(library.has_metatft)
        self.assertTrue(library.has_academy)
        self.assertEqual(library.entries(), [])
        c.pack["comps"][0]["count"] = 5000
        c.pack["academy"]["source_patch"] = "19.2"
        library = CompLibrary(c, source="academy")
        self.assertTrue(library.has_metatft)
        self.assertFalse(library.has_academy)
        self.assertEqual(library.entries(), [])
        self.assertEqual(strength_table(c, source="academy"), [])
        self.assertIsNone(CompLibrary(c, source="metatft").details("1").get("related_academy"))

    def test_academy_tips_stars_conditions_and_tiers_stay_separate_from_win_rates(self):
        c = catalog()
        guides, items, augments = payloads()
        guide = guides["guides"][1]
        guide.update(tier="S", difficulty="Hard", mainAugment={"apiName": "DA_Economy"},
                     tips=[None, {}, {"stage": " 2-1 ", "tip": " 先过渡 "}]
                          + [{"stage": "4-2", "tip": "搜" * 410}] * 9,
                     augmentsTip="经济" * 210)
        guide["finalComp"][0]["stars"] = 3
        c.pack["academy"] = normalize(c, guides, items, augments, "19.1b")
        self.assertEqual(c.pack["academy"]["comps"][1]["tips"], [])
        self.assertEqual(c.pack["academy"]["comps"][1]["augments_tip"], "")
        library = CompLibrary(c, source="academy")
        self.assertEqual(data_scope(c, source="academy")["provider"], "TFT Academy")
        for goal in ("win", "top4", "placement"):
            self.assertEqual(library.entries(goal)[0]["name"], guide["title"])
        for row in (library.entries()[0], library.details("academy:" + guide["compSlug"])):
            self.assertEqual(row["tier"], "S")
            self.assertEqual(row["provider"], "TFT Academy")
            self.assertEqual(row["stats"], dict.fromkeys(("win", "top4", "avg", "count")))
            self.assertEqual(row["difficulty"], "Hard")
            self.assertIn("经济强化", " ".join(row["required_conditions"]))
            self.assertEqual([u["name"] for u in row["three_star_targets"]], ["阿狸"])
            self.assertEqual(len(row["tips"]), 8)
            self.assertEqual(row["tips"][0], {"stage": "2-1", "tip": "先过渡"})
            self.assertEqual(row["tips"][-1]["tip"], "搜" * 400)
            self.assertEqual(row["augments_tip"], "经济" * 200)

    def test_matching_ids_cannot_leak_meta_trends_or_build_samples_into_a_guide(self):
        c = rich_catalog()
        c.pack["academy"] = academy_catalog().pack["academy"]
        c.pack["academy"]["comps"][0]["id"] = "1"
        meta = CompLibrary(c, source="metatft").details("1")
        guide = CompLibrary(c, source="academy").details("1")
        self.assertTrue(meta["trends"])
        self.assertEqual(meta["detail_count"], 80)
        self.assertEqual(guide["trends"], [])
        self.assertIsNone(guide["detail_count"])
        self.assertIsNone(guide["source_builds"][0]["count"])
        self.assertIsNone(guide["stats"]["win"])

    def test_search_combines_alias_item_trait_pace_and_generated_subtitle(self):
        pack = catalog().pack
        pack["entities"]["traits"]["DA_Mage19"] = {"name": "魔法师"}
        pack["comps"][0]["name"] = "Spellcasters"
        raw = {"levelling": "Fast 8", "traits_string": "DA_Mage19_2",
               "stars": ["DA_Unknown19", "DA_19_Ahri"]}
        pack["raw"] = {"comps": {"results": {"data": {"cluster_details": {"1": raw}}}}}
        library = CompLibrary(Catalog(pack))
        entry, = library.entries(query="spell DA_Ahri19 无尽 魔法师 速8")
        self.assertIn("阿狸", entry["chinese_subtitle"])
        self.assertEqual(library.entries(query=entry["chinese_subtitle"]), [entry])
        self.assertEqual(library.entries(query="DA_Ahri19 速9"), [])
        self.assertEqual([u["id"] for u in entry["three_star_targets"]], ["DA_19_Ahri"])
        self.assertEqual(entry["pace_badge"], "速8")
        self.assertEqual(entry["traits"], ["魔法师"])

    def test_meta_star_candidates_keep_only_first_three_core_units(self):
        c = rich_catalog()
        comp = c.pack["comps"][0]
        for unit in ("Carry2", "Carry3", "Carry4"):
            c.entities["champions"][unit] = {"name": unit, "cost": 3}
            comp["units"].append(unit)
            comp["builds"].append({"unit": unit, "items": ["DA_InfinityEdge"]})
        raw = c.pack["raw"]["comps"]["results"]["data"]["cluster_details"]["1"]
        raw.update(levelling="lvl 7", stars=["DA_Garen19", "Carry2", "DA_19_Ahri", "Carry3", "Carry4"])
        detail = CompLibrary(c).details("1")
        self.assertEqual(detail["pace_badge"], "7级赌狗")
        self.assertEqual([u["id"] for u in detail["three_star_targets"]], ["Carry2", "DA_19_Ahri", "Carry3"])

    def test_components_rerank_before_limit_and_do_not_mutate_cached_entries(self):
        pack = catalog().pack
        sword, glove = pack["recipes"]["DA_InfinityEdge"]
        pack["entities"]["items"]["DA_Deathblade"] = {"name": "死亡之刃"}
        pack["recipes"]["DA_Deathblade"] = [sword, sword]
        base = pack["comps"][0]
        strong = dict(base, builds=[dict(unit="DA_19_Ahri", items=["DA_Deathblade"])])
        pack["comps"] = [dict(strong, id=str(i), win=.3 - i * .005) for i in range(15)]
        pack["comps"].append(dict(base, id="fit"))
        library = CompLibrary(Catalog(pack))
        self.assertEqual(len(library.entries()), 15)
        self.assertEqual(len(library.entries(all_comps=True)), 16)
        original = library.entries()[0]
        self.assertEqual(original["id"], "0")
        partial = library.entries(owned_components={sword: 1})[0]
        self.assertEqual(partial["component_match"]["craftable_count"], 0)
        self.assertEqual(partial["component_match"]["component_hits"], 1)
        fit, = library.entries(owned_components={sword: 1, glove: 1}, limit=1)
        self.assertEqual(fit["id"], "fit")
        self.assertEqual(fit["component_match"], dict(craftable_count=1, component_hits=2,
                                                       craftable_names=["无尽之刃"]))
        double = library.entries(owned_components={sword: 2})[0]
        self.assertEqual(double["component_match"]["craftable_names"], ["死亡之刃"])
        self.assertNotIn("component_match", original)
        self.assertNotIn("component_match", library.entries()[0])

    def test_related_academy_uses_carry_or_four_shared_units_and_prefers_closer_guide(self):
        c = academy_catalog()
        extra = ["Support1", "Support2", "Support3"]
        c.entities["champions"].update({unit: {"name": unit, "cost": 2} for unit in extra})
        c.pack["comps"][0]["units"].extend(extra)
        guides = c.pack["academy"]["comps"]
        for guide in guides:
            guide["units"].append(extra[0])
            guide["builds"][0]["unit"] = "DA_Garen19"

        def related():
            return CompLibrary(c, source="metatft").details("1")["related_academy"]

        self.assertIsNone(related())  # Three shared units alone are insufficient.
        guides[0]["builds"][0]["unit"] = "DA_19_Ahri"
        self.assertEqual(related()["id"], guides[0]["id"])
        guides[0]["builds"][0]["unit"] = "DA_Garen19"
        guides[1]["units"].append(extra[1])
        self.assertEqual(related()["overlap"], 4)
        guides[2]["units"].extend(extra[1:])
        match = related()
        self.assertEqual(match["id"], guides[2]["id"])
        self.assertEqual(match["name"], guides[2]["name"])
        self.assertEqual(match["tier"], "A")
        self.assertIn("盖伦", match["chinese_subtitle"])
        self.assertNotIn("stats", match)

    def test_target_preserves_provider_when_same_carry_has_an_academy_guide(self):
        c = academy_catalog()
        guide = c.pack["academy"]["comps"][0]
        guide["recommended_augments"] = ["DA_Economy"]
        choices = dict(comp_choices(c))
        self.assertIn("1", choices)
        self.assertIn(guide["id"], choices)
        self.assertEqual(find_comp(c, "1"), c.pack["comps"][0])
        self.assertFalse(augment_search(c, "经济强化", target="1")[0]["related"])
        self.assertTrue(augment_search(c, "经济强化", target=guide["id"])[0]["related"])

    def test_x_tier_hero_augment_tags_matching_metatft_comp_without_false_positives(self):
        c = academy_catalog()
        guides = c.pack["academy"]["comps"]
        guides[0].update(tier="X", required_augments=["DA_Economy"], required_items=[])
        mt = CompLibrary(c, source="metatft")
        entry = mt.entries("win")[0]
        self.assertIsNotNone(entry["special_condition"])
        expected = "阿璃特殊强化" if c.tw_names else "阿狸特殊强化"
        self.assertEqual(entry["special_condition"]["badge"], expected)
        if c.tw_names:
            self.assertEqual([row["id"] for row in mt.entries(query="阿璃特殊強化")], ["1"])
        self.assertIn("经济强化", entry["special_condition"]["label"])
        self.assertTrue(entry["special_condition"]["inferred"])
        self.assertEqual([row["id"] for row in mt.entries(query="阿狸特殊强化")], ["1"])
        # Different primary carry must not inherit the X-tier hero augment badge.
        guides[0]["builds"][0]["unit"] = "DA_Garen19"
        self.assertIsNone(CompLibrary(c, source="metatft").entries("win")[0]["special_condition"])


class QuickLookupHotkeyTests(unittest.TestCase):
    def run_listener(self, registrations, presses):
        # Run one message pump synchronously, without registering OS shortcuts.
        with patch.object(hotkeys.threading, "Thread"):
            listener = hotkeys.CaptureHotkey()
        user = Mock()
        user.RegisterHotKey.side_effect = registrations
        messages = iter(presses)

        def peek(pointer, *args):
            identifier = next(messages, None)
            if identifier is None:
                listener.stop.set()
                return False
            ctypes.cast(pointer, ctypes.POINTER(wintypes.MSG)).contents.wParam = identifier
            return True

        user.PeekMessageW.side_effect = peek
        with patch.object(ctypes, "WinDLL", return_value=user, create=True), \
                patch.object(ctypes, "get_last_error", return_value=1409, create=True), \
                patch.object(hotkeys.debug, "record"):
            listener._run()
        return listener, user

    def test_hotkeys_dispatch_independently_through_ui_queue_and_unregister(self):
        listener, user = self.run_listener([True, True], [2, 1])
        self.assertEqual(hotkeys.CAPTURE_HOTKEY, "F8")
        self.assertEqual(hotkeys.QUICK_LOOKUP_HOTKEY, "F7")
        self.assertEqual(user.RegisterHotKey.call_args_list, [
            call(None, 1, 0x4000, 0x77), call(None, 2, 0x4000, 0x76)])
        self.assertCountEqual(user.UnregisterHotKey.call_args_list, [call(None, 1), call(None, 2)])
        events = []
        while not listener.events.empty():
            events.append(listener.events.get_nowait()["event"])
        press_events = [e for e in events if e in ("quick_lookup", "capture")]
        self.assertEqual(press_events, ["quick_lookup", "capture"])

    def test_hotkey_conflicts_leave_the_other_binding_operational(self):
        for active, expected, failure in ((1, "capture", "quick_lookup_unavailable"),
                                          (2, "quick_lookup", "unavailable")):
            with self.subTest(active=active):
                listener, user = self.run_listener([active == 1, active == 2], [active])
                events = []
                while not listener.events.empty():
                    events.append(listener.events.get_nowait()["event"])
                self.assertIn(failure, events)
                self.assertIn(expected, events)
                user.UnregisterHotKey.assert_called_once_with(None, active)

    def test_async_key_fallback_fires_on_clean_edge_without_double_trigger(self):
        with patch.object(hotkeys.threading, "Thread"):
            listener = hotkeys.CaptureHotkey()
        user = Mock()
        user.RegisterHotKey.side_effect = [True, True]
        user.PeekMessageW.return_value = False
        # Simulate F7 (0x76) pressed on poll 1, held on poll 2, released on poll 3.
        ticks = iter([0, 0x8000, 0x8000, 0])
        state = {"f7": 0, "step": 0}

        def async_state(vk):
            if vk == 0x76:
                return state["f7"]
            return 0

        def wait(_timeout):
            nxt = next(ticks, None)
            if nxt is None:
                listener.stop.set()
            else:
                state["f7"] = nxt
            state["step"] += 1

        user.GetAsyncKeyState.side_effect = async_state
        listener.stop.wait = wait
        with patch.object(ctypes, "WinDLL", return_value=user, create=True), \
                patch.object(hotkeys.debug, "record"):
            listener._run()
        events = []
        while not listener.events.empty():
            events.append(listener.events.get_nowait()["event"])
        self.assertEqual(events.count("quick_lookup"), 1)


if __name__ == "__main__":
    unittest.main()
