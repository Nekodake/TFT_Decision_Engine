import base64
import json
import os
from types import SimpleNamespace
import unittest
import zlib
from unittest.mock import patch

from tft_assistant.custom_comps import (
    clone_from_existing_comp, decode_tde_share_code, encode_tde_share_code, normalize_custom_comp,
)
from tft_assistant.data import DataStore
from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot
from tft_assistant.overlay_model import (
    DEFAULT_OVERLAY_PREFS, build_overlay_payload, build_sona_and_smeech_plan,
)
from tft_assistant.s19_mechanics import SMEECH_ID, SONA_ID, evaluate_board_traits


BOARD = [
    "DA_TwistedFate19", "DA_Mel19", "DA_Yorick19", "DA_Vayne19",
    "DA_Viego19", "DA_Galio19", "DA_Swain19", "DA_Olaf19",
]
SHOP = ["DA_Kayn19", "DA_Yone19"]


class CustomSmeechTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = apply_jcc_snapshot(DataStore().load(), load_local_jcc_snapshot(19))

    def setUp(self):
        self.comps = []
        for module in ("lookup", "comp_library", "overlay_model"):
            self.enterContext(patch(f"tft_assistant.{module}.load_custom_comps", return_value=self.comps))

    def comp(self, ids, **options):
        comp = normalize_custom_comp({
            "id": "custom:helper", "name": "自建测试",
            "position_units": [{"id": uid, "board_index": i} for i, uid in enumerate(ids)],
            **options,
        }, self.catalog)
        self.comps[:] = [comp]
        return comp

    def payload(self, level=9, stage="4-2", recap=(), shop=SHOP, **kwargs):
        scan = {
            "level": level, "stage": stage, "shop_units": shop,
            "recap_units": [{"id": uid} for uid in recap],
        }
        return build_overlay_payload(scan, self.catalog, target_comp=self.comps[0]["id"], **kwargs)

    def test_final_board_auto_activation_and_confirmed_solutions(self):
        self.comp(BOARD + [SMEECH_ID])
        self.assertFalse(self.payload(6, "3-2")["smeech_live"]["show_on_card"])
        for level, stage in ((7, "3-2"), (6, "4-1")):
            self.assertTrue(self.payload(level, stage)["smeech_live"]["show_on_card"])
        for source, payload in (
            ("recap", self.payload(recap=BOARD)),
            ("snapshot", self.payload(recap=BOARD[:2], smeech_snapshot_units=BOARD)),
        ):
            with self.subTest(source=source):
                live = payload["smeech_live"]
                self.assertIsNone(payload["sona_plan"])
                self.assertTrue(live["show_on_card"])
                self.assertFalse(live["manual_unlocked"])
                self.assertEqual(live["recognized_source"], source)
                self.assertEqual([u["id"] for u in live["recognized_units"]], BOARD)
                self.assertEqual(live["snapshot_count"], 8 if source == "snapshot" else 0)
                self.assertEqual(live["count"], 7)
                self.assertEqual(live["min_add_count"], 1)
                self.assertEqual(live["add_units"], [SHOP[0]])
                self.assertTrue(live["solutions"])
                for sol in live["solutions"]:
                    drops = {u["id"] for u in sol["drop_units"]}
                    adds = [u["id"] for u in sol["add_units"]]
                    result = [u for u in BOARD if u not in drops] + adds
                    self.assertTrue(evaluate_board_traits(result)["smeech_ready"])
                self.assertEqual([s["id"] for s in payload["shop_highlight_slots"]], SHOP)
                self.assertNotIn("史密奇", payload["unlock_line"] or "")

    def test_opt_in_clone_share_and_level_seven_live_scoring(self):
        for enabled in (True, False):
            comp = self.comp(BOARD[:3], smeech_helper=enabled)
            self.assertIs(comp.get("smeech_helper", False), enabled)
            clone = clone_from_existing_comp(self.catalog, comp["id"])
            self.assertIs(clone.get("smeech_helper", False), enabled)
            code = encode_tde_share_code(clone, self.catalog)
            packed = json.loads(zlib.decompress(base64.urlsafe_b64decode(code.split(":")[1] + "===")))
            self.assertEqual(packed.get("sm"), 1 if enabled else None)
            restored = decode_tde_share_code(code, self.catalog)["comp"]
            self.assertIs(restored.get("smeech_helper", False), enabled)
            self.comps[:] = [restored]
            early = self.payload(5, "2-5")
            if enabled:
                self.assertTrue(early["smeech_live"]["show_on_card"])
                live = self.payload(7, "3-5", recap=BOARD[:5])["smeech_live"]
                self.assertIn("+2羁绊", live["shop_tags"][SHOP[0]][1])
            else:
                self.assertIsNone(early["smeech_live"])

    def test_transition_only_and_explicit_opt_in_sources(self):
        for options in ({"early_units": [SMEECH_ID]}, {"mid_units": [{"id": SMEECH_ID}]},
                        {"smeech_helper": True}):
            for details in (options, {"reference": options}):
                with self.subTest(details=details):
                    plan, live = build_sona_and_smeech_plan(
                        {"level": 6, "stage": "3-1"}, details, [{"id": BOARD[0]}], self.catalog,
                        smeech_snapshot_units=BOARD,
                    )
                    self.assertIsNone(plan)
                    self.assertTrue(live["show_on_card"])
                    self.assertTrue(live["solutions"])

    def test_six_live_traits_show_panel_before_level_seven(self):
        traits = ["Arcanist", "Bodyguard", "Choreographer", "Collab", "DemonVision", "EDM"]
        scan = {"level": 6, "stage": "3-2", "traits": [
            {"id": f"DA_{trait}19", "active": True} for trait in traits
        ]}
        _, live = build_sona_and_smeech_plan(scan, {"name": "测试"}, [{"id": SMEECH_ID}], self.catalog)
        self.assertEqual(live["count"], 6)
        self.assertTrue(live["show_on_card"])

    def test_custom_sona_transitions_survive_sharing_and_snapshots(self):
        final = BOARD + [SMEECH_ID, SONA_ID]
        comp = self.comp(final, early_units=BOARD[:6], mid_units=BOARD)
        code = encode_tde_share_code(comp, self.catalog)
        self.comps[:] = [decode_tde_share_code(code, self.catalog)["comp"]]
        for level, tab, expected in ((6, "early", BOARD[:6]), (8, "mid", BOARD), (10, "final", final)):
            with self.subTest(level=level):
                p = self.payload(level, recap=BOARD[:level], smeech_snapshot_units=BOARD,
                                 sona_phase_override="smeech")
                self.assertIsNone(p["sona_plan"])
                self.assertEqual(p["detail"]["default_board_tab"], tab)
                self.assertCountEqual([u["id"] for u in p["roster"]], expected)
                self.assertTrue(p["roster_progress_line"])
                self.assertTrue(p["smeech_live"]["show_on_card"])
                self.assertTrue(p["smeech_live"]["solutions"])
                self.assertEqual(p["smeech_live"]["recognized_source"], "snapshot")

    def test_signature_and_unlock_states(self):
        self.comp(BOARD + [SMEECH_ID])
        recap = self.payload(recap=BOARD, shop=[])
        snapshot = self.payload(recap=BOARD, shop=[], smeech_snapshot_units=BOARD)
        reordered = self.payload(recap=BOARD, shop=[], smeech_snapshot_units=BOARD[::-1])
        disabled = self.payload(recap=BOARD, shop=[], prefs={"shop_hl_smeech": False})
        manual = self.payload(recap=BOARD, shop=[], smeech_manual_unlocked=True, smeech_snapshot_units=BOARD)
        auto = self.payload(recap=BOARD, shop=[SMEECH_ID])
        states = [recap, snapshot, reordered, disabled, manual, auto]
        self.assertEqual(len({p["signature"] for p in states}), len(states))
        for p, marked in ((manual, True), (auto, False)):
            live = p["smeech_live"]
            self.assertTrue(live["unlocked"])
            self.assertIs(live["manual_unlocked"], marked)
            self.assertIs(live["show_on_card"], marked)
            self.assertEqual(live["count"], 9)
            self.assertEqual(live["recognized_source"], "unlocked")
            for field in ("snapshot_locked", "snapshot_count", "snapshot_units", "recognized_units",
                          "solutions", "add_units", "drop_units", "shop_tags"):
                self.assertFalse(live[field])

    def qt_app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        return QApplication.instance() or QApplication([])

    def test_manual_unlock_status_follows_active_roadmap(self):
        from tft_assistant.qt_ui.app import QtApp

        messages = []
        app = SimpleNamespace(
            ranking_catalog=self.catalog, state=SimpleNamespace(target_comp="custom:helper"),
            set_status=messages.append, update_overlay=lambda: None,
        )
        for mid, expected in ((BOARD, "已隐藏史密奇解锁建议"), ([], "琴女大成")):
            self.comp(BOARD + [SONA_ID, SMEECH_ID], mid_units=mid)
            app.smeech_manual_unlocked = False
            QtApp.toggle_smeech_manual_unlocked(app)
            self.assertIn(expected, messages[-1])
            QtApp.toggle_smeech_manual_unlocked(app)
            self.assertFalse(app.smeech_manual_unlocked)

    def test_editor_preserves_transitions_and_syncs_checkbox(self):
        app = self.qt_app()
        from tft_assistant.qt_ui.custom_comp_editor import QtCustomCompEditorDialog

        comp = self.comp(BOARD, mid_units=BOARD, smeech_helper=True)
        editor = QtCustomCompEditorDialog(self.catalog, comp)
        self.addCleanup(editor.close)
        self.assertTrue(editor.smeech_helper_chk.isChecked())
        self.assertEqual(editor.build_payload()["mid_units"], comp["mid_units"])
        editor._clear_board()
        self.assertFalse(editor.smeech_helper_chk.isChecked())
        editor.apply_imported_code(encode_tde_share_code(comp))
        self.assertTrue(editor.build_payload()["smeech_helper"])
        editor.apply_imported_code(encode_tde_share_code(self.comp(BOARD[:3])))
        self.assertFalse(editor.smeech_helper_chk.isChecked())
        self.assertNotIn("mid_units", editor.build_payload())
        with patch("tft_assistant.qt_ui.custom_comp_editor.clone_from_existing_comp", return_value=comp):
            editor.template_combo.setCurrentIndex(1)
            editor._load_selected_template()
        self.assertTrue(editor.smeech_helper_chk.isChecked())
        app.processEvents()

    def test_offscreen_locked_card_actions_solutions_undo_and_compact(self):
        app = self.qt_app()
        from PySide6.QtWidgets import QLabel, QPushButton
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay
        from tft_assistant.qt_ui.theme import APP_QSS
        from tft_assistant.qt_ui.widgets import ChampionPortrait

        self.addCleanup(app.setStyleSheet, app.styleSheet())
        app.setStyleSheet(APP_QSS)
        self.enterContext(patch("tft_assistant.qt_ui.overlay.load_overlay_prefs", return_value=dict(DEFAULT_OVERLAY_PREFS)))
        self.enterContext(patch("tft_assistant.qt_ui.overlay.save_overlay_prefs"))
        calls = []
        overlay = QtAdviceOverlay(
            lambda: None, on_open_s19_tab=calls.append,
            on_capture_smeech_snapshot=lambda: calls.append("capture"),
            on_edit_smeech_snapshot=lambda: calls.append("edit"),
            on_clear_smeech_snapshot=lambda: calls.append("clear"),
            on_toggle_shop_hl_smeech=lambda: calls.append("highlight"),
            on_toggle_smeech_unlocked=lambda: calls.append("toggle"),
        )
        self.addCleanup(overlay.close_overlay)
        self.comp(BOARD + [SMEECH_ID])

        def render(payload):
            overlay.update_structured(payload, app.platformName() == "offscreen", self.catalog)
            app.processEvents()
            card = overlay.structured_container
            self.assertFalse(card.grab().isNull())
            labels = [w.text() for w in card.findChildren(QLabel)]
            buttons = {w.text(): w for w in card.findChildren(QPushButton)}
            return labels, buttons

        labels, buttons = render(self.payload())
        self.assertTrue(any("输出统计" in text for text in labels))
        buttons["📸 拍快照"].click()
        labels, _ = render(self.payload(recap=BOARD[:1]))
        self.assertTrue(any("暂无免换大阵解法" in text for text in labels))
        snap = self.payload(recap=BOARD, smeech_snapshot_units=BOARD)
        snap["phase_footer_line"] = "过渡提示"
        labels, buttons = render(snap)
        self.assertIn("🔓 史密奇解锁（7/9 非单人）", labels)
        self.assertIn("过渡提示", labels)
        self.assertIn(snap["roster_progress_line"], labels)
        self.assertEqual(sum(t.startswith(("最少", "+1·")) for t in labels), 3)
        portraits = overlay.structured_container.findChildren(ChampionPortrait)
        self.assertCountEqual([w.unit["id"] for w in portraits if w.show_name], BOARD + [SMEECH_ID])
        self.assertTrue(any(w.unit["id"] == SHOP[0] and w.in_shop for w in portraits))
        for label in ("📸 重拍(8人)", "✎ 改棋子", "× 解除", "🔓 亮史密奇:开", "计算器", "跳过/已解"):
            buttons[label].click()
        labels, buttons = render(self.payload(smeech_manual_unlocked=True))
        self.assertIn("✓ 已标记史密奇解锁", labels)
        self.assertNotIn("跳过/已解", buttons)
        buttons["撤销"].click()
        self.assertEqual(calls, ["capture", "capture", "edit", "clear", "highlight", "smeech", "toggle", "toggle"])
        ready, _ = render(self.payload(recap=BOARD + [SHOP[0]], shop=[]))
        self.assertTrue(any("已凑齐 9/9" in text for text in ready))
        render(snap)
        overlay._enter_compact_advice()
        labels, buttons = render(snap)
        self.assertNotIn("跳过/已解", buttons)
        self.assertTrue(any(w.toolTip() == snap["smeech_live"]["summary"] and not w.wordWrap()
                            for w in overlay.structured_container.findChildren(QLabel)))
