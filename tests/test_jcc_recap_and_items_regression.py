import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from tft_assistant.board_directions import BoardScanStabilizer
from tft_assistant.recap import ASSETS, RecapRecognizer
from tft_assistant.visual_attributes import pixel_box, scan_unit_slots


class JccRecognitionTests(unittest.TestCase):
    def test_seraphine_alternate_portrait_loaded_in_jcc(self):
        uid = "DA_Seraphine19_Indie"
        catalog = SimpleNamespace(season=19, version="test", pack={"client_mode": "jcc"},
                                  entities={"champions": {uid: {"name": "Seraphine"}}})
        with Image.open(ASSETS / "recap_jcc" / f"{uid}.png") as image:
            expected = np.asarray(image.convert("RGB"))
        recognizer = RecapRecognizer(catalog)
        self.assertTrue(any(t["id"] == uid and np.array_equal(t["pixels"], expected)
                            for t in recognizer.templates))

    def test_segmented_mint_bars_and_empty_blue_floor(self):
        # Simulate a high RGB correlation on the floor even under an unequipped unit.
        def identify(image, box):
            return {"status": "matched", "id": "DA_Component_TearOfTheGoddess",
                    "score": .87, "margin": .2, "bbox": box}

        icons = SimpleNamespace(catalog=SimpleNamespace(pack={"client_mode": "jcc"}), identify=identify)
        frame = np.full((1440, 2560, 3), (120, 185, 240), dtype=np.uint8)
        for x, color in [(600, (153, 227, 154)), (900, (142, 227, 113)), (1200, (124, 224, 109))]:
            frame[400:413, x:x+84] = 15
            frame[400:406, x:x+84] = color
            for tick in range(8, 84, 9):
                frame[400:406, x+tick:x+tick+2] = 15
        frame[418:451, 584:617] = 25
        frame[418:451:2, 584:617] = 225
        frame[500:506, 900:984] = (153, 227, 154)  # No dark rail.
        frame[600:606, 900:984] = (178, 200, 176)  # Weak green dominance.
        frame[606:613, 900:984] = 15
        frame[700:713, 900:984] = 15
        frame[700:706, 900:905] = (120, 224, 101)  # Low HP in combat.
        image = Image.fromarray(frame)
        slots = scan_unit_slots(image, icons)
        self.assertEqual([pixel_box(s["healthbar"], image) for s in slots], [
            (600, 400, 684, 406), (900, 400, 984, 406), (1200, 400, 1284, 406), (900, 700, 905, 706)])
        self.assertEqual([s["items"] for s in slots], [["DA_Component_TearOfTheGoddess"], [], [], []])


class EquippedMemoryTests(unittest.TestCase):
    def test_blind_preps_do_not_count_toward_eviction(self):
        stab = BoardScanStabilizer()
        items = ["DA_SpiritVisage", "DA_SpiritVisage", "DA_InfinityEdge"]
        stab.stabilize({"stage": "4-2", "equipped_items": items}, now_ts=0)
        for ts, stage in [(30, "4-3"), (60, "4-4")]:
            result = stab.stabilize({"stage": stage, "prep_confirmed": True,
                                     "equipped_items": [], "inventory_items": []}, now_ts=ts)
            self.assertCountEqual(result["equipped_items"], items)
        # A single visible item out of three still indicates a partial board.
        for ts, stage in [(90, "4-5"), (120, "4-6")]:
            result = stab.stabilize({"stage": stage, "prep_confirmed": True,
                                     "equipped_items": items[-1:]}, now_ts=ts)
            self.assertCountEqual(result["equipped_items"], items)
        # Two near-complete stages can retire one unseen copy before its TTL.
        for ts, stage, expected in [(140, "4-7", items), (160, "5-1", items[-2:])]:
            result = stab.stabilize({"stage": stage, "prep_confirmed": True,
                                     "equipped_items": items[-2:]}, now_ts=ts)
            self.assertCountEqual(result["equipped_items"], expected)

    def test_confirmed_prep_with_replacement_tool_can_evict_last_item(self):
        for flag in ("has_reforger", "has_salvager", "gwen_salvage_encounter"):
            with self.subTest(flag=flag):
                stab = BoardScanStabilizer()
                items = ["DA_InfinityEdge"]
                stab.stabilize({"stage": "4-2", "equipped_items": items}, now_ts=0)
                for ts, stage, expected in [(30, "4-3", items), (60, "4-4", [])]:
                    result = stab.stabilize({"stage": stage, flag: True, "prep_confirmed": True,
                                             "equipped_items": []}, now_ts=ts)
                    self.assertEqual(result["equipped_items"], expected)


class StagePersistenceTests(unittest.TestCase):
    def test_stage_advance_saves_updated_recorder_once(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.app import QtApp

        app = QApplication.instance() or QApplication([])
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            path = Path(tmp.name)
        self.addCleanup(path.unlink, missing_ok=True)
        with patch.object(QtApp, "_active_match_state_path", return_value=path):
            win = QtApp(start_hotkeys=False)
            self.addCleanup(win.close)
            win.owned_augments = ["DA_MoneyMonsoon"]
            with patch.object(win, "_save_active_match_state", wraps=win._save_active_match_state) as save:
                for stage, hp, writes in [("4-2", 46, 1), ("4-3", 38, 2), ("4-3", 38, 2),
                                          ("4-2", 38, 2), ("4-6", 22, 3), ("5-1", 11, 4)]:
                    scan = {"stage": stage, "level": 7, "hp": hp, "gold": 25, "shop_units": [None]*5}
                    win._apply_board_scan(scan, win.catalog, restore=False, trigger="auto")
                    self.assertEqual(save.call_count, writes, stage)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["stage"], "5-1")
            self.assertEqual(saved["match_recorder"]["peak_stage"], "5-1")
            self.assertEqual(saved["match_recorder"]["final_hp"], 11)


if __name__ == "__main__":
    unittest.main()
