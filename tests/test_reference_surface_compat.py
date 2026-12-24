"""Local-window compatibility regression; no game window or screenshot is used."""
import os
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from tft_assistant.qt_ui.overlay import QtAdviceOverlay, configure_reference_surface
from tft_assistant.qt_ui.shop_highlight import QtShopHighlightOverlay
from tft_assistant.qt_ui.theme import BG_HEX


class ReferenceSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_default_is_still_glass(self):
        with patch.dict(os.environ, {"TDE_NATIVE_OVERLAY_COMPAT": "0"}):
            widget=QWidget()
            try:
                self.assertFalse(configure_reference_surface(widget))
                self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            finally:
                widget.close()

    @unittest.skipUnless(os.name=="nt", "Windows compatibility flag")
    def test_opt_in_ordinary_surface_preserves_whole_window_opacity(self):
        with patch.dict(os.environ, {"TDE_NATIVE_OVERLAY_COMPAT":"1"}):
            widget=QWidget()
            try:
                self.assertTrue(configure_reference_surface(widget))
                self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertTrue(widget.autoFillBackground())
                self.assertEqual(widget.palette().color(QPalette.ColorRole.Window), QColor(BG_HEX))
                widget.setWindowOpacity(0.98)
                self.assertAlmostEqual(widget.windowOpacity(),0.98,delta=0.02)
            finally:
                widget.close()

    @unittest.skipUnless(os.name=="nt", "Windows compatibility flag")
    def test_main_detail_and_shop_use_matching_compatibility_mode(self):
        with patch.dict(os.environ, {"TDE_NATIVE_OVERLAY_COMPAT":"1"}), \
             patch("tft_assistant.qt_ui.overlay.configure_overlay_win32",return_value=(0,False)), \
             patch("tft_assistant.qt_ui.shop_highlight.configure_overlay_win32",return_value=(0,False)), \
             patch("tft_assistant.qt_ui.shop_highlight._make_click_through"):
            main=QtAdviceOverlay(lambda:None)
            shop=QtShopHighlightOverlay()
            try:
                self.assertTrue(main.opaque_reference_surface)
                self.assertTrue(main.detail_popup.opaque_reference_surface)
                for card in (main, main.detail_popup):
                    self.assertFalse(card.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                    self.assertTrue(card.autoFillBackground())
                self.assertTrue(shop.masked_shop_compatibility)
                self.assertFalse(shop.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertTrue(shop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            finally:
                shop.close()
                main.detail_popup.close()
                main.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
