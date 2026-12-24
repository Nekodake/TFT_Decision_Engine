"""Regression tests using synthetic widgets; no desktop or game is captured."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from PySide6.QtWidgets import QApplication, QWidget
from tft_assistant.qt_ui.app import QtApp
from tft_assistant.qt_ui import theme


def surface(*, visible=True, excluded=False):
    value = Mock()
    value.isVisible.return_value = visible
    value.excluded_from_capture = excluded
    value.detail_popup = None
    return value


def app_stub(*, overlay=None, recording=False):
    value = SimpleNamespace(
        closed=False, board_scan_busy=False, shop_scan_busy=False, busy=False,
        recording_mode=recording, overlay=overlay,
        _auto_capture_paused_by_overlay=False, capture_inflight=False,
        quick_lookup_overlay=Mock(), _handle_game_window_change=Mock(),
        set_status=Mock(), update_overlay=Mock(), _start_board_scan=Mock(),
        overlay_enabled=True, shop_highlight_enabled=True,
        collab_shop_highlight=False, _active_aug_session=None,
        last_board_scan=None, overlay_prefs={}, state=SimpleNamespace(target_comp="static-example"),
        ranking_catalog=object(), catalog=None,
        window_picker=Mock(), windows=[SimpleNamespace(handle=999)],
    )
    value.window_picker.currentIndex.return_value = 0
    value._background_capture_blocked = lambda: QtApp._background_capture_blocked(value)
    return value


class AutoCaptureStabilityTests(unittest.TestCase):
    def setUp(self):
        for module in ("app", "theme"):
            flag = patch(f"tft_assistant.qt_ui.{module}.native_overlay_compat_enabled", return_value=True)
            flag.start()
            self.addCleanup(flag.stop)

    def test_default_behavior_does_not_pause_scans(self):
        app = app_stub(overlay=surface())
        with patch("tft_assistant.qt_ui.app.native_overlay_compat_enabled", return_value=False):
            self.assertFalse(app._background_capture_blocked())
            app.set_status.assert_not_called()

    @patch("tft_assistant.qt_ui.app.capture.capture")
    @patch("tft_assistant.qt_ui.app.capture.is_foreground", return_value=True)
    def test_timer_does_not_hide_visible_unsupported_overlay(self, foreground, capture):
        overlay = surface()
        app = app_stub(overlay=overlay)
        for _ in range(20):
            QtApp._capture_board_visible(app, app.windows[0], object(), "auto")
        capture.assert_not_called()
        overlay.hide_overlay.assert_not_called()
        app._start_board_scan.assert_not_called()
        app.set_status.assert_called_once()
        app.update_overlay.assert_called_once()
        self.assertTrue(app._auto_capture_paused_by_overlay)
        self.assertTrue(overlay.isVisible())

    @patch("tft_assistant.qt_ui.app.capture.capture")
    @patch("tft_assistant.qt_ui.app.capture.is_foreground", return_value=True)
    def test_popup_can_block_timer_even_if_main_is_excluded(self, foreground, capture):
        overlay = surface(excluded=True)
        overlay.detail_popup = surface(excluded=False)
        app = app_stub(overlay=overlay)
        QtApp._capture_board_visible(app, app.windows[0], object(), "auto")
        self.assertTrue(app._auto_capture_paused_by_overlay)
        overlay.hide_overlay.assert_not_called()
        capture.assert_not_called()

    @patch("tft_assistant.qt_ui.app.capture.capture", return_value=object())
    @patch("tft_assistant.qt_ui.app.capture.is_foreground", return_value=True)
    def test_existing_safe_path_unchanged(self, foreground, capture):
        overlay = surface(excluded=True)
        app = app_stub(overlay=overlay)
        QtApp._capture_board_visible(app, app.windows[0], object(), "auto")
        capture.assert_called_once()
        overlay.hide_overlay.assert_not_called()
        app._start_board_scan.assert_called_once()
        self.assertFalse(app._auto_capture_paused_by_overlay)

    def test_hiding_the_reference_clears_pause(self):
        overlay = surface()
        app = app_stub(overlay=overlay)
        self.assertTrue(app._background_capture_blocked())
        overlay.isVisible.return_value = False
        self.assertFalse(app._background_capture_blocked())
        self.assertFalse(app._auto_capture_paused_by_overlay)

    def test_existing_recording_mode_unchanged(self):
        app = app_stub(overlay=surface(), recording=True)
        self.assertFalse(app._background_capture_blocked())

    @patch("tft_assistant.qt_ui.app.capture.capture_subrect")
    @patch("tft_assistant.qt_ui.app.capture.is_foreground", return_value=True)
    def test_shop_timer_does_not_capture_while_static(self, foreground, subrect):
        app = app_stub(overlay=surface())
        for _ in range(20):
            QtApp.shop_tick(app)
        subrect.assert_not_called()
        app.set_status.assert_called_once()

    def test_native_show_is_idempotent_for_existing_visible_window(self):
        app = QApplication.instance() or QApplication([])
        widget = QWidget()
        widget.excluded_from_capture = False
        win32 = Mock()
        win32.SetWindowPos.return_value = True
        fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=win32), c_int=int)
        try:
            with patch.object(theme, "ctypes", fake_ctypes), patch.object(
                theme, "configure_overlay_win32",
                side_effect=lambda w: (int(w.winId()), False),
            ) as configure:
                for _ in range(20):
                    theme.show_overlay_noactivate(widget)
                self.assertTrue(widget.isVisible())
                self.assertEqual(configure.call_count, 1)
                self.assertEqual(win32.SetWindowPos.call_count, 1)
                widget.hide()
                theme.show_overlay_noactivate(widget)
                self.assertEqual(configure.call_count, 2)
                self.assertEqual(win32.SetWindowPos.call_count, 2)
        finally:
            widget.close()

    @patch("tft_assistant.qt_ui.app.QFileDialog.getOpenFileName")
    def test_local_image_import_remains_available(self, picker):
        app = app_stub(overlay=surface())
        app._auto_capture_paused_by_overlay = True
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"synthetic.png"
            Image.new("RGB", (100, 80), "blue").save(path)
            picker.return_value = (str(path), "")
            QtApp.scan_board_image(app)
        app._start_board_scan.assert_called_once()
        self.assertEqual(app._start_board_scan.call_args.kwargs["trigger"], "import")


if __name__ == "__main__":
    unittest.main()
