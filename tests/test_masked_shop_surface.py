"""Synthetic visual geometry tests; no game window, content, or strategy."""
import os
import unittest
from unittest.mock import patch
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication
from tft_assistant.qt_ui.shop_highlight import QtShopHighlightOverlay, shop_border_region


class MaskedShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_region_keeps_card_interiors_clear(self):
        mask = shop_border_region(500, 100, [{"slot": 1, "style": "pair"}, {"slot": 3, "style": "core"}])
        for point in ((50, 50), (150, 50), (250, 50), (350, 50), (450, 50)):
            self.assertFalse(mask.contains(QPoint(*point)), point)
        for point in ((102, 50), (302, 50), (150, 12), (350, 12)):
            self.assertTrue(mask.contains(QPoint(*point)), point)
        self.assertFalse(mask.contains(QPoint(202, 50)))

    def test_invalid_slots_produce_empty_region(self):
        self.assertTrue(shop_border_region(500, 100, [{"slot": -1}, {"slot": 5}, {"slot": "bad"}]).isEmpty())
        self.assertTrue(shop_border_region(30, 10, [{"slot": 1}]).isEmpty())

    def test_default_is_transparent(self):
        with patch.dict(os.environ, {"TDE_NATIVE_OVERLAY_COMPAT":"0"}), \
             patch("tft_assistant.qt_ui.shop_highlight.configure_overlay_win32",return_value=(0,False)), \
             patch("tft_assistant.qt_ui.shop_highlight._make_click_through"):
            shop=QtShopHighlightOverlay()
            try:
                self.assertFalse(shop.masked_shop_compatibility)
                self.assertTrue(shop.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            finally:
                shop.close()

    @unittest.skipUnless(os.name=="nt", "local Windows flag")
    def test_nonempty_mask_is_set_before_any_show_and_invalid_never_shows(self):
        slots=[{"slot":1,"style":"pair"}]
        with patch.dict(os.environ,{"TDE_NATIVE_OVERLAY_COMPAT":"1"}), \
             patch("tft_assistant.qt_ui.shop_highlight.configure_overlay_win32",return_value=(0,True)), \
             patch("tft_assistant.qt_ui.shop_highlight._make_click_through"), \
             patch("tft_assistant.qt_ui.shop_highlight._client_screen_rect",return_value=(0,0,1000,600)), \
             patch("tft_assistant.qt_ui.shop_highlight.shop_strip_rect",return_value=(0,0,500,100)), \
             patch("tft_assistant.qt_ui.shop_highlight._set_window_physical_rect"), \
             patch.object(QtShopHighlightOverlay,"_physical_to_logical",return_value=(0,0,500,100,1.0)):
            shop=QtShopHighlightOverlay()
            try:
                with patch("tft_assistant.qt_ui.shop_highlight.show_overlay_noactivate") as show:
                    def assert_mask(widget):
                        self.assertFalse(widget.mask().isEmpty())
                        self.assertTrue(widget.mask().contains(QPoint(102,50)))
                        self.assertFalse(widget.mask().contains(QPoint(150,50)))
                    show.side_effect=assert_mask
                    shop.update_highlights(999,slots,game_active=True)
                    show.assert_called_once()
                    shop.update_highlights(999,[{"slot":99}],game_active=True)
                    show.assert_called_once()
                    self.assertFalse(shop.visible)
            finally:
                shop.close()

    @unittest.skipUnless(os.name=="nt", "local Windows flag")
    def test_masked_mode_is_ordinary_but_not_interactive(self):
        with patch.dict(os.environ, {"TDE_NATIVE_OVERLAY_COMPAT":"1"}), \
             patch("tft_assistant.qt_ui.shop_highlight.configure_overlay_win32",return_value=(0,False)), \
             patch("tft_assistant.qt_ui.shop_highlight._make_click_through"):
            shop=QtShopHighlightOverlay()
            try:
                self.assertTrue(shop.masked_shop_compatibility)
                self.assertFalse(shop.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertTrue(shop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                self.assertFalse(shop.isVisible())
            finally:
                shop.close()


if __name__ == "__main__":
    unittest.main()
