"""Scheme B Frosted Glass in-game overlay and non-activating hover/pinned detail popup."""
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .. import diagnostics as debug
from ..overlay_model import DEFAULT_OVERLAY_PREFS, load_overlay_prefs, save_overlay_prefs
from .theme import (
    FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_HEX, MUTED_HEX,
    SUCCESS_BG, SUCCESS_HEX, WARN_BG, WARN_HEX,
    brand_pixmap, configure_overlay_win32, qfont, show_overlay_noactivate,
)
from .widgets import (
    ChampionPortrait, GlassCard, GlassSurface, HexBoardWidget,
    QtIconCache, SegmentedSwitch, pill_badge,
)


OVERLAY_TEXT_WIDTH = 320
OVERLAY_RICH_WIDTH = 416
DETAIL_POPUP_WIDTH = 404


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _screen_rect_for(widget):
    screen = QApplication.screenAt(widget.pos()) or QApplication.primaryScreen()
    return screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)


def _default_overlay_pos(sr: QRect) -> tuple[int, int]:
    """Place overlay at upper-right of the TFT board, leaving full room on the right for DetailPopup."""
    x = max(sr.left() + 12, sr.right() - OVERLAY_RICH_WIDTH - DETAIL_POPUP_WIDTH - 24)
    y = sr.top() + max(56, min(88, round(sr.height() * 0.055)))
    return x, y


def _mini_btn(text, callback, active=False, tooltip=None):
    btn = QPushButton(text)
    btn.setProperty("variant", "mini")
    btn.setProperty("active", "true" if active else "false")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.clicked.connect(callback)
    return btn


