from collections import Counter
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_academy import academy_catalog, payloads

from tft_assistant.academy import normalize
from tft_assistant.board_directions import _eligible, recommend_directions
from tft_assistant.board_scanner import _SHOP_OCR_ALIASES, _resolve_shop_champion
from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import DataStore
from tft_assistant.engine import rank_comps
from tft_assistant.models import GameState, Unit
from tft_assistant.overlay_model import build_overlay_payload


class V222AcademyEmblemEligibilityTests(unittest.TestCase):
    def test_normalize_only_requires_main_item_for_x_tier_and_ignores_changeme(self):
        c = academy_catalog()
        guides, items, augments = payloads()
        c.entities["items"]["DA_IonicSpark19_Emblem"] = {
            "id": "DA_IonicSpark19_Emblem",
            "name": "离子火花纹章",
            "display": "离子火花纹章",
            "apiName": "DA_IonicSpark19_Emblem",
        }
        guides["guides"][0]["tier"] = "B"
        guides["guides"][0]["mainItem"] = {"apiName": "DA_IonicSpark19_Emblem"}
        guides["guides"][1]["tier"] = "B"
        guides["guides"][1]["mainItem"] = {"apiName": "TFT_Emblem_CHANGEME"}
        guides["guides"][2]["tier"] = "X"
        guides["guides"][2]["mainItem"] = {"apiName": "DA_IonicSpark19_Emblem"}

        normalized = normalize(c, guides, items, augments, "19.1b")
        comps = normalized["comps"]
        self.assertEqual(comps[0]["required_items"], [])
        self.assertFalse(comps[0]["requirements_unknown"])

        self.assertEqual(comps[1]["required_items"], [])
        self.assertFalse(comps[1]["requirements_unknown"])

        self.assertEqual(comps[2]["required_items"], ["DA_IonicSpark19_Emblem"])
        self.assertFalse(comps[2]["requirements_unknown"])

    def test_eligible_ignores_optional_emblem_and_changeme_for_regular_tiers(self):
        regular_emblem_comp = {
            "id": "academy:set-19-ionic-spark",
            "tier": "B",
            "required_items": ["DA_IonicSpark19_Emblem"],
            "required_augments": [],
        }
        changeme_comp = {
            "id": "academy:set-19-malzahar-prodigy",
            "tier": "B",
            "required_items": ["TFT_Emblem_CHANGEME"],
            "required_augments": [],
        }
        x_tier_emblem_comp = {
            "id": "academy:set-19-x-emblem",
            "tier": "X",
            "required_items": ["DA_IonicSpark19_Emblem"],
            "required_augments": [],
        }

        self.assertTrue(_eligible(regular_emblem_comp, None, set(), Counter()))
        self.assertTrue(_eligible(changeme_comp, None, set(), Counter()))
        self.assertFalse(_eligible(x_tier_emblem_comp, None, set(), Counter()))
        self.assertTrue(
            _eligible(x_tier_emblem_comp, None, set(), Counter(["DA_IonicSpark19_Emblem"]))
        )

    def test_engine_rank_comps_allows_cached_regular_emblem_comp(self):
        c = academy_catalog()
        comp = c.pack["academy"]["comps"][0]
        comp.update(tier="B", required_items=["DA_IonicSpark19_Emblem"])
        state = GameState(stage="4-1", board=[Unit("DA_19_Ahri", 2), Unit("DA_Garen19", 2)])
        ranked_ids = [row.evidence["comp"]["id"] for row in rank_comps(state, c)]
        self.assertIn(comp["id"], ranked_ids)

    def test_real_pack_seven_ionic_spark_ranks_ionic_spark_first_in_academy(self):
        pack_dir = Path("data")
        if not (pack_dir / "current.json").exists():
            self.skipTest("data/current.json not present")
        cat = DataStore(pack_dir).load()
        acad_comps = (cat.pack.get("academy") or {}).get("comps") or []
        if not any(c.get("id") == "academy:set-19-ionic-spark" for c in acad_comps):
            self.skipTest("academy:set-19-ionic-spark not in local pack")

        lib = CompLibrary(cat, "academy")
        ionic_entry = next(
            (e for e in lib.entries("win", limit=None) if e["id"] == "academy:set-19-ionic-spark"),
            None,
        )
        self.assertIsNotNone(ionic_entry)
        self.assertIn("离子火花", ionic_entry["traits"])

        scan = {
            "stage": "5-2",
            "level": 8,
            "gold": 50,
            "hp": 60,
            "traits": [
                {"id": "DA_IonicSpark19", "name": "离子火花", "count": 7, "active": True},
                {"id": "DA_Gwen19_UniqueTrait", "name": "灵罗吉他", "count": 1, "active": True},
            ],
            "equipped_items": [
                "DA_GargoyleStoneplate",
                "DA_GargoyleStoneplate",
                "DA_GargoyleStoneplate",
                "DA_LastWhisper",
                "DA_InfinityEdge",
                "DA_GuinsoosRageblade",
            ],
            "inventory_items": [],
            "board_units": [],
            "shop_units": [],
            "augments": [],
        }
        result = recommend_directions(scan, cat, source="academy", goal="win")
        top_ids = [r["id"] for r in (result.get("candidates") or [])[:3]]
        self.assertTrue(top_ids)
        self.assertEqual(top_ids[0], "academy:set-19-ionic-spark")


