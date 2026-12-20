from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from tft_assistant.decisions import ScreenshotAdvisor, TOPICS, grounded_context, local_decisions, validate_decisions
from tft_assistant.engine import recommend
from tft_assistant.model_api import ModelError, ModelSettings, VisionClient
from tft_assistant.models import GameState, Unit
from tft_assistant.snapshot import parse_observation
from tft_assistant.unit_identity import reconcile_identities, unit_regions
from test_core import catalog


def observation(**changes):
    value = {"scene": "board", "view": "self", "stage": "4-1", "gold": 48, "hp": 26, "level": 7, "xp": 4, "xp_max": 60,
             "board": [{"name": "阿狸", "stars": 2, "items": [], "confidence": 0.96, "bbox": [200, 400, 300, 650]}], "bench": [],
             "items": ["暴风大剑", "拳套"], "choices": [], "augments": [], "carousel": None,
             "confidence": {key: 0.96 for key in ("stage", "gold", "hp", "level", "xp", "xp_max", "board", "bench", "items", "choices", "augments", "carousel")}}
    value.update(changes)
    return value


def name_review(name="阿狸", **changes):
    entry = {"slot": "board:0", "name": name, "side": "self", "kind": "champion", "basis": "readable_name",
             "visible_text": name, "details": "单位名字可读", "confidence": 0.96, "stars": 2, "stars_confidence": 0.96}
    entry.update(changes)
    return {"units": [entry]}


def parse_reviewed(raw, data, previous=None):
    regions, _ = unit_regions(raw, Image.new("RGB", (640, 360)))
    checked = reconcile_identities(raw, name_review(), regions, data, set())
    return parse_observation(raw, data, previous, checked)


class SnapshotTests(unittest.TestCase):
    def test_full_observation_maps_identity_stars_and_inventory(self):
        state = parse_reviewed(observation(), catalog())
        self.assertEqual(state.board, [Unit("DA_19_Ahri", 2)])
        self.assertEqual(state.items, ["DA_Component_BFSword", "DA_Component_SparringGloves"])
        self.assertEqual(state.hp, 26)
        self.assertIn("board", state.known_fields)

    def test_self_reported_confidence_alone_cannot_confirm_identity(self):
        raw = observation()
        raw["board"][0]["confidence"] = 0.99
        state = parse_observation(raw, catalog())
        self.assertEqual(state.board, [])
        self.assertNotIn("board", state.known_fields)
        self.assertEqual(state.unit_observations[0]["status"], "unconfirmed")

    def test_unknown_and_verified_empty_are_distinct(self):
        empty = parse_observation(observation(items=[]), catalog())
        unknown = parse_observation(observation(items=None), catalog())
        self.assertEqual(empty.items, unknown.items)
        self.assertIn("items", empty.known_fields)
        self.assertNotIn("items", unknown.known_fields)

    def test_enemy_board_and_low_confidence_hp_are_not_accepted(self):
        raw = observation(view="opponent")
        raw["confidence"]["hp"] = 0.8
        state = parse_observation(raw, catalog())
        self.assertEqual(state.board, [])
        self.assertIsNone(state.hp)

    def test_unknown_unit_is_not_invented_or_reused_from_previous_frame(self):
        previous = GameState(board=[Unit("DA_19_Ahri", 2)])
        state = parse_observation(observation(board=[{"name": "不存在的棋子", "stars": 2, "confidence": 0.99, "items": []}]), catalog(), previous)
        self.assertEqual(state.board, [])
        self.assertNotIn("board", state.known_fields)
        self.assertTrue(state.uncertain)

    def test_new_opening_does_not_inherit_old_direction(self):
        previous = GameState(stage="6-7", plan="reroll", target_comp="1")
        current = parse_observation(observation(stage="1-2", level=2), catalog(), previous)
        self.assertEqual(current.plan, "flexible")
        self.assertIsNone(current.target_comp)

    def test_inconsistent_experience_is_rejected(self):
        state = parse_observation(observation(xp=70, xp_max=60), catalog())
        self.assertIsNone(state.xp)
        self.assertIsNone(state.xp_max)


