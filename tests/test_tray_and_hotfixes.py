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
        from tft_assistant.qt_ui.theme import APP_QSS, MENU_QSS, SURFACE_HEX
        from tft_assistant.qt_ui.widgets import bind_item_recipe_tooltip

        self.assertIn("QToolTip", APP_QSS)
        self.assertIn("#101622", APP_QSS)
        self.assertIn("QMenu", APP_QSS)
        self.assertIn(SURFACE_HEX, MENU_QSS)
        win = self._make_app()
        tray_menu = win._build_tray_menu()
        self.assertIn(SURFACE_HEX, tray_menu.styleSheet())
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

    def test_hover_detail_popup_toggle_and_right_click_button_fallback(self):
        import tempfile
        from pathlib import Path
        from tft_assistant.overlay_model import DEFAULT_OVERLAY_PREFS, load_overlay_prefs, save_overlay_prefs
        from tft_assistant.qt_ui.dialogs import QtSettingsDialog

        self.assertTrue(DEFAULT_OVERLAY_PREFS["hover_detail_popup"])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "overlay.json"
            save_overlay_prefs({"hover_detail_popup": False}, path=p)
            self.assertFalse(load_overlay_prefs(path=p)["hover_detail_popup"])

        win = self._make_app()
        ov = win._create_overlay()
        self.addCleanup(ov.close_overlay)
        sample_detail = {
            "kind": "augment",
            "augment_id": None,
            "key": ("test", "sample"),
            "name": "测试详情",
            "tier_label": "S级",
            "reasons": ["测试理由"],
        }
        ov.update_structured(
            {
                "signature": "test-hover-toggle",
                "mode": "comps",
                "hud_badge": "3-2",
                "items": [],
                "default_detail": sample_detail,
                "footer": "测试页脚",
            },
            True,
            win.catalog,
        )

        # Default ON: hover schedules popup timer, pin_btn reads "固定详情"
        ov.set_hover_detail_enabled(True)
        self.assertEqual(ov.pin_btn.text(), "固定详情")
        ov._card_hover(None, sample_detail, True)
        self.assertTrue(ov._hover_timer.isActive())
        ov._fire_hover_popup()
        self.assertTrue(ov.detail_popup.visible)
        self.assertFalse(ov.detail_pinned)

        # Turning OFF immediately hides unpinned hover popup and switches button to "展开详情"
        ov.set_hover_detail_enabled(False)
        self.assertFalse(ov.detail_popup.visible)
        self.assertEqual(ov.pin_btn.text(), "展开详情")

        # Hover & left-click do NOT open popup when hover_detail_enabled is False
        ov._card_hover(None, sample_detail, True)
        self.assertFalse(ov._hover_timer.isActive())
        self.assertFalse(ov.detail_popup.visible)
        ov._card_left_click(None, sample_detail)
        self.assertFalse(ov.detail_popup.visible)

        # Right-click opens & pins detail popup; second right-click closes it
        ov._card_right_click(None, sample_detail)
        self.assertTrue(ov.detail_pinned)
        self.assertTrue(ov.detail_popup.visible)
        self.assertEqual(ov.pin_btn.text(), "收起详情")
        ov._card_right_click(None, sample_detail)
        self.assertFalse(ov.detail_pinned)
        self.assertFalse(ov.detail_popup.visible)
        self.assertEqual(ov.pin_btn.text(), "展开详情")

        # Top header button opens & closes detail popup
        ov.pin_btn.click()
        self.assertTrue(ov.detail_pinned)
        self.assertTrue(ov.detail_popup.visible)
        ov.pin_btn.click()
        self.assertFalse(ov.detail_pinned)
        self.assertFalse(ov.detail_popup.visible)

        # SettingsDialog keeps Tab 1 & Tab 2 toggles synced
        dlg = QtSettingsDialog(win)
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.hover_detail_toggle.isChecked(), bool(win.hover_detail_popup))
        self.assertEqual(dlg.pref_toggles["hover_detail_popup"].isChecked(), bool(win.hover_detail_popup))

    def test_sponsors_list_ordering_and_no_amounts(self):
        from tft_assistant.qt_ui.dialogs import load_local_sponsors

        data = load_local_sponsors()
        names = [row["name"] for row in data["sponsors"]]
        self.assertGreaterEqual(len(names), 7)
        self.assertEqual(len(names), len(set(names)))
        # Higher contribution tiers stay ordered ahead of lower tiers without exposing amounts.
        self.assertLess(names.index("馒头"), names.index("淡墨"))
        self.assertLess(names.index("淡墨"), names.index("波奇"))
        self.assertLess(names.index("波奇"), names.index("AAA直升机批发科比"))
        self.assertIn("乐乐乐乐乐", names)
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        for row in data["sponsors"]:
            self.assertIn(row["name"], readme)
            combined = f"{row['name']} {row.get('note', '')}"
            for forbidden in ("¥", "￥", "元", "100", "20", "15"):
                self.assertNotIn(forbidden, combined)

    def test_scan_augment_choices_only_no_nameerror_and_nonmodal_manual_picker(self):
        from PIL import Image
        from PySide6.QtCore import Qt
        from tft_assistant.board_scanner import FastBoardScanner
        from tft_assistant.data import DataStore

        cat = DataStore().load()
        scanner = FastBoardScanner(cat)
        blank = Image.new("RGB", (1920, 1080), (12, 16, 24))
        res_tft = scanner.scan_augment_choices_only(blank, client_mode="tft")
        res_jcc = scanner.scan_augment_choices_only(blank, client_mode="jcc")
        self.assertEqual(res_tft["augment_choices"], [])
        self.assertEqual(res_jcc["augment_choices"], [])

        # Manual augment picker opens non-modal & stay-on-top so it never hides behind game or freezes overlay
        win = self._make_app()
        win.open_manual_augment_picker()
        self.assertIsNotNone(win._quick_aug_dlg)
        self.assertFalse(win._quick_aug_dlg.isModal())
        self.assertTrue(bool(win._quick_aug_dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        win._quick_aug_dlg.close()

    def test_overlay_free_resize_drag_grip_and_settings_slider(self):
        import tempfile
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel, QWidget
        from tft_assistant.overlay_model import clamp_overlay_scale, load_overlay_prefs, save_overlay_prefs
        from tft_assistant.qt_ui.dialogs import QtSettingsDialog
        from tft_assistant.qt_ui.overlay import _apply_font_scale_recursive

        # 1) Prefs clamping & roundtrip
        self.assertEqual(clamp_overlay_scale(0.5), 0.75)
        self.assertEqual(clamp_overlay_scale(2.5), 1.60)
        self.assertEqual(clamp_overlay_scale("bad"), 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "overlay.json"
            save_overlay_prefs({"overlay_scale": 1.25}, path=p)
            self.assertAlmostEqual(load_overlay_prefs(path=p)["overlay_scale"], 1.25, places=2)
            save_overlay_prefs({"overlay_scale": 0.40}, path=p)
            self.assertAlmostEqual(load_overlay_prefs(path=p)["overlay_scale"], 0.75, places=2)

        # 2) Font shrink + restore works cleanly without compounding
        root = QWidget()
        lbl = QLabel("缩放测试", root)
        lbl.setStyleSheet("color: #FFFFFF; font-size: 10px;")
        _apply_font_scale_recursive(root, 0.80)
        self.assertIn("font-size: 8px", lbl.styleSheet())
        _apply_font_scale_recursive(root, 1.0)
        self.assertIn("font-size: 10px", lbl.styleSheet())

        # 3) Live overlay drag-resize grip + double-click reset + settings slider sync
        win = self._make_app()
        orig_scale = win.overlay_scale
        try:
            ov = win._create_overlay()
            self.addCleanup(ov.close_overlay)
            ov.set_font_scale("normal")
            ov.set_overlay_scale(1.0, persist=False)
            ov.update_structured(
                {"signature": "test-free-resize", "mode": "comps", "hud_badge": "3-2", "items": [], "footer": "页脚"},
                True,
                win.catalog,
            )
            self.assertEqual(ov.width(), 416)
            self.assertFalse(ov._resize_grip.isHidden())

            # Drag bottom-right grip outward (+25%)
            base_w = ov.width()
            ov._on_resize_press(QPoint(500, 500))
            ov._on_resize_move(QPoint(500 + round(base_w * 0.25), 500))
            ov._on_resize_release(QPoint(500 + round(base_w * 0.25), 500))
            self.assertAlmostEqual(ov.overlay_scale, 1.25, places=2)
            self.assertGreater(ov.width(), 500)
            self.assertGreater(ov.detail_popup.width(), 480)

            # Drag inward to shrink below 100%
            ov.set_overlay_scale(0.80, persist=False)
            self.assertAlmostEqual(ov.overlay_scale, 0.80, places=2)
            self.assertLess(ov.width(), 350)

            # Collapsed capsule hides grip
            ov.toggle_collapsed()
            self.assertTrue(ov._resize_grip.isHidden())
            ov.toggle_collapsed()
            self.assertFalse(ov._resize_grip.isHidden())

            # Double-click reset snaps back to 1.0
            ov.reset_overlay_scale()
            self.assertAlmostEqual(ov.overlay_scale, 1.0, places=2)
            self.assertEqual(ov.width(), 416)

            # Settings slider roundtrip
            dlg = QtSettingsDialog(win)
            self.addCleanup(dlg.close)
            dlg.overlay_scale_slider.setValue(120)
            self.assertEqual(dlg.overlay_scale_val.text(), "120%")
            self.assertAlmostEqual(win.overlay_scale, 1.20, places=2)
        finally:
            win.set_overlay_scale(orig_scale)

    def test_auto_scan_skips_hide_when_reading_detail_and_restores_immediately_after_capture(self):
        from PIL import Image
        win = self._make_app()
        win.recording_mode = False
        win.overlay_compat_mode = False
        ov = win.overlay
        ov.excluded_from_capture = False
        ov.detail_pinned = False
        ov.detail_popup.visible = True
        target = mock.MagicMock(handle=12345)
        img = Image.new("RGB", (1920, 1080), (10, 10, 10))

        with mock.patch.object(app_mod.capture, "is_foreground", return_value=True), \
             mock.patch.object(app_mod.capture, "capture", return_value=img), \
             mock.patch.object(win, "_overlay_overlaps_scan_zones", return_value=True), \
             mock.patch.object(win, "_start_board_scan") as m_scan, \
             mock.patch.object(ov, "hide_overlay") as m_hide, \
             mock.patch.object(ov, "_set_visible") as m_vis:
            # Auto-scan while user is reading detail_popup must NOT hide/flicker overlay.
            win._capture_board_visible(target, win.catalog, trigger="auto")
            m_hide.assert_not_called()
            m_scan.assert_called_once()

            # When detail_popup is closed and hide IS needed, overlay must restore right after capture.
            ov.detail_popup.visible = False
            m_scan.reset_mock()
            win._capture_board_visible(target, win.catalog, trigger="auto")
            m_hide.assert_called_once()
            m_vis.assert_called_with(True)
            m_scan.assert_called_once()

    def test_v202_compact_no_drift_stale_shop_discard_and_pool_mismatch_banners(self):
        import numpy as np
        from PIL import Image
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel, QPushButton
        from tft_assistant.qt_ui.shop_highlight import QtShopHighlightOverlay

        win = self._make_app()
        ov = win.overlay

        # 1) Compact mode never redundantly calls move() when already at anchor (prevents 125%/150% DPI drift).
        locked_payload = {
            "mode": "locked",
            "comp_id": "test_comp",
            "name": "测试阵容",
            "title": "测试阵容",
            "hud_badge": "3-2",
            "signature": ("locked", "test_comp", "3-2"),
            "roster_units": [],
            "shop_line": "测试商店提示",
        }
        ov.update_structured(locked_payload, True, win.catalog)
        ov._enter_compact_advice()
        self.assertIsNotNone(ov._compact_anchor_pos)
        with mock.patch.object(ov, "move") as m_move:
            ov._fit_height(allow_shrink=True)
            ov._fit_height(allow_shrink=False)
            m_move.assert_not_called()
        ov._leave_compact_advice(redraw=False, restore_pinned=False)

        # 2) Fast D-roll stale shop OCR discard: if live shop strip changed while OCR ran, discard stale Shop A.
        win.last_board_scan = {"shop_units": ["DA_Ahri19", None, None, None, None], "stage": "4-2"}
        fp_a = np.zeros((10, 80), dtype=np.int16)
        img_b = Image.new("RGB", (320, 60), (220, 220, 220))
        fake_win = mock.MagicMock(handle=999)
        win.shop_scan_results.put((
            ["DA_Sona19", None, None, None, None],
            ["娑娜", "", "", "", ""],
            "pvp",
            85.0,
            win.capture_generation,
            None,
            None,
            (fp_a, fake_win, (0.18, 0.875, 0.82, 0.998)),
        ))
        with mock.patch.object(app_mod.capture, "is_foreground", return_value=True), \
             mock.patch.object(app_mod.capture, "capture_subrect", return_value=(img_b, (1920, 1080))):
            win.drain_shop_scan()
        self.assertEqual(win.last_board_scan["shop_units"], [None, None, None, None, None])
        self.assertIsNone(win._last_shop_fingerprint)

        # 3) ShopHighlight clears transparently on empty D-roll without destroying geometry cache.
        sh = QtShopHighlightOverlay()
        self.addCleanup(sh.close)
        sh.visible = True
        sh._last_geom = (100, 900, 1000, 140)
        sh.slots = [{"slot": 0, "id": "DA_Ahri19"}]
        sh._last_slots_sig = ((0, "DA_Ahri19", False, "", ""),)
        sh.update_highlights(12345, [], enabled=True, game_active=True)
        self.assertEqual(sh.slots, [])
        self.assertTrue(sh.visible)
        self.assertEqual(sh._last_geom, (100, 900, 1000, 140))
        sh.update_highlights(12345, [], enabled=True, game_active=False)
        self.assertFalse(sh.visible)

        # 4) Empty custom pool warning + client mismatch banner render actionable 1-click buttons.
        disabled_calls = []
        switched_calls = []
        ov.on_disable_comp_pool = lambda: disabled_calls.append(True)
        ov.on_switch_client_mode = lambda m: switched_calls.append(m)
        empty_pool_payload = {
            "mode": "comps",
            "hud_badge": "2-3",
            "items": [],
            "pool_count": 1,
            "client_mismatch": {
                "current": "jcc",
                "detected": "tft",
                "label": "当前为「铲」模式，但检测到《云顶之弈》窗口",
                "btn": "切回云顶",
            },
            "signature": ("comps", "empty-pool-test"),
        }
        ov.update_structured(empty_pool_payload, True, win.catalog)
        lbl_texts = [lbl.text() for lbl in ov.structured_container.findChildren(QLabel)]
        self.assertTrue(any("自定义推荐池（1 套）" in t for t in lbl_texts))
        self.assertTrue(any("检测到《云顶之弈》窗口" in t for t in lbl_texts))
        btns = {b.text(): b for b in ov.structured_container.findChildren(QPushButton)}
        self.assertIn("关闭池限制", btns)
        self.assertIn("切回云顶", btns)
        btns["关闭池限制"].click()
        btns["切回云顶"].click()
        self.assertEqual(disabled_calls, [True])
        self.assertEqual(switched_calls, ["tft"])

    def test_gu_feng_unblocked_from_trait_item_and_recap_clears_sold_and_scout_units(self):
        from tft_assistant.board_directions import BoardScanStabilizer, recommend_directions
        from tft_assistant.comp_library import CompLibrary
        from tft_assistant.data import DataStore

        cat = DataStore().load()
        # 1) Gu Feng (国风 · 霞) must NOT be hard-locked by trait-granted 异兽绘卷 (DA_Heavenscale19_DangerousItem).
        mt_lib = CompLibrary(cat, "metatft")
        gu_entries = [e for e in mt_lib.entries("win", all_comps=True, limit=None) if "国风" in e["name"]]
        self.assertTrue(gu_entries, "Expected MetaTFT Gu Feng comp in catalog")
        for e in gu_entries:
            self.assertIsNone(e.get("special_condition"))
        scan_gf = {
            "stage": "4-1", "level": 8, "gold": 30,
            "traits": [{"id": "DA_Heavenscale19", "name": "国风", "count": 3, "active": True}],
            "recap_units": [{"id": "DA_Xayah19", "name": "霞"}, {"id": "DA_LeeSin19", "name": "李青"}],
            "equipped_items": ["DA_Item_GuinsoosRageblade"],
            "inventory_items": [],
            "shop_units": [None] * 5,
        }
        rec_gf = recommend_directions(scan_gf, cat, source="metatft", goal="win", limit=5)
        rec_names = [c["name"] for c in rec_gf["candidates"]]
        self.assertTrue(any("国风" in n for n in rec_names), f"Gu Feng missing from top recs: {rec_names}")

        # Real Hero Augment comps (e.g. Kennen) must remain gated without their Hero Augment.
        kennen_entries = [e for e in mt_lib.entries("win", all_comps=True, limit=None) if e["id"] == "431003"]
        self.assertTrue(kennen_entries and kennen_entries[0].get("special_condition"))

        # 2) BoardScanStabilizer replaces sold early-game units on stage change during combat (no phantom ghosts).
        stab = BoardScanStabilizer()
        f_35 = {
            "stage": "3-5", "level": 7, "gold": 40, "in_combat": True,
            "traits": [{"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True}],
            "recap_units": [
                {"id": "DA_Zoe19", "name": "佐伊"},
                {"id": "DA_Kennen19", "name": "凯南"},
                {"id": "DA_Bard19", "name": "巴德"},
                {"id": "DA_Galio19", "name": "加里奥"},
            ],
            "shop_units": ["DA_Ahri19", None, None, None, None],
        }
        out_35 = stab.stabilize(f_35, now_ts=100.0)
        self.assertEqual({u["id"] for u in out_35["recap_units"]}, {"DA_Zoe19", "DA_Kennen19", "DA_Bard19", "DA_Galio19"})

        # Stage 4-2 pivot: Zoe & Kennen sold, replaced by Mel, Mundo, Annie, Jax, Vi.
        f_42 = {
            "stage": "4-2", "level": 8, "gold": 12, "in_combat": True,
            "traits": [{"id": "DA_Bodyguard19", "name": "护卫", "count": 2, "active": True}],
            "recap_units": [
                {"id": "DA_Mel19", "name": "梅尔"},
                {"id": "DA_DrMundo19", "name": "蒙多医生"},
                {"id": "DA_Annie19", "name": "安妮"},
                {"id": "DA_Jax19", "name": "贾克斯"},
                {"id": "DA_Vi19", "name": "蔚"},
            ],
            "shop_units": ["DA_Sona19", None, None, None, None],
        }
        out_42 = stab.stabilize(f_42, now_ts=105.0)
        ids_42 = {u["id"] for u in out_42["recap_units"]}
        self.assertNotIn("DA_Zoe19", ids_42)
        self.assertNotIn("DA_Kennen19", ids_42)
        self.assertEqual(ids_42, {"DA_Mel19", "DA_DrMundo19", "DA_Annie19", "DA_Jax19", "DA_Vi19"})

        # 3) Scouting opponent who shares Bodyguard trait (no shop HUD) is caught and never pollutes recap.
        scout_frame = {
            "stage": "4-2", "level": None, "gold": None, "in_combat": True,
            "traits": [{"id": "DA_Bodyguard19", "name": "护卫", "count": 4, "active": True}],
            "recap_units": [
                {"id": "DA_Jinx19", "name": "金克丝"},
                {"id": "DA_Kaisa19", "name": "卡莎"},
                {"id": "DA_Jax19", "name": "贾克斯"},
                {"id": "DA_Nautilus19", "name": "诺提勒斯"},
            ],
            "shop_units": [None] * 5,
        }
        self.assertTrue(app_mod._is_suspected_scout_frame(out_42, scout_frame))
        # Even if passed directly to stabilizer, no_shop_hud must NOT overwrite _match_recap_units.
        stab.stabilize(scout_frame, now_ts=108.0)
        self.assertNotIn("DA_Jinx19", stab._match_recap_units)
        self.assertNotIn("DA_Kaisa19", stab._match_recap_units)

    def test_tft_augment_dual_source_in_tier_tiebreaker(self):
        from tft_assistant.data import DataStore
        from tft_assistant.lookup import compare_augments

        cat = DataStore().load()
        # Both DA_MadScience (Academy A, MetaTFT S) and DA_PatienceIsAVirtue vs lower MetaTFT A/B/C
        cmp_res = compare_augments(
            cat,
            ["DA_MadScience", "DA_19_IonicSparkCrown", "DA_AllThatShimmers"],
            stage="2-1",
        )
        by_id = {r["id"]: r for r in cmp_res["choices"]}
        # Full tier still wins: S (AllThatShimmers) > A+MetaS (MadScience) > A+MetaC (IonicSparkCrown)
        self.assertGreater(by_id["DA_AllThatShimmers"]["score"], by_id["DA_MadScience"]["score"])
        self.assertGreater(by_id["DA_MadScience"]["score"], by_id["DA_19_IonicSparkCrown"]["score"])
        self.assertTrue(any("MetaTFT S级" in s for s in by_id["DA_MadScience"]["reasons"]))
        self.assertTrue(any("MetaTFT C级" in s for s in by_id["DA_19_IonicSparkCrown"]["reasons"]))


if __name__ == "__main__":
    unittest.main()
