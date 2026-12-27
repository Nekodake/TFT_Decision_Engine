"""Compact advice view: exercise layout and existing callbacks without live capture."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, QRect, QEvent, Qt
from PySide6.QtGui import QMouseEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from tft_assistant.overlay_model import DEFAULT_OVERLAY_PREFS, build_overlay_payload
from tft_assistant.qt_ui import overlay as ui
from tft_assistant.qt_ui.theme import APP_QSS, BG_HEX
from tft_assistant.qt_ui.widgets import ChampionPortrait, GlassCard
from test_academy import academy_catalog


def locked_payload():
    detail = {"kind": "comp", "name": "Fixture lineup", "comp_id": "1",
              "is_target": True, "key": ("comp", "1")}
    return {
        "mode": "locked", "comp_id": "1", "name": "Fixture lineup",
        "signature": ("locked", 1), "hud_badge": "2-7",
        "roster": [{"id": "unit1", "name": "Unit", "cost": 2, "stars": 1}],
        "roster_progress_line": "Roster progress",
        "unlock_line": "Fixture unlock",
        "idle_item_line": "Fixture idle item",
        "artifact_line": "Fixture artifact",
        "craft_line": "Fixture craft", "carousel_line": "Fixture carousel",
        "missing_gear_line": "Fixture missing gear",
        "tempo_compact": "Fixture tempo", "pacing_hint": "Fixture pacing",
        "owned_aug_line": "Recorded augment",
        "detail": detail, "default_detail": detail,
    }


class CompactAdviceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def setUp(self):
        self.prefs = patch.object(ui, "load_overlay_prefs", return_value=dict(DEFAULT_OVERLAY_PREFS))
        self.save = patch.object(ui, "save_overlay_prefs")
        self.prefs.start()
        self.save_mock = self.save.start()
        self.addCleanup(self.prefs.stop)
        self.addCleanup(self.save.stop)
        self.picks = []
        self.stars = []
        self.overlay = ui.QtAdviceOverlay(
            lambda: None, on_pick_augment=lambda *args: self.picks.append(args),
            on_lock_comp=lambda *args: None, on_toggle_unit_star=lambda *args: self.stars.append(args),
            on_exit_augment=lambda: None, on_dismiss_pending_aug=lambda: None,
        )
        self.addCleanup(self.overlay.close_overlay)

    def tick(self):
        self.app.processEvents()
        QTest.qWait(10)
        self.app.processEvents()

    def update(self, payload, show=True):
        self.overlay.update_structured(payload, show)
        self.tick()

    def texts(self):
        return [w.text() for w in self.overlay.findChildren(QLabel) if w.isVisible()]

    def buttons(self, text):
        return [b for b in self.overlay.findChildren(QPushButton) if b.isVisible() and b.text() == text]

    def click(self, text):
        buttons = self.buttons(text)
        self.assertTrue(buttons, text)
        QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
        self.tick()

    def test_locked_only_manual_compact_preserves_existing_advice_and_new_star_control(self):
        o = self.overlay
        self.update({"mode": "comps", "signature": ("unlocked",), "items": []})
        self.assertFalse(self.buttons("精简建议"))
        p = locked_payload()
        self.update(p)
        full_pos = QPoint(o.pos())
        full_width = o.width()
        self.assertTrue(self.buttons("精简建议"))
        self.assertIsNone(o._compact_comp_id)
        for field in ("roster_progress_line", "unlock_line", "idle_item_line"):
            self.assertIn(p[field], " ".join(self.texts()))
        self.click("精简建议")
        self.assertIsNotNone(o._compact_comp_id)
        self.assertFalse(o.header_widget.isVisible())
        self.assertLess(o.width(), full_width)
        self.assertNotIn(p["name"], " ".join(self.texts()))
        self.assertNotIn(p["roster_progress_line"], " ".join(self.texts()))
        for field in ("artifact_line", "craft_line", "carousel_line", "missing_gear_line",
                      "tempo_compact", "pacing_hint", "owned_aug_line", "unlock_line", "idle_item_line"):
            self.assertIn(p[field], " ".join(self.texts()))
        self.assertFalse(any(w.isVisible() for w in o.findChildren(ChampionPortrait)))
        p2 = deepcopy(p)
        p2.update(signature=("locked", 2), hud_badge="3-2", craft_line="Updated craft",
                  unlock_line="Updated unlock", idle_item_line="Updated idle item")
        self.update(p2)
        self.assertIn("Updated craft", " ".join(self.texts()))
        self.assertNotIn("Fixture craft", " ".join(self.texts()))
        for field in ("unlock_line", "idle_item_line"):
            self.assertIn(p2[field], " ".join(self.texts()))
            self.assertNotIn(p[field], " ".join(self.texts()))
        self.assertIn("3-2", self.texts())
        o.hide_overlay()
        self.tick()
        self.assertFalse(o.isVisible())
        self.update(p2)
        self.click("恢复")
        self.assertIsNone(o._compact_comp_id)
        self.assertEqual(o.pos(), full_pos)
        self.assertEqual(o.width(), full_width)
        self.assertTrue(o.header_widget.isVisible())
        for field in ("roster_progress_line", "unlock_line", "idle_item_line"):
            self.assertIn(p2[field], " ".join(self.texts()))
        portraits = [w for w in o.findChildren(ChampionPortrait) if w.isVisible()]
        self.assertEqual(len(portraits), 1)
        QTest.mouseClick(portraits[0], Qt.MouseButton.LeftButton)
        self.assertEqual(self.stars, [("unit1", False)])
        self.save_mock.assert_not_called()

    def test_pending_confirmation_and_selection_keep_the_same_lock_in_compact_mode(self):
        p = locked_payload()
        self.update(p)
        self.click("精简建议")
        p2 = deepcopy(p)
        p2["signature"] = ("locked", "pending")
        p2["pending_aug_pick"] = [{"id": f"aug{i}", "name": f"Pending {i}"} for i in range(3)]
        self.update(p2)
        self.assertEqual(self.overlay._compact_comp_id, "1")
        self.assertTrue(self.buttons("Pending 2"))
        # Confirm through the same original callback; no ranking or game action.
        self.click("Pending 1")
        self.assertEqual(self.picks[-1], ("aug1", None))
        self.click("恢复")
        self.assertTrue(self.buttons("精简建议"))
        self.assertTrue(self.buttons("Pending 1"))
        self.click("精简建议")
        modal = {
            "mode": "augments", "comp_id": "1", "signature": ("augments", 1),
            "hud_badge": "3-2", "target_line": "Existing recommendation",
            "items": [
                {"id": f"choice{i}", "name": f"Choice {i}", "tags": "A",
                 "fit_summary": "Existing reason", "fit_tone": "good",
                 "recommended_comps_line": "Existing comps line"} for i in range(3)
            ],
        }
        self.update(modal)
        self.assertEqual(self.overlay._compact_comp_id, "1")
        self.assertIn("Choice 2", self.texts())
        self.assertIn("Existing comps line", self.texts())
        self.assertTrue(self.buttons("恢复"))
        cards = [w for w in self.overlay.findChildren(GlassCard) if w.isVisible()]
        QTest.mouseClick(cards[0], Qt.MouseButton.LeftButton)
        self.assertEqual(self.picks[-1], ("choice0", None))
        armory = {"mode": "artifacts", "comp_id": "1", "signature": ("artifacts",),
                  "target_line": "Existing armory", "items": []}
        self.update(armory)
        self.assertEqual(self.overlay._compact_comp_id, "1")
        self.update(p)
        self.assertEqual(self.overlay._compact_comp_id, "1")
        self.update({"mode": "comps", "signature": ("unlocked",), "items": []})
        self.assertIsNone(self.overlay._compact_comp_id)
        self.assertFalse(self.buttons("精简建议"))
        self.update(p)
        self.assertIsNone(self.overlay._compact_comp_id)

    def test_drag_full_screen_short_height_and_background_after_round_trips(self):
        o = self.overlay
        p = locked_payload()
        p["pacing_hint"] = "Existing long advice " * 28
        screen = self.app.primaryScreen().geometry()
        work_area = QRect(screen.x(), screen.y(), screen.width(), screen.height() - 40)
        with patch.object(ui, "_screen_rect_for", return_value=work_area):
            self.update(p)
            full_pos = QPoint(o.pos())
            self.click("精简建议")
            # Compact advice stays in place at the overlay's current top-left position instead of snapping to bottom-right.
            self.assertEqual(o.pos(), full_pos)
            o.move(screen.left(), screen.top() + 20)
            start = o.compact_header.mapToGlobal(QPoint(5, 5))
            local = o.mapFromGlobal(start)
            o.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress,
                                         QPointF(local), QPointF(start),
                                         Qt.MouseButton.LeftButton,
                                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            self.assertIsNotNone(o._drag_offset)
            end = QPoint(screen.right() - 1, screen.bottom() - 1)
            o.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove,
                                        QPointF(o.mapFromGlobal(end)), QPointF(end),
                                        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                        Qt.KeyboardModifier.NoModifier))
            o._drag_offset = None
            self.tick()
            self.assertEqual(o.geometry().bottom(), screen.bottom())
            self.assertEqual(o.geometry().right(), screen.right())
            height = o.height()
            self.click("矮窗")
            self.assertLess(o.height(), height)
            self.assertGreater(o.compact_scroll.verticalScrollBar().maximum(), 0)
            self.assertTrue(self.buttons("恢复"))
            self.click("加高")
            self.assertEqual(o.height(), height)
            for _ in range(2):
                self.click("恢复")
                self.assertFalse(o.structured_container.autoFillBackground())
                self.assertEqual(o.structured_container.palette().color(QPalette.ColorRole.Window).name(),
                                 BG_HEX.lower())
                self.click("精简建议")
                self.assertFalse(o.structured_container.autoFillBackground())

    def test_atomic_off_tree_swap_in_compact_and_full_modes(self):
        o = self.overlay
        p = locked_payload()
        p["pacing_hint"] = "Existing long advice " * 32
        self.update(p)
        original_pos = QPoint(o.pos())
        original = o.structured_container
        observed = []
        add_card = o._add_locked_card

        def observe_build(payload):
            # The old visible page must remain installed while the replacement
            # is populated. The builder writes only into the detached layout.
            old = o.structured_container
            new = o.structured_layout.parentWidget()
            self.assertIsNot(new, old)
            self.assertIsNone(new.parent())
            self.assertTrue(old.isVisible())
            observed.append(old)
            return add_card(payload)

        with patch.object(o, "_add_locked_card", side_effect=observe_build):
            self.click("精简建议")
            compact_page = o.structured_container
            self.assertIs(observed[-1], original)
            self.assertIs(o.compact_scroll.widget(), compact_page)
            self.assertEqual(o.shell_layout.indexOf(compact_page), -1)
            self.click("矮窗")
            sb = o.compact_scroll.verticalScrollBar()
            self.assertGreater(sb.maximum(), 0)
            sb.setValue(min(40, sb.maximum()))
            scroll_value = sb.value()

            p2 = deepcopy(p)
            p2.update(signature=("locked", 2), craft_line="New fixture craft")
            self.update(p2)
            self.assertIs(observed[-1], compact_page)
            self.assertIsNot(o.structured_container, compact_page)
            self.assertIs(o.compact_scroll.widget(), o.structured_container)
            self.assertIn("New fixture craft", " ".join(self.texts()))
            self.assertEqual(sb.value(), min(scroll_value, sb.maximum()))
            # Repeated identical payloads retain the existing page.
            installed = o.structured_container
            self.update(p2)
            self.assertIs(o.structured_container, installed)
            self.click("恢复")
            self.assertIs(observed[-1], installed)
            self.assertIsNone(o.compact_scroll.widget())
            self.assertGreaterEqual(o.shell_layout.indexOf(o.structured_container), 0)
            self.assertEqual(o.pos(), original_pos)
        self.assertEqual(len(observed), 3)

    def test_plain_and_target_change_exit_compact_and_restore_original_location(self):
        o = self.overlay
        p = locked_payload()
        self.update(p)
        original_pos = QPoint(o.pos())
        self.click("精简建议")
        o.update("Existing plain message", True)
        self.tick()
        self.assertIsNone(o._compact_comp_id)
        self.assertFalse(o.compact_scroll.isVisible())
        self.assertTrue(o.plain_label.isVisible())
        self.assertEqual(o.pos(), original_pos)
        self.update(p)
        self.click("精简建议")
        changed = deepcopy(p)
        changed.update(comp_id="2", signature=("locked", 2), name="New fixture")
        self.update(changed)
        self.assertIsNone(o._compact_comp_id)
        self.assertIsNone(o.compact_scroll.widget())
        self.assertTrue(self.buttons("精简建议"))
        self.assertEqual(o.pos(), original_pos)

    def test_upstream_two_click_reset_still_requires_confirmation(self):
        called = []
        o = ui.QtAdviceOverlay(lambda: None, on_reset_initial=lambda: called.append(True))
        self.addCleanup(o.close_overlay)
        o.update_structured(locked_payload(), True)
        self.tick()
        QTest.mouseClick(o.reset_btn, Qt.MouseButton.LeftButton)
        self.assertFalse(called)
        self.assertTrue(o._reset_confirm_armed)
        QTest.mouseClick(o.reset_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(called, [True])
        self.assertFalse(o._reset_confirm_armed)

    def test_selection_payload_exposes_existing_resolved_lock_id(self):
        c = academy_catalog()
        scan = {"stage": "3-2", "augment_choices": ["DA_Economy", "DA_Combat"]}
        locked = build_overlay_payload(scan, c, target_comp="1")
        unlocked = build_overlay_payload(scan, c)
        self.assertEqual(locked["mode"], "augments")
        self.assertEqual(locked["comp_id"], "1")
        self.assertIsNone(unlocked["comp_id"])
        self.assertEqual(len(locked["items"]), 2)
        self.assertEqual(len(unlocked["items"]), 2)

    def test_hover_and_right_click_persistent_detail_popup(self):
        o = self.overlay
        d1 = {"kind": "comp", "name": "Comp One", "comp_id": "1", "key": ("comp", "1")}
        d2 = {"kind": "comp", "name": "Comp Two", "comp_id": "2", "key": ("comp", "2")}
        comps_payload = {
            "mode": "comps",
            "signature": ("comps", 1),
            "default_detail": d1,
            "items": [
                {"id": "1", "name": "Comp One", "fit_pct": 85, "detail": d1},
                {"id": "2", "name": "Comp Two", "fit_pct": 72, "detail": d2},
            ],
        }
        self.update(comps_payload)
        cards = [w for w in o.findChildren(GlassCard) if w.isVisible()]
        self.assertEqual(len(cards), 2)

        # 1) Hover still opens non-pinned detail popup
        o._card_hover(cards[0], d1, True)
        o._fire_hover_popup()
        self.assertTrue(o.detail_popup.visible)
        self.assertFalse(o.detail_pinned)
        self.assertEqual(o._active_detail["key"], ("comp", "1"))

        # 2) Right-click on card 1 pins detail for persistent display
        QTest.mouseClick(cards[0], Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.pinned)
        self.assertTrue(o.detail_popup.visible)
        self.assertEqual(o._active_detail["key"], ("comp", "1"))

        # 3) Sweeping hover across card 2 while pinned must NOT steal pinned detail, and leave does not hide it
        o._card_hover(cards[1], d2, True)
        o._card_hover(cards[1], d2, False)
        o._check_hide_popup()
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.visible)
        self.assertEqual(o._active_detail["key"], ("comp", "1"))

        # 4) Right-click on card 2 switches pinned detail to card 2
        QTest.mouseClick(cards[1], Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.visible)
        self.assertEqual(o._active_detail["key"], ("comp", "2"))

        # 5) Right-click on the same pinned card 2 toggles persistent display OFF
        QTest.mouseClick(cards[1], Qt.MouseButton.RightButton)
        self.tick()
        self.assertFalse(o.detail_pinned)
        self.assertFalse(o.detail_popup.visible)

        # 6) Right-click on augment card pins detail WITHOUT selecting the augment
        aug_detail = {"kind": "augment", "name": "Aug A", "augment_id": "augA", "key": ("aug", "augA")}
        aug_payload = {
            "mode": "augments",
            "signature": ("aug", 1),
            "items": [{"id": "augA", "name": "Aug A", "tags": "A", "detail": aug_detail}],
            "default_detail": aug_detail,
        }
        self.update(aug_payload)
        aug_cards = [w for w in o.findChildren(GlassCard) if w.isVisible()]
        self.assertEqual(len(aug_cards), 1)
        QTest.mouseClick(aug_cards[0], Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.visible)
        self.assertEqual(self.picks, [])

        # 7) Right-click also works in compact locked mode and stays pinned on restore
        self.update(locked_payload())
        self.click("精简建议")
        self.assertFalse(o.detail_pinned)
        compact_cards = [w for w in o.findChildren(GlassCard) if w.isVisible()]
        self.assertEqual(len(compact_cards), 1)
        QTest.mouseClick(compact_cards[0], Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.visible)
        self.click("恢复")
        self.assertTrue(o.detail_pinned)
        self.assertTrue(o.detail_popup.visible)

    def test_item_recipe_tooltip_hover_and_right_click_persistent_popup(self):
        from tft_assistant.qt_ui.widgets import PinnedRecipeTooltip, bind_item_recipe_tooltip, format_item_recipe_tooltip
        from PySide6.QtGui import QPixmap

        toggled = []
        pix = QPixmap(24, 24)
        ic1 = ui._ToggleableItemIcon(pix, "IE", owned=False, on_toggle=lambda iid: toggled.append(iid))
        ic2 = ui._ToggleableItemIcon(pix, "LW", owned=False, on_toggle=lambda iid: toggled.append(iid))
        tip1 = format_item_recipe_tooltip(None, "无尽之刃", recipe="暴风大剑 + 拳套")
        tip2 = format_item_recipe_tooltip(None, "最后的轻语", recipe="反曲之弓 + 拳套")
        bind_item_recipe_tooltip(ic1, tip1)
        bind_item_recipe_tooltip(ic2, tip2)
        ic1.show()
        ic2.show()
        self.addCleanup(ic1.close)
        self.addCleanup(ic2.close)
        self.addCleanup(PinnedRecipeTooltip.hide_if_open)
        self.tick()

        # Hover tooltip is preserved with recipe text + right-click hint
        self.assertIn("暴风大剑 + 拳套", ic1.toolTip())
        self.assertIn("右键", ic1.toolTip())

        # Left-click still triggers manual owned toggle without opening pinned recipe popup
        QTest.mouseClick(ic1, Qt.MouseButton.LeftButton)
        self.tick()
        self.assertEqual(toggled, ["IE"])
        self.assertFalse(PinnedRecipeTooltip.instance().isVisible())

        # Right-click pins recipe popup persistently
        QTest.mouseClick(ic1, Qt.MouseButton.RightButton)
        self.tick()
        popup = PinnedRecipeTooltip.instance()
        self.assertTrue(popup.isVisible())
        self.assertIn("无尽之刃", popup.body_label.text())
        self.assertIn("暴风大剑 + 拳套", popup.body_label.text())
        self.assertEqual(toggled, ["IE"])

        # Right-click another item icon switches the pinned recipe cleanly
        QTest.mouseClick(ic2, Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(popup.isVisible())
        self.assertIn("最后的轻语", popup.body_label.text())

        # Right-click same icon toggles it OFF
        QTest.mouseClick(ic2, Qt.MouseButton.RightButton)
        self.tick()
        self.assertFalse(popup.isVisible())

        # Right-click popup itself also closes it
        QTest.mouseClick(ic1, Qt.MouseButton.RightButton)
        self.tick()
        self.assertTrue(popup.isVisible())
        QTest.mouseClick(popup, Qt.MouseButton.RightButton)
        self.tick()
        self.assertFalse(popup.isVisible())

    def test_comp_pool_dialog_sorting_modes(self):
        from tft_assistant.data import DataStore
        from tft_assistant.qt_ui.dialogs import QtCompPoolDialog

        cat = DataStore().load()
        dlg = QtCompPoolDialog(cat, {"enabled": True, "metatft": [], "academy": [], "custom": []}, initial_source="metatft")
        self.addCleanup(dlg.close)
        lib = dlg.libraries["metatft"]

        # 1) Default win sort matches lib.entries("win")
        win_ids = [str(e["id"]) for e in dlg._sorted_entries(lib, "", set())]
        self.assertEqual(win_ids, [str(e["id"]) for e in lib.entries("win", "", True, limit=None)])

        # 2) Top4 & placement sorts switch ordering cleanly
        dlg.sort_switch.set_value("top4", emit=True)
        top4_ids = [str(e["id"]) for e in dlg._sorted_entries(lib, "", set())]
        self.assertEqual(top4_ids, [str(e["id"]) for e in lib.entries("top4", "", True, limit=None)])

        dlg.sort_switch.set_value("placement", emit=True)
        avg_ids = [str(e["id"]) for e in dlg._sorted_entries(lib, "", set())]
        self.assertEqual(avg_ids, [str(e["id"]) for e in lib.entries("placement", "", True, limit=None)])

        # 3) Pace sort groups reroll comps before Fast 8 / Fast 9
        dlg.sort_switch.set_value("pace", emit=True)
        pace_rows = dlg._sorted_entries(lib, "", set())
        ranks = [dlg._pace_sort_rank(e.get("pace_badge") or "") for e in pace_rows]
        self.assertEqual(ranks, sorted(ranks))

        # 4) Selected-first sort floats checked comps to the very top
        picked = {win_ids[-1], win_ids[-2]}
        dlg.selected["metatft"] = set(picked)
        dlg.sort_switch.set_value("selected", emit=True)
        sel_rows = dlg._sorted_entries(lib, "", picked)
        self.assertEqual({str(sel_rows[0]["id"]), str(sel_rows[1]["id"])}, picked)

        # 5) Switching to academy preserves shared modes ('selected') and falls back on MetaTFT-only modes ('top4')
        if "academy" in dlg.libraries:
            dlg.source_switch.set_value("academy", emit=True)
            self.assertEqual(dlg.sort_mode, "selected")
            dlg.source_switch.set_value("metatft", emit=True)
            dlg.sort_switch.set_value("top4", emit=True)
            dlg.source_switch.set_value("academy", emit=True)
            self.assertEqual(dlg.sort_mode, "win")
            dlg.sort_switch.set_value("pace", emit=True)
            ac_rows = dlg._sorted_entries(dlg.libraries["academy"], "", set())
            ac_ranks = [dlg._pace_sort_rank(e.get("pace_badge") or "") for e in ac_rows]
            self.assertEqual(ac_ranks, sorted(ac_ranks))

        # 6) QtApp.show_comp_pool and toggle_language must execute without AttributeError
        from tft_assistant.qt_ui.app import QtApp
        win = QtApp(start_hotkeys=False)
        self.addCleanup(win.close)
        win.catalog = cat
        win.ranking_catalog = cat
        opened = []
        with patch.object(QtCompPoolDialog, "exec", lambda d: opened.append((d.current_source, d.sort_mode)) or 0):
            win.show_comp_pool()
        self.assertEqual(len(opened), 1)
        from tft_assistant.i18n import get_language, set_language
        orig_lang = get_language()
        try:
            with patch(
                "tft_assistant.qt_ui.app.set_language",
                side_effect=lambda lang, persist=True: set_language(lang, persist=False),
            ):
                win.toggle_language()
                win.toggle_language()
                win.toggle_language()
            self.assertEqual(get_language(), orig_lang)
        finally:
            set_language(orig_lang, persist=False)


if __name__ == "__main__":
    unittest.main()