class QtDetailPopup(QWidget):
    """Frosted-glass non-activating detail popup with 4x7 hex board, early transition & team code."""

    def __init__(self, icon_cache, *, on_enter=None, on_leave=None, on_toggle_pin=None,
                 on_lock_comp=None, on_pick_augment=None, on_exclude_comp=None,
                 on_copy_code=None, opacity=0.94):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.icon_cache = icon_cache
        self.on_enter = on_enter
        self.on_leave = on_leave
        self.on_toggle_pin = on_toggle_pin
        self.on_lock_comp = on_lock_comp
        self.on_pick_augment = on_pick_augment
        self.on_exclude_comp = on_exclude_comp
        self.on_copy_code = on_copy_code
        self.pinned = False
        self.visible = False
        self.current_key = None
        self._board_tab_override = {}
        self._last_render_args = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.shell = GlassSurface(self, radius=14, alpha=250, border_alpha=155)
        outer.addWidget(self.shell)
        shell_lay = QVBoxLayout(self.shell)
        shell_lay.setContentsMargins(2, 4, 2, 4)
        shell_lay.setSpacing(0)

        self._scroll = QScrollArea(self.shell)
        self._scroll.setObjectName("detailPopupScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet("QScrollArea#detailPopupScroll { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._content = QWidget()
        self._content.setObjectName("detailPopupContent")
        self._content.setAutoFillBackground(False)
        self._content.setStyleSheet("#detailPopupContent { background: transparent; }")
        self.body_layout = QVBoxLayout(self._content)
        self.body_layout.setContentsMargins(10, 6, 10, 7)
        self.body_layout.setSpacing(7)
        self._scroll.setWidget(self._content)
        shell_lay.addWidget(self._scroll)

        self.setFixedWidth(DETAIL_POPUP_WIDTH)
        self.setWindowOpacity(opacity)
        self._handle, self.excluded_from_capture = configure_overlay_win32(self)

    def enterEvent(self, event):
        if self.on_enter:
            self.on_enter()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.on_leave:
            self.on_leave()
        super().leaveEvent(event)

    def _switch_board_tab(self, comp_id, tab):
        self._board_tab_override[comp_id] = tab
        if self._last_render_args:
            anchor, overlay_win, detail, catalog, pinned = self._last_render_args
            self.current_key = None
            self.show_for(anchor, overlay_win, detail, catalog, pinned=pinned)

    def _copy_code_clicked(self, code, name, btn):
        if self.on_copy_code:
            self.on_copy_code(code, name)
        else:
            QApplication.clipboard().setText(code)
        btn.setText("✓ 已复制")
        QTimer.singleShot(1400, lambda b=btn: b.setText("复制码") if b and not b.isHidden() else None)

    def _render_early_board(self, parent_layout, early_board):
        lbl = QLabel(early_board.get("source_label", "前期过渡与打工"))
        lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
        parent_layout.addWidget(lbl)

        card = GlassCard(radius=10, clickable=False)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(9, 8, 9, 8)
        cl.setSpacing(6)

        early_units = early_board.get("early_units") or []
        if early_units:
            prow = QHBoxLayout()
            prow.setSpacing(6)
            for u in early_units[:6]:
                prow.addWidget(ChampionPortrait(
                    u, self.icon_cache, size=36,
                    is_star=(u.get("stars") == 3), show_name=True,
                ))
            prow.addStretch(1)
            cl.addLayout(prow)

        holders = early_board.get("item_holders") or []
        for h in holders[:2]:
            hrow = QHBoxLayout()
            hrow.setSpacing(6)
            hl = QLabel(f"打工 · {h['name']}")
            hl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
            hrow.addWidget(hl)
            for it in h["items"][:3]:
                pix = self.icon_cache.get(it["id"], 22, item=True, radius=5)
                if pix:
                    ic = QLabel()
                    ic.setPixmap(pix)
                    ic.setFixedSize(22, 22)
                    ic.setToolTip(it["name"])
                    hrow.addWidget(ic)
            hrow.addStretch(1)
            cl.addLayout(hrow)

        flex_units = early_board.get("flex_units") or []
        if flex_units:
            fl = QLabel("高人口补强：" + " · ".join(u["name"] for u in flex_units[:5]))
            fl.setWordWrap(True)
            fl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
            cl.addWidget(fl)

        parent_layout.addWidget(card)

    def _render_comp(self, detail):
        # Header Row
        top = QHBoxLayout()
        top.setSpacing(5)
        title = QLabel(detail["name"])
        title.setFont(qfont(10, True))
        title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        top.addWidget(title, 1)
        if detail.get("team_code"):
            copy_btn = _mini_btn("复制码", lambda: None, tooltip="复制游戏内小队规划器阵容码 (Ctrl+V 导入)")
            copy_btn.clicked.connect(
                lambda _=False, c=detail["team_code"], n=detail["name"], b=copy_btn: self._copy_code_clicked(c, n, b)
            )
            top.addWidget(copy_btn)
        if self.on_lock_comp and detail.get("comp_id"):
            locked = bool(detail.get("is_target"))
            top.addWidget(_mini_btn(
                "★ 已锁阵" if locked else "锁阵",
                lambda _=False, cid=detail["comp_id"], l=locked: self.on_lock_comp(None if l else cid),
                active=locked,
            ))
        if self.on_exclude_comp and detail.get("comp_id") and not detail.get("is_target"):
            top.addWidget(_mini_btn(
                "避同行",
                lambda _=False, cid=detail["comp_id"]: self.on_exclude_comp(cid),
                tooltip="标记同行卷死，排除该阵容并重排最优转阵",
            ))
        if self.on_toggle_pin:
            top.addWidget(_mini_btn("收起固定" if self.pinned else "固定详情", self.on_toggle_pin, active=self.pinned))
        self.body_layout.addLayout(top)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        if detail.get("metrics_line"):
            m = QLabel(detail["metrics_line"])
            m.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
            sub_row.addWidget(m, 1)
        if detail.get("pace_badge"):
            sub_row.addWidget(pill_badge(detail["pace_badge"]))
        if sub_row.count():
            self.body_layout.addLayout(sub_row)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: rgba(229, 197, 122, 0.22);")
        self.body_layout.addWidget(sep)

        special = detail.get("special_condition")
        if special:
            warn = QLabel("⚠ " + special["label"])
            warn.setWordWrap(True)
            warn.setStyleSheet(
                f"background-color: {WARN_BG}; color: {WARN_HEX}; "
                "border: 1px solid rgba(244, 184, 96, 0.40); border-radius: 8px; "
                "padding: 5px 8px; font-size: 11px; font-weight: 700;"
            )
            self.body_layout.addWidget(warn)

        craftable = detail.get("craftable_now") or []
        slams = detail.get("flexible_slams") or []
        carousel = detail.get("carousel_components") or []
        if craftable or slams or carousel:
            box = GlassCard(radius=9, clickable=False)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(9, 6, 9, 6)
            bl.setSpacing(3)
            if craftable:
                lbl = QLabel("◆ 可立刻合：" + " / ".join(f"{c['name']}({c['recipe']})" for c in craftable[:2]))
                lbl.setWordWrap(True)
                lbl.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
                bl.addWidget(lbl)
            if slams:
                s0 = slams[0]
                samples = "、".join(s0["sample_comps"][:2])
                lbl = QLabel(f"万能抢血装：{s0['name']}({s0['recipe']}) · 通用{s0['comp_count']}套阵（{samples}等）")
                lbl.setWordWrap(True)
                lbl.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 10px; font-weight: 600;")
                bl.addWidget(lbl)
            if carousel:
                c_lbl = detail.get("carousel_label") or "选秀抢"
                lbl = QLabel(f"{c_lbl}：" + " · ".join(c["name"] for c in carousel[:3]))
                lbl.setWordWrap(True)
                lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
                bl.addWidget(lbl)
            self.body_layout.addWidget(box)

        # Board view: Early Transition vs Final 4x7 Hex Board switcher!
        mini_board = detail.get("mini_board")
        early_board = detail.get("early_board")
        comp_id = detail.get("comp_id")
        active_tab = self._board_tab_override.get(comp_id, detail.get("default_board_tab", "final"))
        if active_tab == "early" and not early_board:
            active_tab = "final"
        if active_tab == "final" and not (mini_board and mini_board.get("cells")) and early_board:
            active_tab = "early"

        if (mini_board and mini_board.get("cells")) and early_board:
            tab_row = QHBoxLayout()
            sw = SegmentedSwitch({"early": "前期过渡打工", "final": "最终大成站位"}, active_tab)
            sw.changed.connect(lambda t, cid=comp_id: self._switch_board_tab(cid, t))
            tab_row.addWidget(sw)
            tab_row.addStretch(1)
            self.body_layout.addLayout(tab_row)

        if active_tab == "early" and early_board:
            self._render_early_board(self.body_layout, early_board)
        elif mini_board and mini_board.get("cells"):
            lbl = QLabel(mini_board.get("source_label", "站位示例 · 上方朝向敌方"))
            lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(lbl)
            self.body_layout.addWidget(HexBoardWidget(mini_board["cells"], self.icon_cache, height=150))

        # Core Gear (compact 3-icon rows + alternative substitutes; hover icon for name & recipe)
        gear = detail.get("gear") or []
        if gear:
            lbl = QLabel("核心三神装（含平替）")
            lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(lbl)
            gear_row = QHBoxLayout()
            gear_row.setSpacing(6)
            for group in gear[:2]:
                card = GlassCard(radius=9, clickable=False)
                cv = QVBoxLayout(card)
                cv.setContentsMargins(8, 6, 8, 6)
                cv.setSpacing(4)
                cl = QHBoxLayout()
                cl.setSpacing(4)
                h = QLabel(f"{group['role']} · {group['unit_name']}")
                h.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if group['role'] == '主C' else FG_HEX}; font-size: 11px; font-weight: 700;")
                cl.addWidget(h)
                cl.addStretch(1)
                alts = group.get("alternatives") or []
                alt_tip = ("\n常用平替：" + " / ".join(a["name"] for a in alts[:3])) if alts else ""
                for item in group.get("items", [])[:3]:
                    pix = self.icon_cache.get(item.get("id"), 24, item=True, radius=5)
                    if pix:
                        ic = QLabel()
                        ic.setPixmap(pix)
                        ic.setFixedSize(24, 24)
                        recipe = item.get("recipe")
                        ic.setToolTip(item["name"] + (f"\n合成：{recipe}" if recipe else "") + alt_tip)
                        cl.addWidget(ic)
                cv.addLayout(cl)
                if alts:
                    ar = QHBoxLayout()
                    ar.setSpacing(4)
                    al = QLabel("平替")
                    al.setStyleSheet(f"color: {MUTED_HEX}; font-size: 9.5px;")
                    ar.addWidget(al)
                    ar.addStretch(1)
                    for alt in alts[:3]:
                        pix = self.icon_cache.get(alt.get("id"), 18, item=True, radius=4)
                        if pix:
                            ic = QLabel()
                            ic.setPixmap(pix)
                            ic.setFixedSize(18, 18)
                            recipe = alt.get("recipe")
                            ic.setToolTip(f"平替 · {alt['name']}" + (f"\n合成：{recipe}" if recipe else ""))
                            ar.addWidget(ic)
                    cv.addLayout(ar)
                gear_row.addWidget(card, 1)
            self.body_layout.addLayout(gear_row)

        # Overflow Gear (副C / 副坦 when extra items are available)
        overflow = detail.get("overflow_gear") or []
        if overflow:
            olbl = QLabel("装备富余 · 养副C / 副坦")
            olbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10.5px; font-weight: 700;")
            self.body_layout.addWidget(olbl)
            orow = QHBoxLayout()
            orow.setSpacing(6)
            for group in overflow[:2]:
                card = GlassCard(radius=9, clickable=False)
                cl = QHBoxLayout(card)
                cl.setContentsMargins(8, 5, 8, 5)
                cl.setSpacing(5)
                h = QLabel(f"{group['role']} · {group['unit_name']}")
                h.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 10.5px; font-weight: 700;")
                cl.addWidget(h)
                cl.addStretch(1)
                for item in group.get("items", [])[:3]:
                    pix = self.icon_cache.get(item.get("id"), 22, item=True, radius=5)
                    if pix:
                        ic = QLabel()
                        ic.setPixmap(pix)
                        ic.setFixedSize(22, 22)
                        recipe = item.get("recipe")
                        ic.setToolTip(item["name"] + (f"\n合成：{recipe}" if recipe else ""))
                        cl.addWidget(ic)
                orow.addWidget(card, 1)
            self.body_layout.addLayout(orow)

        # Round-exact Tempo Plan (Leveling + Rolling + 2-1~2-3 Seraphine unlock reminder)
        tempo = detail.get("tempo_plan") or {}
        if tempo:
            tmplbl = QLabel("运营要点")
            tmplbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(tmplbl)
            tmpcard = GlassCard(radius=9, clickable=False)
            tml = QVBoxLayout(tmpcard)
            tml.setContentsMargins(9, 7, 9, 7)
            tml.setSpacing(4)
            if tempo.get("seraphine_alert"):
                sa = QLabel(tempo["seraphine_alert"])
                sa.setWordWrap(True)
                sa.setStyleSheet(
                    f"background: {WARN_BG}; color: {GOLD_BRIGHT_HEX}; border: 1px solid rgba(244,184,96,0.45); "
                    "border-radius: 6px; padding: 4px 6px; font-size: 10.5px; font-weight: 700;"
                )
                tml.addWidget(sa)
            elif tempo.get("seraphine_note"):
                sn = QLabel("★ 萨勒芬妮：" + tempo["seraphine_note"])
                sn.setWordWrap(True)
                sn.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10.5px; font-weight: 700;")
                tml.addWidget(sn)
            for prefix, key in (("升人口：", "level_line"), ("D牌：", "roll_line")):
                if tempo.get(key):
                    row = QLabel(prefix + tempo[key])
                    row.setWordWrap(True)
                    row.setStyleSheet(f"color: {FG_HEX}; font-size: 10.5px;")
                    tml.addWidget(row)
            late_cap = detail.get("late_cap") or {}
            for key in ("cap_line", "emblem_line"):
                if late_cap.get(key):
                    row = QLabel(late_cap[key])
                    row.setWordWrap(True)
                    row.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 10px;")
                    tml.addWidget(row)
            self.body_layout.addWidget(tmpcard)

        # S19 In-Game Tactical Details (Illbeats, Mundo contract, Heartsteel bias, etc.)
        tactical_tips = detail.get("tactical_tips") or []
        if tactical_tips:
            tlbl = QLabel("局内细节")
            tlbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(tlbl)
            tcard = GlassCard(radius=9, clickable=False)
            tl = QVBoxLayout(tcard)
            tl.setContentsMargins(9, 7, 9, 7)
            tl.setSpacing(4)
            for tip in tactical_tips[:3]:
                trow = QLabel("▸ " + tip)
                trow.setWordWrap(True)
                trow.setStyleSheet(f"color: {FG_HEX}; font-size: 10.5px;")
                tl.addWidget(trow)
            self.body_layout.addWidget(tcard)

        # Full core roster portraits (up to 10 in 2 rows of 5)
        units = detail.get("units") or []
        targets = set(detail.get("three_star_ids") or [])
        if units:
            lbl = QLabel("完整阵容" + ("  （金标追三）" if targets else ""))
            lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(lbl)
            grid = QGridLayout()
            grid.setHorizontalSpacing(6)
            grid.setVerticalSpacing(4)
            for idx, unit in enumerate(units[:10]):
                r, c = divmod(idx, 5)
                grid.addWidget(
                    ChampionPortrait(unit, self.icon_cache, size=34, is_star=unit["id"] in targets, show_name=True),
                    r, c, Qt.AlignmentFlag.AlignCenter,
                )
            self.body_layout.addLayout(grid)

        if detail.get("pacing_hint") and detail["pacing_hint"] != (detail.get("tempo_plan") or {}).get("seraphine_alert"):
            p = QLabel("节奏：" + detail["pacing_hint"])
            p.setWordWrap(True)
            p.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px;")
            self.body_layout.addWidget(p)

        for reason in (detail.get("reasons") or [])[:2]:
            color = SUCCESS_HEX if reason.startswith(("成装", "已上场", "商店", "已选")) else FG_SOFT_HEX
            r = QLabel("• " + reason)
            r.setWordWrap(True)
            r.setStyleSheet(f"color: {color}; font-size: 11px;")
            self.body_layout.addWidget(r)

        if detail.get("guide_summary"):
            g = QLabel(detail["guide_summary"])
            g.setWordWrap(True)
            g.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
            self.body_layout.addWidget(g)

    def _render_augment(self, detail):
        top = QHBoxLayout()
        top.setSpacing(6)
        title = QLabel(detail["name"])
        title.setFont(qfont(11, True))
        title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        top.addWidget(title, 1)
        if self.on_pick_augment and detail.get("augment_id"):
            owned = bool(detail.get("is_owned"))
            top.addWidget(_mini_btn(
                "✓ 已记录" if owned else "我选了这个",
                lambda _=False, aid=detail["augment_id"], ucid=detail.get("unlocks_comp_id"): self.on_pick_augment(aid, ucid),
                active=owned,
            ))
        if self.on_toggle_pin:
            top.addWidget(_mini_btn("收起固定" if self.pinned else "固定详情", self.on_toggle_pin, active=self.pinned))
        self.body_layout.addLayout(top)

        if detail.get("unlocks_text"):
            warn = QLabel(detail["unlocks_text"])
            warn.setWordWrap(True)
            warn.setStyleSheet(
                f"background-color: {WARN_BG}; color: {WARN_HEX}; "
                "border: 1px solid rgba(244, 184, 96, 0.40); border-radius: 8px; "
                "padding: 5px 8px; font-size: 11px; font-weight: 700;"
            )
            self.body_layout.addWidget(warn)
        for reason in (detail.get("reasons") or [])[:4]:
            r = QLabel("• " + reason)
            r.setWordWrap(True)
            r.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
            self.body_layout.addWidget(r)

    def show_for(self, anchor_widget, overlay_window, detail, catalog=None, pinned=False):
        if not detail:
            return
        self._last_render_args = (anchor_widget, overlay_window, detail, catalog, pinned)
        self.icon_cache.sync(catalog)
        self.pinned = pinned
        comp_tab = self._board_tab_override.get(detail.get("comp_id"))
        render_key = (detail.get("key"), pinned, comp_tab)
        if render_key != self.current_key:
            self.current_key = render_key
            _clear_layout(self.body_layout)
            if detail.get("kind") == "augment":
                self._render_augment(detail)
            else:
                self._render_comp(detail)
            self._content.adjustSize()
            self._scroll.verticalScrollBar().setValue(0)

        sr = _screen_rect_for(overlay_window)
        pw = self.width()
        content_h = self._content.sizeHint().height() + 14
        ph = min(sr.height() - 24, max(120, content_h))
        self.resize(pw, ph)

        ox, oy, ow = overlay_window.x(), overlay_window.y(), overlay_window.width()
        x = ox + ow + 10
        if x + pw > sr.right() - 8:
            x = max(sr.left() + 8, ox - pw - 10)
        if not pinned and anchor_widget is not None:
            ay = anchor_widget.mapToGlobal(QPoint(0, 0)).y()
        else:
            ay = oy
        y = max(sr.top() + 8, min(ay, sr.bottom() - ph - 8))
        self.move(x, y)
        show_overlay_noactivate(self)
        self.visible = True

    def hide_popup(self):
        if self.visible or self.isVisible():
            self.hide()
        self.visible = False


