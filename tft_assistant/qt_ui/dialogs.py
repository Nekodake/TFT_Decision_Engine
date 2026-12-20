"""Scheme B Frosted Glass auxiliary dialogs: Augment Helper, Comp Plan, Settings, Diagnostics."""
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSlider, QTabWidget, QVBoxLayout, QWidget,
)

from .. import diagnostics as debug
from ..comp_library import CompLibrary
from ..data import DATA, atomic_json
from ..hotkeys import (
    CAPTURE_HOTKEY, QUICK_LOOKUP_HOTKEY, hotkey_conflict_warning,
    parse_hotkey, save_hotkey_config, vk_to_key_name,
)
from ..lookup import augment_search, comp_choices, compare_augments, component_plan, find_comp
from ..model_api import PRESETS
from ..overlay_model import resolve_positioning
from .theme import (
    BG_HEX, FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_HEX, MUTED_HEX,
    SUCCESS_HEX, WARN_HEX, apply_dark_titlebar, qfont,
)
from .widgets import ComponentTile, GlassCard, HexBoardWidget, PillToggle, QtIconCache, pill_badge


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class QtCompDetailDialog(QDialog):
    """Full positioning hex board & interactive component deficit calculator."""

    def __init__(self, catalog, comp_id, *, source="auto", select_target=None, get_target=None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.comp_id = str(comp_id)
        self.select_target = select_target
        self.get_target = get_target
        self.icon_cache = QtIconCache()
        self.icon_cache.sync(catalog)
        self.owned = {}
        self.tiles = {}

        comp = find_comp(catalog, self.comp_id)
        lib_source = source if source in ("metatft", "academy") else (
            "academy" if (comp and comp.get("provider") == "TFT Academy") else "metatft"
        )
        self.library = CompLibrary(catalog, lib_source)
        self.details = self.library.details(self.comp_id) if self.comp_id in self.library.comps else None

        self.setWindowTitle(f"完整站位与散件计算 · {self.details['name'] if self.details else comp_id}")
        self.resize(860, 720)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        inner.setObjectName("dlgScrollInner")
        inner.setStyleSheet("#dlgScrollInner { background: transparent; }")
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(0, 0, 6, 0)
        self.body.setSpacing(10)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        if not self.details:
            self.body.addWidget(QLabel("当前赛季资料中未找到该阵容。"))
            return

        # Header
        hcard = GlassCard(radius=12, active=True, clickable=False)
        hl = QHBoxLayout(hcard)
        hl.setContentsMargins(14, 10, 14, 10)
        title = QLabel(self.details["name"] + (" · " + self.details["chinese_subtitle"] if self.details.get("chinese_subtitle") else ""))
        title.setFont(qfont(13, True))
        title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        hl.addWidget(title, 1)
        hl.addWidget(pill_badge(self.details["pace_badge"]))
        if select_target:
            self.pin_btn = QPushButton()
            self.pin_btn.setProperty("variant", "primary")
            self.pin_btn.clicked.connect(self._toggle_target)
            self._sync_target()
            hl.addWidget(self.pin_btn)
        self.body.addWidget(hcard)

        # Hex Positioning Board
        board = resolve_positioning(self.details, catalog)
        if board and board.get("cells"):
            bcard = GlassCard(radius=12, clickable=False)
            bl = QVBoxLayout(bcard)
            bl.setContentsMargins(14, 10, 14, 12)
            bl.setSpacing(6)
            bt = QLabel(board["source_label"])
            bt.setFont(qfont(10, True))
            bt.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
            bl.addWidget(bt)
            bl.addWidget(HexBoardWidget(board["cells"], self.icon_cache, height=230))
            self.body.addWidget(bcard)

        # Component Deficit Calculator
        ccard = GlassCard(radius=12, clickable=False)
        cl = QVBoxLayout(ccard)
        cl.setContentsMargins(14, 10, 14, 12)
        cl.setSpacing(8)
        ct = QLabel("散件缺口实时计算（左键 +1 / 右键 -1）")
        ct.setFont(qfont(10, True))
        ct.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        cl.addWidget(ct)

        trow = QHBoxLayout()
        trow.setSpacing(4)
        for iid, info in catalog.entities["items"].items():
            if "Component_" not in iid:
                continue
            tile = ComponentTile(iid, info["name"], self.icon_cache)
            tile.changed.connect(self._change_part)
            trow.addWidget(tile)
            self.tiles[iid] = tile
        clr = QPushButton("清空")
        clr.setProperty("variant", "ghost")
        clr.clicked.connect(self._clear_parts)
        trow.addWidget(clr)
        trow.addStretch(1)
        cl.addLayout(trow)

        self.plan_label = QLabel("")
        self.plan_label.setWordWrap(True)
        self.plan_label.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
        cl.addWidget(self.plan_label)
        self.body.addWidget(ccard)
        self.body.addStretch(1)
        self._refresh_plan()

    def _sync_target(self):
        cur = str(self.get_target() or "") if self.get_target else ""
        self.pin_btn.setText("★ 已设为目标阵容" if cur == self.comp_id else "设为目标阵容")

    def _toggle_target(self):
        cur = str(self.get_target() or "") if self.get_target else ""
        self.select_target(None if cur == self.comp_id else self.comp_id)
        self._sync_target()

    def _change_part(self, iid, delta):
        c = max(0, min(99, self.owned.get(iid, 0) + delta))
        if c:
            self.owned[iid] = c
        else:
            self.owned.pop(iid, None)
        self.tiles[iid].set_count(c)
        self._refresh_plan()

    def _clear_parts(self):
        self.owned.clear()
        for t in self.tiles.values():
            t.set_count(0)
        self._refresh_plan()

    def _refresh_plan(self):
        try:
            plan = component_plan(self.catalog, self.comp_id, owned=self.owned)
        except ValueError as err:
            self.plan_label.setText(str(err))
            return
        req = " · ".join(f"{self.catalog.name(k)}×{v}" for k, v in plan["required"].items()) or "无"
        mis = " · ".join(f"{self.catalog.name(k)}×{v}" for k, v in plan["missing"].items()) or "全部齐备！"
        self.plan_label.setText(f"总需散件：{req}\n\n当前仍缺：{mis}")


class QtAugmentHelperDialog(QDialog):
    """Offline Augment Tier Lookup & 3-choice comparator."""

    def __init__(self, catalog, target_comp=None, *, on_target=None, on_capture=None, on_pick_augment=None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.on_target = on_target
        self.on_capture = on_capture
        self.on_pick_augment = on_pick_augment
        self.setWindowTitle("海克斯自查与三选一对比")
        self.resize(900, 680)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("目标阵容"))
        self.target_pairs = [(None, "保持灵活（无固定目标）"), *comp_choices(catalog)]
        self.target_box = QComboBox()
        for _, label in self.target_pairs:
            self.target_box.addItem(label)
        cur_idx = next((i for i, (cid, _) in enumerate(self.target_pairs) if cid == target_comp), 0)
        self.target_box.setCurrentIndex(cur_idx)
        self.target_box.currentIndexChanged.connect(self._target_changed)
        top.addWidget(self.target_box, 1)

        top.addWidget(QLabel("阶段"))
        self.stage_box = QComboBox()
        self.stage_box.addItems(["自动", "2-1", "3-2", "4-2"])
        self.stage_box.currentTextChanged.connect(lambda _: (self.compare(), self.search()))
        top.addWidget(self.stage_box)

        if on_capture:
            cap = QPushButton("扫描海克斯")
            cap.setProperty("variant", "primary")
            cap.clicked.connect(on_capture)
            top.addWidget(cap)
        lay.addLayout(top)

        # 3-slot input
        slots_row = QHBoxLayout()
        slots_row.setSpacing(8)
        self.slot_edits = []
        for idx in range(3):
            edit = QLineEdit()
            edit.setPlaceholderText(f"备选海克斯 {idx + 1}（输入中文名）")
            edit.textChanged.connect(self.compare)
            slots_row.addWidget(edit, 1)
            self.slot_edits.append(edit)
        lay.addLayout(slots_row)

        self.compare_label = QLabel("输入当轮三张海克斯名称（或点击上方「扫描海克斯」），立即按当前阶段与目标阵容排序。")
        self.compare_label.setWordWrap(True)
        self.compare_label.setStyleSheet(
            f"background: rgba(229,197,122,0.12); border: 1px solid rgba(229,197,122,0.35); "
            f"border-radius: 10px; padding: 10px 12px; color: {GOLD_BRIGHT_HEX}; font-size: 12px;"
        )
        lay.addWidget(self.compare_label)

        # Search tier list
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText("⌕  搜索本赛季全部海克斯名称或效果关键词…")
        self.query_edit.textChanged.connect(self.search)
        lay.addWidget(self.query_edit)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        inner.setObjectName("dlgScrollInner")
        inner.setStyleSheet("#dlgScrollInner { background: transparent; }")
        self.results_layout = QVBoxLayout(inner)
        self.results_layout.setContentsMargins(0, 0, 6, 0)
        self.results_layout.setSpacing(6)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)

        self.compare()
        self.search()

    def _current_target(self):
        return self.target_pairs[self.target_box.currentIndex()][0]

    def _current_stage(self):
        val = self.stage_box.currentText()
        return None if val == "自动" else val

    def _target_changed(self):
        if self.on_target:
            self.on_target(self._current_target())
        self.compare()
        self.search()

    def apply_choices(self, names, stage=None):
        if stage in ("2-1", "3-2", "4-2"):
            self.stage_box.setCurrentText(stage)
        for edit, name in zip(self.slot_edits, names):
            edit.setText(name or "")
        self.compare()

    def compare(self):
        raws = [e.text().strip() for e in self.slot_edits]
        if not any(raws):
            self.compare_label.setText("输入当轮三张海克斯名称（或游戏内按 F8 扫描海克斯画面），自动按评级与目标阵容排序。")
            return
        ids = [self.catalog.resolve(t, "augments") or "" if t else "" for t in raws]
        comp = compare_augments(self.catalog, ids, self._current_stage(), self._current_target(), bridge_academy=True)
        lines = [f"◆ {comp['action']}"]
        ordered = list(comp.get("ranked", [])) + [r for r in comp.get("choices", []) if r.get("score") is None]
        for idx, row in enumerate(ordered[:3], 1):
            name = row.get("name") or "未匹配"
            tier = (row.get("rating") or {}).get("tier") or "无评级"
            unlocks = f" · ★{row['unlocks_comp']['unit'] or row['unlocks_comp']['name']}专属" if row.get("unlocks_comp") else ""
            reasons = "；".join(row.get("reasons") or [])
            lines.append(f"#{idx} {name}（{tier}级{unlocks}）— {reasons}")
        self.compare_label.setText("\n".join(lines))

    def search(self):
        _clear_layout(self.results_layout)
        rows = augment_search(self.catalog, self.query_edit.text(), self._current_stage(), self._current_target(), limit=50)
        for row in rows:
            card = GlassCard(radius=10, active=bool(row.get("related")), clickable=False)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(11, 8, 11, 8)
            cl.setSpacing(3)
            top = QHBoxLayout()
            nm = QLabel(row["name"])
            nm.setFont(qfont(10, True))
            nm.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if row.get('related') else FG_HEX};")
            top.addWidget(nm, 1)
            tier = (row.get("rating") or {}).get("tier") or "无评级"
            if row.get("related"):
                top.addWidget(pill_badge("适配目标", color=SUCCESS_HEX, bg="rgba(72,199,142,0.16)", border="rgba(72,199,142,0.4)"))
            top.addWidget(pill_badge(f"{tier}级"))
            if self.on_pick_augment:
                pb = QPushButton("记为已选")
                pb.setProperty("variant", "mini")
                pb.clicked.connect(lambda _=False, aid=row["id"]: self.on_pick_augment(aid, None))
                top.addWidget(pb)
            cl.addLayout(top)
            desc = QLabel(row.get("description") or "")
            desc.setWordWrap(True)
            desc.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            cl.addWidget(desc)
            self.results_layout.addWidget(card)
        self.results_layout.addStretch(1)