class V222SmeechAndShopHighlightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pack_dir = Path("data")
        if not (pack_dir / "current.json").exists():
            raise unittest.SkipTest("data/current.json not present")
        cls.cat = DataStore(pack_dir).load()

    def test_shop_ocr_aliases_cover_two_char_champions(self):
        for wrong, expected in (
            ("阿里", "DA_19_Ahri"),
            ("阿理", "DA_19_Ahri"),
            ("盖仑", "DA_Garen19"),
            ("盖论", "DA_Garen19"),
            ("永思", "DA_Yone19"),
            ("亚素", "DA_Yasuo19"),
            ("梅尓", "DA_Mel19"),
            ("巴徳", "DA_Bard19"),
        ):
            self.assertEqual(_SHOP_OCR_ALIASES.get(wrong), expected)

        self.assertEqual(_resolve_shop_champion("阿里", self.cat), "DA_19_Ahri")
        self.assertEqual(_resolve_shop_champion("阿理", self.cat), "DA_19_Ahri")
        self.assertEqual(_resolve_shop_champion("盖仑", self.cat), "DA_Garen19")
        self.assertEqual(_resolve_shop_champion("盖论", self.cat), "DA_Garen19")

    def test_early_phase_highlights_four_cost_final_units(self):
        # Find an Academy comp with separate early_units and a 4/5-cost final unit not in early_units.
        target_id = None
        four_cost_id = None
        for comp in ((self.cat.pack.get("academy") or {}).get("comps") or []):
            units = list(comp.get("units") or [])
            early_raw = comp.get("early_units") or []
            early = {u["id"] if isinstance(u, dict) else u for u in early_raw}
            if not early:
                continue
            for uid in units:
                cost = int((self.cat.entities.get("champions", {}).get(uid) or {}).get("cost") or 0)
                if cost >= 4 and uid not in early:
                    target_id = comp["id"]
                    four_cost_id = uid
                    break
            if target_id:
                break
        if not target_id or not four_cost_id:
            self.skipTest("No Academy comp with separate early_units and 4-cost final unit in local pack")

        scan = {
            "stage": "2-3",
            "level": 5,
            "gold": 20,
            "hp": 90,
            "traits": [],
            "equipped_items": [],
            "inventory_items": [],
            "board_units": [],
            "shop_units": [four_cost_id, None, None, None, None],
            "augments": [],
        }
        payload = build_overlay_payload(
            scan,
            self.cat,
            source="academy",
            goal="win",
            target_comp=target_id,
        )
        hl_slots = payload.get("shop_highlight_slots") or []
        self.assertTrue(
            any(s.get("slot") == 0 and s.get("id") == four_cost_id for s in hl_slots),
            f"Expected 4-cost final unit {four_cost_id} to be highlighted in early phase, got {hl_slots}",
        )

    def test_smeech_shop_highlight_suppressed_at_lv10_and_when_manual_unlocked(self):
        # Pick a comp containing Smeech so smeech_live activates at Lv8+.
        smeech_comp_id = None
        for comp in (self.cat.pack.get("comps") or []):
            if "DA_Smeech19" in (comp.get("units") or []):
                smeech_comp_id = comp["id"]
                break
        if not smeech_comp_id:
            self.skipTest("No Smeech comp found in local pack")

        candidate_shop_ids = [
            uid for uid in ("DA_Yuumi19", "DA_19_Ahri", "DA_Bard19", "DA_Ekko19", "DA_Neeko19")
            if uid in self.cat.entities.get("champions", {})
        ][:5]
        while len(candidate_shop_ids) < 5:
            candidate_shop_ids.append(None)

        base_scan = {
            "stage": "5-5",
            "level": 10,
            "gold": 40,
            "hp": 50,
            "traits": [
                {"id": "DA_Superfan19", "name": "超级粉丝", "count": 2, "active": True},
                {"id": "DA_Brawler19", "name": "格斗家", "count": 2, "active": True},
            ],
            "equipped_items": [],
            "inventory_items": [],
            "board_units": ["DA_Garen19", "DA_Leona19"],
            "shop_units": candidate_shop_ids,
            "augments": [],
        }

        payload_lv10 = build_overlay_payload(
            deepcopy(base_scan),
            self.cat,
            source="metatft",
            goal="win",
            target_comp=smeech_comp_id,
            smeech_manual_unlocked=False,
        )
        smeech_slots_lv10 = [
            s for s in (payload_lv10.get("shop_highlight_slots") or [])
            if s.get("style") == "smeech"
        ]
        self.assertEqual(smeech_slots_lv10, [])

        scan_lv9 = deepcopy(base_scan)
        scan_lv9["level"] = 9
        payload_skipped = build_overlay_payload(
            scan_lv9,
            self.cat,
            source="metatft",
            goal="win",
            target_comp=smeech_comp_id,
            smeech_manual_unlocked=True,
        )
        smeech_slots_skipped = [
            s for s in (payload_skipped.get("shop_highlight_slots") or [])
            if s.get("style") == "smeech"
        ]
        self.assertEqual(smeech_slots_skipped, [])


