from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from tft_assistant.data import DataStore
from tft_assistant.decisions import grounded_context, local_decisions
from tft_assistant.models import GameState, now
from tft_assistant.recap import RecapAdvisor, RecapRecognizer, save_special_portrait
from tft_assistant.snapshot import parse_observation
from tft_assistant.unit_identity import reconcile_identities, unit_regions
from test_core import catalog


ROOT = Path(__file__).resolve().parent.parent
CASE = ROOT / "data/history/recognition-cases"
PACK = ROOT / "data/packs/s19_2026-12-02T23-56-39+00-00_89b373/catalog.json"


def recap(data, side="self", stamp=None):
    return {"scope": "combat_recap", "side": side, "snapshot": data.snapshot, "season": data.season,
            "observed_at": stamp or now(), "rows": [{"id": "DA_19_Ahri", "name": "阿狸", "kind": "champion", "status": "matched"}],
            "warnings": [], "elapsed_ms": 2, "notice": "战斗记录不是当前棋盘"}


class RecapSafetyTests(unittest.TestCase):
    def test_recap_can_reference_a_comp_without_becoming_current_board(self):
        data = catalog()
        state = GameState(stage="4-1", gold=48, level=7, scene="recap", combat_recap=recap(data))
        context = grounded_context(state, data)
        self.assertTrue(context["candidates"])
        self.assertEqual(state.board, [])
        self.assertNotIn("board", state.known_fields)
        choices = local_decisions(state, data, context)
        self.assertIn("上场名单", choices["阵容方向"].action)
        self.assertEqual(choices["阵容方向"].status, "conditional")
        self.assertNotEqual(choices["D牌时机"].status, "ready")

    def test_opponent_stale_or_confirmed_empty_board_cannot_supply_owned_units(self):
        data = catalog()
        old = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
        cases = [(recap(data, "opponent"), []), (recap(data, stamp=old), []), (recap(data), ["board"])]
        for record, known in cases:
            state = GameState(scene="recap", combat_recap=record, known_fields=known)
            self.assertEqual(grounded_context(state, data)["candidates"], [])

    def test_special_units_are_excluded_from_normal_champion_composition(self):
        data = catalog()
        record = recap(data)
        record["rows"][0].update(id="special:demon", kind="special", name="恶魔偶像")
        self.assertEqual(grounded_context(GameState(combat_recap=record), data)["candidates"], [])

    def test_local_advisor_never_calls_api_or_inherits_previous_board(self):
        data = catalog()
        matcher, ocr = Mock(), Mock()
        matcher.read.return_value = recap(data)
        ocr.read.return_value = {"readings": [{"field": "stage", "value": "4-1", "confidence": .99},
                                              {"field": "gold", "value": 48, "confidence": .99}]}
        with patch("tft_assistant.model_api.VisionClient.complete", side_effect=AssertionError("paid request")):
            result = RecapAdvisor(data, matcher, ocr).analyze(Image.new("RGB", (640, 360)), GameState(target_comp="1"))
        self.assertEqual(result["request_count"], 0)
        self.assertEqual(result["state"]["board"], [])
        self.assertIsNone(result["state"]["hp"])
        self.assertEqual(result["state"]["gold"], 48)
        self.assertEqual(result["state"]["target_comp"], "1")

    def test_missing_panel_does_not_assign_any_avatar(self):
        data = catalog()
        with tempfile.TemporaryDirectory() as folder:
            result = RecapRecognizer(data, Path(folder), Path(folder)).read(Image.new("RGB", (1920, 1080), "#234455"))
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["side"], "unknown")

    def test_human_special_template_is_scoped_to_season(self):
        data = catalog()
        rng = np.random.default_rng(83)
        icon = Image.fromarray(rng.integers(0, 256, (36, 36, 3), dtype=np.uint8))
        frame = Image.new("RGB", (2560, 1381), "#12343b")
        frame.paste(icon, (2353, 623))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            identifier = save_special_portrait(data, icon, "恶魔偶像", {"source": "explicit_test_label"}, root)
            matcher = RecapRecognizer(data, root / "empty", root)
            result = matcher.match(frame, [2349, 619, 44, 44])
            self.assertEqual(result["id"], identifier)
            self.assertEqual(result["status"], "matched")
            data.season = 20
            other = RecapRecognizer(data, root / "empty", root)
            self.assertEqual(other.templates, [])


@unittest.skipUnless(PACK.exists() and (CASE / "live-output-statistics-holdout-20261203.png").exists(), "requires local S19 replay captures")
class RealRecapReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = DataStore().load(PACK)
        cls.matcher = RecapRecognizer(cls.data)

    def test_original_and_independent_later_round_have_expected_portraits(self):
        cases = [("live-output-statistics-20261203.png", ["韦鲁斯", "卡蜜尔", "纳尔", "恶魔偶像", "奥拉夫"]),
                 ("live-output-statistics-holdout-20261203.png", ["韦鲁斯", "卡蜜尔", "凯隐", "纳尔", "奥拉夫", "布隆", "恶魔偶像"])]
        for filename, names in cases:
            with self.subTest(filename=filename), Image.open(CASE / filename) as image:
                result = self.matcher.read(image, side="self")
                self.assertEqual([row["name"] for row in result["rows"] if row["status"] == "matched"], names)
                self.assertEqual(result["api_calls"], 0)
                self.assertEqual(sum(row["kind"] == "special" for row in result["rows"]), 1)

    def test_recorded_shop_error_cannot_survive_even_a_confident_second_model(self):
        case = json.loads((ROOT / "tests/fixtures/shop-as-board-20261204.json").read_text(encoding="utf-8"))
        raw = case["observation"]
        regions, _ = unit_regions(raw, Image.new("RGB", (2560, 1369)))
        self.assertFalse(any(region["slot"] in {f"board:{i}" for i in range(1, 6)} for region in regions))
        checked = reconcile_identities(raw, case["review"], regions, self.data, set(self.data.entities["champions"]))
        state = parse_observation(raw, self.data, identity_review=checked)
        self.assertEqual(state.board, [])
        self.assertEqual(state.special_units, [])  # The player name in the raw result is not a summon.
        self.assertEqual(grounded_context(state, self.data)["candidates"], [])
        self.assertTrue(any("商店" in message for message in state.uncertain))
