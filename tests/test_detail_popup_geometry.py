"""Regression tests for GitHub Issue #10: QtDetailPopup height stability & shrinking."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QWidget

from tft_assistant.qt_ui.overlay import QtDetailPopup


class _StubIconCache:
    def sync(self, catalog):
        pass

    def pixmap(self, *args, **kwargs):
        return None


def _make_detail(key: str, *, reasons: list[str], extra_lines: int = 0) -> dict:
    notes = "\n".join(
        f"第 {i+1} 条运营说明：前期保血连胜，中期根据散件和海克斯灵活切换前后排站位与主C出装节奏。"
        for i in range(extra_lines)
    )
    out = {
        "kind": "comp",
        "key": key,
        "comp_id": "test_comp",
        "name": "爵士乐柯里",
        "tier": "S",
        "metrics_line": "吃分 61.2% · 登顶 17.8% · 均名 3.85",
        "reasons": list(reasons),
        "board_units": [],
        "early_units": [],
        "carries": [],
        "augments": [],
        "team_code": "",
    }
    if notes:
        out["special_condition"] = {"label": notes}
    return out


class DetailPopupGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_popup(self, *, compat_mode: bool = True, font_scale: str = "xlarge"):
        anchor_win = QWidget()
        anchor_win.setGeometry(620, 1200, 380, 520)
        popup = QtDetailPopup(_StubIconCache(), compat_mode=compat_mode, font_scale=font_scale, overlay_scale=1.0)
        self.addCleanup(popup.close)
        self.addCleanup(anchor_win.close)
        return anchor_win, popup

    def test_pinned_repeated_refresh_does_not_grow_height(self):
        """Reproduces Issue #10: repeated show_for(..., pinned=True) must never drift +8px/tick."""
        anchor_win, popup = self._make_popup(compat_mode=True, font_scale="xlarge")
        detail = _make_detail("k_same", reasons=["主C装备齐备，优先合成羊刀与科技枪。", "8级搜二星前排锁血。"])
        portrait_screen = QRect(0, 0, 1080, 1872)

        with patch("tft_assistant.qt_ui.overlay._screen_rect_for", return_value=portrait_screen):
            heights = []
            for _ in range(10):
                popup.show_for(None, anchor_win, detail, catalog=None, pinned=True)
                self.app.processEvents()
                heights.append(popup.height())

        self.assertEqual(len(set(heights)), 1, f"Popup height drifted across refreshes: {heights}")
        self.assertLess(heights[0], portrait_screen.height() - 24)

    def test_forced_50x_rebuild_stays_constant_and_shrinks_on_shorter_content(self):
        """Even 50 forced content rebuilds stay constant, and switching to shorter content shrinks cleanly."""
        anchor_win, popup = self._make_popup(compat_mode=True, font_scale="xlarge")
        long_detail = _make_detail("k_long", reasons=["主线说明"], extra_lines=14)
        short_detail = _make_detail("k_short", reasons=["简短说明"])
        portrait_screen = QRect(0, 0, 1080, 1872)

        with patch("tft_assistant.qt_ui.overlay._screen_rect_for", return_value=portrait_screen):
            rebuild_heights = []
            for i in range(50):
                d = dict(long_detail, key=f"k_long_{i}")
                popup.show_for(None, anchor_win, d, catalog=None, pinned=True)
                self.app.processEvents()
                rebuild_heights.append(popup.height())

            self.assertEqual(len(set(rebuild_heights)), 1, f"Height grew on rebuilds: {rebuild_heights[:10]}..{rebuild_heights[-3:]}")
            long_h = rebuild_heights[0]

            # Switching to shorter content must shrink back cleanly and remain stable on refresh.
            popup.show_for(None, anchor_win, short_detail, catalog=None, pinned=True)
            self.app.processEvents()
            short_h1 = popup.height()
            popup.show_for(None, anchor_win, short_detail, catalog=None, pinned=True)
            self.app.processEvents()
            short_h2 = popup.height()

            self.assertLess(short_h1, long_h)
            self.assertEqual(short_h1, short_h2)

    def test_overflow_content_respects_screen_height_cap_on_landscape_and_portrait(self):
        """Content taller than available screen height caps cleanly at sr.height() - 24 with scrolling."""
        anchor_win, popup = self._make_popup(compat_mode=True, font_scale="xlarge")
        huge_detail = _make_detail("k_huge", reasons=["超长内容测试"], extra_lines=60)
        landscape = QRect(0, 0, 2560, 1392)
        portrait = QRect(0, 0, 1080, 1872)

        with patch("tft_assistant.qt_ui.overlay._screen_rect_for", return_value=landscape):
            popup.show_for(None, anchor_win, huge_detail, catalog=None, pinned=True)
            self.app.processEvents()
            self.assertEqual(popup.height(), landscape.height() - 24)
            self.assertGreater(popup._scroll.verticalScrollBar().maximum(), 0)

        with patch("tft_assistant.qt_ui.overlay._screen_rect_for", return_value=portrait):
            popup.show_for(None, anchor_win, huge_detail, catalog=None, pinned=True)
            self.app.processEvents()
            self.assertEqual(popup.height(), portrait.height() - 24)
            self.assertGreater(popup._scroll.verticalScrollBar().maximum(), 0)

    def test_custom_comp_final_board_cells_always_include_champion_name_for_tooltip(self):
        from tft_assistant.comp_library import CUSTOM_PROVIDER
        from tft_assistant.overlay_model import resolve_positioning

        class _MockCatalog:
            entities = {"champions": {"DA_Yasuo19": {"name": "亚索", "cost": 4}, "DA_Yone19": {"name": "永恩", "cost": 4}}}
            def name(self, cid):
                return self.entities["champions"].get(cid, {}).get("name", cid)

        details = {
            "id": "custom:test1",
            "name": "自定义测试阵",
            "provider": CUSTOM_PROVIDER,
            "position_units": [
                {"id": "DA_Yasuo19", "board_index": 3, "stars": 2, "items": []},
                {"id": "DA_Yone19", "board_index": 24, "stars": 3, "items": []},
            ],
            "three_star_targets": [{"id": "DA_Yone19"}],
        }
        res = resolve_positioning(details, _MockCatalog())
        self.assertIsNotNone(res)
        self.assertIn("自建站位", res["source_label"])
        names = {c["id"]: c.get("name") for c in res["cells"]}
        self.assertEqual(names, {"DA_Yasuo19": "亚索", "DA_Yone19": "永恩"})


if __name__ == "__main__":
    unittest.main()