class StrategicRegressionTests(unittest.TestCase):
    def test_empty_state_no_longer_returns_fixed_comp_rankings(self):
        self.assertEqual(recommend(GameState(stage="3-2", gold=59, level=5), catalog())["阵容"], [])

    def test_recorded_late_game_no_longer_defaults_to_saving(self):
        for stage, gold, level in [("3-2", 59, 5), ("5-1", 17, 7), ("6-7", 26, 9), ("7-1", 35, 9)]:
            with self.subTest(stage=stage):
                output = recommend(GameState(stage=stage, gold=gold, level=level), catalog())
                self.assertNotEqual(output["搜牌与经济"][0].title, "存钱／只搜利息以上")
                self.assertTrue(output["搜牌与经济"][0].evidence["conditional"])

    def test_low_health_and_weak_board_can_prioritize_search(self):
        state = GameState(stage="4-1", gold=48, level=7, hp=26, strength="weak", board=[Unit("DA_19_Ahri", 1)])
        self.assertEqual(recommend(state, catalog())["搜牌与经济"][0].title, "现在搜牌")

    def test_cannot_craft_missing_component_even_if_model_says_so(self):
        state = parse_observation(observation(items=["暴风大剑"]), catalog())
        context = grounded_context(state, catalog())
        raw = {"decisions": [{"topic": "装备合成", "action": "立即合成无尽", "why": ["有剑和拳套"], "target": "DA_InfinityEdge", "status": "ready"}]}
        output, warnings = validate_decisions(raw, state, catalog(), local_decisions(state, catalog(), context), context)
        self.assertIsNone(output["装备合成"].target)
        self.assertTrue(any("配方" in warning for warning in warnings))

    def test_augment_choice_must_be_on_screen(self):
        state = parse_observation(observation(scene="augment", choices=["经济强化", "战斗强化"]), catalog())
        context = grounded_context(state, catalog())
        raw = {"decisions": [{"topic": "海克斯", "action": "选不存在的强化", "why": ["评级最高"], "target": "not-an-option", "status": "ready"}]}
        output, warnings = validate_decisions(raw, state, catalog(), local_decisions(state, catalog(), context), context)
        self.assertIn(output["海克斯"].target, state.choices)
        self.assertTrue(any("备选" in warning for warning in warnings))

    def test_carousel_target_must_be_present(self):
        raw_state = observation(scene="carousel", carousel=[{"item": "拳套", "position": "左边"}])
        state = parse_observation(raw_state, catalog())
        context = grounded_context(state, catalog())
        raw = {"decisions": [{"topic": "选秀", "action": "拿大剑", "why": ["补装备"], "target": "DA_Component_BFSword", "status": "ready"}]}
        _, warnings = validate_decisions(raw, state, catalog(), local_decisions(state, catalog(), context), context)
        self.assertTrue(any("选秀选项" in warning for warning in warnings))

    def test_missing_health_cannot_approve_unconditional_all_in(self):
        state = parse_observation(observation(hp=None), catalog())
        context = grounded_context(state, catalog())
        raw = {"decisions": [{"topic": "D牌时机", "action": "现在必须梭哈", "why": ["很危险"], "status": "ready"}]}
        output, warnings = validate_decisions(raw, state, catalog(), local_decisions(state, catalog(), context), context)
        self.assertNotIn("梭哈", output["D牌时机"].action)
        self.assertTrue(warnings)