class V222MultiCustomCompUXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        pack_dir = Path("data")
        if not (pack_dir / "current.json").exists():
            raise unittest.SkipTest("data/current.json not present")
        cls.cat = DataStore(pack_dir).load()

    def test_editor_save_as_new_creates_distinct_custom_comp_without_overwriting(self):
        from PySide6.QtWidgets import QApplication, QPushButton
        from tft_assistant.custom_comps import load_custom_comps, upsert_custom_comp
        from tft_assistant.qt_ui.custom_comp_editor import QtCustomCompEditorDialog

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "custom_comps.json"
            first = upsert_custom_comp({
                "name": "自建第一套",
                "position_units": [
                    {"id": "DA_19_Ahri", "board_index": 21, "stars": 2, "items": []},
                    {"id": "DA_Garen19", "board_index": 3, "stars": 2, "items": []},
                ],
            }, catalog=self.cat, path=store_path)

            saved_entries = []
            dlg = QtCustomCompEditorDialog(
                self.cat,
                comp_data=first,
                on_save=lambda entry, lock_after=False: saved_entries.append(
                    upsert_custom_comp(entry, catalog=self.cat, path=store_path)
                ),
            )
            btn_texts = {b.text() for b in dlg.findChildren(QPushButton)}
            self.assertIn("另存为新阵容", btn_texts)

            same_payload = dlg.build_payload(as_new=False)
            self.assertEqual(same_payload["id"], first["id"])

            dlg.name_input.setText("自建第二套")
            dlg._save_current(lock_after=False, as_new=True)
            all_saved = load_custom_comps(path=store_path)
            self.assertEqual(len(all_saved), 2)
            self.assertEqual({c["name"] for c in all_saved}, {"自建第一套", "自建第二套"})
            self.assertNotEqual(saved_entries[0]["id"], first["id"])
            dlg.close()

    def test_quick_lookup_custom_tab_keeps_new_button_and_duplicate_button_when_non_empty(self):
        from PySide6.QtWidgets import QApplication, QPushButton
        from tft_assistant.custom_comps import upsert_custom_comp
        from tft_assistant.qt_ui.quick_lookup import QtQuickLookupPanel

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "custom_comps.json"
            upsert_custom_comp({
                "name": "我的独门阵容",
                "position_units": [
                    {"id": "DA_19_Ahri", "board_index": 21, "stars": 2, "items": []},
                    {"id": "DA_Garen19", "board_index": 3, "stars": 2, "items": []},
                ],
            }, catalog=self.cat, path=store_path)

            new_clicks = []
            clone_clicks = []
            with patch("tft_assistant.custom_comps.CUSTOM_COMPS_PATH", store_path):
                panel = QtQuickLookupPanel(
                    self.cat,
                    request_update=lambda: None,
                    select_target=lambda _cid: None,
                    get_target=lambda: None,
                    open_library=lambda: None,
                    on_new_custom_comp=lambda: new_clicks.append(True),
                    on_edit_custom_comp=lambda _c: None,
                    on_clone_to_custom=lambda cid, src: clone_clicks.append((cid, src)),
                    on_delete_custom_comp=lambda _cid: None,
                )
                panel.source_switch.set_value("custom", emit=True)

                list_btns = {b.text(): b for b in panel.list_inner.findChildren(QPushButton)}
                self.assertIn("+ 新建自定义阵容", list_btns)
                list_btns["+ 新建自定义阵容"].click()
                self.assertEqual(len(new_clicks), 1)

                detail_btns = {b.text(): b for b in panel.detail_inner.findChildren(QPushButton)}
                self.assertIn("复制副本", detail_btns)
                detail_btns["复制副本"].click()
                self.assertEqual(len(clone_clicks), 1)
                self.assertEqual(clone_clicks[0][1], "custom")
                panel.close()


if __name__ == "__main__":
    unittest.main()
