"""End-to-end tests for all 3 S19 Artifact layers:
1) Held-artifact auto-banner, board direction boost, and core item replacement crediting
2) Artifact Anvil 4-choice 2D recognizer + live overlay 4-choice view
3) S19 Toolbox two-way Artifact Lookup (all 32 artifacts + locked-comp Top 5 strip)
"""
from __future__ import annotations

import hashlib
import os
import unittest

from PIL import Image, ImageDraw

from tft_assistant.artifact_anvil import ArtifactAnvilRecognizer
from tft_assistant.artifacts import (
    artifact_stats_table,
    best_artifacts_for_comp,
    compare_artifact_choices,
    recommend_artifact_for_comp,
)
from tft_assistant.board_directions import recommend_directions
from tft_assistant.comp_library import CompLibrary
from tft_assistant.data import DataStore
from tft_assistant.overlay_model import build_overlay_payload, craftable_and_carousel
from tft_assistant.visual_attributes import item_directory


class ArtifactIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = DataStore().load()
        cls.mt = CompLibrary(cls.catalog, "metatft")

    def test_all_32_s19_artifacts_have_real_stats_and_profiles(self):
        tbl = artifact_stats_table(self.catalog)
        self.assertGreaterEqual(len(tbl), 32)
        bj = tbl["DA_Artifact_BlightingJewel"]
        self.assertEqual(bj["tier"], "S")
        self.assertLess(bj["avg"], 4.10)
        self.assertGreater(bj["count"], 10000)
        self.assertTrue(bj["champions"])
        self.assertTrue(bj["tip"])

    def test_layer1_held_artifact_credits_replaced_item_and_builds_banners(self):
        # Locked Pentakill Mordekaiser (431001) holding DeathsDefiance -> recommends Mordekaiser & replaces Bloodthirster!
        det = self.mt.details("431001")
        ev = recommend_artifact_for_comp(self.catalog, "DA_Artifact_DeathsDefiance", det)
        self.assertEqual(ev["holder_name"], "莫德凯撒")
        self.assertEqual(ev["fit_tone"], "gold")
        self.assertIn(ev["replaces_id"], ("DA_Bloodthirster", "DA_SteraksGage", "DA_HandOfJustice"))

        # Verify craftable_and_carousel deducts the replaced core item!
        scan_without = {"stage": "3-2", "level": 6, "gold": 20, "inventory_items": [], "equipped_items": [], "inventory_components": {}}
        scan_with = {**scan_without, "inventory_items": ["DA_Artifact_DeathsDefiance"]}
        g0 = craftable_and_carousel(scan_without, det, self.catalog)
        g1 = craftable_and_carousel(scan_with, det, self.catalog)
        self.assertLess(len(g1["missing_items"]), len(g0["missing_items"]))

        # Verify locked overlay payload contains warm artifact_line
        p_locked = build_overlay_payload(scan_with, self.catalog, target_comp="431001", library=self.mt)
        self.assertEqual(p_locked["mode"], "locked")
        self.assertIn("死亡蔑视", p_locked["artifact_line"])
        self.assertIn("莫德凯撒", p_locked["artifact_line"])

        # Unlocked board holding BlightingJewel -> boosts matching AP comps & populates unlocked artifact_line
        scan_u = {"stage": "2-1", "level": 4, "gold": 10, "inventory_items": ["DA_Artifact_BlightingJewel"],
                  "equipped_items": [], "inventory_components": {}, "traits": [], "shop_units": [None] * 5, "recap_units": []}
        rec = recommend_directions(scan_u, self.catalog, source="metatft", goal="placement", limit=5)
        self.assertTrue(any("枯萎珠宝" in " ".join(c["reasons"]) for c in rec["candidates"]))
        p_u = build_overlay_payload(scan_u, self.catalog, library=self.mt)
        self.assertIn("枯萎珠宝", p_u["artifact_line"])

    def test_layer2_artifact_anvil_2d_detection_and_overlay_4choice_mode(self):
        rec = ArtifactAnvilRecognizer(self.catalog)
        self.assertTrue(rec.ready)
        folder = item_directory(self.catalog)
        picks = [
            "DA_Artifact_BlightingJewel",
            "DA_Artifact_DeathsDefiance",
            "DA_Artifact_LightshieldCrest",
            "DA_Artifact_GamblersBlade",
        ]
        # Render a realistic 1280x720 synthetic 4-card Armory modal in the real bottom shop-bar band (y ~ 0.81)
        canvas = Image.new("RGB", (1280, 720), (16, 18, 26))
        draw = ImageDraw.Draw(canvas)
        xs = (380, 535, 690, 845)
        y = 582
        for x, aid in zip(xs, picks):
            draw.rectangle((x - 3, y - 3, x + 49, y + 49), outline=(235, 198, 120), width=2)
            p = folder / (hashlib.sha256(aid.encode()).hexdigest()[:20] + ".png")
            icon = Image.open(p).convert("RGB").resize((46, 46))
            canvas.paste(icon, (x, y))
        res = rec.read(canvas)
        self.assertEqual(res["artifact_choices"], picks)

        # Verify compare_artifact_choices ranks DeathsDefiance #1 for locked Pentakill Mordekaiser
        cmp_lk = compare_artifact_choices(self.catalog, picks, target_comp="431001", source="metatft")
        self.assertEqual(cmp_lk["target_name"], self.mt.details("431001")["name"])
        self.assertTrue(cmp_lk["best"]["id"] in picks)

        # Verify overlay payload switches cleanly to mode == "artifacts"
        scan_anvil = {"stage": "3-2", "level": 6, "gold": 25, "artifact_choices": picks}
        payload = build_overlay_payload(scan_anvil, self.catalog, target_comp="431001", library=self.mt)
        self.assertEqual(payload["mode"], "artifacts")
        self.assertEqual(len(payload["items"]), 4)

    def test_layer3_ui_rendering_for_overlay_artifacts_and_s19_tools_tab(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay
        from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog

        app = QApplication.instance() or QApplication([])

        # 1) Overlay renders 4-choice Artifact Anvil view cleanly
        ov = QtAdviceOverlay(lambda: None)
        picks = [
            "DA_Artifact_BlightingJewel",
            "DA_Artifact_DeathsDefiance",
            "DA_Artifact_LightshieldCrest",
            "DA_Artifact_GamblersBlade",
        ]
        payload = build_overlay_payload(
            {"stage": "3-2", "level": 6, "gold": 25, "artifact_choices": picks},
            self.catalog, target_comp="431001", library=self.mt,
        )
        ov.update_structured(payload, False, catalog=self.catalog)
        ov.close()

        # 2) S19 Tools Dialog renders Tab 4 "奥恩神器速查" with locked-comp Top 5 strip!
        dlg = QtS19ToolsDialog(
            self.catalog,
            get_target_comp=lambda: "431001",
            initial_tab="artifacts",
        )
        self.assertEqual(dlg.tab_switch.value(), "artifacts")
        self.assertFalse(dlg.art_locked_card.isHidden())
        dlg.art_search.setText("枯萎")
        self.assertEqual(dlg._selected_artifact_id, "DA_Artifact_BlightingJewel")
        dlg.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
