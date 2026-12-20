from pathlib import Path
import tempfile
import unittest

from tft_assistant.overlay_model import (
    build_overlay_payload, load_overlay_prefs, pacing_advice, save_overlay_prefs,
)
from test_academy import academy_catalog


class OverlayModelTests(unittest.TestCase):
    def test_overlay_model_craftable_carousel_pacing_locked_focus_and_prefs(self):
        c = academy_catalog()
        # Add positioning cells to academy guide so both academy and related MetaTFT get mini_board
        c.pack["academy"]["comps"][0]["position_units"] = [
            {"id": "DA_19_Ahri", "board_index": 24, "stars": 3},
            {"id": "DA_Garen19", "board_index": 3, "stars": 2},
        ]
        scan = {
            "stage": "3-2", "level": 6, "gold": 52,
            "equipped_items": [],
            "inventory_items": ["DA_Component_BFSword", "DA_Component_SparringGloves"],
            "inventory_components": {"DA_Component_BFSword": 1, "DA_Component_SparringGloves": 1},
            "traits": [],
            "recap_units": [{"id": "DA_19_Ahri"}],
            "shop_units": ["DA_Garen19", None, None, None, None],
        }
        # 1) Comps mode shows immediately craftable Infinity Edge + mini_board via related Academy
        comps_payload = build_overlay_payload(scan, c, source="metatft", goal="win")
        self.assertEqual(comps_payload["mode"], "comps")
        self.assertIn("无尽之刃", comps_payload["craft_line"])
        self.assertIsNotNone(comps_payload["items"][0]["detail"]["mini_board"])
        self.assertEqual(len(comps_payload["items"][0]["detail"]["mini_board"]["cells"]), 2)

        # 2) Locked focus mode tracks owned, in_shop, pacing, and mini_board
        locked_payload = build_overlay_payload(scan, c, source="metatft", target_comp="1")
        self.assertEqual(locked_payload["mode"], "locked")
        by_uid = {u["id"]: u for u in locked_payload["roster"]}
        self.assertTrue(by_uid["DA_19_Ahri"]["owned"])
        self.assertTrue(by_uid["DA_Garen19"]["in_shop"])
        self.assertIn("无尽之刃", locked_payload["craft_line"])
        self.assertTrue(locked_payload["pacing_hint"])
        self.assertIsNotNone(locked_payload["detail"]["mini_board"])

        # 3) Pacing rules cover early / reroll / fast-8
        self.assertIn("前期", pacing_advice("2-3", 4, 20, "速8"))
        self.assertIn("慢D", pacing_advice("3-2", 6, 54, "赌2费"))
        self.assertIn("拉 8", pacing_advice("4-1", 7, 46, "速8"))

        # 4) Prefs persistence & clamping
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "overlay.json"
            save_overlay_prefs({"x": 120, "y": 240, "opacity": 0.4, "collapsed": True}, path=path)
            loaded = load_overlay_prefs(path=path)
            self.assertEqual((loaded["x"], loaded["y"], loaded["opacity"], loaded["collapsed"]), (120, 240, 0.65, True))


if __name__ == "__main__":
    unittest.main()
