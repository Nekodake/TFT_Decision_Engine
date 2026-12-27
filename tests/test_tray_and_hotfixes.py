"""Regression tests for system tray menu wiring, minimize-to-tray close flow, and QtApp attribute integrity."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from tft_assistant.qt_ui import app as app_mod
from tft_assistant.qt_ui.app import QtApp


class _FakeTrayIcon:
    """Minimal stand-in for QSystemTrayIcon in headless offscreen tests."""

    class MessageIcon:
        Information = 1

    class ActivationReason:
        Trigger = 3
        DoubleClick = 2

    def __init__(self, icon, parent=None):
        self.icon = icon
        self.parent = parent
        self.tooltip = ""
        self.menu = None
        self.visible = False
        self.messages = []
        self.activated = mock.MagicMock()

    @staticmethod
    def isSystemTrayAvailable():
        return True

    def setToolTip(self, tip):
        self.tooltip = tip

    def setContextMenu(self, menu):
        self.menu = menu

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def isVisible(self):
        return self.visible

    def showMessage(self, title, msg, icon=None, msecs=0):
        self.messages.append((title, msg))

    def deleteLater(self):
        pass


class TrayAndHotfixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = QApplication.instance() or QApplication([])

    def _make_app(self):
        win = QtApp()
        self.addCleanup(lambda: (setattr(win, "_force_quit", True), win.close()))
        return win

    def test_tray_menu_actions_bind_to_real_methods(self):
        win = self._make_app()
        menu = win._build_tray_menu()
        actions = {a.text(): a for a in menu.actions() if not a.isSeparator()}
        self.assertIn("打开主窗口", actions)
        self.assertIn("显示 / 隐藏游戏内悬浮窗", actions)
        self.assertIn("立即更新今日榜单", actions)
        self.assertIn("检查软件更新", actions)
        self.assertIn("彻底退出 TDE", actions)

        with mock.patch.object(win, "toggle_advice_overlay") as m_ov, \
             mock.patch.object(win, "update_comp_rankings") as m_rank, \
             mock.patch.object(win, "open_update_dialog") as m_upd, \
             mock.patch.object(win, "restore_from_tray") as m_restore, \
             mock.patch.object(win, "force_quit") as m_quit:
            # Triggering actions wired via lambdas / direct slots must not raise AttributeError.
            actions["立即更新今日榜单"].trigger()
            m_rank.assert_called_once_with(manual=True)

            actions["检查软件更新"].trigger()
            m_restore.assert_called_once()
            m_upd.assert_called_once()

            # Rebuild menu with patched direct slot targets to verify direct signal connections.
            menu2 = win._build_tray_menu()
            actions2 = {a.text(): a for a in menu2.actions() if not a.isSeparator()}
            actions2["显示 / 隐藏游戏内悬浮窗"].trigger()
            m_ov.assert_called_once()
            actions2["彻底退出 TDE"].trigger()
            m_quit.assert_called_once()

    def test_minimize_to_tray_hides_instead_of_closing_and_force_quit_exits(self):
        win = self._make_app()
        with mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "windows"}), \
             mock.patch.object(app_mod, "QSystemTrayIcon", _FakeTrayIcon):
            win.minimize_to_tray = True
            win._init_system_tray()
            self.assertIsNotNone(win._tray_icon)
            self.assertTrue(win._tray_icon.isVisible())

            ev = QCloseEvent()
            win.closeEvent(ev)
            self.assertFalse(ev.isAccepted(), "closeEvent should ignore close and hide to tray")
            self.assertFalse(win.closed)
            self.assertEqual(len(win._tray_icon.messages), 1)

            # Force quit should actually mark the window closed and tear down the tray icon.
            with mock.patch.object(app_mod.QApplication, "quit"):
                win._force_quit = True
                ev2 = QCloseEvent()
                win.closeEvent(ev2)
                self.assertTrue(win.closed)
                self.assertIsNone(win._tray_icon)

    def test_qtapp_has_no_missing_self_attributes(self):
        src = Path(app_mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "QtApp")
        methods = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
        assigned = set()
        used = set()
        for node in ast.walk(cls):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
                used.add((node.attr, node.lineno))
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                        assigned.add(target.attr)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Attribute) and isinstance(node.target.value, ast.Name) and node.target.value.id == "self":
                assigned.add(node.target.attr)
        qt_attrs = set(dir(QMainWindow))
        missing = sorted({(a, ln) for a, ln in used if a not in methods and a not in assigned and a not in qt_attrs}, key=lambda x: x[1])
        self.assertEqual(missing, [], f"QtApp references undefined self attributes: {missing}")

    def test_dark_tooltip_qss_and_recipe_html_wrapper(self):
        from PySide6.QtWidgets import QLabel
        from tft_assistant.qt_ui.theme import APP_QSS
        from tft_assistant.qt_ui.widgets import bind_item_recipe_tooltip

        self.assertIn("QToolTip", APP_QSS)
        self.assertIn("#101622", APP_QSS)
        lbl = QLabel()
        bind_item_recipe_tooltip(lbl, "<div><span>无用大棒 + 无用大棒</span></div>")
        self.assertIn("background-color:#101622", lbl.toolTip())

    def test_slightly_magic_roll_ocr_and_kaisa_artifacts(self):
        from tft_assistant.artifacts import ARTIFACT_PROFILES
        from tft_assistant.board_scanner import _resolve_augment_ocr_detailed
        from tft_assistant.data import DataStore

        cat = DataStore().load()
        self.assertEqual(_resolve_augment_ocr_detailed("轻量级魔法投掷", 0.95, cat)[0], "DA_SlightlyMagicRoll")
        self.assertEqual(_resolve_augment_ocr_detailed("轻量魔法投掷", 0.95, cat)[0], "DA_SlightlyMagicRoll")
        self.assertIn("DA_Kaisa19", ARTIFACT_PROFILES["DA_Artifact_TitanicHydra"]["champions"])
        self.assertIn("DA_Kaisa19", ARTIFACT_PROFILES["DA_Artifact_HellfireHatchet"]["champions"])

    def test_overlay_font_scale_prefs_and_non_compounding_qss_scaling(self):
        import tempfile
        from PySide6.QtWidgets import QLabel, QWidget
        from tft_assistant.overlay_model import load_overlay_prefs, save_overlay_prefs
        from tft_assistant.qt_ui.overlay import _apply_font_scale_recursive

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "overlay.json"
            save_overlay_prefs({"overlay_font_scale": "xlarge"}, path=p)
            self.assertEqual(load_overlay_prefs(path=p)["overlay_font_scale"], "xlarge")
            save_overlay_prefs({"overlay_font_scale": "invalid"}, path=p)
            self.assertEqual(load_overlay_prefs(path=p)["overlay_font_scale"], "normal")

        root = QWidget()
        child = QLabel("测试", root)
        child.setStyleSheet("color: #FFFFFF; font-size: 10px; font-weight: 700;")
        _apply_font_scale_recursive(root, 1.18)
        self.assertIn("font-size: 11.8px", child.styleSheet())
        # Applying a second scale must scale from original base (10px), never compound!
        _apply_font_scale_recursive(root, 1.35)
        self.assertIn("font-size: 13.5px", child.styleSheet())
        # Resetting back to 1.0 restores exact original QSS.
        _apply_font_scale_recursive(root, 1.0)
        self.assertIn("font-size: 10px", child.styleSheet())

    def test_overlay_position_memory_multimonitor_and_settings_preserve(self):
        import tempfile
        from tft_assistant.overlay_model import load_overlay_prefs, save_overlay_prefs

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "overlay.json"
            save_overlay_prefs(
                {"x": -1180, "y": 95, "compact_x": -960, "compact_y": 140, "overlay_font_scale": "large"},
                path=p,
            )
            loaded = load_overlay_prefs(path=p)
            self.assertEqual(loaded["x"], -1180)
            self.assertEqual(loaded["y"], 95)
            self.assertEqual(loaded["compact_x"], -960)
            self.assertEqual(loaded["compact_y"], 140)
            self.assertEqual(loaded["overlay_font_scale"], "large")

        # Live set_font_scale on rendered structured overlay must not raise and must clamp inside screen.
        win = self._make_app()
        ov = win._create_overlay()
        self.addCleanup(ov.close_overlay)
        ov.update_structured(
            {"signature": "test-font-scale", "mode": "comps", "hud_badge": "3-2", "items": [], "footer": "测试页脚"},
            True,
            win.catalog,
        )
        ov.set_font_scale("xlarge")
        self.assertEqual(ov.font_scale_mode, "xlarge")
        self.assertGreater(ov.maximumWidth(), 450)
        self.assertGreater(ov.detail_popup.maximumWidth(), 450)
        ov.set_font_scale("normal")
        self.assertEqual(ov.font_scale_mode, "normal")
        self.assertEqual(ov.maximumWidth(), 416)


if __name__ == "__main__":
    unittest.main()