class QtAdviceOverlay(QWidget):
    """Scheme B Frosted Obsidian Glass in-game overlay (non-activating, capture-excluded)."""

    def __init__(self, on_close, *, on_lock_comp=None, on_pick_augment=None,
                 on_toggle_list=None, on_exclude_comp=None, on_clear_excluded=None,
                 on_copy_code=None, on_open_s19_tools=None,
                 on_exit_augment=None, on_reset_initial=None):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("云顶即时建议")

        self.on_close = on_close
        self.on_lock_comp = on_lock_comp
        self.on_pick_augment = on_pick_augment
        self.on_toggle_list = on_toggle_list
        self.on_exclude_comp = on_exclude_comp
        self.on_clear_excluded = on_clear_excluded
        self.on_copy_code = on_copy_code
        self.on_open_s19_tools = on_open_s19_tools
        self.on_exit_augment = on_exit_augment
        self.on_reset_initial = on_reset_initial

        self.prefs = load_overlay_prefs()
        self.opacity = self.prefs["opacity"]
        self.collapsed = self.prefs["collapsed"]
        self.detail_pinned = False
        self.visible = False
        self.text = None
        self.structured_mode = False
        self.structured_signature = None
        self._catalog = None
        self._last_payload = None
        self._default_detail = None
        self._active_detail = None
        self._hovered_card = None
        self._drag_offset = None

        self.icon_cache = QtIconCache()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.shell = GlassSurface(self, radius=14, alpha=246, border_alpha=145)
        outer.addWidget(self.shell)

        self.shell_layout = QVBoxLayout(self.shell)
        self.shell_layout.setContentsMargins(10, 8, 10, 9)
        self.shell_layout.setSpacing(6)

        self.header_widget = QWidget()
        header = QHBoxLayout(self.header_widget)
        header.setContentsMargins(2, 0, 0, 0)
        header.setSpacing(4)
        brand_pix = brand_pixmap(18)
        if brand_pix:
            ic_lbl = QLabel()
            ic_lbl.setPixmap(brand_pix)
            ic_lbl.setFixedSize(18, 18)
            header.addWidget(ic_lbl)
        self.brand_label = QLabel("TDE" if brand_pix else "◆ TDE")
        self.brand_label.setFont(qfont(10, True))
        self.brand_label.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        header.addWidget(self.brand_label)

        self.hud_label = QLabel("")
        self.hud_label.setFont(qfont(9, True))
        self.hud_label.setStyleSheet(f"color: {FG_HEX};")
        header.addWidget(self.hud_label, 1)

        if self.on_open_s19_tools:
            self.s19_btn = _mini_btn(
                "机制",
                self.on_open_s19_tools,
                tooltip="打开 S19 机制工具箱（史密奇 9 羁绊计算 / 琴女合奏速查 / 全 32 解锁表）",
            )
            header.addWidget(self.s19_btn)
        self.pin_btn = _mini_btn("固定详情", self.toggle_detail_pin, active=False)
        header.addWidget(self.pin_btn)
        if self.on_reset_initial:
            self.reset_btn = _mini_btn(
                "重置",
                self.on_reset_initial,
                tooltip="回到初始状态：退出海克斯/锁阵并清空本局记录（适合进入下一局）",
            )
            header.addWidget(self.reset_btn)
        else:
            self.reset_btn = None
        self.collapse_btn = _mini_btn("▾" if self.collapsed else "—", self.toggle_collapsed)
        header.addWidget(self.collapse_btn)
        self.close_btn = _mini_btn("×", on_close)
        header.addWidget(self.close_btn)
        self.shell_layout.addWidget(self.header_widget)

        self.divider = QFrame()
        self.divider.setFixedHeight(1)
        self.divider.setStyleSheet("background-color: rgba(229, 197, 122, 0.20);")
        self.shell_layout.addWidget(self.divider)

        self.plain_label = QLabel("")
        self.plain_label.setWordWrap(True)
        self.plain_label.setStyleSheet(f"color: {FG_HEX}; font-size: 12px; padding: 4px 2px;")
        self.shell_layout.addWidget(self.plain_label)

        self.structured_container = QWidget()
        self.structured_layout = QVBoxLayout(self.structured_container)
        self.structured_layout.setContentsMargins(0, 2, 0, 0)
        self.structured_layout.setSpacing(6)
        self.structured_container.hide()
        self.shell_layout.addWidget(self.structured_container)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._fire_hover_popup)
        self._pending_hover = None

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._check_hide_popup)

        self.detail_popup = QtDetailPopup(
            self.icon_cache,
            on_enter=self._hide_timer.stop,
            on_leave=self._schedule_hide_popup,
            on_toggle_pin=self.toggle_detail_pin,
            on_lock_comp=self._handle_lock_comp,
            on_pick_augment=self._handle_pick_augment,
            on_exclude_comp=self._handle_exclude_comp,
            on_copy_code=self.on_copy_code,
            opacity=self.opacity,
        )

        sr = _screen_rect_for(self)
        def_x, def_y = _default_overlay_pos(sr)
        raw_x = self.prefs.get("x")
        raw_y = self.prefs.get("y")
        init_x = def_x if raw_x is None else max(sr.left(), min(raw_x, sr.right() - OVERLAY_RICH_WIDTH - 12))
        init_y = def_y if raw_x is None or raw_y is None else max(sr.top(), min(raw_y, sr.bottom() - 120))
        self.setFixedWidth(OVERLAY_TEXT_WIDTH)
        self.move(init_x, init_y)
        self.setWindowOpacity(self.opacity)
        self._handle, self.excluded_from_capture = configure_overlay_win32(self)
        debug.record("overlay.ready", backend="PySide6", excluded_from_capture=self.excluded_from_capture, opacity=self.opacity)

    def _save_prefs(self):
        self.prefs["x"] = max(0, self.x())
        self.prefs["y"] = max(0, self.y())
        self.prefs["opacity"] = self.opacity
        self.prefs["collapsed"] = self.collapsed
        save_overlay_prefs(self.prefs)

    def reset_position(self):
        self.collapsed = False
        self.collapse_btn.setText("—")
        def_x, def_y = _default_overlay_pos(_screen_rect_for(self))
        self.move(def_x, def_y)
        self._apply_collapse_layout()
        self._save_prefs()
        if self.detail_pinned and self.detail_popup.visible and self._active_detail:
            self.detail_popup.show_for(None, self, self._active_detail, self._catalog, pinned=True)

    def set_opacity(self, opacity):
        self.opacity = round(min(1.0, max(0.65, float(opacity))), 2)
        self.setWindowOpacity(self.opacity)
        self.detail_popup.setWindowOpacity(self.opacity)
        self._save_prefs()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.header_widget.geometry().contains(event.position().toPoint()):
            if not self.detail_pinned:
                self._hide_popup_now()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(max(0, pos.x()), max(0, pos.y()))
            if self.detail_pinned and self.detail_popup.visible and self._active_detail:
                self.detail_popup.show_for(None, self, self._active_detail, self._catalog, pinned=True)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_offset is not None:
            self._drag_offset = None
            self._save_prefs()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.header_widget.geometry().contains(event.position().toPoint()):
            self.toggle_collapsed()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _handle_lock_comp(self, comp_id):
        if self.on_lock_comp:
            self.on_lock_comp(comp_id)

    def _handle_pick_augment(self, aug_id, unlocks_comp_id=None):
        if self.on_pick_augment:
            self.on_pick_augment(aug_id, unlocks_comp_id)

    def _handle_exclude_comp(self, comp_id):
        if self.on_exclude_comp:
            self.on_exclude_comp(comp_id)

    def _sync_pin_button(self):
        self.pin_btn.setText("收起详情" if self.detail_pinned else "固定详情")
        self.pin_btn.setProperty("active", "true" if self.detail_pinned else "false")
        self.pin_btn.style().unpolish(self.pin_btn)
        self.pin_btn.style().polish(self.pin_btn)

    def toggle_detail_pin(self):
        self.detail_pinned = not self.detail_pinned
        self._sync_pin_button()
        self._hover_timer.stop()
        self._hide_timer.stop()
        if self.detail_pinned:
            detail = self._active_detail or self._default_detail
            if detail and self.visible:
                self._active_detail = detail
                self.detail_popup.show_for(None, self, detail, self._catalog, pinned=True)
        else:
            self.detail_popup.pinned = False
            self.detail_popup.hide_popup()

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self.collapse_btn.setText("▾" if self.collapsed else "—")
        self._save_prefs()
        self._apply_collapse_layout()

    def _apply_collapse_layout(self):
        if self.collapsed:
            self.divider.hide()
            self.plain_label.hide()
            self.structured_container.hide()
            capsule = (self._last_payload or {}).get("collapsed_text") or (
                f"◆ {self.hud_label.text()}" if self.hud_label.text() else "◆ 云顶定阵"
            )
            self.brand_label.setText(capsule)
            self.hud_label.setText("")
            self.setMinimumWidth(300)
            self.setMaximumWidth(480)
            self.adjustSize()
        else:
            self.brand_label.setText("TDE" if brand_pixmap(18) else "◆ TDE")
            self.divider.show()
            if self.structured_mode:
                self.hud_label.setText((self._last_payload or {}).get("hud_badge", ""))
                self.plain_label.hide()
                self.structured_container.show()
                self.setFixedWidth(OVERLAY_RICH_WIDTH)
            else:
                self.hud_label.setText("")
                self.structured_container.hide()
                self.plain_label.show()
                self.setFixedWidth(OVERLAY_TEXT_WIDTH)
            self.adjustSize()

    def _card_hover(self, card, detail, entered):
        if entered:
            self._hide_timer.stop()
            self._hovered_card = card
            self._active_detail = detail
            self._pending_hover = (card, detail)
            self._hover_timer.start(0 if (self.detail_popup.visible or self.detail_pinned) else 110)
        else:
            self._schedule_hide_popup()

    def _fire_hover_popup(self):
        if not self._pending_hover or not self.visible:
            return
        card, detail = self._pending_hover
        if not self.detail_pinned and self._hovered_card is not card:
            return
        self._active_detail = detail
        self.detail_popup.show_for(card, self, detail, self._catalog, pinned=self.detail_pinned)

    def _schedule_hide_popup(self):
        if not self.detail_pinned:
            self._hide_timer.start(190)

    def _check_hide_popup(self):
        if self.detail_pinned:
            return
        pos = QCursor.pos()
        if self.detail_popup.visible and self.detail_popup.frameGeometry().adjusted(-6, -6, 6, 6).contains(pos):
            return
        if self._hovered_card is not None:
            try:
                rect = QRect(self._hovered_card.mapToGlobal(QPoint(0, 0)), self._hovered_card.size())
                if rect.adjusted(-3, -3, 3, 3).contains(pos):
                    return
            except RuntimeError:
                pass
        self._hide_popup_now()

    def _hide_popup_now(self):
        self._hover_timer.stop()
        self._hide_timer.stop()
        self._hovered_card = None
        self.detail_popup.hide_popup()

    def _set_visible(self, show):
        if show != self.visible:
            if show:
                show_overlay_noactivate(self)
                if self.detail_pinned:
                    detail = self._active_detail or self._default_detail
                    if detail:
                        self.detail_popup.show_for(None, self, detail, self._catalog, pinned=True)
            else:
                self._hide_popup_now()
                self.hide()
            self.visible = show
            debug.record("overlay.shown" if show else "overlay.hidden")

    def update(self, text, show):
        self._last_payload = None
        self._default_detail = None
        self._active_detail = None
        self.structured_mode = False
        self.structured_signature = None
        if self.detail_pinned or self.detail_popup.visible:
            self.detail_pinned = False
            self.pin_btn.setText("固定详情")
            self.pin_btn.setProperty("active", "false")
            self.pin_btn.style().unpolish(self.pin_btn)
            self.pin_btn.style().polish(self.pin_btn)
            self._hide_popup_now()
        if text != self.text:
            self.text = text
            self.plain_label.setText(text)
            self._apply_collapse_layout()
        self._set_visible(show)

    def _add_comp_card(self, item, rank):
        sera_hl = item.get("seraphine_highlight")
        card_tone = sera_hl["tone"] if sera_hl else None
        card = GlassCard(radius=11, active=(rank == 1 or bool(item.get("is_target"))), tone=card_tone)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(5)
        rk = QLabel(f"#{rank}")
        rk.setFont(qfont(10, True))
        rk_color = "#FF7A7A" if card_tone == "red" else (GOLD_BRIGHT_HEX if (rank == 1 or card_tone == "gold") else MUTED_HEX)
        rk.setStyleSheet(f"color: {rk_color};")
        top.addWidget(rk)
        nm = QLabel(item["name"])
        nm.setFont(qfont(10, True))
        nm.setStyleSheet(f"color: {FG_HEX};")
        top.addWidget(nm, 1)
        tag_text = f"{item['fit_pct']}%" + (f" · {item['pace_badge']}" if item.get("pace_badge") else "")
        top.addWidget(pill_badge(
            tag_text,
            color=GOLD_BRIGHT_HEX if rank == 1 else FG_SOFT_HEX,
            bg="rgba(229, 197, 122, 0.18)" if rank == 1 else "rgba(255, 255, 255, 0.07)",
            border="rgba(229, 197, 122, 0.40)" if rank == 1 else "rgba(255, 255, 255, 0.12)",
        ))
        if self.on_exclude_comp and item.get("id"):
            top.addWidget(_mini_btn(
                "避",
                lambda _=False, cid=item["id"]: self._handle_exclude_comp(cid),
                tooltip="有同行：排除此阵容，立即重排备选转阵",
            ))
        cl.addLayout(top)

        if item.get("special_badge"):
            sp = QLabel("⚠ " + item["special_badge"])
            sp.setStyleSheet(f"color: {WARN_HEX}; font-size: 10px; font-weight: 700;")
            cl.addWidget(sp)

        if sera_hl:
            is_red = sera_hl["tone"] == "red"
            sh = QLabel(sera_hl["label"])
            sh.setWordWrap(True)
            if is_red:
                sh.setStyleSheet(
                    "background: rgba(255, 76, 76, 0.24); color: #FFB3B3; "
                    "border: 1px solid rgba(255, 96, 96, 0.72); border-radius: 6px; "
                    "padding: 3px 7px; font-size: 10.5px; font-weight: 700;"
                )
            else:
                sh.setStyleSheet(
                    f"background: rgba(245, 220, 155, 0.18); color: {GOLD_BRIGHT_HEX}; "
                    "border: 1px solid rgba(245, 220, 155, 0.58); border-radius: 6px; "
                    "padding: 3px 7px; font-size: 10.5px; font-weight: 700;"
                )
            cl.addWidget(sh)

        body = QHBoxLayout()
        body.setSpacing(5)
        targets = set(item.get("three_star_ids") or [])
        for unit in (item.get("key_units") or [])[:5]:
            body.addWidget(ChampionPortrait(unit, self.icon_cache, size=36, is_star=unit["id"] in targets))
        body.addStretch(1)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        if item.get("sub_top"):
            st = QLabel(item["sub_top"])
            st.setAlignment(Qt.AlignmentFlag.AlignRight)
            st.setStyleSheet(
                f"color: {SUCCESS_HEX if item.get('sub_top_highlight') else GOLD_BRIGHT_HEX}; "
                "font-size: 11px; font-weight: 700;"
            )
            meta.addWidget(st)
        if item.get("sub_bottom"):
            sb = QLabel(item["sub_bottom"])
            sb.setAlignment(Qt.AlignmentFlag.AlignRight)
            sb.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
            meta.addWidget(sb)
        body.addLayout(meta)
        cl.addLayout(body)

        detail = item.get("detail")
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
            card.clicked.connect(lambda c=card, d=detail: self._card_hover(c, d, True))
        self.structured_layout.addWidget(card)

    def _add_locked_card(self, payload):
        sera_hl = payload.get("seraphine_highlight")
        card_tone = sera_hl["tone"] if sera_hl else None
        card = GlassCard(radius=11, active=True, tone=card_tone)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 9)
        cl.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(5)
        nm = QLabel("★ " + payload["name"])
        nm.setFont(qfont(10, True))
        nm.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        top.addWidget(nm, 1)
        if payload.get("pace_badge"):
            top.addWidget(pill_badge(payload["pace_badge"]))
        if self.on_toggle_list:
            top.addWidget(_mini_btn("看推荐", lambda: self.on_toggle_list(True)))
        if self.on_lock_comp:
            top.addWidget(_mini_btn("解锁", lambda: self._handle_lock_comp(None)))
        cl.addLayout(top)

        roster = payload.get("roster") or []
        has_board = bool(payload.get("has_board_evidence"))
        in_combat = bool(payload.get("in_combat"))
        if roster:
            grid = QGridLayout()
            grid.setHorizontalSpacing(5)
            grid.setVerticalSpacing(5)
            for idx, unit in enumerate(roster[:10]):
                r, c = divmod(idx, 5)
                in_shop = bool(unit.get("in_shop"))
                owned = bool(unit.get("owned"))
                # Only dim unowned roster portraits during preparation phase, never during combat.
                dim = has_board and (not in_combat) and not owned and not in_shop
                grid.addWidget(
                    ChampionPortrait(
                        unit, self.icon_cache, size=40,
                        is_star=bool(unit.get("is_three_star")),
                        owned=owned, in_shop=in_shop, dim=dim, show_name=True,
                    ),
                    r, c, Qt.AlignmentFlag.AlignCenter,
                )
            cl.addLayout(grid)

        if payload.get("shop_line"):
            lbl = QLabel("● " + payload["shop_line"])
            lbl.setStyleSheet(f"background: {SUCCESS_BG}; color: {SUCCESS_HEX}; border-radius: 7px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
            cl.addWidget(lbl)
        if payload.get("craft_line"):
            lbl = QLabel("◆ " + payload["craft_line"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"background: rgba(229, 197, 122, 0.14); color: {SUCCESS_HEX}; border-radius: 7px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
            cl.addWidget(lbl)
        elif payload.get("slam_line"):
            lbl = QLabel("◆ " + payload["slam_line"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"background: rgba(72, 199, 142, 0.12); color: {SUCCESS_HEX}; border-radius: 7px; padding: 3px 8px; font-size: 10px; font-weight: 700;")
            cl.addWidget(lbl)
        if payload.get("carousel_line"):
            lbl = QLabel(payload["carousel_line"])
            lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
            cl.addWidget(lbl)
        if payload.get("missing_gear_line"):
            lbl = QLabel(payload["missing_gear_line"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
            cl.addWidget(lbl)
        if sera_hl:
            is_red = sera_hl["tone"] == "red"
            sa = QLabel(sera_hl["label"])
            sa.setWordWrap(True)
            if is_red:
                sa.setStyleSheet(
                    "background: rgba(255, 76, 76, 0.24); color: #FFB3B3; "
                    "border: 1px solid rgba(255, 96, 96, 0.75); border-radius: 7px; "
                    "padding: 4px 8px; font-size: 11px; font-weight: 700;"
                )
            else:
                sa.setStyleSheet(
                    f"background: rgba(245, 220, 155, 0.18); color: {GOLD_BRIGHT_HEX}; "
                    "border: 1px solid rgba(245, 220, 155, 0.60); border-radius: 7px; "
                    "padding: 4px 8px; font-size: 11px; font-weight: 700;"
                )
            cl.addWidget(sa)
        if payload.get("tempo_compact"):
            tl = QLabel("运营：" + payload["tempo_compact"])
            tl.setWordWrap(True)
            tl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10.5px; font-weight: 600;")
            cl.addWidget(tl)
        if payload.get("pacing_hint") and payload["pacing_hint"] != payload.get("seraphine_alert"):
            lbl = QLabel("节奏：" + payload["pacing_hint"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"background: rgba(255, 255, 255, 0.045); color: {FG_SOFT_HEX}; border-radius: 7px; padding: 4px 8px; font-size: 11px;")
            cl.addWidget(lbl)

        detail = payload.get("detail")
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
            card.clicked.connect(lambda c=card, d=detail: self._card_hover(c, d, True))
        self.structured_layout.addWidget(card)

    def _add_augment_card(self, item, rank):
        card = GlassCard(radius=11, active=(rank == 1 or bool(item.get("is_owned"))))
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        prefix = "✓ 已选" if item.get("is_owned") else ("★ 首选" if rank == 1 else f"#{rank}")
        pr = QLabel(prefix)
        pr.setFont(qfont(9, True))
        pr.setStyleSheet(f"color: {SUCCESS_HEX if item.get('is_owned') else (GOLD_BRIGHT_HEX if rank == 1 else MUTED_HEX)};")
        top.addWidget(pr)
        nm = QLabel(item["name"])
        nm.setFont(qfont(10, True))
        nm.setStyleSheet(f"color: {FG_HEX};")
        top.addWidget(nm, 1)
        top.addWidget(pill_badge(item["tags"]))
        cl.addLayout(top)
        if item.get("unlocks"):
            ul = QLabel(item["unlocks"])
            ul.setStyleSheet(f"color: {WARN_HEX}; font-size: 10px; font-weight: 700;")
            cl.addWidget(ul)
        detail = item.get("detail")
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
        if item.get("id") and self.on_pick_augment:
            card.clicked.connect(lambda aid=item["id"], ucid=item.get("unlocks_comp_id"): self._handle_pick_augment(aid, ucid))
        self.structured_layout.addWidget(card)

    def _find_updated_detail(self, payload):
        if not self._active_detail:
            return payload.get("default_detail")
        if payload.get("mode") == "locked":
            return payload.get("detail")
        kind = self._active_detail.get("kind")
        if kind == "comp" and payload.get("mode") == "comps":
            cid = self._active_detail.get("comp_id")
            for item in payload.get("items", []):
                if item.get("id") == cid:
                    return item.get("detail")
        if kind == "augment" and payload.get("mode") == "augments":
            aid = self._active_detail.get("augment_id")
            for item in payload.get("items", []):
                if item.get("id") == aid:
                    return item.get("detail")
        return payload.get("default_detail")

    def update_structured(self, payload, show, catalog=None):
        self._catalog = catalog
        self._last_payload = payload
        self._default_detail = payload.get("default_detail")
        self.icon_cache.sync(catalog)
        self.structured_mode = True
        self.text = None
        signature = payload.get("signature")
        if signature != self.structured_signature:
            if not self.detail_pinned:
                self._hide_popup_now()
            self.structured_signature = signature
            _clear_layout(self.structured_layout)
            mode = payload.get("mode", "comps")
            if mode == "augments":
                aug_bar = QHBoxLayout()
                aug_bar.setSpacing(6)
                tl = QLabel(payload.get("target_line") or "海克斯三选一推荐")
                tl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
                aug_bar.addWidget(tl, 1)
                if self.on_exit_augment:
                    aug_bar.addWidget(_mini_btn("← 返回阵容", self.on_exit_augment, active=True, tooltip="退出海克斯界面，回到当前盘面阵容推荐"))
                self.structured_layout.addLayout(aug_bar)
                for idx, item in enumerate(payload.get("items", [])[:3], 1):
                    self._add_augment_card(item, idx)
            elif mode == "locked":
                self._add_locked_card(payload)
                if payload.get("owned_aug_line"):
                    al = QLabel(payload["owned_aug_line"])
                    al.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    self.structured_layout.addWidget(al)
            else:
                if payload.get("has_target") and self.on_toggle_list:
                    bar = QHBoxLayout()
                    lbl = QLabel("当前预览 Top 3 推荐")
                    lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    bar.addWidget(lbl, 1)
                    bar.addWidget(_mini_btn("返回锁阵专注", lambda: self.on_toggle_list(False), active=True))
                    self.structured_layout.addLayout(bar)
                items = payload.get("items", [])
                if not items:
                    empty = QLabel("等待识别更多盘面线索…")
                    empty.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px; padding: 10px 0;")
                    self.structured_layout.addWidget(empty)
                else:
                    for idx, item in enumerate(items[:3], 1):
                        self._add_comp_card(item, idx)
                if payload.get("excluded_count") and self.on_clear_excluded:
                    ex_bar = QHBoxLayout()
                    el = QLabel(f"已避开 {payload['excluded_count']} 套同行阵容")
                    el.setStyleSheet(f"color: {WARN_HEX}; font-size: 10px; font-weight: 700;")
                    ex_bar.addWidget(el, 1)
                    ex_bar.addWidget(_mini_btn("全部恢复", self.on_clear_excluded))
                    self.structured_layout.addLayout(ex_bar)
                if payload.get("craft_line"):
                    cl = QLabel("◆ " + payload["craft_line"])
                    cl.setWordWrap(True)
                    cl.setStyleSheet(f"background: {SUCCESS_BG}; color: {SUCCESS_HEX}; border-radius: 8px; padding: 4px 8px; font-size: 11px; font-weight: 700;")
                    self.structured_layout.addWidget(cl)
                if payload.get("slam_line"):
                    sl = QLabel("◆ " + payload["slam_line"])
                    sl.setWordWrap(True)
                    sl.setStyleSheet(f"background: rgba(72, 199, 142, 0.11); color: {SUCCESS_HEX}; border-radius: 8px; padding: 3px 8px; font-size: 10px; font-weight: 700;")
                    self.structured_layout.addWidget(sl)
                if payload.get("carousel_line"):
                    cr = QLabel(payload["carousel_line"])
                    cr.setStyleSheet(f"background: rgba(255, 255, 255, 0.045); color: {GOLD_BRIGHT_HEX}; border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
                    self.structured_layout.addWidget(cr)
                if payload.get("shop_line"):
                    sh = QLabel(payload["shop_line"])
                    sh.setStyleSheet(f"background: {SUCCESS_BG}; color: {SUCCESS_HEX}; border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
                    self.structured_layout.addWidget(sh)
                if payload.get("owned_aug_line"):
                    al = QLabel(payload["owned_aug_line"])
                    al.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    self.structured_layout.addWidget(al)
            if payload.get("footer"):
                ft = QLabel(payload["footer"])
                ft.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                self.structured_layout.addWidget(ft)
            self._apply_collapse_layout()
            if self.detail_pinned and show:
                refreshed = self._find_updated_detail(payload)
                if refreshed:
                    self._active_detail = refreshed
                    self.detail_popup.show_for(None, self, refreshed, self._catalog, pinned=True)
        self._set_visible(show)

    def hide_overlay(self):
        self._set_visible(False)

    def close_overlay(self):
        self.detail_pinned = False
        self._hide_popup_now()
        self.detail_popup.close()
        self.close()