class HotkeyRecorderEdit(QLineEdit):
    """Click-to-record custom hotkey input supporting single keys & Ctrl/Alt/Shift combinations."""

    _QT_KEY_MAP = {
        **{getattr(Qt.Key, f"Key_F{n}"): f"F{n}" for n in range(1, 13)},
        **{getattr(Qt.Key, f"Key_{chr(c)}"): chr(c) for c in range(ord("A"), ord("Z") + 1)},
        **{getattr(Qt.Key, f"Key_{d}"): str(d) for d in range(10)},
        Qt.Key.Key_QuoteLeft: "`",
        Qt.Key.Key_AsciiTilde: "`",
        Qt.Key.Key_Minus: "-",
        Qt.Key.Key_Equal: "=",
        Qt.Key.Key_BracketLeft: "[",
        Qt.Key.Key_BracketRight: "]",
        Qt.Key.Key_Backslash: "\\",
        Qt.Key.Key_Semicolon: ";",
        Qt.Key.Key_Apostrophe: "'",
        Qt.Key.Key_Comma: ",",
        Qt.Key.Key_Period: ".",
        Qt.Key.Key_Slash: "/",
        Qt.Key.Key_Tab: "Tab",
        Qt.Key.Key_CapsLock: "CapsLock",
        Qt.Key.Key_Space: "Space",
        Qt.Key.Key_PageUp: "PageUp",
        Qt.Key.Key_PageDown: "PageDown",
        Qt.Key.Key_Home: "Home",
        Qt.Key.Key_End: "End",
        Qt.Key.Key_Insert: "Insert",
        Qt.Key.Key_Delete: "Delete",
        Qt.Key.Key_Up: "Up",
        Qt.Key.Key_Down: "Down",
        Qt.Key.Key_Left: "Left",
        Qt.Key.Key_Right: "Right",
    }
    _MODIFIER_KEYS = {
        Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr,
    }

    def __init__(self, initial_key: str, *, on_error=None, parent=None):
        super().__init__(parent)
        self._value = str(initial_key or "")
        self._recording = False
        self._on_error = on_error
        self.setReadOnly(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedWidth(136)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击此框后，直接按下键盘上想要设置的单键或组合键（Esc 取消）")
        self.setText(self._value)
        self._apply_visual_state(False)

    def hotkey_value(self) -> str:
        return self._value

    def set_hotkey_value(self, value: str):
        self._value = str(value or "")
        self._recording = False
        self.setText(self._value)
        self._apply_visual_state(False)

    def _apply_visual_state(self, recording: bool):
        if recording:
            self.setStyleSheet(
                f"QLineEdit {{ background: rgba(229,197,122,0.16); border: 1.5px solid {GOLD_BRIGHT_HEX}; "
                f"border-radius: 9px; padding: 5px 8px; color: {GOLD_BRIGHT_HEX}; font-weight: 700; font-size: 12px; }}"
            )
        else:
            self.setStyleSheet(
                f"QLineEdit {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(229,197,122,0.35); "
                f"border-radius: 9px; padding: 5px 8px; color: {FG_HEX}; font-weight: 700; font-size: 12px; }}"
            )

    def event(self, ev):
        if self._recording and ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.keyPressEvent(ev)
            return True
        return super().event(ev)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._recording = True
        self.setText("请按下快捷键…")
        self._apply_visual_state(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._recording = False
        self.setText(self._value)
        self._apply_visual_state(False)

    def keyPressEvent(self, event):
        if not self._recording:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._recording = False
            self.setText(self._value)
            self._apply_visual_state(False)
            self.clearFocus()
            event.accept()
            return
        if key in self._MODIFIER_KEYS:
            event.accept()
            return
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.MetaModifier:
            if self._on_error:
                self._on_error("不支持 Win 组合键，请改用 Ctrl / Alt / Shift 或功能键。")
            event.accept()
            return

        # Prefer raw Windows VK (works reliably even with Chinese IME active or Shift held)
        key_name = vk_to_key_name(event.nativeVirtualKey())
        if not key_name:
            if (mods & Qt.KeyboardModifier.KeypadModifier) and Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
                key_name = f"Num{key - Qt.Key.Key_0}"
            else:
                key_name = self._QT_KEY_MAP.get(key)
        if not key_name:
            if self._on_error:
                self._on_error("该按键暂不支持作为全局快捷键，请按 F1~F12、字母、数字、小键盘或常见符号键（如 `）。")
            event.accept()
            return

        parts = []
        if mods & Qt.KeyboardModifier.ControlModifier:
            parts.append("Ctrl")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("Alt")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("Shift")
        parts.append(key_name)
        candidate = "+".join(parts)
        try:
            canon, _, _ = parse_hotkey(candidate)
        except ValueError as err:
            if self._on_error:
                self._on_error(str(err))
            event.accept()
            return

        self.set_hotkey_value(canon)
        self.clearFocus()
        if self._on_error:
            warn = hotkey_conflict_warning(canon)
            self._on_error(f"⚠ {warn}" if warn else "")
        event.accept()


class QtSettingsDialog(QDialog):
    """Season Data, Overlay Opacity, and Optional Vision Model Settings."""

    def __init__(self, app_ref, parent=None):
        super().__init__(parent)
        self.app_ref = app_ref
        self.setWindowTitle("数据、热键与悬浮窗设置")
        self.resize(720, 620)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # Tab 1: Data, Overlay & Hotkeys
        data_tab = QWidget()
        dl = QVBoxLayout(data_tab)
        dl.setSpacing(10)

        # Overlay opacity + shop highlight + reset position
        ocard = GlassCard(radius=11, clickable=False)
        ol = QVBoxLayout(ocard)
        ol.setContentsMargins(14, 11, 14, 11)
        ol.setSpacing(8)
        oh = QHBoxLayout()
        ot = QLabel("游戏内悬浮窗与商店提醒")
        ot.setFont(qfont(10, True))
        ot.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        oh.addWidget(ot, 1)
        cur_pct = int(round(app_ref.overlay_opacity * 100))
        self.op_val = QLabel(f"透明度 {cur_pct}%")
        self.op_val.setStyleSheet(f"color: {FG_HEX}; font-weight: 700; font-size: 12px;")
        oh.addWidget(self.op_val)
        ol.addLayout(oh)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(65, 100)
        slider.setValue(cur_pct)
        slider.valueChanged.connect(self._opacity_changed)
        ol.addWidget(slider)

        shop_row = QHBoxLayout()
        shop_row.setSpacing(14)
        self.shop_hl_toggle = PillToggle("商店底部核心卡穿透高亮框")
        self.shop_hl_toggle.setChecked(bool(app_ref.shop_highlight_enabled))
        self.shop_hl_toggle.toggled.connect(app_ref.set_shop_highlight)
        shop_row.addWidget(self.shop_hl_toggle)
        self.shop_snd_toggle = PillToggle("刷到核心卡轻提示音")
        self.shop_snd_toggle.setChecked(bool(app_ref.shop_sound_enabled))
        self.shop_snd_toggle.toggled.connect(app_ref.set_shop_sound)
        shop_row.addWidget(self.shop_snd_toggle)
        shop_row.addStretch(1)
        reset_pos = QPushButton("重置悬浮窗位置")
        reset_pos.setProperty("variant", "ghost")
        reset_pos.clicked.connect(app_ref.reset_overlay_position)
        shop_row.addWidget(reset_pos)
        calib_btn = QPushButton("画面坐标校准与自检")
        calib_btn.setProperty("variant", "gold")
        calib_btn.clicked.connect(app_ref.show_calibration)
        shop_row.addWidget(calib_btn)
        ol.addLayout(shop_row)
        dl.addWidget(ocard)

        # Custom Hotkeys Card
        hkcard = GlassCard(radius=11, clickable=False)
        hkl = QVBoxLayout(hkcard)
        hkl.setContentsMargins(14, 11, 14, 11)
        hkl.setSpacing(8)
        hkt = QLabel("自定义全局快捷键（点击输入框直接按键录入，实时生效无需重启）")
        hkt.setFont(qfont(10, True))
        hkt.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        hkl.addWidget(hkt)

        hk_row = QHBoxLayout()
        hk_row.setSpacing(8)
        hk_row.addWidget(QLabel("小建议悬浮窗"))
        self.ql_key_edit = HotkeyRecorderEdit(
            app_ref.hotkey_config.get("quick_lookup", QUICK_LOOKUP_HOTKEY),
            on_error=self._show_hk_warn,
        )
        hk_row.addWidget(self.ql_key_edit)

        hk_row.addWidget(QLabel("盘面扫描"))
        self.cap_key_edit = HotkeyRecorderEdit(
            app_ref.hotkey_config.get("capture", CAPTURE_HOTKEY),
            on_error=self._show_hk_warn,
        )
        hk_row.addWidget(self.cap_key_edit)

        apply_hk = QPushButton("应用快捷键")
        apply_hk.setProperty("variant", "gold")
        apply_hk.clicked.connect(self._apply_hotkeys)
        hk_row.addWidget(apply_hk)

        reset_hk = QPushButton("默认 F7/F8")
        reset_hk.setProperty("variant", "ghost")
        reset_hk.clicked.connect(self._reset_hotkeys)
        hk_row.addWidget(reset_hk)
        hk_row.addStretch(1)
        hkl.addLayout(hk_row)
        self.hk_hint = QLabel("支持任意单键（如 F1~F12、`、Tab、Home、Num1）或 Ctrl / Alt / Shift 组合键；按 Esc 取消录入。")
        self.hk_hint.setWordWrap(True)
        self.hk_hint.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        hkl.addWidget(self.hk_hint)
        dl.addWidget(hkcard)

        # Season Data controls
        scard = GlassCard(radius=11, clickable=False)
        sl = QVBoxLayout(scard)
        sl.setContentsMargins(14, 11, 14, 11)
        sl.setSpacing(8)
        st = QLabel("当前赛季公开数据包（MetaTFT + TFT Academy + Data Dragon）")
        st.setFont(qfont(10, True))
        st.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        sl.addWidget(st)
        cat = app_ref.ranking_catalog or app_ref.catalog
        info = f"当前已加载：S{cat.season} · 补丁 {cat.patch} · Data Dragon {cat.version}" if cat else "尚未加载本地数据包"
        sl.addWidget(QLabel(info))
        brow = QHBoxLayout()
        upd = QPushButton("立即更新榜单与补丁")
        upd.setProperty("variant", "primary")
        upd.clicked.connect(lambda: app_ref.update_comp_rankings(manual=True))
        brow.addWidget(upd)
        load_btn = QPushButton("加载本地 catalog.json")
        load_btn.clicked.connect(self._load_pack)
        brow.addWidget(load_btn)
        brow.addStretch(1)
        sl.addLayout(brow)
        dl.addWidget(scard)
        dl.addStretch(1)
        tabs.addTab(data_tab, "悬浮窗 · 热键 · 赛季数据")

        # Tab 2: Optional Vision Model API
        model_tab = QWidget()
        ml = QVBoxLayout(model_tab)
        ml.setSpacing(8)
        note = QLabel("日常快查与盘面/海克斯识别均在本地完成，仅在需要额外视觉模型分析时配置下方密钥。")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {MUTED_HEX}; font-size: 12px;")
        ml.addWidget(note)

        self.preset_box = QComboBox()
        self.preset_box.addItems([*PRESETS.keys(), "自定义兼容接口"])
        self.url_edit = QLineEdit(app_ref.settings.base_url)
        self.model_edit = QLineEdit(app_ref.settings.model)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("已配置，留空保持不变" if app_ref.settings.api_key else "输入 API Key")
        self.consent_toggle = PillToggle("同意仅在我主动触发模型分析时发送截图")
        self.consent_toggle.setChecked(bool(app_ref.settings.consent))

        self.preset_box.currentTextChanged.connect(
            lambda p: (self.url_edit.setText(PRESETS[p]), self.model_edit.setText("qwen3-vl-plus")) if p in PRESETS else None
        )
        for label, widget in (("预设接口", self.preset_box), ("Base URL", self.url_edit), ("模型名称", self.model_edit), ("API Key", self.key_edit)):
            ml.addWidget(QLabel(label))
            ml.addWidget(widget)
        ml.addWidget(self.consent_toggle)
        save_btn = QPushButton("保存模型配置")
        save_btn.setProperty("variant", "primary")
        save_btn.clicked.connect(self._save_model)
        ml.addWidget(save_btn, 0, Qt.AlignmentFlag.AlignLeft)
        ml.addStretch(1)
        tabs.addTab(model_tab, "视觉模型（可选）")

    def _opacity_changed(self, value):
        self.op_val.setText(f"透明度 {value}%")
        self.app_ref.set_overlay_opacity(value / 100.0)

    def _show_hk_warn(self, message: str):
        if not message:
            self.hk_hint.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            self.hk_hint.setText("已录入新按键，点击「应用快捷键」立即生效。")
        else:
            self.hk_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px; font-weight: 700;")
            self.hk_hint.setText(message)

    def _reset_hotkeys(self):
        self.ql_key_edit.set_hotkey_value(QUICK_LOOKUP_HOTKEY)
        self.cap_key_edit.set_hotkey_value(CAPTURE_HOTKEY)
        self._apply_hotkeys()

    def _apply_hotkeys(self):
        cap = self.cap_key_edit.hotkey_value()
        ql = self.ql_key_edit.hotkey_value()
        try:
            cfg = save_hotkey_config(cap, ql)
            self.app_ref.reload_hotkeys(cfg)
            self.ql_key_edit.set_hotkey_value(cfg["quick_lookup"])
            self.cap_key_edit.set_hotkey_value(cfg["capture"])
            warns = [w for w in (hotkey_conflict_warning(cfg["quick_lookup"]), hotkey_conflict_warning(cfg["capture"])) if w]
            if warns:
                self.hk_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px; font-weight: 700;")
                self.hk_hint.setText(f"✓ 已生效（{cfg['quick_lookup']} / {cfg['capture']}）· 注意：{'；'.join(warns)}")
            else:
                self.hk_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
                self.hk_hint.setText(f"✓ 已生效：小建议悬浮窗 {cfg['quick_lookup']} · 盘面扫描 {cfg['capture']}")
        except ValueError as err:
            self.hk_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px; font-weight: 700;")
            self.hk_hint.setText(str(err))

    def _load_pack(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择赛季数据包", str(DATA / "packs"), "数据包 (catalog.json)")
        if path:
            try:
                self.app_ref.set_catalog(self.app_ref.store.load(Path(path)))
                self.app_ref.new_state()
                self.accept()
            except Exception as err:
                self.app_ref.set_status("数据包无法读取：" + str(err))

    def _save_model(self):
        s = self.app_ref.settings
        s.base_url = self.url_edit.text().strip()
        s.model = self.model_edit.text().strip()
        if self.key_edit.text().strip():
            s.api_key = self.key_edit.text().strip()
        s.consent = self.consent_toggle.isChecked()
        s.save(remember_key=True)
        self.app_ref.set_status("模型配置已保存。")
        self.accept()


class QtDiagnosticsDialog(QDialog):
    """Diagnostics log viewer & export."""

    def __init__(self, app_ref, parent=None):
        super().__init__(parent)
        self.app_ref = app_ref
        self.setWindowTitle("调试日志与排错导出")
        self.resize(560, 320)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        desc = QLabel("日志记录盘面识别耗时、HUD 原始读数、快捷键与榜单更新事件（不含密钥）。")
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
        lay.addWidget(desc)

        recorder = debug.get_log()
        self.save_img = PillToggle("保存采集画面用于排错（最多 30 张 / 60MB）")
        self.save_img.setChecked(bool(recorder and recorder.save_images))
        self.save_img.toggled.connect(self._toggle_images)
        lay.addWidget(self.save_img)

        path_lbl = QLabel("日志目录：" + str(DATA / "logs"))
        path_lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        lay.addWidget(path_lbl)

        brow = QHBoxLayout()
        exp1 = QPushButton("导出文字日志 (.zip)")
        exp1.setProperty("variant", "primary")
        exp1.clicked.connect(lambda: self._export(False))
        brow.addWidget(exp1)
        exp2 = QPushButton("导出日志与已保存截图 (.zip)")
        exp2.clicked.connect(lambda: self._export(True))
        brow.addWidget(exp2)
        brow.addStretch(1)
        lay.addLayout(brow)
        lay.addStretch(1)

    def _toggle_images(self, checked):
        recorder = debug.get_log()
        if recorder:
            recorder.save_images = bool(checked)
            atomic_json(DATA / "debug_settings.json", {"save_images": recorder.save_images})

    def _export(self, include_images):
        recorder = debug.get_log()
        if not recorder:
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "保存调试包",
            str(DATA / f"tft-debug-{datetime.now():%Y%m%d-%H%M%S}.zip"),
            "调试包 (*.zip)",
        )
        if name:
            recorder.export(Path(name), self.app_ref.diagnostic_context(), include_images)
            self.app_ref.set_status("调试包已保存。")
            self.accept()


class EconomyChartWidget(QWidget):
    """QPainter obsidian-glass economy (gold) & level curve across match snapshots."""

    def __init__(self, entries, parent=None):
        super().__init__(parent)
        self.entries = list(entries or [])
        self.setMinimumHeight(185)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bg = QRectF(0.5, 0.5, w - 1, h - 1)
        path = QPainterPath()
        path.addRoundedRect(bg, 11, 11)
        painter.fillPath(path, QColor(255, 255, 255, 10))
        painter.setPen(QPen(QColor(229, 197, 122, 55), 1.0))
        painter.drawPath(path)

        pts = [e for e in self.entries if isinstance(e.get("gold"), int) or isinstance(e.get("level"), int)]
        if len(pts) < 2:
            painter.setPen(QColor(MUTED_HEX))
            painter.setFont(qfont(10))
            painter.drawText(bg, Qt.AlignmentFlag.AlignCenter, "至少记录 2 个阶段节点后自动绘制金币与等级曲线")
            painter.end()
            return

        left, top, right, bottom = 40.0, 22.0, w - 34.0, h - 28.0
        cw, ch = max(1.0, right - left), max(1.0, bottom - top)
        max_gold = max(60, max((e["gold"] for e in pts if isinstance(e.get("gold"), int)), default=50))

        # Horizontal grid lines (0, 50, max)
        for val in (0, 50, max_gold):
            y = bottom - (val / max_gold) * ch
            painter.setPen(QPen(QColor(255, 255, 255, 22 if val != 50 else 55), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(left, y), QPointF(right, y))
            painter.setPen(QColor(GOLD_HEX if val == 50 else MUTED_HEX))
            painter.setFont(qfont(8))
            painter.drawText(QRectF(4, y - 7, 32, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{val}金")

        n = len(pts)
        gold_poly = []
        lvl_poly = []
        for i, entry in enumerate(pts):
            x = left + (i / max(1, n - 1)) * cw
            if isinstance(entry.get("gold"), int):
                gy = bottom - (entry["gold"] / max_gold) * ch
                gold_poly.append((x, gy, entry["gold"]))
            if isinstance(entry.get("level"), int):
                ly = bottom - (min(10, entry["level"]) / 10.0) * ch
                lvl_poly.append((x, ly, entry["level"]))
            if i == 0 or i == n - 1 or (n <= 8) or (i % max(1, n // 6) == 0):
                painter.setPen(QColor(MUTED_HEX))
                painter.setFont(qfont(8))
                painter.drawText(QRectF(x - 20, bottom + 6, 40, 14), Qt.AlignmentFlag.AlignCenter, str(entry["stage"]))

        # Level line (emerald)
        if len(lvl_poly) >= 2:
            painter.setPen(QPen(QColor(SUCCESS_HEX), 2.0))
            for i in range(len(lvl_poly) - 1):
                painter.drawLine(QPointF(lvl_poly[i][0], lvl_poly[i][1]), QPointF(lvl_poly[i + 1][0], lvl_poly[i + 1][1]))
        # Gold line (champagne gold)
        if len(gold_poly) >= 2:
            painter.setPen(QPen(QColor(GOLD_BRIGHT_HEX), 2.4))
            for i in range(len(gold_poly) - 1):
                painter.drawLine(QPointF(gold_poly[i][0], gold_poly[i][1]), QPointF(gold_poly[i + 1][0], gold_poly[i + 1][1]))
            painter.setBrush(QColor(GOLD_BRIGHT_HEX))
            for x, y, _ in gold_poly:
                painter.drawEllipse(QPointF(x, y), 3.0, 3.0)

        # Legend
        painter.setFont(qfont(8, True))
        painter.setPen(QColor(GOLD_BRIGHT_HEX))
        painter.drawText(QRectF(left, 4, 100, 14), Qt.AlignmentFlag.AlignLeft, "● 金币曲线")
        painter.setPen(QColor(SUCCESS_HEX))
        painter.drawText(QRectF(left + 78, 4, 100, 14), Qt.AlignmentFlag.AlignLeft, "● 等级曲线")
        painter.end()


class QtTimelineDialog(QDialog):
    """Lightweight local match review timeline (zero API)."""

    def __init__(self, timeline, parent=None):
        super().__init__(parent)
        self.setWindowTitle("本局复盘时间线")
        self.resize(780, 620)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        summary = timeline.summary()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # Summary tiles
        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        stats = [
            ("记录节点", str(summary["count"])),
            ("最高金币", f"{summary['max_gold']} 金" if summary["max_gold"] is not None else "—"),
            ("最高等级", f"{summary['max_level']} 级" if summary["max_level"] is not None else "—"),
            ("方向/锁阵切换", str(len(summary["pivots"]))),
        ]
        for idx, (label, val) in enumerate(stats):
            card = GlassCard(radius=10, active=(idx == 0), clickable=False)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            v = QLabel(val)
            v.setAlignment(Qt.AlignmentFlag.AlignCenter)
            v.setFont(qfont(13, True))
            v.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if idx < 2 else FG_HEX};")
            l = QLabel(label)
            l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            l.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            cl.addWidget(v)
            cl.addWidget(l)
            tiles.addWidget(card, 1)
        lay.addLayout(tiles)

        # Economy & Level Curve
        lay.addWidget(EconomyChartWidget(summary["entries"]))

        # Pivots strip
        if summary["pivots"]:
            pcard = GlassCard(radius=10, clickable=False)
            pl = QVBoxLayout(pcard)
            pl.setContentsMargins(12, 8, 12, 8)
            pt = QLabel("本局阵容路线演变")
            pt.setFont(qfont(10, True))
            pt.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
            pl.addWidget(pt)
            chain = "  →  ".join(
                f"{p['stage']} {'★' if p['locked'] else ''}{p['comp']}" for p in summary["pivots"][-6:]
            )
            cl = QLabel(chain)
            cl.setWordWrap(True)
            cl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
            pl.addWidget(cl)
            lay.addWidget(pcard)

        # Stage-by-stage detail list
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        inner.setObjectName("timelineInner")
        inner.setStyleSheet("#timelineInner { background: transparent; }")
        sl = QVBoxLayout(inner)
        sl.setContentsMargins(0, 0, 6, 0)
        sl.setSpacing(6)
        if not summary["entries"]:
            empty = QLabel("本局暂无扫描记录。开启「自动巡检(5s)」或按盘面扫描快捷键后，将自动记录每阶段经济与转阵节点。")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {MUTED_HEX}; padding: 36px 12px; font-size: 12px;")
            sl.addWidget(empty)
        else:
            for entry in reversed(summary["entries"]):
                card = GlassCard(radius=9, active=bool(entry["target_comp"]), clickable=False)
                el = QVBoxLayout(card)
                el.setContentsMargins(10, 7, 10, 7)
                el.setSpacing(3)
                top = QHBoxLayout()
                gold_s = f"{entry['gold']}金" if entry["gold"] is not None else "?金"
                lvl_s = f"{entry['level']}级" if entry["level"] is not None else "?级"
                head = QLabel(f"{entry['stage']}  ·  {lvl_s}  ·  {gold_s}")
                head.setFont(qfont(10, True))
                head.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
                top.addWidget(head)
                focus = ("★ 锁阵：" + entry["target_comp"]) if entry["target_comp"] else ("推荐：" + (entry["top_comp"] or "过渡"))
                top.addWidget(pill_badge(focus))
                top.addStretch(1)
                tm = QLabel(entry["time"])
                tm.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                top.addWidget(tm)
                el.addLayout(top)
                meta_parts = []
                if entry["traits"]:
                    meta_parts.append("羁绊：" + " / ".join(entry["traits"]))
                if entry["equipped"]:
                    meta_parts.append("装备：" + "、".join(entry["equipped"]))
                if entry["augments"]:
                    meta_parts.append("海克斯：" + " / ".join(entry["augments"]))
                if meta_parts:
                    ml = QLabel("   |   ".join(meta_parts))
                    ml.setWordWrap(True)
                    ml.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
                    el.addWidget(ml)
                sl.addWidget(card)
        sl.addStretch(1)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