class MockModelServer:
    def __init__(self, answers, status=200):
        self.answers = list(answers)
        self.requests = []
        parent = self
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                parent.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if status != 200:
                    self.wfile.write(b'{"error":"mock error"}')
                    return
                answer = parent.answers.pop(0)
                self.wfile.write(json.dumps({"model": "mock-vision", "choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}, "finish_reason": "stop"}],
                                            "usage": {"total_tokens": 123}}, ensure_ascii=False).encode("utf-8"))
            def log_message(self, *_):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.settings = ModelSettings(f"http://127.0.0.1:{self.server.server_port}/v1", "mock-vision", "test-key", True)
    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ModelPipelineTests(unittest.TestCase):
    def test_complete_image_request_observation_grounding_and_decision(self):
        answer = {"decisions": [{"topic": "D牌时机", "action": "先小搜补核心质量", "why": ["当前4-1、26血，核心尚需补强"], "change_when": ["达成关键二星后停止"], "confidence": "中", "status": "ready", "target": None}]}
        server = MockModelServer([observation(), name_review(), answer])
        self.addCleanup(server.close)
        result = ScreenshotAdvisor(server.settings).analyze(Image.new("RGB", (640, 360), "blue"), catalog(), detailed=True, review_3d=True)
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(result["request_count"], 3)
        self.assertTrue(server.requests[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(len(server.requests[1]["messages"][1]["content"]), 3)  # Full frame plus crop sheet.
        self.assertIn("inventory_names", server.requests[2]["messages"][1]["content"][0]["text"])
        self.assertEqual(len(server.requests[2]["messages"][1]["content"]), 1)  # Detailed reasoning uses text only.
        self.assertEqual(result["state"]["board"][0]["stars"], 2)
        self.assertEqual({entry["topic"] for entry in result["decisions"]}, set(TOPICS))
        self.assertEqual(next(entry for entry in result["decisions"] if entry["topic"] == "D牌时机")["action"], "先小搜补核心质量")
        self.assertEqual(sum(row["total_tokens"] for row in result["usage"]), 369)

    def test_explicit_legacy_review_displays_first_reading_before_review(self):
        server = MockModelServer([observation(), name_review()])
        self.addCleanup(server.close)
        stages = []
        result = ScreenshotAdvisor(server.settings, on_progress=lambda result: stages.append((len(server.requests), result))).analyze(
            Image.new("RGB", (640, 360)), catalog(), review_3d=True)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(stages[0][0], 1)
        self.assertTrue(stages[0][1]["partial"])
        self.assertEqual(stages[0][1]["state"]["board"], [])
        self.assertEqual(result["analysis_mode"], "keyshot")
        self.assertEqual(result["state"]["board"][0]["id"], "DA_19_Ahri")

    def test_clear_augment_options_need_only_one_reading_request(self):
        server = MockModelServer([observation(scene="augment", board=None, bench=None, choices=["经济强化", "战斗强化"])])
        self.addCleanup(server.close)
        result = ScreenshotAdvisor(server.settings).analyze(Image.new("RGB", (640, 360)), catalog(), focus="海克斯")
        self.assertEqual(len(server.requests), 1)
        self.assertIn(next(row for row in result["decisions"] if row["topic"] == "海克斯")["target"], ["DA_Economy", "DA_Combat"])

    def test_cancellation_after_identity_review_prevents_decision_request(self):
        server = MockModelServer([observation(), name_review()])
        self.addCleanup(server.close)
        with self.assertRaisesRegex(ModelError, "取消"):
            ScreenshotAdvisor(server.settings, cancelled=lambda: len(server.requests) >= 2).analyze(Image.new("RGB", (640, 360)), catalog(), review_3d=True)
        self.assertEqual(len(server.requests), 2)

    def test_failed_identity_request_stops_further_api_calls_and_keeps_fallback(self):
        client = Mock(usage=[], calls=2)
        client.complete.side_effect = [observation(), ModelError("API 429：本次未自动重试")]
        result = ScreenshotAdvisor(ModelSettings(), client=client).analyze(Image.new("RGB", (640, 360)), catalog(), review_3d=True)
        self.assertEqual(client.complete.call_count, 2)
        self.assertEqual(result["state"]["board"], [])
        self.assertEqual({row["topic"] for row in result["decisions"]}, set(TOPICS))
        self.assertTrue(any("停止后续" in row for row in result["warnings"]))
        self.assertIn("429", result["model_error"])

    def test_default_api_mode_no_longer_pays_for_3d_identity_review(self):
        server = MockModelServer([observation()])
        self.addCleanup(server.close)
        result = ScreenshotAdvisor(server.settings).analyze(Image.new("RGB", (640, 360)), catalog())
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(result["state"]["board"], [])
        self.assertEqual(result["timings"]["identity_ms"], 0)

    def test_multi_image_transport_preserves_order(self):
        import base64
        import io
        server = MockModelServer([{"ok": True}])
        self.addCleanup(server.close)
        VisionClient(server.settings).complete("test", "three images", [Image.new("RGB", (80, 40), color) for color in ("red", "blue", "green")])
        parts = server.requests[0]["messages"][1]["content"][1:]
        colors = [Image.open(io.BytesIO(base64.b64decode(part["image_url"]["url"].split(",")[1]))).getpixel((0, 0)) for part in parts]
        self.assertGreater(colors[0][0], 240)
        self.assertGreater(colors[1][2], 240)
        self.assertGreater(colors[2][1], 100)

    def test_missing_consent_cannot_transmit_image(self):
        server = MockModelServer([])
        self.addCleanup(server.close)
        server.settings.consent = False
        with self.assertRaises(ModelError):
            VisionClient(server.settings).test()
        self.assertEqual(server.requests, [])

    def test_http_error_is_not_automatically_retried(self):
        server = MockModelServer([], status=429)
        self.addCleanup(server.close)
        with self.assertRaisesRegex(ModelError, "429"):
            VisionClient(server.settings).test()
        self.assertEqual(len(server.requests), 1)

    def test_lobby_does_not_trigger_paid_second_decision_call(self):
        server = MockModelServer([{"scene": "lobby"}])
        self.addCleanup(server.close)
        result = ScreenshotAdvisor(server.settings).analyze(Image.new("RGB", (50, 50)), catalog())
        self.assertEqual(len(server.requests), 1)
        self.assertTrue(all(entry["status"] == "blocked" for entry in result["decisions"]))

    def test_cancellation_between_calls_prevents_second_request(self):
        server = MockModelServer([observation()])
        self.addCleanup(server.close)
        with self.assertRaisesRegex(ModelError, "取消"):
            ScreenshotAdvisor(server.settings, cancelled=lambda: True).analyze(Image.new("RGB", (50, 50)), catalog())
        self.assertEqual(len(server.requests), 1)

    def test_credentials_not_written_in_cleartext(self):
        from unittest.mock import patch
        settings = ModelSettings(api_key="sensitive-test-key")
        with tempfile.TemporaryDirectory() as directory, patch("tft_assistant.model_api._protect", return_value=b"encrypted-by-os"):
            settings.save(directory=Path(directory))
            self.assertNotIn(settings.api_key, (Path(directory) / "model.json").read_text())
            self.assertNotIn(settings.api_key.encode(), (Path(directory) / "api-key.protected").read_bytes())


if __name__ == "__main__":
    unittest.main()
