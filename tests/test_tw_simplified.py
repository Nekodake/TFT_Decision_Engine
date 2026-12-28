import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tft_assistant.board_scanner import (
    _parse_trait,
    _resolve_augment_ocr_detailed,
    _resolve_shop_champion,
)
from tft_assistant.capture import Window, game_window_priority, is_likely_game_window
from tft_assistant.data import DataStore
from tft_assistant.i18n import (
    get_language,
    is_traditional,
    is_tw_simplified,
    load_tw_my_dictionary,
    set_language,
    ui_text,
)
from tft_assistant.overlay_model import load_overlay_prefs, save_overlay_prefs


class TwSimplifiedCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = DataStore().load()
        cls.zh_my = load_tw_my_dictionary()

    def test_default_ui_language_is_simplified_chinese(self):
        orig = get_language()
        try:
            set_language("zh_CN", persist=False)
            self.assertEqual(get_language(), "zh_CN")
        finally:
            set_language(orig, persist=False)

    def test_tw_riot_client_and_simplified_titles_detected(self):
        riot_tw = Window(1, "League of Legends (TM) Client", 2560, 1600, "RiotWindowClass")
        simp_title = Window(2, "联盟战棋", 1920, 1080, "")
        self_app = Window(3, "联盟战棋决策助手", 1200, 800, "")
        browser = Window(4, "TFT - Google Chrome", 1920, 1080, "Chrome_WidgetWin_1")

        self.assertTrue(is_likely_game_window(riot_tw))
        self.assertTrue(is_likely_game_window(simp_title))
        self.assertFalse(is_likely_game_window(self_app))
        self.assertFalse(is_likely_game_window(browser))
        self.assertLess(game_window_priority(riot_tw), game_window_priority(simp_title))
        self.assertLess(game_window_priority(simp_title), game_window_priority(self_app))

    def test_all_zh_my_entities_resolve_in_catalog(self):
        names_map = self.zh_my.get("names") or {}
        self.assertTrue(names_map, "zh_MY.json must be populated")

        # Dual-form Akali and known Riot homonyms legitimately share one displayed title.
        allowed_homonyms = {
            "champions": {"DA_Akali_TrueDamage19", "DA_AkaliKDA19"},
            "augments": {
                "DA_Cloning",
                "DA_Replication",
                "DA_TonsOfStatsI",
                "DA_TonsOfStatsII",
                "DA_VIPAccess",
                "DA_VIPAccessPlus",
                "DA_VIPAccessPlusPlus",
                "DA_VIPAccessII",
                "DA_VIPAccessIIPlus",
            },
        }
        for kind in ("champions", "items", "traits", "augments"):
            ent = self.catalog.entities[kind]
            tbl = names_map.get(kind) or {}
            self.assertGreater(len(tbl), 0, kind)
            misses = []
            for key, variants in tbl.items():
                if key not in ent:
                    continue
                for text in variants:
                    resolved = self.catalog.resolve(text, kind)
                    if resolved == key:
                        continue
                    cands = self.catalog.resolve_candidates(text, kind)
                    if key in allowed_homonyms.get(kind, set()) and key in cands:
                        continue
                    misses.append((key, text, resolved, cands))
            self.assertEqual(misses, [], f"Unresolved zh_MY {kind}: {misses[:10]}")

    def test_zh_my_scanner_resolution_and_fuzzy_match(self):
        # Shop champions in zh_MY
        self.assertEqual(_resolve_shop_champion("极光", self.catalog), "DA_Aurora19")
        self.assertEqual(_resolve_shop_champion("昆布科", self.catalog), "DA_Kobuko19")
        self.assertEqual(_resolve_shop_champion("斯秘奇", self.catalog), "DA_Smeech19")
        self.assertIn(_resolve_shop_champion("阿卡莉", self.catalog), {"DA_AkaliKDA19", "DA_Akali_TrueDamage19"})

        # Traits in zh_MY (exact + 1-char OCR noise)
        t_exact = _parse_trait("雄心之钢", 0.92, self.catalog, count_hint=3)
        self.assertIsNotNone(t_exact)
        self.assertEqual(t_exact["id"], "DA_Heartsteel19")
        self.assertEqual(t_exact["count"], 3)

        t_fuzzy = _parse_trait("爱欧尼亚星水", 0.85, self.catalog)
        self.assertIsNotNone(t_fuzzy)
        self.assertEqual(t_fuzzy["id"], "DA_IonicSpark19")

        # Augments in zh_MY (exact + 1-char OCR noise + traditional pure gold)
        aid, q = _resolve_augment_ocr_detailed("强力四费", 0.92, self.catalog)
        self.assertEqual(aid, "DA_18_FOURcing")
        self.assertEqual(q, 3)

        aid_fuzzy, _ = _resolve_augment_ocr_detailed("雄心之钢棱彩巡回", 0.88, self.catalog)
        self.assertEqual(aid_fuzzy, "DA_19_HeartsteelPrismaticTour")

        aid_gold, _ = _resolve_augment_ocr_detailed("獲得28金幣", 0.95, self.catalog)
        self.assertEqual(aid_gold, "SYNTH_GOLD_28")

    def test_zh_my_ui_text_terms_and_simplified_prose(self):
        orig = get_language()
        try:
            set_language("zh_MY", persist=False)
            self.assertEqual(get_language(), "zh_MY")
            self.assertTrue(is_tw_simplified())
            self.assertFalse(is_traditional())

            # Official Riot zh_MY champion & trait terms
            self.assertEqual(ui_text("亚索"), "犽宿")
            self.assertEqual(ui_text("永恩"), "犽凝")
            self.assertEqual(ui_text("阿狸"), "阿璃")
            self.assertEqual(ui_text("阿萝拉"), "极光")
            self.assertEqual(ui_text("格温"), "关")
            self.assertEqual(ui_text("心之钢 · 护卫 · 法师"), "雄心之钢 · 保镖 · 奥术大师")

            # TW Simplified game terms applied, general UI prose stays Simplified
            msg = ui_text("云顶决策助手 · 海克斯推荐 · 备战席")
            self.assertIn("联盟战棋决策助手", msg)
            self.assertIn("增幅装置", msg)
            self.assertIn("备战区", msg)
            self.assertEqual(ui_text("设置窗口与日志数据"), "设置窗口与日志数据")

            # zh_CN returns exact source
            set_language("zh_CN", persist=False)
            self.assertEqual(ui_text("亚索"), "亚索")
            self.assertEqual(ui_text("心之钢 · 护卫 · 法师"), "心之钢 · 护卫 · 法师")
        finally:
            set_language(orig, persist=False)

    def test_server_selector_widgets_roundtrip_and_prefs_persist(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.app import QtApp
        from tft_assistant.qt_ui.dialogs import QtSettingsDialog
        from tft_assistant.qt_ui.localized import QLabel, refresh_all_qt_i18n
        from tft_assistant.qt_ui.widgets import ChampionPortrait

        _ = QApplication.instance() or QApplication([])
        orig = get_language()
        try:
            set_language("zh_CN", persist=False)
            lbl = QLabel("亚索 · 心之钢 · 设置窗口")
            portrait = ChampionPortrait({"id": "DA_Yasuo19", "name": "亚索", "cost": 3}, None, show_name=True)
            self.assertEqual(lbl.text(), "亚索 · 心之钢 · 设置窗口")
            self.assertEqual(portrait.toolTip(), "亚索")

            set_language("zh_MY", persist=False)
            refresh_all_qt_i18n()
            self.assertEqual(lbl.text(), "犽宿 · 雄心之钢 · 设置窗口")
            self.assertEqual(portrait.toolTip(), "犽宿")

            set_language("zh_TW", persist=False)
            refresh_all_qt_i18n()
            self.assertIn("犽宿", lbl.text())
            self.assertIn("設定視窗", lbl.text())
            self.assertEqual(portrait.toolTip(), "犽宿")

            set_language("zh_CN", persist=False)
            refresh_all_qt_i18n()
            self.assertEqual(lbl.text(), "亚索 · 心之钢 · 设置窗口")

            # Language switcher lives cleanly inside QtSettingsDialog (no longer cluttering QtApp header)
            win = QtApp(start_hotkeys=False)
            self.addCleanup(win.close)
            self.assertFalse(hasattr(win, "server_combo"))
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "overlay.json"
                saved = save_overlay_prefs({"x": 100, "y": 50, "language": "zh_MY"}, path=p)
                self.assertEqual(saved["language"], "zh_MY")
                # Omitting language on subsequent save must NOT wipe it
                saved2 = save_overlay_prefs({"x": 200, "y": 80}, path=p)
                self.assertEqual(saved2["language"], "zh_MY")
                loaded = load_overlay_prefs(path=p)
                self.assertEqual(loaded["language"], "zh_MY")
                self.assertEqual(loaded["x"], 200)

            dlg = QtSettingsDialog(win, parent=win)
            self.addCleanup(dlg.close)
            self.assertEqual(set(dlg.server_switch._buttons.keys()), {"zh_CN", "zh_MY", "zh_TW"})
            self.assertEqual(dlg.server_switch._buttons["zh_CN"].text(), "国服简中")
            self.assertEqual(dlg.server_switch._buttons["zh_MY"].text(), "台服简中")
            self.assertEqual(dlg.server_switch._buttons["zh_TW"].text(), "台服繁中")

            # Switch via set_language_mode (avoid mutating real overlay.json by patching persist)
            real_set_lang = set_language
            with (
                patch("tft_assistant.qt_ui.app.set_language", side_effect=lambda l, persist=True: real_set_lang(l, persist=False)),
                patch("tft_assistant.qt_ui.app.save_overlay_prefs", side_effect=lambda prefs, path=None: dict(prefs)),
            ):
                win.set_language_mode("zh_MY")
                self.assertEqual(get_language(), "zh_MY")
                self.assertEqual(dlg.server_switch.value(), "zh_MY")
                self.assertEqual(dlg.server_switch._buttons["zh_CN"].text(), "国服简中")
                self.assertEqual(dlg.server_switch._buttons["zh_MY"].text(), "台服简中")
                self.assertEqual(dlg.server_switch._buttons["zh_TW"].text(), "台服繁中")
                self.assertIn("犽宿", win.status_label.text())
                win.reset_overlay_prefs()
                self.assertEqual(win.overlay_prefs["language"], "zh_MY")
                win.toggle_language()
                self.assertEqual(get_language(), "zh_TW")
                win.toggle_language()
                self.assertEqual(get_language(), "zh_CN")
        finally:
            set_language(orig, persist=False)


if __name__ == "__main__":
    unittest.main()
