"""Scheme B Frosted Glass in-game overlay and non-activating hover/pinned detail popup."""
import re
import time
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout,
    QScrollArea, QVBoxLayout, QWidget,
)
from .localized import QLabel, QPushButton

from .. import diagnostics as debug
from ..overlay_model import (
    DEFAULT_OVERLAY_PREFS,
    OVERLAY_SCALE_MAX,
    OVERLAY_SCALE_MIN,
    clamp_overlay_scale,
    load_overlay_prefs,
    save_overlay_prefs,
)
from .theme import (
    BG_HEX, FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_DIM_HEX, GOLD_HEX, MUTED_HEX,
    SURFACE_HEX, SUCCESS_BG, SUCCESS_HEX, WARN_BG, WARN_HEX, Win32FastDrag,
    brand_pixmap, configure_overlay_win32, qfont, show_overlay_noactivate,
)
from .widgets import (
    ChampionPortrait, GlassCard, GlassSurface, HexBoardWidget,
    PinnedRecipeTooltip, QtIconCache, SegmentedSwitch,
    bind_item_recipe_tooltip, format_item_recipe_tooltip, pill_badge,
)


OVERLAY_TEXT_WIDTH = 320
OVERLAY_RICH_WIDTH = 416
COMPACT_ADVICE_WIDTH = 296
COMPACT_ADVICE_SHORT_BODY_HEIGHT = 132
DETAIL_POPUP_WIDTH = 404

OVERLAY_FONT_SCALES = {
    "normal": 1.0,
    "large": 1.18,
    "xlarge": 1.35,
}
_FONT_PX_RE = re.compile(r"(font-size\s*:\s*)(\d+(?:\.\d+)?)(px)", re.I)


class _TrackSlideSwitch(QFrame):
    """Compact horizontal sliding capsule toggle for 物 (AD/Zeri) | 法 (AP/TF) Sona track."""

    def __init__(self, active_track: str, on_select, *, scale: float = 1.0, parent=None):
        super().__init__(parent)
        self._value = "ad" if active_track == "ad" else "ap"
        self._on_select = on_select
        self._drag_start_x = None
        sc = max(0.75, min(1.80, float(scale or 1.0)))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(max(20, round(22 * sc)))
        self.setFixedWidth(max(48, round(58 * sc)))
        rad = max(9, round(11 * sc))
        self.setToolTip(
            "左右滑动或点击切换前期过渡方向：\n"
            "• 物 = 物理过渡（前期物理装打工 → 9级泽丽+史密奇 → 10级琴女泽丽）\n"
            "• 法 = 法系过渡（前期法装打工 → 9级泽丽+史密奇 → 10级琴女泽丽）"
        )
        self.setStyleSheet(
            f"_TrackSlideSwitch {{ background: rgba(14, 17, 24, 0.90); "
            f"border: 1px solid rgba(229, 197, 122, 0.52); border-radius: {rad}px; }}"
            "_TrackSlideSwitch:hover { border-color: rgba(244, 217, 152, 0.92); }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(0)
        self._lbl_ad = QLabel("物")
        self._lbl_ap = QLabel("法")
        for lbl in (self._lbl_ad, self._lbl_ap):
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lay.addWidget(lbl, 1)
        self._refresh_visuals()

    def _refresh_visuals(self):
        ad_on = (self._value == "ad")
        thumb_on = (
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #F3D998,stop:1 #C9A14A); "
            "color: #16181F; border-radius: 8px; font-size: 10.5px; font-weight: 800; border: none;"
        )
        thumb_off = (
            f"background: transparent; color: {MUTED_HEX}; "
            "border-radius: 8px; font-size: 10px; font-weight: 600; border: none;"
        )
        self._lbl_ad.setStyleSheet(thumb_on if ad_on else thumb_off)
        self._lbl_ap.setStyleSheet(thumb_on if not ad_on else thumb_off)

    def _commit(self, nxt: str):
        if nxt not in ("ad", "ap"):
            return
        if nxt != self._value:
            self._value = nxt
            self._refresh_visuals()
            if self._on_select:
                self._on_select(nxt)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = event.position().x()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start_x is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dx = event.position().x() - self._drag_start_x
            if abs(dx) >= 8:
                self._commit("ap" if dx > 0 else "ad")
                self._drag_start_x = event.position().x()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start_x is not None:
            x = event.position().x()
            dx = x - self._drag_start_x
            self._drag_start_x = None
            if abs(dx) >= 8:
                self._commit("ap" if dx > 0 else "ad")
            else:
                clicked = "ad" if x < (self.width() / 2.0) else "ap"
                # Clicking the inactive side switches to it; clicking the active side toggles for quick 1-click flip
                self._commit(clicked if clicked != self._value else ("ap" if self._value == "ad" else "ad"))
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _font_scale_factor(mode: str | None) -> float:
    return OVERLAY_FONT_SCALES.get(str(mode or "normal").strip().lower(), 1.0)


def _apply_font_scale_recursive(root: QWidget | None, scale: float) -> None:
    """Scale inline QSS font-size (px) and QFont point sizes cleanly without compounding."""
    if root is None:
        return
    factor = max(0.70, min(2.20, float(scale or 1.0)))
    widgets = [root, *root.findChildren(QWidget)]
    for w in widgets:
        qss = w.styleSheet() or ""
        base_qss = getattr(w, "_tde_base_qss", None)
        if base_qss is None and "font-size" in qss.lower():
            base_qss = qss
            setattr(w, "_tde_base_qss", base_qss)
        if base_qss is not None:
            if abs(factor - 1.0) < 0.01:
                if qss != base_qss:
                    w.setStyleSheet(base_qss)
            else:
                scaled_qss = _FONT_PX_RE.sub(
                    lambda m: f"{m.group(1)}{round(float(m.group(2)) * factor, 1):g}{m.group(3)}",
                    base_qss,
                )
                if qss != scaled_qss:
                    w.setStyleSheet(scaled_qss)
        elif isinstance(w, (QLabel, QPushButton)):
            base_pt = getattr(w, "_tde_base_pt", None)
            if base_pt is None:
                pt = w.font().pointSizeF()
                if pt > 0:
                    base_pt = pt
                    setattr(w, "_tde_base_pt", base_pt)
            if base_pt is not None:
                target_pt = round(base_pt * factor, 1)
                f = w.font()
                if abs(f.pointSizeF() - target_pt) >= 0.05:
                    f.setPointSizeF(target_pt)
                    w.setFont(f)


def _show_layout_widgets(layout):
    """Deeply polish, show, and activate every widget & nested widget layout (e.g. inside GlassCard) before measuring."""
    for i in range(layout.count()):
        it = layout.itemAt(i)
        if it is None:
            continue
        w = it.widget()
        if w is not None:
            w.ensurePolished()
            child_lay = w.layout()
            if child_lay is not None:
                _show_layout_widgets(child_lay)
                child_lay.invalidate()
                child_lay.activate()
            if w.isHidden():
                w.show()
        elif it.layout() is not None:
            sub = it.layout()
            _show_layout_widgets(sub)
            sub.invalidate()
            sub.activate()


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _screen_rect_for(widget, point=None):
    pos = widget.frameGeometry().center() if point is None else point
    screen = QApplication.screenAt(pos) or widget.screen() or QApplication.primaryScreen()
    return screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)


def _compact_screen_rect_for(widget, point=None):
    """Compact in-game panels may cover the taskbar reserve while the game is fullscreen."""
    pos = widget.frameGeometry().center() if point is None else point
    screen = QApplication.screenAt(pos) or widget.screen() or QApplication.primaryScreen()
    return screen.geometry() if screen else QRect(0, 0, 1920, 1080)


def _default_overlay_pos(sr: QRect) -> tuple[int, int]:
    """Place overlay near top-right leaving room on its right for DetailPopup so expanding never covers the board."""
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


class _ToggleableItemIcon(QLabel):
    """Clickable 24x24 core item icon supporting 1-click manual owned/unowned correction."""

    def __init__(self, pixmap, item_id, owned=False, on_toggle=None, tooltip="", parent=None):
        super().__init__(parent)
        self._item_id = item_id
        self._on_toggle = on_toggle
        self.setFixedSize(24, 24)
        self.setToolTip(tooltip)
        if on_toggle and item_id:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        if owned and pixmap is not None:
            marked = QPixmap(pixmap)
            p = QPainter(marked)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(0, 0, marked.width(), marked.height(), QColor(6, 12, 16, 125))
            p.setBrush(QColor(46, 184, 122, 235))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(marked.width() - 12, marked.height() - 12, 11, 11)
            p.setPen(QColor(255, 255, 255))
            f = QFont("Microsoft YaHei UI", 7)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRect(marked.width() - 12, marked.height() - 12, 11, 11), Qt.AlignmentFlag.AlignCenter, "✓")
            p.end()
            self.setPixmap(marked)
        elif pixmap is not None:
            self.setPixmap(pixmap)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_toggle and self._item_id:
            self._on_toggle(self._item_id)
            event.accept()
            return
        super().mousePressEvent(event)


class _BoughtUnitChip(QFrame):
    """Stage 1 bench-tracked champion chip: left-click +1, right-click -1 (for sold cards)."""

    def __init__(self, unit_id, name, count, pixmap, on_adjust=None, parent=None):
        super().__init__(parent)
        self._unit_id = unit_id
        self._on_adjust = on_adjust
        self.setStyleSheet(
            "QFrame { background: rgba(229, 197, 122, 0.12); border: 1px solid rgba(229, 197, 122, 0.38); "
            "border-radius: 6px; }"
        )
        if on_adjust:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{name} ×{count}（左键 +1 · 右键 -1 纠偏卖牌）")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 1, 5, 1)
        lay.setSpacing(3)
        if pixmap:
            ic = QLabel()
            ic.setPixmap(pixmap)
            ic.setFixedSize(16, 16)
            ic.setStyleSheet("border: none; background: transparent;")
            lay.addWidget(ic)
        lbl = QLabel(f"{name}×{count}" if not pixmap else f"×{count}")
        lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10px; font-weight: 700; border: none; background: transparent;")
        lay.addWidget(lbl)

    def mousePressEvent(self, event):
        if self._on_adjust and self._unit_id:
            if event.button() == Qt.MouseButton.RightButton:
                self._on_adjust(self._unit_id, -1)
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton:
                self._on_adjust(self._unit_id, 1)
                event.accept()
                return
        super().mousePressEvent(event)


class _OverlayResizeGrip(QWidget):
    """Subtle bottom-right corner handle for free drag-resizing the overlay (double-click resets 100%)."""

    def __init__(self, parent, *, on_press=None, on_move=None, on_release=None, on_double_click=None):
        super().__init__(parent)
        self._on_press = on_press
        self._on_move = on_move
        self._on_release = on_release
        self._on_double_click = on_double_click
        self._hovered = False
        self._active = False
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setToolTip("按住拖拽自由缩放悬浮窗大小（75% ~ 160%）· 双击恢复 100%")

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        alpha = 240 if (self._hovered or self._active) else 155
        pen = QPen(QColor(229, 197, 122, alpha))
        pen.setWidthF(1.45)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(6, 15, 15, 6)
        p.drawLine(10, 15, 15, 10)
        p.drawLine(14, 15, 15, 14)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._active = True
            self.update()
            if self._on_press:
                self._on_press(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._active and (event.buttons() & Qt.MouseButton.LeftButton):
            if self._on_move:
                self._on_move(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._active:
            self._active = False
            self.update()
            if self._on_release:
                self._on_release(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_double_click:
            self._on_double_click()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class QtDetailPopup(QWidget):
    """Frosted-glass non-activating detail popup with 4x7 hex board, early transition & team code."""

    def __init__(self, icon_cache, *, on_enter=None, on_leave=None, on_toggle_pin=None,
                 on_lock_comp=None, on_pick_augment=None, on_exclude_comp=None,
                 on_copy_code=None, on_toggle_owned_item=None, opacity=0.94, compat_mode=False,
                 font_scale="normal", overlay_scale=1.0):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.compat_mode = bool(compat_mode)
        if not self.compat_mode:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        else:
            self.setAutoFillBackground(True)
            pal = self.palette()
            pal.setColor(QPalette.ColorRole.Window, QColor(BG_HEX))
            self.setPalette(pal)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.icon_cache = icon_cache
        self.on_enter = on_enter
        self.on_leave = on_leave
        self.on_toggle_pin = on_toggle_pin
        self.on_lock_comp = on_lock_comp
        self.on_pick_augment = on_pick_augment
        self.on_exclude_comp = on_exclude_comp
        self.on_copy_code = on_copy_code
        self.on_toggle_owned_item = on_toggle_owned_item
        self.pinned = False
        self.visible = False
        self.current_key = None
        self._board_tab_override = {}
        self._last_render_args = None
        self.font_scale_mode = str(font_scale or "normal").strip().lower()
        self._font_scale = _font_scale_factor(self.font_scale_mode)
        self.overlay_scale = clamp_overlay_scale(overlay_scale)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.shell = GlassSurface(
            self,
            radius=0 if self.compat_mode else 14,
            alpha=255 if self.compat_mode else 250,
            border_alpha=185 if self.compat_mode else 155,
        )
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

        self.setFixedWidth(self._popup_width())
        if not self.compat_mode:
            self.setWindowOpacity(opacity)
        self._handle, self.excluded_from_capture = configure_overlay_win32(self)

    def _effective_font_scale(self) -> float:
        return round(self._font_scale * self.overlay_scale, 3)

    def _portrait_px(self, base: int) -> int:
        return max(24, min(58, round(base * self.overlay_scale)))

    def _popup_width(self) -> int:
        return round(DETAIL_POPUP_WIDTH * (1.0 + (self._font_scale - 1.0) * 0.65) * self.overlay_scale)

    def set_font_scale(self, mode: str) -> None:
        self.font_scale_mode = str(mode or "normal").strip().lower()
        self._font_scale = _font_scale_factor(self.font_scale_mode)
        self.setFixedWidth(self._popup_width())
        self.current_key = None
        if self.visible and self._last_render_args:
            anchor, overlay_win, detail, catalog, pinned = self._last_render_args
            self.show_for(anchor, overlay_win, detail, catalog, pinned=pinned)

    def set_overlay_scale(self, scale: float) -> None:
        self.overlay_scale = clamp_overlay_scale(scale)
        self.setFixedWidth(self._popup_width())
        self.current_key = None
        if self.visible and self._last_render_args:
            anchor, overlay_win, detail, catalog, pinned = self._last_render_args
            self.show_for(anchor, overlay_win, detail, catalog, pinned=pinned)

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

    def _render_early_board(self, parent_layout, early_board, phase="early"):
        is_mid = (phase == "mid") and bool(early_board.get("mid_cells") or early_board.get("mid_units"))
        phase_title = (
            early_board.get("mid_phase_title") or "6级中期过渡（3 阶段）"
            if is_mid
            else early_board.get("early_phase_title") or "4级前期过渡（2 阶段）"
        )
        src_hint = early_board.get("source_label") or ""
        lbl = QLabel(f"{phase_title} · {src_hint}" if src_hint else phase_title)
        lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
        parent_layout.addWidget(lbl)

        card = GlassCard(radius=10, clickable=False)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(9, 8, 9, 8)
        cl.setSpacing(6)

        cells = early_board.get("mid_cells" if is_mid else "early_cells") or []
        units = early_board.get("mid_units" if is_mid else "early_units") or []
        if cells:
            cl.addWidget(HexBoardWidget(cells, self.icon_cache, height=136))
        elif units:
            prow = QHBoxLayout()
            prow.setSpacing(6)
            for u in units[:6]:
                prow.addWidget(ChampionPortrait(
                    u, self.icon_cache, size=36,
                    is_star=(u.get("stars") == 3), show_name=True,
                ))
            prow.addStretch(1)
            cl.addLayout(prow)

        traits = early_board.get("mid_traits" if is_mid else "early_traits") or []
        if traits:
            trow = QHBoxLayout()
            trow.setSpacing(5)
            tl = QLabel("激活羁绊")
            tl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
            trow.addWidget(tl)
            for tr in traits[:4]:
                trow.addWidget(pill_badge(tr))
            trow.addStretch(1)
            cl.addLayout(trow)

        transfers = early_board.get("holder_transfers") or []
        if transfers:
            for tr in transfers[:2]:
                hrow = QHBoxLayout()
                hrow.setSpacing(5)
                hl = QLabel("装 · " + tr["text"])
                hl.setWordWrap(True)
                hl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10.5px; font-weight: 700;")
                hrow.addWidget(hl, 1)
                for it in (tr.get("items") or [])[:3]:
                    pix = self.icon_cache.get(it["id"], 20, item=True, radius=4)
                    if pix:
                        ic = QLabel()
                        ic.setPixmap(pix)
                        ic.setFixedSize(20, 20)
                        ic.setToolTip(it["name"])
                        hrow.addWidget(ic)
                cl.addLayout(hrow)
        else:
            for h in (early_board.get("item_holders") or [])[:2]:
                hrow = QHBoxLayout()
                hrow.setSpacing(6)
                hl = QLabel(f"打工 · {h['name']}")
                hl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
                hrow.addWidget(hl)
                for it in h["items"][:3]:
                    pix = self.icon_cache.get(it["id"], 20, item=True, radius=4)
                    if pix:
                        ic = QLabel()
                        ic.setPixmap(pix)
                        ic.setFixedSize(20, 20)
                        ic.setToolTip(it["name"])
                        hrow.addWidget(ic)
                hrow.addStretch(1)
                cl.addLayout(hrow)

        stage_tip = early_board.get("stage3_tip" if is_mid else "stage2_tip") or ""
        if stage_tip:
            st = QLabel(("3阶段：" if is_mid else "2阶段：") + stage_tip)
            st.setWordWrap(True)
            st.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 10px;")
            cl.addWidget(st)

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
            tc = str(detail["team_code"])
            copy_tip = (
                "复制金铲铲原生阵容码（游戏内「阵容 → 新建阵容 → 导入代码」粘贴导入）"
                if tc.startswith("【阵容码】")
                else "复制游戏内小队规划器阵容码 (Ctrl+V 导入)"
            )
            copy_btn = _mini_btn("复制码", lambda: None, tooltip=copy_tip)
            copy_btn.clicked.connect(
                lambda _=False, c=detail["team_code"], n=detail["name"], b=copy_btn: self._copy_code_clicked(c, n, b)
            )
            top.addWidget(copy_btn)
        elif detail.get("is_jcc"):
            no_code_btn = _mini_btn(
                "暂无铲铲码",
                lambda: None,
                tooltip="上游数据源暂未提供该阵容的金铲铲云端阵容码，可切「DataTFT 攻略榜」查看或照下方站位配装抄阵",
            )
            no_code_btn.setEnabled(False)
            top.addWidget(no_code_btn)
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
        reforge = detail.get("reforge_line")
        if craftable or slams or carousel or reforge:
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
            if reforge:
                rf = QLabel("↻ " + reforge)
                rf.setWordWrap(True)
                rf.setStyleSheet("color: #5CC8FF; font-size: 10.5px; font-weight: 700;")
                bl.addWidget(rf)
            self.body_layout.addWidget(box)

        # Board view: 4-Lv Early / 6-Lv Mid / Final 4x7 Hex Board 3-tab switcher!
        mini_board = detail.get("mini_board")
        early_board = detail.get("early_board")
        comp_id = detail.get("comp_id")
        has_final = bool(mini_board and mini_board.get("cells"))
        has_early = bool(early_board and (early_board.get("early_cells") or early_board.get("early_units")))
        has_mid = bool(early_board and (early_board.get("mid_cells") or early_board.get("mid_units")))

        tab_opts = {}
        if has_early:
            tab_opts["early"] = (early_board or {}).get("early_tab_label") or "4级前期"
        if has_mid:
            tab_opts["mid"] = (early_board or {}).get("mid_tab_label") or "6级中期"
        if has_final:
            tab_opts["final"] = "最终大成"

        active_tab = self._board_tab_override.get(comp_id, detail.get("default_board_tab", "final"))
        if active_tab not in tab_opts:
            active_tab = "final" if "final" in tab_opts else (next(iter(tab_opts), "final"))

        if len(tab_opts) >= 2:
            tab_row = QHBoxLayout()
            sw = SegmentedSwitch(tab_opts, active_tab)
            sw.changed.connect(lambda t, cid=comp_id: self._switch_board_tab(cid, t))
            tab_row.addWidget(sw)
            tab_row.addStretch(1)
            self.body_layout.addLayout(tab_row)

        if active_tab in ("early", "mid") and early_board:
            self._render_early_board(self.body_layout, early_board, phase=active_tab)
        elif has_final:
            lbl = QLabel(mini_board.get("source_label", "站位示例 · 上方朝向敌方"))
            lbl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(lbl)
            self.body_layout.addWidget(HexBoardWidget(mini_board["cells"], self.icon_cache, height=150))

        # Core Gear (compact 3-icon rows + alternative substitutes; click icon to toggle owned/unowned)
        gear = detail.get("gear") or []
        if gear:
            lbl = QLabel("核心三神装（含平替 · 点击图标标已有/未有）" if self.on_toggle_owned_item else "核心三神装（含平替）")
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
                for item in group.get("items", [])[:3]:
                    pix = self.icon_cache.get(item.get("id"), 24, item=True, radius=5)
                    if pix:
                        recipe = item.get("recipe")
                        core_note = item.get("core_note")
                        is_owned_it = bool(item.get("owned"))
                        slot_alts = [
                            (a["name"] + "(次选)" if a.get("degraded") else a["name"])
                            for a in alts[:3] if a.get("replaces_id") == item.get("id")
                        ]
                        extras = []
                        if core_note:
                            extras.append(core_note)
                        if slot_alts:
                            extras.append("可平替：" + " / ".join(slot_alts))
                        if self.on_toggle_owned_item:
                            extras.append("状态：✓ 已有（点击取消标记）" if is_owned_it else "点击手动标记「已有」以扣除选秀缺口")
                        tip = format_item_recipe_tooltip(
                            self.icon_cache, item["name"],
                            component_ids=item.get("component_ids"),
                            recipe=recipe or "",
                            extra_lines=extras,
                        )
                        ic = _ToggleableItemIcon(
                            pix, item.get("id"), owned=is_owned_it,
                            on_toggle=self.on_toggle_owned_item, tooltip=tip,
                        )
                        bind_item_recipe_tooltip(ic, tip)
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
                        pix = self.icon_cache.get(alt.get("id"), 16, item=True, radius=4)
                        if not pix:
                            continue
                        rep_id = alt.get("replaces_id")
                        rep_name = alt.get("replaces_name") or ""
                        role_hint = alt.get("role_hint") or ""
                        recipe = alt.get("recipe") or ""
                        prefix_lbl = "降级次选" if alt.get("degraded") else "平替"
                        title_alt = (
                            f"{prefix_lbl} · 缺「{rep_name}」→ 换「{alt['name']}」"
                            + (f"（{role_hint}）" if role_hint else "")
                            if rep_name else f"平替 · {alt['name']}"
                        )
                        tip = format_item_recipe_tooltip(
                            self.icon_cache, title_alt,
                            component_ids=alt.get("component_ids"),
                            recipe=recipe,
                        )
                        rep_pix = self.icon_cache.get(rep_id, 14, item=True, radius=3) if rep_id else None
                        if rep_pix:
                            pair = QFrame()
                            pair.setStyleSheet(
                                "QFrame { background: rgba(255,255,255,0.045); "
                                "border: 1px solid rgba(229,197,122,0.22); border-radius: 5px; }"
                            )
                            pair.setToolTip(tip)
                            pl = QHBoxLayout(pair)
                            pl.setContentsMargins(2, 1, 2, 1)
                            pl.setSpacing(2)
                            ri = QLabel()
                            ri.setPixmap(rep_pix)
                            ri.setFixedSize(14, 14)
                            ri.setStyleSheet("border: none; background: transparent;")
                            pl.addWidget(ri)
                            arr = QLabel("→")
                            arr.setStyleSheet(f"color: {GOLD_HEX}; font-size: 9px; font-weight: 700; border: none; background: transparent;")
                            pl.addWidget(arr)
                            ai = QLabel()
                            ai.setPixmap(pix)
                            ai.setFixedSize(16, 16)
                            ai.setStyleSheet("border: none; background: transparent;")
                            pl.addWidget(ai)
                            bind_item_recipe_tooltip(pair, tip)
                            ar.addWidget(pair)
                        else:
                            ic = QLabel()
                            ic.setPixmap(pix)
                            ic.setFixedSize(18, 18)
                            bind_item_recipe_tooltip(ic, tip)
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
                        tip = format_item_recipe_tooltip(
                            self.icon_cache, item["name"],
                            component_ids=item.get("component_ids"),
                            recipe=recipe or "",
                        )
                        bind_item_recipe_tooltip(ic, tip)
                        cl.addWidget(ic)
                orow.addWidget(card, 1)
            self.body_layout.addLayout(orow)

        # Prominent Gold-Framed Unlockable Champion Callout (below Equipment, above Tempo Plan)
        unlock_hints = detail.get("unlock_hints") or []
        if unlock_hints:
            has_key = any(uh.get("is_key") or uh.get("urgent") for uh in unlock_hints)
            ulbl = QLabel(
                f"★ 关键解锁条件（共 {len(unlock_hints)} 名）"
                if has_key else f"◆ 解锁弈子提示（共 {len(unlock_hints)} 名）"
            )
            ulbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
            self.body_layout.addWidget(ulbl)
            ucard = GlassCard(radius=9, clickable=False, tone="gold")
            ul = QVBoxLayout(ucard)
            ul.setContentsMargins(9, 7, 9, 7)
            ul.setSpacing(6)
            for uh in unlock_hints[:5]:
                urow = QHBoxLayout()
                urow.setSpacing(7)
                pix = self.icon_cache.get(uh.get("id"), 26, radius=6)
                if pix:
                    ic = QLabel()
                    ic.setPixmap(pix)
                    ic.setFixedSize(26, 26)
                    ic.setStyleSheet("border: 1.5px solid rgba(245, 220, 155, 0.85); border-radius: 6px;")
                    urow.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
                txt_col = QVBoxLayout()
                txt_col.setContentsMargins(0, 0, 0, 0)
                txt_col.setSpacing(2)
                role_tag = "主C · " if uh.get("is_carry") else (f"{uh['cost']}费核心 · " if uh.get("cost", 0) >= 4 else "")
                head = QLabel(f"<b>{uh['name']}</b>（{role_tag}{uh['badge']}）：{uh['condition']}")
                head.setWordWrap(True)
                head.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if (uh.get('is_key') or uh.get('urgent')) else FG_HEX}; font-size: 10.5px;")
                txt_col.addWidget(head)
                if uh.get("caution"):
                    caut = QLabel("⚠ " + uh["caution"])
                    caut.setWordWrap(True)
                    caut.setStyleSheet(f"color: {WARN_HEX}; font-size: 10px; font-weight: 700;")
                    txt_col.addWidget(caut)
                urow.addLayout(txt_col, 1)
                ul.addLayout(urow)
            self.body_layout.addWidget(ucard)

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
            for key in ("cap_line", "emblem_line", "flex_swap_line"):
                if late_cap.get(key):
                    row = QLabel(late_cap[key])
                    row.setWordWrap(True)
                    if key == "flex_swap_line":
                        row.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10px; font-weight: 600;")
                    else:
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
                    ChampionPortrait(unit, self.icon_cache, size=self._portrait_px(34), is_star=unit["id"] in targets, show_name=True),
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
        render_key = (detail.get("key"), pinned, comp_tab, self.font_scale_mode, self.overlay_scale)
        needs_rebuild = (render_key != self.current_key)
        if needs_rebuild:
            self.setUpdatesEnabled(False)
        try:
            if needs_rebuild:
                prev_comp_id = getattr(self, "_last_rendered_comp_id", None)
                prev_scroll = self._scroll.verticalScrollBar().value()
                cur_comp_id = detail.get("comp_id") or detail.get("title")
                self.current_key = render_key
                _clear_layout(self.body_layout)
                if detail.get("kind") == "augment":
                    self._render_augment(detail)
                else:
                    self._render_comp(detail)
                eff_scale = self._effective_font_scale()
                if abs(eff_scale - 1.0) >= 0.01:
                    _apply_font_scale_recursive(self._content, eff_scale)
                _show_layout_widgets(self.body_layout)
                if cur_comp_id is not None and cur_comp_id == prev_comp_id:
                    sb = self._scroll.verticalScrollBar()
                    sb.setValue(min(prev_scroll, sb.maximum()))
                else:
                    self._scroll.verticalScrollBar().setValue(0)
                self._last_rendered_comp_id = cur_comp_id

            sr = _screen_rect_for(overlay_window)
            pw = self._popup_width()
            if self.width() != pw:
                self.setFixedWidth(pw)
            content_w = max(120, pw - 26)
            if self._content.minimumWidth() != content_w or self._content.maximumWidth() != content_w:
                self._content.setFixedWidth(content_w)
            layout = self._content.layout()
            if needs_rebuild and layout is not None:
                layout.invalidate()
                layout.activate()
            # Compute intrinsic content height strictly from layout/widget hints (never from the
            # scroll viewport's stretched `self._content.height()`, which creates a +8px growth loop).
            hint_h = self._content.sizeHint().height()
            min_h = self._content.minimumSizeHint().height()
            hfw_h = layout.totalHeightForWidth(content_w) if (layout is not None and layout.hasHeightForWidth()) else 0
            content_h = max(hint_h, min_h, hfw_h) + 16
            ph = min(sr.height() - 24, max(120, content_h))

            target_x, target_y = self._compute_target_pos(
                overlay_window, pw, ph, screen_rect=sr, anchor_widget=anchor_widget, pinned=pinned
            )
            geom_changed = (
                self.x() != target_x
                or self.y() != target_y
                or self.width() != pw
                or self.height() != ph
            )
            if geom_changed:
                self.setGeometry(target_x, target_y, pw, ph)
        finally:
            if needs_rebuild:
                self.setUpdatesEnabled(True)
        if not self.isVisible() or needs_rebuild:
            show_overlay_noactivate(self)
        self.visible = True

    def _compute_target_pos(self, overlay_window, pw: int, ph: int, *, screen_rect=None, anchor_widget=None, pinned=None):
        if overlay_window is None:
            return self.x(), self.y()
        sr = screen_rect if screen_rect is not None else _screen_rect_for(overlay_window)
        ox, oy, ow = overlay_window.x(), overlay_window.y(), overlay_window.width()
        is_pinned = self.pinned if pinned is None else bool(pinned)
        # Always prefer opening to the RIGHT of the overlay so expanding never covers the center chessboard.
        if ox + ow + 10 + pw <= sr.right() - 8:
            x = ox + ow + 10
        elif ox - pw - 10 >= sr.left() + 8:
            x = ox - pw - 10
        else:
            x = max(sr.left() + 8, min(ox + ow + 10, sr.right() - pw - 8))
        if not is_pinned and anchor_widget is not None:
            try:
                ay = anchor_widget.mapToGlobal(QPoint(0, 0)).y()
            except RuntimeError:
                ay = oy
        else:
            ay = oy
        y = max(sr.top() + 8, min(ay, sr.bottom() - ph - 8))
        return x, y

    def reposition_for(self, overlay_window, *, screen_rect=None, anchor_widget=None, pinned=None):
        """Lightweight coordinate-only move used while dragging (skips layout/icon/Win32 churn)."""
        if overlay_window is None:
            return
        x, y = self._compute_target_pos(
            overlay_window, self.width(), self.height(),
            screen_rect=screen_rect, anchor_widget=anchor_widget, pinned=pinned,
        )
        if self.x() != x or self.y() != y:
            self.move(x, y)

    def hide_popup(self):
        if self.visible or self.isVisible():
            self.hide()
        self.visible = False


class QtAdviceOverlay(QWidget):
    """Scheme B Frosted Obsidian Glass in-game overlay (non-activating, capture-excluded)."""

    def __init__(self, on_close, *, on_lock_comp=None, on_pick_augment=None,
                 on_toggle_list=None, on_exclude_comp=None, on_clear_excluded=None,
                 on_copy_code=None, on_open_s19_tools=None,
                 on_exit_augment=None, on_reset_initial=None, on_refresh=None,
                 on_toggle_owned_item=None, on_adjust_stage1_bought=None,
                 on_switch_auto_augment=None, on_dismiss_pending_aug=None,
                 on_add_augment=None, on_toggle_unit_star=None,
                 on_pick_worth_wait_unit=None, on_set_sona_phase=None,
                 on_open_s19_tab=None, on_scale_changed=None,
                 on_capture_smeech_snapshot=None, on_edit_smeech_snapshot=None,
                 on_clear_smeech_snapshot=None, on_toggle_smeech_unlocked=None,
                 on_toggle_shop_hl_smeech=None,
                 on_toggle_sona_track=None, on_set_sona_track=None,
                 on_disable_comp_pool=None, on_switch_client_mode=None,
                 compat_mode=None):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.prefs = load_overlay_prefs()
        self.compat_mode = bool(self.prefs.get("overlay_compat_mode", False) if compat_mode is None else compat_mode)
        if not self.compat_mode:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        else:
            self.setAutoFillBackground(True)
            pal = self.palette()
            pal.setColor(QPalette.ColorRole.Window, QColor(BG_HEX))
            self.setPalette(pal)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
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
        self.on_refresh = on_refresh
        self.on_toggle_unit_star = on_toggle_unit_star
        self.on_pick_worth_wait_unit = on_pick_worth_wait_unit
        self.on_toggle_owned_item = on_toggle_owned_item
        self.on_adjust_stage1_bought = on_adjust_stage1_bought
        self.on_switch_auto_augment = on_switch_auto_augment
        self.on_dismiss_pending_aug = on_dismiss_pending_aug
        self.on_add_augment = on_add_augment
        self.on_set_sona_phase = on_set_sona_phase
        self.on_open_s19_tab = on_open_s19_tab
        self.on_scale_changed = on_scale_changed
        self.on_capture_smeech_snapshot = on_capture_smeech_snapshot
        self.on_edit_smeech_snapshot = on_edit_smeech_snapshot
        self.on_clear_smeech_snapshot = on_clear_smeech_snapshot
        self.on_toggle_smeech_unlocked = on_toggle_smeech_unlocked
        self.on_toggle_shop_hl_smeech = on_toggle_shop_hl_smeech
        self.on_toggle_sona_track = on_toggle_sona_track
        self.on_set_sona_track = on_set_sona_track
        self.on_disable_comp_pool = on_disable_comp_pool
        self.on_switch_client_mode = on_switch_client_mode

        self.opacity = self.prefs["opacity"]
        self.collapsed = self.prefs["collapsed"]
        self.client_mode = "jcc" if str(self.prefs.get("game_client") or "tft").strip().lower() == "jcc" else "tft"
        self.hover_detail_enabled = bool(self.prefs.get("hover_detail_popup", True))
        self.font_scale_mode = str(self.prefs.get("overlay_font_scale") or "normal").strip().lower()
        self._font_scale = _font_scale_factor(self.font_scale_mode)
        self.overlay_scale = clamp_overlay_scale(self.prefs.get("overlay_scale", 1.0))
        self._resizing = False
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_start_w = OVERLAY_RICH_WIDTH
        self._resize_start_h = 300
        self._resize_start_scale = self.overlay_scale
        self._pending_resize_scale = None
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._flush_resize_scale)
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
        self._dragging = False
        self._fast_drag = Win32FastDrag()
        self._hid_detail_for_drag = False
        self._drag_screen_rect = None
        self._pending_drag_pos = None
        self._last_drag_move_ts = 0.0
        self._deferred_structured = None
        self._drag_timer = QTimer(self)
        self._drag_timer.setSingleShot(True)
        self._drag_timer.timeout.connect(self._flush_drag_move)
        self._compact_comp_id = None
        self._compact_origin = None
        self._compact_anchor_pos = None
        self._compact_was_pinned = False
        self._compact_short = False
        self._full_anchor_pos = None
        self._restore_full_pos = None

        self.icon_cache = QtIconCache()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.shell = GlassSurface(
            self,
            radius=0 if self.compat_mode else 14,
            alpha=255 if self.compat_mode else 246,
            border_alpha=180 if self.compat_mode else 145,
            client_mode=self.client_mode,
        )
        outer.addWidget(self.shell)

        self.shell_layout = QVBoxLayout(self.shell)
        self.shell_layout.setContentsMargins(10, 8, 10, 9)
        self.shell_layout.setSpacing(6)
        self.shell_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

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

        if self.on_refresh:
            self.refresh_btn = _mini_btn(
                "↻ 刷新",
                self.on_refresh,
                active=True,
                tooltip="立即扫描当前盘面、爆出的棋子/装备与商店（不切出游戏）",
            )
            header.addWidget(self.refresh_btn)
        else:
            self.refresh_btn = None
        if self.on_open_s19_tools:
            self.s19_btn = _mini_btn(
                "机制",
                self.on_open_s19_tools,
                tooltip="打开 S19 机制工具箱（史密奇 9 羁绊计算 / 琴女合奏速查 / 全 32 解锁表）",
            )
            header.addWidget(self.s19_btn)
        self.pin_btn = _mini_btn("固定详情", self.toggle_detail_pin, active=False)
        self._sync_pin_button()
        header.addWidget(self.pin_btn)
        self._reset_confirm_armed = False
        self._reset_confirm_timer = QTimer(self)
        self._reset_confirm_timer.setSingleShot(True)
        self._reset_confirm_timer.timeout.connect(self._disarm_reset_confirm)
        if self.on_reset_initial:
            self.reset_btn = _mini_btn(
                "重置",
                self._handle_reset_click,
                tooltip="回到初始状态：退出海克斯/锁阵并清空本局记录（对局中需连点两次防误触）",
            )
            header.addWidget(self.reset_btn)
        else:
            self.reset_btn = None
        self.collapse_btn = _mini_btn("▾" if self.collapsed else "—", self.toggle_collapsed)
        header.addWidget(self.collapse_btn)
        self.close_btn = _mini_btn("×", on_close)
        header.addWidget(self.close_btn)
        self.shell_layout.addWidget(self.header_widget)

        self.compact_header = QWidget()
        compact_header_layout = QHBoxLayout(self.compact_header)
        compact_header_layout.setContentsMargins(2, 0, 0, 0)
        compact_header_layout.setSpacing(5)
        compact_label = QLabel("实时建议")
        compact_label.setFont(qfont(10, True))
        compact_label.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        compact_header_layout.addWidget(compact_label)
        self.compact_stage = QLabel("")
        self.compact_stage.setFont(qfont(9, True))
        self.compact_stage.setWordWrap(False)
        self.compact_stage.setStyleSheet(f"color: {FG_HEX};")
        compact_header_layout.addWidget(self.compact_stage, 1)
        self.compact_height_btn = _mini_btn("矮窗", self._toggle_compact_height,
            tooltip="降低窗口高度，保留全部建议并允许滚动；再次点击恢复高度")
        compact_header_layout.addWidget(self.compact_height_btn)
        self.compact_restore_btn = _mini_btn("恢复", self._leave_compact_advice,
            tooltip="恢复原完整锁阵布局（不会解锁）")
        compact_header_layout.addWidget(self.compact_restore_btn)
        compact_header_layout.addWidget(_mini_btn("×", on_close))
        self.compact_header.hide()
        self.shell_layout.addWidget(self.compact_header)

        self.divider = QFrame()
        self.divider.setFixedHeight(1)
        self.divider.setStyleSheet("background-color: rgba(229, 197, 122, 0.20);")
        self.shell_layout.addWidget(self.divider)

        self.plain_label = QLabel("")
        self.plain_label.setWordWrap(True)
        self.plain_label.setStyleSheet(f"color: {FG_HEX}; font-size: 12px; padding: 4px 2px;")
        self.shell_layout.addWidget(self.plain_label)

        self.structured_container = QWidget()
        self.structured_container.setObjectName("tdeAdviceBody")
        self.structured_container.setStyleSheet("QWidget#tdeAdviceBody { background: transparent; }")
        self._reset_advice_body_background()
        self.structured_layout = QVBoxLayout(self.structured_container)
        self.structured_layout.setContentsMargins(0, 2, 0, 0)
        self.structured_layout.setSpacing(6)
        self.structured_container.hide()
        self.shell_layout.addWidget(self.structured_container)
        self.compact_scroll = QScrollArea()
        self.compact_scroll.setWidgetResizable(True)
        self.compact_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.compact_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.compact_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.compact_scroll.setObjectName("tdeCompactAdviceScroll")
        self.compact_scroll.setStyleSheet("QScrollArea#tdeCompactAdviceScroll { background: transparent; border: none; }")
        self.compact_scroll.viewport().setAutoFillBackground(False)
        self.compact_scroll.hide()
        self.shell_layout.addWidget(self.compact_scroll)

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
            on_toggle_owned_item=self.on_toggle_owned_item,
            opacity=self.opacity,
            compat_mode=self.compat_mode,
            font_scale=self.font_scale_mode,
            overlay_scale=self.overlay_scale,
        )
        self._resize_grip = _OverlayResizeGrip(
            self.shell,
            on_press=self._on_resize_press,
            on_move=self._on_resize_move,
            on_release=self._on_resize_release,
            on_double_click=self.reset_overlay_scale,
        )
        self._scale_badge = QLabel("", self.shell)
        self._scale_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scale_badge.setStyleSheet(
            f"background: rgba(16, 22, 34, 238); color: {GOLD_BRIGHT_HEX}; "
            "border: 1px solid rgba(229, 197, 122, 0.72); border-radius: 7px; "
            "padding: 2px 7px; font-size: 11px; font-weight: 700;"
        )
        self._scale_badge.hide()

        eff_init = self._effective_font_scale()
        if abs(eff_init - 1.0) >= 0.01:
            _apply_font_scale_recursive(self.header_widget, eff_init)
            _apply_font_scale_recursive(self.compact_header, eff_init)
            _apply_font_scale_recursive(self.plain_label, eff_init)

        raw_x = self.prefs.get("x")
        raw_y = self.prefs.get("y")
        saved_screen = (
            QApplication.screenAt(QPoint(int(raw_x), int(raw_y)))
            if raw_x is not None and raw_y is not None else None
        )
        sr = saved_screen.availableGeometry() if saved_screen is not None else _screen_rect_for(self)
        def_x, def_y = _default_overlay_pos(sr)
        rich_w = self._rich_width()
        init_x = def_x if raw_x is None else max(sr.left(), min(int(raw_x), sr.right() - rich_w - 12))
        init_y = def_y if raw_x is None or raw_y is None else max(sr.top(), min(int(raw_y), sr.bottom() - 120))
        self.setFixedWidth(self._text_width())
        self._full_anchor_pos = QPoint(init_x, init_y)
        self.move(init_x, init_y)
        if not self.compat_mode:
            self.setWindowOpacity(self.opacity)
        self._handle, self.excluded_from_capture = configure_overlay_win32(self)
        debug.record("overlay.ready", backend="PySide6", excluded_from_capture=self.excluded_from_capture,
                     opacity=self.opacity, compat_mode=self.compat_mode)

    def _effective_font_scale(self) -> float:
        return round(self._font_scale * self.overlay_scale, 3)

    def _portrait_px(self, base: int) -> int:
        return max(24, min(58, round(base * self.overlay_scale)))

    def _rich_width(self) -> int:
        return round(OVERLAY_RICH_WIDTH * (1.0 + (self._font_scale - 1.0) * 0.65) * self.overlay_scale)

    def _text_width(self) -> int:
        return round(OVERLAY_TEXT_WIDTH * (1.0 + (self._font_scale - 1.0) * 0.65) * self.overlay_scale)

    def _compact_width(self) -> int:
        return round(COMPACT_ADVICE_WIDTH * (1.0 + (self._font_scale - 1.0) * 0.65) * self.overlay_scale)

    def _position_resize_grip(self):
        grip = getattr(self, "_resize_grip", None)
        if grip is None:
            return
        if self.collapsed and self._compact_comp_id is None:
            grip.hide()
            return
        sw, sh = self.shell.width(), self.shell.height()
        if sw >= 24 and sh >= 24:
            grip.move(sw - grip.width() - 2, sh - grip.height() - 2)
            grip.show()
            grip.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_resize_grip()
        if self._scale_badge.isVisible():
            self._scale_badge.adjustSize()
            self._scale_badge.move(
                max(8, self.shell.width() - self._scale_badge.width() - 22),
                max(8, self.shell.height() - self._scale_badge.height() - 6),
            )
            self._scale_badge.raise_()

    def _on_resize_press(self, gpos: QPoint):
        if not self.detail_pinned:
            self._hide_popup_now()
        else:
            self._hover_timer.stop()
        self._resizing = True
        self._resize_start_x = gpos.x()
        self._resize_start_y = gpos.y()
        self._resize_start_w = max(180, self.width())
        self._resize_start_h = max(120, self.height())
        self._resize_start_scale = self.overlay_scale
        self._pending_resize_scale = None
        self._scale_badge.setText(f"{round(self.overlay_scale * 100)}%")
        self._scale_badge.adjustSize()
        self._scale_badge.move(
            max(8, self.shell.width() - self._scale_badge.width() - 22),
            max(8, self.shell.height() - self._scale_badge.height() - 6),
        )
        self._scale_badge.show()
        self._scale_badge.raise_()

    def _on_resize_move(self, gpos: QPoint):
        if not self._resizing:
            return
        dx = gpos.x() - self._resize_start_x
        dy = gpos.y() - self._resize_start_y
        rx = (self._resize_start_w + dx) / float(self._resize_start_w)
        ry = (self._resize_start_h + dy) / float(self._resize_start_h)
        ratio = rx if abs(rx - 1.0) >= abs(ry - 1.0) else ry
        new_scale = clamp_overlay_scale(self._resize_start_scale * ratio)
        self._scale_badge.setText(f"{round(new_scale * 100)}%")
        self._scale_badge.adjustSize()
        self._scale_badge.move(
            max(8, self.shell.width() - self._scale_badge.width() - 22),
            max(8, self.shell.height() - self._scale_badge.height() - 6),
        )
        self._scale_badge.raise_()
        if abs(new_scale - self.overlay_scale) < 0.01:
            return
        self._pending_resize_scale = new_scale
        if not self._resize_timer.isActive():
            self._resize_timer.start(40)

    def _flush_resize_scale(self):
        val = self._pending_resize_scale
        self._pending_resize_scale = None
        if val is not None:
            self.set_overlay_scale(val, persist=False)

    def _on_resize_release(self, _gpos: QPoint):
        if not self._resizing:
            return
        self._resize_timer.stop()
        self._flush_resize_scale()
        self._resizing = False
        self._scale_badge.hide()
        self._save_prefs()
        if self.on_scale_changed:
            self.on_scale_changed(self.overlay_scale)
        deferred = self._deferred_structured
        self._deferred_structured = None
        if deferred is not None:
            self.update_structured(*deferred)

    def reset_overlay_scale(self):
        self.set_overlay_scale(1.0, persist=True)
        if self.on_scale_changed:
            self.on_scale_changed(1.0)

    def _apply_scale_refresh(self):
        eff = self._effective_font_scale()
        _apply_font_scale_recursive(self.header_widget, eff)
        _apply_font_scale_recursive(self.compact_header, eff)
        _apply_font_scale_recursive(self.plain_label, eff)
        self.detail_popup.font_scale_mode = self.font_scale_mode
        self.detail_popup._font_scale = self._font_scale
        self.detail_popup.set_overlay_scale(self.overlay_scale)
        if self._last_payload is not None and self.structured_mode:
            was_resizing = self._resizing
            self._resizing = False
            try:
                self.structured_signature = object()
                self.update_structured(self._last_payload, self.visible, self._catalog)
            finally:
                self._resizing = was_resizing
        else:
            self._apply_collapse_layout()
        sr = _compact_screen_rect_for(self) if self._compact_comp_id is not None else _screen_rect_for(self)
        clamped_x = max(sr.left(), min(self.x(), sr.right() - self.width() + 1))
        clamped_y = max(sr.top(), min(self.y(), sr.bottom() - self.height() + 1))
        if clamped_x != self.x() or clamped_y != self.y():
            self.move(clamped_x, clamped_y)
        if self.detail_popup.visible:
            self.detail_popup.reposition_for(self, pinned=self.detail_pinned)
        self._position_resize_grip()

    def set_font_scale(self, mode: str) -> None:
        self.font_scale_mode = str(mode or "normal").strip().lower()
        self._font_scale = _font_scale_factor(self.font_scale_mode)
        self.prefs["overlay_font_scale"] = self.font_scale_mode
        self._apply_scale_refresh()

    def set_overlay_scale(self, scale: float, *, persist: bool = True) -> None:
        val = clamp_overlay_scale(scale)
        self.overlay_scale = val
        self.prefs["overlay_scale"] = val
        self._apply_scale_refresh()
        if persist:
            self._save_prefs()

    def _disarm_reset_confirm(self):
        self._reset_confirm_armed = False
        if self.reset_btn is not None:
            self.reset_btn.setText("重置")
            self.reset_btn.setStyleSheet(
                f"QPushButton {{ background: rgba(255, 255, 255, 0.06); color: {FG_SOFT_HEX}; "
                "border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 6px; padding: 2px 7px; font-size: 10px; font-weight: 700; }"
                f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.14); color: {FG_HEX}; }}"
            )

    def _handle_reset_click(self):
        if not self.on_reset_initial:
            return
        payload = self._last_payload if isinstance(self._last_payload, dict) else {}
        active_match = bool(
            payload.get("has_target")
            or payload.get("mode") in ("locked", "augments", "artifacts")
            or payload.get("owned_augment_chips")
        )
        if active_match and not self._reset_confirm_armed:
            self._reset_confirm_armed = True
            if self.reset_btn is not None:
                self.reset_btn.setText("确认重置?")
                self.reset_btn.setStyleSheet(
                    "QPushButton { background: rgba(255, 92, 92, 0.28); color: #FFD0D0; "
                    "border: 1px solid rgba(255, 110, 110, 0.85); border-radius: 6px; padding: 2px 7px; font-size: 10px; font-weight: 700; }"
                    "QPushButton:hover { background: rgba(255, 92, 92, 0.42); color: #FFFFFF; }"
                )
            self._reset_confirm_timer.start(3000)
            return
        self._reset_confirm_timer.stop()
        self._disarm_reset_confirm()
        self.on_reset_initial()

    def _save_prefs(self):
        # Merge with fresh on-disk prefs so dragging never reverts unrelated settings toggled in SettingsDialog.
        merged = load_overlay_prefs()
        pos = self.pos()
        if self._compact_comp_id is not None:
            cpos = self._compact_anchor_pos if self._compact_anchor_pos is not None else pos
            merged["compact_x"] = cpos.x()
            merged["compact_y"] = cpos.y()
            fpos = self._compact_origin if self._compact_origin is not None else self._full_anchor_pos
            if fpos is not None:
                merged["x"] = fpos.x()
                merged["y"] = fpos.y()
        else:
            fpos = self._full_anchor_pos if self._full_anchor_pos is not None else pos
            merged["x"] = fpos.x()
            merged["y"] = fpos.y()
        merged["opacity"] = self.opacity
        merged["collapsed"] = self.collapsed
        merged["overlay_font_scale"] = self.font_scale_mode
        merged["overlay_scale"] = self.overlay_scale
        self.prefs = save_overlay_prefs(merged)

    def reset_position(self):
        if self._compact_comp_id is not None:
            self._leave_compact_advice(restore_pinned=False)
        self.collapsed = False
        self.collapse_btn.setText("—")
        def_x, def_y = _default_overlay_pos(_screen_rect_for(self))
        self._full_anchor_pos = QPoint(def_x, def_y)
        self._restore_full_pos = None
        self.move(def_x, def_y)
        self._apply_collapse_layout()
        merged = load_overlay_prefs()
        merged["x"] = def_x
        merged["y"] = def_y
        merged["compact_x"] = None
        merged["compact_y"] = None
        merged["collapsed"] = False
        self.prefs = save_overlay_prefs(merged)
        if self.detail_pinned and self.detail_popup.visible and self._active_detail:
            self.detail_popup.reposition_for(self, pinned=True)

    def set_client_mode(self, mode: str):
        norm = "jcc" if str(mode or "").strip().lower() == "jcc" else "tft"
        self.client_mode = norm
        self.shell.set_client_theme(norm)
        if getattr(self, "detail_popup", None) is not None and getattr(self.detail_popup, "shell", None) is not None:
            self.detail_popup.shell.set_client_theme(norm)
        if getattr(self, "divider", None) is not None:
            self.divider.setStyleSheet(
                "background-color: rgba(116, 192, 252, 0.28);"
                if norm == "jcc"
                else "background-color: rgba(229, 197, 122, 0.20);"
            )

    def set_opacity(self, opacity):
        self.opacity = round(min(1.0, max(0.65, float(opacity))), 2)
        if not self.compat_mode:
            self.setWindowOpacity(self.opacity)
            self.detail_popup.setWindowOpacity(self.opacity)
        self._save_prefs()

    def _flush_drag_move(self):
        pos = self._pending_drag_pos
        if pos is None:
            return
        self._pending_drag_pos = None
        self._last_drag_move_ts = time.perf_counter()
        if self.x() != pos.x() or self.y() != pos.y():
            self.move(pos.x(), pos.y())
        if self.detail_pinned and self.detail_popup.visible:
            self.detail_popup.reposition_for(self, screen_rect=self._drag_screen_rect, pinned=True)

    def _can_start_drag_at(self, local_pos: QPoint, global_pos: QPoint) -> bool:
        header = self.compact_header if self._compact_comp_id is not None else self.header_widget
        if header.rect().contains(header.mapFromGlobal(global_pos)):
            return True
        # Allow dragging from any non-interactive overlay background/label/margin area,
        # while preserving clicks on clickable GlassCard widgets (augment picks, comp cards).
        w = self.childAt(local_pos)
        while w is not None and w is not self:
            if isinstance(w, GlassCard) and getattr(w, "_clickable", False):
                return False
            w = w.parentWidget()
        return True

    def mousePressEvent(self, event):
        gpos = event.globalPosition().toPoint()
        lpos = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._can_start_drag_at(lpos, gpos):
            self._hid_detail_for_drag = False
            if not self.detail_pinned:
                self._hide_popup_now()
            else:
                self._hover_timer.stop()
                if self.detail_popup.visible:
                    # Temporarily hide pinned detail popup during drag so DWM translates only one surface at 144Hz+.
                    self._hid_detail_for_drag = True
                    self.detail_popup.hide_popup()
            self._drag_offset = gpos - self.frameGeometry().topLeft()
            self._dragging = True
            self._pending_drag_pos = None
            self._last_drag_move_ts = 0.0
            self._drag_screen_rect = (
                _compact_screen_rect_for(self, gpos)
                if self._compact_comp_id is not None
                else _screen_rect_for(self, gpos)
            )
            self._fast_drag.begin(self)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if self._fast_drag.active:
                self._fast_drag.move()
                event.accept()
                return
            gpos = event.globalPosition().toPoint()
            pos = gpos - self._drag_offset
            sr = self._drag_screen_rect
            if sr is None or not sr.contains(gpos):
                sr = (
                    _compact_screen_rect_for(self, gpos)
                    if self._compact_comp_id is not None
                    else _screen_rect_for(self, gpos)
                )
                self._drag_screen_rect = sr
            target = QPoint(
                max(sr.left(), min(pos.x(), sr.right() - self.width() + 1)),
                max(sr.top(), min(pos.y(), sr.bottom() - self.height() + 1)),
            )
            self._pending_drag_pos = target
            if (time.perf_counter() - self._last_drag_move_ts) >= 0.008:
                self._drag_timer.stop()
                self._flush_drag_move()
            elif not self._drag_timer.isActive():
                self._drag_timer.start(8)
            event.accept()
            return
        if self._drag_offset is not None and not (event.buttons() & Qt.MouseButton.LeftButton):
            self._finish_drag()
        super().mouseMoveEvent(event)

    def _finish_drag(self):
        self._drag_timer.stop()
        if self._fast_drag.active:
            self._fast_drag.finish()
        else:
            self._flush_drag_move()
        self._drag_offset = None
        self._dragging = False
        self._drag_screen_rect = None
        if self._compact_comp_id is not None:
            self._compact_anchor_pos = QPoint(self.pos())
        else:
            self._full_anchor_pos = QPoint(self.pos())
        if self._hid_detail_for_drag:
            self._hid_detail_for_drag = False
            if self.detail_pinned and self.detail_popup._last_render_args:
                aw, ow, det, cat, pin = self.detail_popup._last_render_args
                self.detail_popup.show_for(aw, self, det, cat, pinned=pin)
        self._save_prefs()
        deferred = self._deferred_structured
        self._deferred_structured = None
        if deferred is not None:
            self.update_structured(*deferred)

    def mouseReleaseEvent(self, event):
        if self._drag_offset is not None:
            self._finish_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._compact_comp_id is not None:
            if self.compact_header.rect().contains(self.compact_header.mapFromGlobal(event.globalPosition().toPoint())):
                self._leave_compact_advice()
                event.accept()
                return
        elif self.header_widget.geometry().contains(event.position().toPoint()):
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
        if self.detail_pinned:
            self.pin_btn.setText("收起详情")
            self.pin_btn.setToolTip("收起当前展开的右侧详情弹窗")
        elif self.hover_detail_enabled:
            self.pin_btn.setText("固定详情")
            self.pin_btn.setToolTip("固定展开右侧详情弹窗（也可鼠标悬停或右键卡片查看）")
        else:
            self.pin_btn.setText("展开详情")
            self.pin_btn.setToolTip("展开/收起右侧详情弹窗（已关闭悬停展开，可点此或右键卡片展开）")
        self.pin_btn.setProperty("active", "true" if self.detail_pinned else "false")
        self.pin_btn.style().unpolish(self.pin_btn)
        self.pin_btn.style().polish(self.pin_btn)

    def set_hover_detail_enabled(self, enabled: bool) -> None:
        self.hover_detail_enabled = bool(enabled)
        self.prefs["hover_detail_popup"] = self.hover_detail_enabled
        if not self.hover_detail_enabled and not self.detail_pinned:
            self._pending_hover = None
            self._hide_popup_now()
        self._sync_pin_button()

    def set_refreshing(self, busy: bool):
        if not self.refresh_btn:
            return
        self.refresh_btn.setEnabled(not busy)
        self.refresh_btn.setText("刷新中" if busy else "↻ 刷新")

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
        if self._compact_comp_id is not None:
            self._leave_compact_advice()
            return
        self.collapsed = not self.collapsed
        self.collapse_btn.setText("▾" if self.collapsed else "—")
        self._save_prefs()
        self._apply_collapse_layout()

    def _ensure_fixed_width(self, width: int):
        if self.minimumWidth() != width or self.maximumWidth() != width:
            self.setFixedWidth(width)

    def _reset_advice_body_background(self, body=None):
        # QScrollArea.setWidget() enables autoFillBackground. Keep the body
        # transparent over the upstream glass shell, including newly built pages.
        body = self.structured_container if body is None else body
        body.setObjectName("tdeAdviceBody")
        body.setStyleSheet("QWidget#tdeAdviceBody { background: transparent; }")
        body.setAutoFillBackground(False)
        palette = body.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(BG_HEX))
        body.setPalette(palette)

    def _enter_compact_advice(self):
        payload = self._last_payload or {}
        if (self._compact_comp_id is not None or payload.get("mode") not in ("locked", "augments", "artifacts") or
                not payload.get("comp_id")):
            return
        origin = QPoint(self._full_anchor_pos) if self._full_anchor_pos is not None else QPoint(self.pos())
        self._compact_origin = origin
        sr = _compact_screen_rect_for(self)
        self._compact_was_pinned = self.detail_pinned
        self.detail_pinned = False
        self._sync_pin_button()
        self._hide_popup_now()
        self._pending_hover = None
        self._compact_comp_id = payload["comp_id"]
        # update_structured prepares a new page off-tree and swaps it into
        # the scroll area atomically. Never detach the visible old body here.
        self.structured_signature = None
        self.update_structured(payload, self.visible, self._catalog)
        self._fit_height()
        # Restore previously remembered compact-mode position if saved; otherwise stay at current overlay top-left.
        fresh_prefs = load_overlay_prefs()
        cx_saved = fresh_prefs.get("compact_x")
        cy_saved = fresh_prefs.get("compact_y")
        if cx_saved is not None and cy_saved is not None:
            c_scr = QApplication.screenAt(QPoint(int(cx_saved), int(cy_saved)))
            csr = c_scr.geometry() if c_scr is not None else sr
            target_x, target_y = int(cx_saved), int(cy_saved)
        else:
            csr = sr
            target_x, target_y = origin.x(), origin.y()
        clamped_cx = max(csr.left(), min(target_x, csr.right() - self.width() + 1))
        clamped_cy = max(csr.top(), min(target_y, csr.bottom() - self.height() + 1))
        self._compact_anchor_pos = QPoint(clamped_cx, clamped_cy)
        self.move(clamped_cx, clamped_cy)

    def _toggle_compact_height(self):
        if self._compact_comp_id is None:
            return
        self._compact_short = not self._compact_short
        self.compact_height_btn.setText("加高" if self._compact_short else "矮窗")
        self.compact_height_btn.setProperty("active", "true" if self._compact_short else "false")
        self.compact_height_btn.style().unpolish(self.compact_height_btn)
        self.compact_height_btn.style().polish(self.compact_height_btn)
        self._fit_height()

    def _leave_compact_advice(self, *, redraw=True, restore_pinned=True):
        if self._compact_comp_id is None:
            return
        original_pos = self._compact_origin
        was_pinned = self._compact_was_pinned
        self._compact_comp_id = None
        self._compact_origin = None
        self._compact_anchor_pos = None
        self._compact_was_pinned = False
        self.structured_signature = None
        # The new full page will be installed in the shell by the same atomic
        # swap. Plain/unlocked transitions consume the restore position too.
        self._restore_full_pos = original_pos
        keep_pinned = bool(restore_pinned and (was_pinned or self.detail_pinned))
        if redraw and self._last_payload:
            self.update_structured(self._last_payload, self.visible, self._catalog)
        if redraw and keep_pinned:
            self.detail_pinned = True
            self._sync_pin_button()
            payload = self._last_payload or {}
            detail = self._active_detail or payload.get("detail") or payload.get("default_detail")
            if detail and self.visible:
                self._active_detail = detail
                self.detail_popup.show_for(None, self, detail, self._catalog, pinned=True)

    def _fit_height(self, *, allow_shrink: bool = True):
        """Resize the frameless overlay atomically to its exact settled height without upward collapse."""
        try:
            root_lay = self.layout()
            if self.collapsed and self._compact_comp_id is None:
                self.shell_layout.invalidate()
                self.shell_layout.activate()
                if root_lay is not None:
                    root_lay.invalidate()
                    root_lay.activate()
                hdr_h = self.header_widget.sizeHint().height() + 14
                target_w = max(300, min(480, root_lay.sizeHint().width() if root_lay is not None else 360))
                hint_h = max(34, min(hdr_h, root_lay.sizeHint().height() if root_lay is not None else hdr_h))
                if self.minimumHeight() != 0:
                    self.setMinimumHeight(0)
                if self.maximumHeight() != 16777215:
                    self.setMaximumHeight(16777215)
                if self.height() != hint_h or self.width() != target_w:
                    self.resize(target_w, hint_h)
                anchor = self._full_anchor_pos
                sr_col = _screen_rect_for(self, anchor)
                want_x = anchor.x() if anchor is not None else self.x()
                want_y = anchor.y() if anchor is not None else self.y()
                clamped_x = max(sr_col.left(), min(want_x, sr_col.right() - self.width() + 1))
                clamped_y = max(sr_col.top(), min(want_y, sr_col.bottom() - self.height() + 1))
                if clamped_x != self.x() or clamped_y != self.y():
                    self.move(clamped_x, clamped_y)
                return

            compact = self._compact_comp_id is not None
            if compact:
                # A scrollable body keeps the restore control visible even with long hints.
                sr = _compact_screen_rect_for(self)
                body_w = self._compact_width() - 20
                self.structured_container.setMinimumWidth(0)
                self.structured_container.setMaximumWidth(body_w)
                self.structured_layout.invalidate()
                _show_layout_widgets(self.structured_layout)
                self.structured_layout.activate()
                hfw = self.structured_layout.totalHeightForWidth(body_w) if self.structured_layout.hasHeightForWidth() else -1
                height = max(hfw, self.structured_layout.sizeHint().height())
                max_body = max(60, sr.height() - self.compact_header.sizeHint().height() - 70)
                if self._compact_short:
                    max_body = min(max_body, COMPACT_ADVICE_SHORT_BODY_HEIGHT)
                if height > max_body:
                    body_w -= self.compact_scroll.verticalScrollBar().sizeHint().width()
                    hfw = self.structured_layout.totalHeightForWidth(body_w) if self.structured_layout.hasHeightForWidth() else -1
                    height = max(hfw, self.structured_layout.sizeHint().height())
                scroll_h = max(40, min(height + 4, max_body))
                if not allow_shrink:
                    scroll_h = max(self.compact_scroll.height(), scroll_h)
                self.compact_scroll.setFixedHeight(scroll_h)
                self.shell_layout.invalidate()
                self.shell_layout.activate()
                if root_lay is not None:
                    root_lay.invalidate()
                    root_lay.activate()
                cur_x, cur_y = self.x(), self.y()
                self.setMinimumHeight(0)
                self.setMaximumHeight(16777215)
                target_w = self._compact_width()
                target_h = root_lay.sizeHint().height()
                if self.width() != target_w or self.height() != target_h:
                    self.resize(target_w, target_h)
                anchor = self._compact_anchor_pos
                want_x = anchor.x() if anchor is not None else cur_x
                want_y = anchor.y() if anchor is not None else cur_y
                clamped_x = max(sr.left(), min(want_x, sr.right() - self.width() + 1))
                clamped_y = max(sr.top(), min(want_y, sr.bottom() - self.height() + 1))
                if clamped_x != cur_x or clamped_y != cur_y:
                    self.move(clamped_x, clamped_y)
                return
            target_w = self._rich_width() if self.structured_mode else self._text_width()
            body_w = max(200, target_w - 20)
            if self.structured_mode:
                if self.structured_container.minimumWidth() != body_w or self.structured_container.maximumWidth() != body_w:
                    self.structured_container.setFixedWidth(body_w)
                _show_layout_widgets(self.structured_layout)
            self.structured_layout.invalidate()
            self.structured_layout.activate()
            self.shell_layout.invalidate()
            self.shell_layout.activate()
            if root_lay is not None:
                root_lay.invalidate()
                root_lay.activate()
            if self.minimumHeight() != 0:
                self.setMinimumHeight(0)
            if self.maximumHeight() != 16777215:
                self.setMaximumHeight(16777215)

            hdr_h = max(26, self.header_widget.sizeHint().height())
            hfw = root_lay.totalHeightForWidth(target_w) if (root_lay is not None and root_lay.hasHeightForWidth()) else -1
            lay_h = root_lay.sizeHint().height() if root_lay is not None else 0
            hint_h = max(34, hfw, lay_h, self.sizeHint().height())

            if self.structured_mode and self.structured_layout.count() > 0:
                body_hfw = self.structured_layout.totalHeightForWidth(body_w) if self.structured_layout.hasHeightForWidth() else -1
                body_sh = self.structured_layout.sizeHint().height()
                body_h = max(body_hfw, body_sh)
                if body_h <= 10:
                    # Layout still settling: never collapse upward to header-only height.
                    return
                hint_h = max(hint_h, body_h + hdr_h + 26)

            anchor = self._full_anchor_pos
            sr_fit = _screen_rect_for(self, anchor)
            max_h = max(240, sr_fit.height() - 24)
            hint_h = min(hint_h, max_h)

            if not allow_shrink and hint_h < self.height():
                hint_h = min(self.height(), max_h)

            if self.height() != hint_h or self.width() != target_w:
                self.resize(target_w, hint_h)
            want_x = anchor.x() if anchor is not None else self.x()
            want_y = anchor.y() if anchor is not None else self.y()
            clamped_x = max(sr_fit.left(), min(want_x, sr_fit.right() - self.width() + 1))
            clamped_y = max(sr_fit.top(), min(want_y, sr_fit.bottom() - self.height() + 1))
            if clamped_x != self.x() or clamped_y != self.y():
                self.move(clamped_x, clamped_y)
        except RuntimeError:
            pass

    @staticmethod
    def _compact_stage_label(badge: str) -> str:
        s = str(badge or "").strip()
        for long_prefix, short_prefix in (
            ("神器三选一 · ", "神器 "),
            ("神器四选一 · ", "神器 "),
            ("神器五选一 · ", "神器 "),
            ("光明五选一 · ", "光明 "),
            ("光明四选一 · ", "光明 "),
            ("光明三选一 · ", "光明 "),
            ("成装四选一 · ", "成装 "),
            ("成装五选一 · ", "成装 "),
            ("成装三选一 · ", "成装 "),
            ("散件四选一 · ", "散件 "),
            ("散件三选一 · ", "散件 "),
            ("纹章四选一 · ", "纹章 "),
            ("纹章三选一 · ", "纹章 "),
        ):
            if s.startswith(long_prefix):
                return short_prefix + s[len(long_prefix):]
        return s.replace(" · ", " ")

    def _apply_collapse_layout(self):
        if self._compact_comp_id is not None:
            self.header_widget.hide()
            self.compact_header.show()
            self.compact_stage.setText(self._compact_stage_label((self._last_payload or {}).get("hud_badge", "")))
            self.divider.show()
            self.plain_label.hide()
            self.structured_container.show()
            self.compact_scroll.show()
            self._ensure_fixed_width(self._compact_width())
            self._fit_height(allow_shrink=True)
            QTimer.singleShot(0, lambda: self._fit_height(allow_shrink=False))
            self._position_resize_grip()
            return
        self.compact_header.hide()
        self.compact_scroll.hide()
        self.header_widget.show()
        if self._restore_full_pos is not None:
            self._full_anchor_pos = QPoint(self._restore_full_pos)
            self._restore_full_pos = None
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
            self._fit_height(allow_shrink=True)
            self._position_resize_grip()
        else:
            self.brand_label.setText("TDE" if brand_pixmap(18) else "◆ TDE")
            if self.divider.isHidden():
                self.divider.show()
            if self.structured_mode:
                self.hud_label.setText((self._last_payload or {}).get("hud_badge", ""))
                if not self.plain_label.isHidden():
                    self.plain_label.hide()
                if self.structured_container.isHidden():
                    self.structured_container.show()
                self._ensure_fixed_width(self._rich_width())
            else:
                self.hud_label.setText("")
                if not self.structured_container.isHidden():
                    self.structured_container.hide()
                if self.plain_label.isHidden():
                    self.plain_label.show()
                self._ensure_fixed_width(self._text_width())
            self._fit_height(allow_shrink=True)
            # Only grow (never shrink upward) if async font metrics add a few pixels on next tick.
            QTimer.singleShot(0, lambda: self._fit_height(allow_shrink=False))
            self._position_resize_grip()

    def _card_hover(self, card, detail, entered):
        if not self.hover_detail_enabled:
            return
        if entered:
            if self.detail_pinned:
                return
            self._hide_timer.stop()
            self._hovered_card = card
            self._active_detail = detail
            self._pending_hover = (card, detail)
            self._hover_timer.start(0 if self.detail_popup.visible else 110)
        else:
            self._schedule_hide_popup()

    def _card_left_click(self, card, detail):
        if not detail or not self.visible:
            return
        if self.detail_pinned:
            self._hover_timer.stop()
            self._hide_timer.stop()
            self._active_detail = detail
            self.detail_popup.show_for(None, self, detail, self._catalog, pinned=True)
            return
        self._card_hover(card, detail, True)

    def _card_right_click(self, card, detail):
        if not detail or not self.visible:
            return
        self._hover_timer.stop()
        self._hide_timer.stop()
        same_pinned = (
            self.detail_pinned
            and self.detail_popup.visible
            and self._active_detail is not None
            and self._active_detail.get("key") == detail.get("key")
        )
        if same_pinned:
            self.detail_pinned = False
            self._sync_pin_button()
            self.detail_popup.pinned = False
            self._hide_popup_now()
            return
        self.detail_pinned = True
        self._sync_pin_button()
        self._active_detail = detail
        self.detail_popup.show_for(None, self, detail, self._catalog, pinned=True)

    def _fire_hover_popup(self):
        if not self.hover_detail_enabled or self.detail_pinned or not self._pending_hover or not self.visible:
            return
        card, detail = self._pending_hover
        if self._hovered_card is not card:
            return
        try:
            # Verify the anchor card's underlying C++ QWidget is still alive after layout rebuilds.
            if card is not None:
                _ = card.isVisible()
        except RuntimeError:
            self._pending_hover = None
            self._hovered_card = None
            return
        self._active_detail = detail
        self.detail_popup.show_for(card, self, detail, self._catalog, pinned=False)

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
        self._leave_compact_advice(redraw=False, restore_pinned=False)
        self._last_payload = None
        self._default_detail = None
        self._active_detail = None
        self.structured_mode = False
        self.structured_signature = None
        if self.detail_pinned or self.detail_popup.visible:
            self.detail_pinned = False
            self._sync_pin_button()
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
        if self.on_lock_comp and item.get("id"):
            top.addWidget(_mini_btn(
                "锁",
                lambda _=False, cid=item["id"]: self._handle_lock_comp(cid),
                active=(rank == 1),
                tooltip="锁定此阵容：立即开启专属商店高亮、星级追踪与海克斯定向评分",
            ))
        if self.on_exclude_comp and item.get("id"):
            top.addWidget(_mini_btn(
                "避",
                lambda _=False, cid=item["id"]: self._handle_exclude_comp(cid),
                active=False,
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
            body.addWidget(ChampionPortrait(unit, self.icon_cache, size=self._portrait_px(36), is_star=unit["id"] in targets))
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
            card.clicked.connect(lambda c=card, d=detail: self._card_left_click(c, d))
            card.right_clicked.connect(lambda c=card, d=detail: self._card_right_click(c, d))
        self.structured_layout.addWidget(card)

    @staticmethod
    def _phase_banner(headline, tip):
        pbanner = QFrame()
        pbanner.setStyleSheet(
            "QFrame { background: rgba(229, 197, 122, 0.12); "
            "border: 1px solid rgba(229, 197, 122, 0.42); border-radius: 8px; }"
        )
        pbl = QVBoxLayout(pbanner)
        pbl.setContentsMargins(8, 5, 8, 5)
        pbl.setSpacing(2)
        ph_lbl = QLabel(headline or "")
        ph_lbl.setWordWrap(True)
        ph_lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        pbl.addWidget(ph_lbl)
        if tip:
            pt_lbl = QLabel(tip)
            pt_lbl.setWordWrap(True)
            pt_lbl.setStyleSheet(f"color: {FG_HEX}; font-size: 10.5px; border: none; background: transparent;")
            pbl.addWidget(pt_lbl)
        return pbanner

    def _add_smeech_actions(self, pbl, state, payload, *, active_pid=None):
        snap_row = QHBoxLayout()
        snap_row.setSpacing(4)
        snap_locked = bool(state.get("snapshot_locked"))
        sm_unlocked = bool(state.get("smeech_unlocked"))
        if active_pid in (None, "smeech") and not sm_unlocked:
            if self.on_capture_smeech_snapshot:
                snap_lbl = (
                    f"📸 重拍({state.get('snapshot_count', 0)}人)"
                    if snap_locked else "📸 拍快照"
                )
                snap_row.addWidget(_mini_btn(
                    snap_lbl,
                    self.on_capture_smeech_snapshot,
                    active=snap_locked,
                    tooltip="冻结当前场上棋子为快照，彻底防止史密奇方案随战斗帧反复横跳",
                ))
            if self.on_edit_smeech_snapshot:
                snap_row.addWidget(_mini_btn(
                    "✎ 改棋子",
                    self.on_edit_smeech_snapshot,
                    active=False,
                    tooltip="打开置顶小浮窗，一键删掉已卖旧卡或微调棋子，实时锁定差哪 1~2 张卡",
                ))
            if snap_locked and self.on_clear_smeech_snapshot:
                snap_row.addWidget(_mini_btn(
                    "× 解除",
                    self.on_clear_smeech_snapshot,
                    active=False,
                    tooltip="解除快照锁定，恢复自动识别",
                ))
        if active_pid is None and snap_row.count():
            pbl.addLayout(snap_row)
            snap_row = QHBoxLayout()
            snap_row.setSpacing(4)
        if active_pid is not None:
            snap_row.addStretch(1)
        if self.on_toggle_shop_hl_smeech and not sm_unlocked:
            sm_hl_on = bool(payload.get("shop_hl_smeech", True))
            snap_row.addWidget(_mini_btn(
                "🔓 亮史密奇:开" if sm_hl_on else "🔓 亮史密奇:关",
                self.on_toggle_shop_hl_smeech,
                active=sm_hl_on,
                tooltip="一键开启/关闭底部商店的「史密奇解锁工具牌」高亮框（拉九大搜不想混在一起时可一键关闭）",
            ))
        if active_pid is None and self.on_open_s19_tab:
            snap_row.addWidget(_mini_btn(
                "计算器", lambda: self.on_open_s19_tab("smeech"),
                tooltip="打开史密奇 9 非单人羁绊实时计算器",
            ))
        if self.on_toggle_smeech_unlocked:
            label = "跳过/已解"
            tip = "已解锁或放弃解锁史密奇时点击：立刻隐藏解锁建议并关闭牌库史密奇工具牌高亮（可随时撤销）"
            if active_pid is not None:
                label = "✓ 已跳过/已解" if sm_unlocked else "跳过/已解史密奇"
                tip = "已解锁或放弃解锁史密奇时点击：切入「9级拼5费 → 10级大成」并关闭史密奇工具牌高亮（再点可撤销）"
            snap_row.addWidget(_mini_btn(
                label, self.on_toggle_smeech_unlocked, active=sm_unlocked, tooltip=tip,
            ))
        if snap_row.count():
            pbl.addLayout(snap_row)

    def _add_smeech_solutions(self, cl, sm_cnt, smeech_sols, min_add, *, limit):
        r2_box = QFrame()
        r2_box.setStyleSheet(
            "QFrame { background: rgba(72, 199, 142, 0.07); "
            "border: 1px solid rgba(72, 199, 142, 0.34); border-radius: 7px; }"
        )
        r2_lay = QVBoxLayout(r2_box)
        r2_lay.setContentsMargins(6, 4, 6, 5)
        r2_lay.setSpacing(4)
        if sm_cnt >= 9:
            r2_title = "✓ 已凑齐 9/9 非单人羁绊，9级上场/备战即可直接解锁史密奇！"
            r2_lbl = QLabel(r2_title)
            r2_lbl.setWordWrap(True)
            r2_lbl.setStyleSheet(
                f"color: {SUCCESS_HEX}; font-size: 10.5px; font-weight: 700; border: none; background: transparent;"
            )
            r2_lay.addWidget(r2_lbl)
        elif smeech_sols:
            tier_hint = (
                f"最少 {min_add} 张 · 仅列 {min_add}~{min_add + 1} 张组合"
                if isinstance(min_add, int) and min_add >= 1
                else "可补齐组合"
            )
            r2_lbl = QLabel(f"可补齐羁绊组合（{tier_hint}）")
            r2_lbl.setStyleSheet(
                f"color: {SUCCESS_HEX}; font-size: 10px; font-weight: 700; border: none; background: transparent;"
            )
            r2_lay.addWidget(r2_lbl)
            for sol in smeech_sols[:limit]:
                sol_row = QFrame()
                has_shop = int(sol.get("shop_hits") or 0) > 0
                is_min = bool(sol.get("is_min"))
                sol_bg = "rgba(72, 199, 142, 0.16)" if has_shop else "rgba(255, 255, 255, 0.04)"
                sol_bd = "rgba(72, 199, 142, 0.58)" if has_shop else (
                    "rgba(229, 197, 122, 0.36)" if is_min else "rgba(255, 255, 255, 0.12)"
                )
                sol_row.setStyleSheet(
                    f"QFrame {{ background: {sol_bg}; border: 1px solid {sol_bd}; border-radius: 6px; }}"
                )
                new_t_txt = "、".join(sol.get("new_traits") or ())
                sol_row.setToolTip(
                    f"补亮羁绊：{new_t_txt or '9/9 非单人'} · 费用约 {sol.get('gold_cost', 0)} 金"
                )
                srl = QHBoxLayout(sol_row)
                srl.setContentsMargins(5, 3, 5, 3)
                srl.setSpacing(2)
                cnt_n = int(sol.get("add_count") or len(sol.get("add_units") or ()))
                badge_txt = f"最少{cnt_n}张" if is_min else f"+1·{cnt_n}张"
                badge_fg = GOLD_BRIGHT_HEX if is_min else "#9ED4FF"
                badge_bg = "rgba(229, 197, 122, 0.18)" if is_min else "rgba(92, 200, 255, 0.15)"
                blbl = QLabel(badge_txt)
                blbl.setIndent(0)
                blbl.setStyleSheet(
                    f"color: {badge_fg}; background: {badge_bg}; border: none; "
                    "border-radius: 4px; padding: 1px 4px; font-size: 9.5px; font-weight: 700;"
                )
                srl.addWidget(blbl)
                drops = list(sol.get("drop_units") or ())
                if drops:
                    drop_txt = "下" + "/".join(d.get("name", "") for d in drops) + "→"
                    dlbl = QLabel(drop_txt)
                    dlbl.setWordWrap(True)
                    dlbl.setStyleSheet(
                        "color: #FF9C9C; font-size: 9.5px; font-weight: 600; border: none; background: transparent;"
                    )
                    srl.addWidget(dlbl)
                adds = list(sol.get("add_units") or ())
                for a_idx, au in enumerate(adds):
                    if a_idx > 0:
                        pl_lbl = QLabel("+")
                        pl_lbl.setStyleSheet(
                            f"color: {MUTED_HEX}; font-size: 10px; font-weight: 700; border: none; background: transparent;"
                        )
                        srl.addWidget(pl_lbl)
                    srl.addWidget(
                        ChampionPortrait(
                            au, self.icon_cache, size=self._portrait_px(22),
                            owned=False, in_shop=bool(au.get("in_shop")), dim=False, show_name=False,
                        )
                    )
                    un_lbl = QLabel(au.get("name") or "")
                    un_lbl.setWordWrap(True)
                    un_fg = SUCCESS_HEX if au.get("in_shop") else FG_HEX
                    un_lbl.setStyleSheet(
                        f"color: {un_fg}; font-size: 10px; font-weight: 700; border: none; background: transparent;"
                    )
                    srl.addWidget(un_lbl)
                srl.addStretch(1)
                nt_short = "/".join((sol.get("new_traits") or ())[:2])
                if nt_short:
                    nt_lbl = QLabel("+" + nt_short)
                    nt_lbl.setWordWrap(True)
                    nt_lbl.setStyleSheet(
                        f"color: {MUTED_HEX}; font-size: 9.5px; border: none; background: transparent;"
                    )
                    srl.addWidget(nt_lbl)
                r2_lay.addWidget(sol_row)
        else:
            no_lbl = QLabel("当前人口下暂无免换大阵解法 · 点上方「✎ 改棋子」微调盘面或先拉9级")
            no_lbl.setWordWrap(True)
            no_lbl.setStyleSheet(
                f"color: {MUTED_HEX}; font-size: 10px; border: none; background: transparent;"
            )
            r2_lay.addWidget(no_lbl)
        cl.addWidget(r2_box)

    def _add_smeech_panel(self, layout, live, payload):
        if live.get("unlocked"):
            if live.get("manual_unlocked") and self.on_toggle_smeech_unlocked:
                row = QHBoxLayout()
                label = QLabel("✓ 已标记史密奇解锁")
                label.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
                row.addWidget(label, 1)
                row.addWidget(_mini_btn("撤销", self.on_toggle_smeech_unlocked))
                layout.addLayout(row)
            return
        if not live.get("show_on_card"):
            return

        count = live["count"]
        banner = self._phase_banner(f"🔓 史密奇解锁（{count}/9 非单人）", live["summary"])
        self._add_smeech_actions(banner.layout(), live, payload)
        layout.addWidget(banner)
        confirmed = live.get("recognized_source") in ("snapshot", "recap")
        if confirmed and live.get("recognized_units"):
            self._add_smeech_solutions(
                layout, count, live.get("solutions") or [], live.get("min_add_count"), limit=3,
            )
        elif not confirmed and count < 9:
            tip = QLabel("打开右侧【输出统计】1秒或点「📸 拍快照 / ✎ 改棋子」即可精确算出差哪 1~2 张卡")
            tip.setStyleSheet(f"color: {MUTED_HEX}; font-size: 9px;")
            tip.ensurePolished()
            available = self._rich_width() - 40
            text_width = tip.sizeHint().width() * self._effective_font_scale()
            if text_width > available:
                font = tip.font()
                font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 98 * available / text_width)
                tip.setFont(font)
            layout.addWidget(tip)

    def _add_locked_card(self, payload):
        sera_hl = payload.get("seraphine_highlight")
        card_tone = sera_hl["tone"] if sera_hl else None
        card = GlassCard(radius=11, active=True, tone=card_tone)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 9)
        cl.setSpacing(6)

        compact = self._compact_comp_id is not None
        sona_plan = payload.get("sona_plan")
        smeech_live = payload.get("smeech_live")
        if not compact:
            top = QHBoxLayout()
            top.setSpacing(5)
            nm = QLabel("★ " + payload["name"])
            nm.setFont(qfont(10, True))
            nm.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
            top.addWidget(nm, 1)
            if sona_plan and (self.on_set_sona_track or self.on_toggle_sona_track):
                cur_tr = sona_plan.get("track") or "ap"
                def _pick_track(nxt):
                    if self.on_set_sona_track:
                        self.on_set_sona_track(nxt)
                    elif self.on_toggle_sona_track:
                        self.on_toggle_sona_track()
                top.addWidget(_TrackSlideSwitch(cur_tr, _pick_track, scale=self.overlay_scale * self._font_scale))
            elif payload.get("pace_badge"):
                top.addWidget(pill_badge(payload["pace_badge"]))
            if self.on_toggle_list:
                top.addWidget(_mini_btn("看推荐", lambda: self.on_toggle_list(True)))
            if self.on_lock_comp:
                top.addWidget(_mini_btn("解锁", lambda: self._handle_lock_comp(None)))
            cl.addLayout(top)

            if sona_plan:
                phase_row = QHBoxLayout()
                phase_row.setSpacing(3)
                active_pid = sona_plan.get("active_phase")
                for ph in (sona_plan.get("phases") or []):
                    pid = ph["id"]
                    phase_row.addWidget(_mini_btn(
                        ph["label"],
                        lambda _=False, p=pid: self.on_set_sona_phase(p) if self.on_set_sona_phase else None,
                        active=(pid == active_pid),
                        tooltip="切换琴女阶段视图（再次点击当前阶段恢复自动跟随等级）",
                    ))
                phase_row.addStretch(1)
                if self.on_open_s19_tab or self.on_open_s19_tools:
                    phase_row.addWidget(_mini_btn(
                        "合奏池",
                        lambda: (self.on_open_s19_tab("collab") if self.on_open_s19_tab else self.on_open_s19_tools()),
                        active=(not sona_plan.get("has_collab_pool")),
                        tooltip="打开琴女合奏池反查：点选 2~3 张合奏卡唯一定位本局合奏池并同步商店高亮",
                    ))
                    phase_row.addWidget(_mini_btn(
                        "史密奇",
                        lambda: (self.on_open_s19_tab("smeech") if self.on_open_s19_tab else self.on_open_s19_tools()),
                        active=False,
                        tooltip="打开史密奇 9 非单人羁绊实时计算器",
                    ))
                cl.addLayout(phase_row)

                pbanner = self._phase_banner(sona_plan.get("headline"), sona_plan.get("tip"))
                pbl = pbanner.layout()
                if active_pid in ("smeech", "lv9") and (
                    self.on_capture_smeech_snapshot
                    or self.on_edit_smeech_snapshot
                    or self.on_toggle_smeech_unlocked
                ):
                    self._add_smeech_actions(pbl, sona_plan, payload, active_pid=active_pid)
                cl.addWidget(pbanner)
            elif smeech_live:
                self._add_smeech_panel(cl, smeech_live, payload)

            smeech_rec_units = list((sona_plan or {}).get("smeech_recognized_units") or ())
            smeech_sols = list((sona_plan or {}).get("smeech_solutions") or ())
            use_smeech_two_row = bool(
                sona_plan
                and sona_plan.get("active_phase") == "smeech"
                and not sona_plan.get("smeech_unlocked")
                and smeech_rec_units
            )
            if use_smeech_two_row:
                # Row 1: Currently recognized / snapshotted board units
                rec_src = str(sona_plan.get("smeech_recognized_source") or "recap")
                sm_cnt = int(sona_plan.get("smeech_count") or 0)
                if rec_src == "snapshot":
                    r1_title = f"📸 快照棋子（{len(smeech_rec_units)}人 · {sm_cnt}/9 非单人）"
                elif rec_src == "recap":
                    r1_title = f"识别到的场上棋子（{len(smeech_rec_units)}人 · {sm_cnt}/9 非单人）"
                else:
                    r1_title = f"当前盘面棋子（{len(smeech_rec_units)}人 · {sm_cnt}/9 非单人）"
                r1_box = QFrame()
                r1_box.setStyleSheet(
                    "QFrame { background: rgba(255, 255, 255, 0.04); "
                    "border: 1px solid rgba(229, 197, 122, 0.24); border-radius: 7px; }"
                )
                r1_lay = QVBoxLayout(r1_box)
                r1_lay.setContentsMargins(6, 4, 6, 5)
                r1_lay.setSpacing(3)
                r1_lbl = QLabel(r1_title)
                r1_lbl.setStyleSheet(
                    f"color: {FG_SOFT_HEX}; font-size: 10px; font-weight: 700; border: none; background: transparent;"
                )
                r1_lay.addWidget(r1_lbl)
                r1_grid = QGridLayout()
                r1_grid.setHorizontalSpacing(4)
                r1_grid.setVerticalSpacing(3)
                r1_cols = 5 if len(smeech_rec_units) <= 5 else 5
                for idx, unit in enumerate(smeech_rec_units[:10]):
                    rr, cc = divmod(idx, r1_cols)
                    r1_grid.addWidget(
                        ChampionPortrait(
                            unit, self.icon_cache, size=self._portrait_px(32),
                            stars=int(unit.get("stars") or 0),
                            owned=True, in_shop=bool(unit.get("in_shop")), dim=False, show_name=True,
                        ),
                        rr, cc, Qt.AlignmentFlag.AlignCenter,
                    )
                r1_lay.addLayout(r1_grid)
                cl.addWidget(r1_box)

                self._add_smeech_solutions(
                    cl, sm_cnt, smeech_sols, sona_plan.get("smeech_min_add_count"), limit=5,
                )
            else:
                if sona_plan and sona_plan.get("active_phase") != "lv10" and sona_plan.get("phase_roster"):
                    roster = sona_plan["phase_roster"]
                else:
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
                        uid_cur = unit.get("id")
                        is_three = bool(unit.get("is_three_star"))
                        click_cb = (
                            (lambda u=uid_cur, t=is_three: self.on_toggle_unit_star(u, t))
                            if (self.on_toggle_unit_star and uid_cur) else None
                        )
                        portrait_w = ChampionPortrait(
                            unit, self.icon_cache, size=self._portrait_px(40),
                            is_star=is_three,
                            stars=int(unit.get("stars") or 0),
                            owned=owned, in_shop=in_shop, dim=dim, show_name=True,
                            on_click=click_cb,
                        )
                        slot_note = str(unit.get("slot_note") or "").strip()
                        if slot_note:
                            badge_h = max(15, round(16 * self.overlay_scale * self._font_scale))
                            cell_box = QWidget()
                            cell_box.setStyleSheet("background: transparent;")
                            cell_box.setFixedSize(portrait_w.width(), portrait_w.height() + badge_h + 2)
                            cell_lay = QVBoxLayout(cell_box)
                            cell_lay.setContentsMargins(0, 0, 0, 0)
                            cell_lay.setSpacing(2)
                            cell_lay.addWidget(portrait_w, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                            if slot_note == "主C":
                                note_fg, note_bg = "#FFD27D", "rgba(255, 196, 86, 0.22)"
                            elif slot_note == "主T":
                                note_fg, note_bg = "#9ED4FF", "rgba(92, 200, 255, 0.20)"
                            else:
                                note_fg, note_bg = GOLD_BRIGHT_HEX, "rgba(229, 197, 122, 0.16)"
                            note_lbl = QLabel(slot_note)
                            note_lbl.setFixedHeight(badge_h)
                            note_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                            note_lbl.setStyleSheet(
                                f"color: {note_fg}; background: {note_bg}; border: none; "
                                "border-radius: 4px; padding: 0px 4px; font-size: 9.5px; font-weight: 700;"
                            )
                            cell_lay.addWidget(note_lbl, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                            grid.addWidget(cell_box, r, c, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                        else:
                            grid.addWidget(portrait_w, r, c, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                    cl.addLayout(grid)

            if payload.get("phase_footer_line"):
                pf = QLabel(payload["phase_footer_line"])
                pf.setWordWrap(True)
                pf.setStyleSheet(
                    f"color: {GOLD_BRIGHT_HEX}; background: rgba(229, 197, 122, 0.11); "
                    "border: 1px solid rgba(229, 197, 122, 0.32); border-radius: 6px; "
                    "padding: 3px 7px; font-size: 10px; font-weight: 600;"
                )
                cl.addWidget(pf)

            if payload.get("roster_progress_line"):
                pr = QLabel(payload["roster_progress_line"])
                pr.setWordWrap(True)
                pr.setStyleSheet(
                    f"color: {FG_SOFT_HEX}; background: rgba(255, 255, 255, 0.04); "
                    "border-radius: 6px; padding: 3px 7px; font-size: 10.5px; font-weight: 600;"
                )
                cl.addWidget(pr)
        elif (sona_plan and sona_plan.get("headline")) or (
            not sona_plan and smeech_live and smeech_live.get("show_on_card") and not smeech_live.get("unlocked")
        ):
            sp_c = QLabel(sona_plan["headline"] if sona_plan else smeech_live["summary"])
            sp_c.setWordWrap(bool(sona_plan))
            sp_c.setStyleSheet(
                f"background: rgba(229, 197, 122, 0.14); color: {GOLD_BRIGHT_HEX}; "
                "border: 1px solid rgba(229, 197, 122, 0.40); border-radius: 7px; "
                "padding: 3px 7px; font-size: 10.5px; font-weight: 700;"
            )
            if not sona_plan:
                sp_c.setToolTip(smeech_live["summary"])
                sp_c.ensurePolished()
                sp_c.setText(sp_c.fontMetrics().elidedText(
                    sp_c.text(), Qt.TextElideMode.ElideRight,
                    int((self._compact_width() - 66) / self._effective_font_scale()),
                ))
            cl.addWidget(sp_c)
        if payload.get("unlock_line"):
            ul = QLabel("🔒 " + payload["unlock_line"])
            ul.setWordWrap(True)
            ul.setStyleSheet(
                "background: rgba(255, 166, 77, 0.18); color: #FFD29D; "
                "border: 1px solid rgba(255, 166, 77, 0.55); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
            )
            cl.addWidget(ul)
        if payload.get("emblem_line"):
            em = QLabel("✦ " + payload["emblem_line"])
            em.setWordWrap(True)
            em.setStyleSheet(
                f"background: rgba(186, 134, 252, 0.16); color: #E2C6FF; "
                "border: 1px solid rgba(186, 134, 252, 0.45); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
            )
            cl.addWidget(em)
        if payload.get("artifact_line"):
            ar = QLabel("✦ " + payload["artifact_line"])
            ar.setWordWrap(True)
            ar.setStyleSheet(
                "background: rgba(255, 179, 71, 0.16); color: #FFD18A; "
                "border: 1px solid rgba(255, 179, 71, 0.55); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
            )
            cl.addWidget(ar)

        if payload.get("shop_line"):
            lbl = QLabel("● " + payload["shop_line"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"background: {SUCCESS_BG}; color: {SUCCESS_HEX}; border-radius: 7px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
            cl.addWidget(lbl)
        if payload.get("idle_item_line"):
            idl = QLabel("⚡ " + payload["idle_item_line"])
            idl.setWordWrap(True)
            idl.setStyleSheet(
                "background: rgba(92, 200, 255, 0.16); color: #AEE6FF; "
                "border: 1px solid rgba(92, 200, 255, 0.50); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
            )
            cl.addWidget(idl)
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
        if payload.get("craft_caution_line"):
            cc = QLabel("⚠ " + payload["craft_caution_line"])
            cc.setWordWrap(True)
            cc.setStyleSheet(
                "background: rgba(255, 179, 71, 0.16); color: #FFD18A; "
                "border: 1px solid rgba(255, 179, 71, 0.50); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10px; font-weight: 700;"
            )
            cl.addWidget(cc)
        if payload.get("carousel_line"):
            lbl = QLabel(payload["carousel_line"])
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
            cl.addWidget(lbl)
        if payload.get("reforge_line"):
            rf = QLabel("↻ " + payload["reforge_line"])
            rf.setWordWrap(True)
            rf.setStyleSheet(
                "background: rgba(92, 200, 255, 0.12); color: #7ED8FF; "
                "border: 1px solid rgba(92, 200, 255, 0.35); border-radius: 7px; "
                "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
            )
            cl.addWidget(rf)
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
        if compact and cl.count() == 0:
            waiting = QLabel("暂无即时建议")
            waiting.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            cl.addWidget(waiting)
        if not compact and payload.get("comp_id"):
            cl.addWidget(_mini_btn("精简建议", self._enter_compact_advice,
                tooltip="只看当前已有装备、选秀、运营、节奏等建议，隐藏阵容名称和棋子列表"))
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
            card.clicked.connect(lambda c=card, d=detail: self._card_left_click(c, d))
            card.right_clicked.connect(lambda c=card, d=detail: self._card_right_click(c, d))
        self.structured_layout.addWidget(card)

    def _add_augment_card(self, item, rank):
        fit_tone = item.get("fit_tone")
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
        if self._compact_comp_id is not None:
            nm.setWordWrap(True)
        top.addWidget(nm, 1)
        if self._compact_comp_id is not None:
            cl.addLayout(top)
            badge_text = QLabel(item["tags"])
            badge_text.setWordWrap(True)
            color = SUCCESS_HEX if fit_tone == "good" else ("#FF9B8A" if fit_tone == "warn" else GOLD_BRIGHT_HEX)
            badge_text.setStyleSheet(f"color: {color}; font-size: 10px; font-weight: 600;")
            cl.addWidget(badge_text)
        else:
            if fit_tone == "good":
                top.addWidget(pill_badge(item["tags"], color=SUCCESS_HEX, bg="rgba(72,199,142,0.16)", border="rgba(72,199,142,0.42)"))
            elif fit_tone == "warn":
                top.addWidget(pill_badge(item["tags"], color="#FF9B8A", bg="rgba(255,107,107,0.16)", border="rgba(255,107,107,0.42)"))
            elif fit_tone == "gold":
                top.addWidget(pill_badge(item["tags"], color=GOLD_BRIGHT_HEX, bg="rgba(229,197,122,0.22)", border="rgba(229,197,122,0.55)"))
            else:
                top.addWidget(pill_badge(item["tags"]))
            cl.addLayout(top)
        if item.get("fit_summary"):
            fs = QLabel(item["fit_summary"])
            fs.setWordWrap(True)
            fs_color = "#FF9B8A" if fit_tone == "warn" else (SUCCESS_HEX if fit_tone == "good" else GOLD_BRIGHT_HEX)
            fs.setStyleSheet(f"color: {fs_color}; font-size: 10px; font-weight: 600;")
            cl.addWidget(fs)
        if item.get("recommended_comps_line"):
            rc = QLabel(item["recommended_comps_line"])
            rc.setWordWrap(True)
            rc.setStyleSheet(
                "background: rgba(92, 200, 255, 0.13); color: #9CE0FF; "
                "border: 1px solid rgba(92, 200, 255, 0.36); border-radius: 6px; "
                "padding: 2px 6px; font-size: 10px; font-weight: 700;"
            )
            cl.addWidget(rc)
        if item.get("unlocks") and not item.get("recommended_comps_line"):
            ul = QLabel(item["unlocks"])
            ul.setWordWrap(True)
            ul.setStyleSheet(f"color: {WARN_HEX}; font-size: 10px; font-weight: 700;")
            cl.addWidget(ul)
        detail = item.get("detail")
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
            card.right_clicked.connect(lambda c=card, d=detail: self._card_right_click(c, d))
        if item.get("id") and self.on_pick_augment:
            card.clicked.connect(lambda aid=item["id"], ucid=item.get("unlocks_comp_id"): self._handle_pick_augment(aid, ucid))
        self.structured_layout.addWidget(card)

    def _add_artifact_card(self, item, rank):
        fit_tone = item.get("fit_tone")
        card = GlassCard(radius=11, active=(rank == 1), tone="gold" if fit_tone == "gold" else None)
        cl = QHBoxLayout(card)
        cl.setContentsMargins(9, 7, 9, 7)
        cl.setSpacing(8)
        pix = self.icon_cache.get(item.get("id"), 30, item=True, radius=6)
        if pix:
            ic = QLabel()
            ic.setPixmap(pix)
            ic.setFixedSize(30, 30)
            ic.setStyleSheet("border: 1.5px solid rgba(255, 179, 71, 0.70); border-radius: 6px;")
            cl.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(5)
        pr = QLabel("★ 首选" if rank == 1 else f"#{rank}")
        pr.setFont(qfont(9, True))
        pr.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if rank == 1 else MUTED_HEX};")
        top.addWidget(pr)
        nm = QLabel(item["name"])
        nm.setFont(qfont(10, True))
        nm.setStyleSheet(f"color: {FG_HEX};")
        if self._compact_comp_id is not None:
            nm.setWordWrap(True)
        top.addWidget(nm, 1)
        if self._compact_comp_id is not None:
            col.addLayout(top)
            badge_text = QLabel(item["tags"])
            badge_text.setWordWrap(True)
            color = SUCCESS_HEX if fit_tone == "good" else ("#FF9B8A" if fit_tone == "warn" else GOLD_BRIGHT_HEX)
            badge_text.setStyleSheet(f"color: {color}; font-size: 10px; font-weight: 600;")
            col.addWidget(badge_text)
        else:
            if fit_tone == "gold":
                top.addWidget(pill_badge(item["tags"], color=GOLD_BRIGHT_HEX, bg="rgba(229,197,122,0.22)", border="rgba(229,197,122,0.55)"))
            elif fit_tone == "good":
                top.addWidget(pill_badge(item["tags"], color=SUCCESS_HEX, bg="rgba(72,199,142,0.16)", border="rgba(72,199,142,0.42)"))
            elif fit_tone == "warn":
                top.addWidget(pill_badge(item["tags"], color="#FF9B8A", bg="rgba(255,107,107,0.16)", border="rgba(255,107,107,0.42)"))
            else:
                top.addWidget(pill_badge(item["tags"]))
            col.addLayout(top)
        if item.get("summary"):
            sm = QLabel(item["summary"])
            sm.setWordWrap(True)
            sm_color = "#FF9B8A" if fit_tone == "warn" else (GOLD_BRIGHT_HEX if fit_tone == "gold" else (SUCCESS_HEX if fit_tone == "good" else FG_SOFT_HEX))
            sm.setStyleSheet(f"color: {sm_color}; font-size: 10px; font-weight: 600;")
            col.addWidget(sm)
        if item.get("advice_line"):
            adv_txt = str(item["advice_line"])
            adv = QLabel(adv_txt)
            adv.setWordWrap(True)
            adv_color = "#FFB86C" if "⚠" in adv_txt else "#7CF0BD"
            adv.setStyleSheet(f"color: {adv_color}; font-size: 9.5px; font-weight: 600;")
            col.addWidget(adv)
        cl.addLayout(col, 1)
        detail = item.get("detail")
        if detail:
            card.hovered.connect(lambda entered, c=card, d=detail: self._card_hover(c, d, entered))
            card.right_clicked.connect(lambda c=card, d=detail: self._card_right_click(c, d))
        self.structured_layout.addWidget(card)

    def _add_pending_augment_choices(self, payload, *, compact=False):
        pending = payload.get("pending_aug_pick") or []
        if pending and self.on_pick_augment:
            prow = QVBoxLayout() if compact else QHBoxLayout()
            prow.setSpacing(4)
            pl = QLabel("刚选了？")
            pl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 10px; font-weight: 700;")
            prow.addWidget(pl)
            for opt in pending[:3]:
                prow.addWidget(_mini_btn(
                    opt["name"],
                    lambda _=False, x=opt["id"]: self._handle_pick_augment(x, None),
                    active=True,
                    tooltip="轻点补记本轮所选海克斯",
                ))
            if self.on_dismiss_pending_aug:
                prow.addWidget(_mini_btn("忽略" if compact else "×", self.on_dismiss_pending_aug, tooltip="忽略"))
            if not compact:
                prow.addStretch(1)
            self.structured_layout.addLayout(prow)

    def _add_owned_augments_row(self, payload):
        self._add_pending_augment_choices(payload)
        chips = payload.get("owned_augment_chips") or []
        if not chips:
            if payload.get("owned_aug_line"):
                al = QLabel(payload["owned_aug_line"])
                al.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                self.structured_layout.addWidget(al)
            elif self.on_add_augment and not payload.get("stage1_compact") and not payload.get("is_stage1"):
                erow = QHBoxLayout()
                erow.setSpacing(4)
                el = QLabel("已选海克斯：暂无")
                el.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                erow.addWidget(el)
                erow.addWidget(_mini_btn(
                    "+ 补录",
                    self.on_add_augment,
                    tooltip="手动搜索并补录已选海克斯",
                ))
                erow.addStretch(1)
                self.structured_layout.addLayout(erow)
            return
        row = QHBoxLayout()
        row.setSpacing(4)
        lbl = QLabel("已选：")
        lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
        row.addWidget(lbl)
        for chip in chips[:4]:
            aid = chip["id"]
            name = chip["name"]
            if self.on_pick_augment:
                btn = _mini_btn(
                    f"{name} ×",
                    lambda _=False, x=aid: self._handle_pick_augment(x, None),
                    tooltip="点击移除该已选海克斯",
                )
                row.addWidget(btn)
            else:
                row.addWidget(pill_badge(name))
            sw_list = chip.get("switch_choices") or []
            if sw_list and self.on_switch_auto_augment:
                ids = [c["id"] for c in sw_list if c.get("id")]
                if len(ids) >= 2 and aid in ids:
                    nxt = ids[(ids.index(aid) + 1) % len(ids)]
                    nxt_name = next((c["name"] for c in sw_list if c["id"] == nxt), nxt)
                    row.addWidget(_mini_btn(
                        "换",
                        lambda _=False, o=aid, n=nxt: self.on_switch_auto_augment(o, n),
                        active=True,
                        tooltip=f"自动记录纠偏：切换为本轮另一个候选「{nxt_name}」",
                    ))
            if aid in ("DA_WorththeWait", "DA_WorththeWaitII") and self.on_pick_worth_wait_unit:
                ww = payload.get("worth_wait_state") or {}
                ww_cost = 2 if aid == "DA_WorththeWaitII" else 1
                ww_name = ww.get("unit_name")
                ww_btn = _mini_btn(
                    f"送:{ww_name}" if ww_name else f"选{ww_cost}费送牌",
                    lambda _=False, c=ww_cost: self._open_worth_wait_menu(c),
                    active=True,
                    tooltip="指定「值得等待」每回合赠送的弈子，立即推荐对应直通阵容",
                )
                row.addWidget(ww_btn)
        if self.on_add_augment and len(chips) < 4:
            row.addWidget(_mini_btn(
                "+",
                self.on_add_augment,
                tooltip="手动搜索并补录已选海克斯",
            ))
        row.addStretch(1)
        self.structured_layout.addLayout(row)

    def _open_worth_wait_menu(self, cost: int):
        if not self.on_pick_worth_wait_unit or not self._catalog:
            return
        from PySide6.QtWidgets import QMenu
        champs = (self._catalog.entities.get("champions") or {})
        cands = sorted(
            (
                (info.get("name") or uid, uid)
                for uid, info in champs.items()
                if isinstance(info, dict) and int(info.get("cost") or 0) == int(cost)
            ),
            key=lambda x: x[0],
        )
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {SURFACE_HEX}; color: {FG_HEX}; border: 1px solid {GOLD_HEX}; "
            "border-radius: 8px; padding: 4px; font-size: 11px; }"
            f"QMenu::item {{ padding: 4px 12px; border-radius: 4px; }}"
            f"QMenu::item:selected {{ background-color: #2E2A1E; color: {GOLD_BRIGHT_HEX}; }}"
        )
        clear_act = menu.addAction("清除指定（改为自动识别场上棋子）")
        clear_act.triggered.connect(lambda _=False: self.on_pick_worth_wait_unit(None))
        menu.addSeparator()
        for nm, uid in cands:
            act = menu.addAction(nm)
            act.triggered.connect(lambda _=False, u=uid: self.on_pick_worth_wait_unit(u))
        menu.exec(QCursor.pos())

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
        if self._dragging or self._resizing:
            self._deferred_structured = (payload, show, catalog)
            return
        self._catalog = catalog
        previous_payload = self._last_payload or {}
        self._last_payload = payload
        # Preserve the user's display choice across existing selection/confirmation
        # screens belonging to the same lock. Unlock/change target still clears it.
        if self._compact_comp_id is not None and (
                payload.get("mode") not in ("locked", "augments", "artifacts") or
                payload.get("comp_id") != self._compact_comp_id):
            self._leave_compact_advice(redraw=False, restore_pinned=False)
        self._default_detail = payload.get("default_detail")
        self.icon_cache.sync(catalog)
        self.structured_mode = True
        self.text = None
        mismatch = payload.get("client_mismatch")
        mismatch_sig = (
            (mismatch.get("current"), mismatch.get("detected"))
            if isinstance(mismatch, dict) else None
        )
        signature = payload.get("signature")
        extra_sig = (mismatch_sig, payload.get("pool_count"))
        if signature != self.structured_signature or extra_sig != getattr(self, "_structured_extra_sig", None):
            # Always clear pending/hovered card refs before swapping out child cards so _hover_timer never fires on deleted C++ widgets.
            self._hover_timer.stop()
            self._pending_hover = None
            self._hovered_card = None
            was_popup_visible = bool(self.detail_popup.visible)
            cursor_in_popup = bool(
                was_popup_visible
                and self.detail_popup.frameGeometry().adjusted(-6, -6, 6, 6).contains(QCursor.pos())
            )
            refreshed_popup = self._find_updated_detail(payload) if (self.detail_pinned or was_popup_visible) else None
            keep_existing_popup = bool(
                was_popup_visible
                and self._active_detail is not None
                and (self.detail_pinned or cursor_in_popup)
            )
            if not self.detail_pinned and not (was_popup_visible and refreshed_popup) and not keep_existing_popup:
                self._hide_popup_now()
            self.structured_signature = signature
            self._structured_extra_sig = extra_sig

            # Build the entire new page OFF-TREE (detached QWidget) so the live visible layered window
            # NEVER has an empty 0-height intermediate state that collapses upward on Windows DWM!
            old_container = self.structured_container
            new_container = QWidget()
            self._reset_advice_body_background(new_container)
            compact = self._compact_comp_id is not None
            if compact:
                new_container.setMaximumWidth(self._compact_width() - 20)
            else:
                new_container.setFixedWidth(max(200, self._rich_width() - 20))
            new_layout = QVBoxLayout(new_container)
            new_layout.setContentsMargins(0, 2, 0, 0)
            new_layout.setSpacing(6)
            self.structured_layout = new_layout

            if isinstance(mismatch, dict) and mismatch.get("label"):
                mm_bar = QHBoxLayout()
                mm_bar.setSpacing(6)
                mm_lbl = QLabel("⚠ " + str(mismatch["label"]))
                mm_lbl.setWordWrap(True)
                mm_lbl.setStyleSheet(
                    "background: rgba(244, 184, 96, 0.16); color: #FFD27A; "
                    "border: 1px solid rgba(244, 184, 96, 0.55); border-radius: 7px; "
                    "padding: 3px 7px; font-size: 10.5px; font-weight: 700;"
                )
                mm_bar.addWidget(mm_lbl, 1)
                if self.on_switch_client_mode and mismatch.get("detected"):
                    target_client = str(mismatch["detected"])
                    mm_bar.addWidget(_mini_btn(
                        str(mismatch.get("btn") or "一键切换"),
                        lambda _=False, m=target_client: self.on_switch_client_mode(m),
                        active=True,
                        tooltip="自动切换至当前前台游戏对应的客户端模式",
                    ))
                self.structured_layout.addLayout(mm_bar)

            mode = payload.get("mode", "comps")
            if mode == "augments":
                aug_bar = QVBoxLayout() if compact else QHBoxLayout()
                aug_bar.setSpacing(6)
                tl = QLabel(payload.get("target_line") or "海克斯三选一推荐")
                if compact:
                    tl.setWordWrap(True)
                tl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
                aug_bar.addWidget(tl, 0 if compact else 1)
                if payload.get("comp_id") and not compact:
                    aug_bar.addWidget(_mini_btn("精简建议", self._enter_compact_advice))
                if self.on_exit_augment:
                    aug_bar.addWidget(_mini_btn("← 返回阵容", self.on_exit_augment, active=True, tooltip="退出海克斯界面，回到当前盘面阵容推荐"))
                self.structured_layout.addLayout(aug_bar)
                for idx, item in enumerate(payload.get("items", [])[:3], 1):
                    self._add_augment_card(item, idx)
            elif mode == "artifacts":
                art_bar = QVBoxLayout() if compact else QHBoxLayout()
                art_bar.setSpacing(6)
                tl = QLabel(payload.get("target_line") or "装备锻造器推荐")
                if compact:
                    tl.setWordWrap(True)
                tl.setStyleSheet("color: #FFD18A; font-size: 11px; font-weight: 700;")
                art_bar.addWidget(tl, 0 if compact else 1)
                if payload.get("comp_id") and not compact:
                    art_bar.addWidget(_mini_btn("精简建议", self._enter_compact_advice))
                if self.on_exit_augment:
                    art_bar.addWidget(_mini_btn("← 返回阵容", self.on_exit_augment, active=True, tooltip="退出装备选择界面，回到当前盘面阵容推荐"))
                self.structured_layout.addLayout(art_bar)
                for idx, item in enumerate(payload.get("items", [])[:5], 1):
                    self._add_artifact_card(item, idx)
            elif mode == "locked":
                if compact:
                    self._add_pending_augment_choices(payload, compact=True)
                self._add_locked_card(payload)
                if compact:
                    line = payload.get("owned_aug_line")
                    if not line:
                        chips = payload.get("owned_augment_chips") or []
                        line = "已选：" + " · ".join(c["name"] for c in chips) if chips else ""
                    if line:
                        summary = QLabel(line)
                        summary.setWordWrap(True)
                        summary.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                        self.structured_layout.addWidget(summary)
                else:
                    self._add_owned_augments_row(payload)
            else:
                if payload.get("has_target") and self.on_toggle_list:
                    bar = QHBoxLayout()
                    lbl = QLabel("当前预览 Top 3 推荐")
                    lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    bar.addWidget(lbl, 1)
                    bar.addWidget(_mini_btn("返回锁阵专注", lambda: self.on_toggle_list(False), active=True))
                    self.structured_layout.addLayout(bar)
                elif payload.get("is_stage1") and not payload.get("stage1_compact") and self.on_toggle_list:
                    bar = QHBoxLayout()
                    lbl = QLabel("一阶段参考方向预览")
                    lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    bar.addWidget(lbl, 1)
                    bar.addWidget(_mini_btn("返回极简", lambda: self.on_toggle_list(False), active=True))
                    self.structured_layout.addLayout(bar)
                if payload.get("opener_banner"):
                    banner = QLabel(payload["opener_banner"])
                    banner.setWordWrap(True)
                    banner.setStyleSheet(
                        f"background: {BG_HEX}; color: {GOLD_BRIGHT_HEX}; "
                        f"border: 1px solid {GOLD_DIM_HEX}; border-left: 3px solid {GOLD_HEX}; "
                        "border-radius: 7px; padding: 4px 8px; font-size: 10.5px; font-weight: 700;"
                    )
                    self.structured_layout.addWidget(banner)
                bought_badges = payload.get("opener_bought_badges") or []
                if bought_badges:
                    brow = QHBoxLayout()
                    brow.setSpacing(4)
                    bl = QLabel("已购：")
                    bl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    brow.addWidget(bl)
                    for b in bought_badges[:5]:
                        pix = self.icon_cache.get(b["id"], 16, item=False, radius=4)
                        brow.addWidget(_BoughtUnitChip(
                            b["id"], b["name"], b["count"], pix,
                            on_adjust=self.on_adjust_stage1_bought,
                        ))
                    brow.addStretch(1)
                    self.structured_layout.addLayout(brow)
                if payload.get("emblem_line"):
                    em = QLabel("✦ " + payload["emblem_line"])
                    em.setWordWrap(True)
                    em.setStyleSheet(
                        "background: rgba(186, 134, 252, 0.16); color: #E2C6FF; "
                        "border: 1px solid rgba(186, 134, 252, 0.45); border-radius: 7px; "
                        "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
                    )
                    self.structured_layout.addWidget(em)
                if payload.get("artifact_line"):
                    ar = QLabel("✦ " + payload["artifact_line"])
                    ar.setWordWrap(True)
                    ar.setStyleSheet(
                        "background: rgba(255, 179, 71, 0.16); color: #FFD18A; "
                        "border: 1px solid rgba(255, 179, 71, 0.55); border-radius: 7px; "
                        "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
                    )
                    self.structured_layout.addWidget(ar)
                items = payload.get("items", [])
                if payload.get("stage1_compact"):
                    if payload.get("stage1_preview_line"):
                        prow = QHBoxLayout()
                        prow.setSpacing(5)
                        pl = QLabel(payload["stage1_preview_line"])
                        pl.setWordWrap(True)
                        pl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                        prow.addWidget(pl, 1)
                        if self.on_toggle_list:
                            prow.addWidget(_mini_btn(
                                "看阵容",
                                lambda: self.on_toggle_list(True),
                                tooltip="提前展开 Top 3 阵容推荐",
                            ))
                        self.structured_layout.addLayout(prow)
                elif not items:
                    pool_cnt = int(payload.get("pool_count") or 0)
                    if pool_cnt > 0:
                        p_empty = QHBoxLayout()
                        p_empty.setSpacing(6)
                        el = QLabel(
                            f"⚠ 当前自定义推荐池（{pool_cnt} 套）暂无匹配阵容（可能受海克斯门槛或数据源限制）"
                        )
                        el.setWordWrap(True)
                        el.setStyleSheet(
                            "background: rgba(244, 184, 96, 0.14); color: #FFD27A; "
                            "border: 1px solid rgba(244, 184, 96, 0.45); border-radius: 7px; "
                            "padding: 5px 8px; font-size: 10.5px; font-weight: 600;"
                        )
                        p_empty.addWidget(el, 1)
                        if self.on_disable_comp_pool:
                            p_empty.addWidget(_mini_btn(
                                "关闭池限制",
                                self.on_disable_comp_pool,
                                active=True,
                                tooltip="关闭自定义推荐池限制，立即恢复全榜阵容推荐",
                            ))
                        self.structured_layout.addLayout(p_empty)
                    else:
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
                if payload.get("reforge_line"):
                    rf = QLabel("↻ " + payload["reforge_line"])
                    rf.setWordWrap(True)
                    rf.setStyleSheet(
                        "background: rgba(92, 200, 255, 0.12); color: #7ED8FF; "
                        "border: 1px solid rgba(92, 200, 255, 0.35); border-radius: 8px; "
                        "padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
                    )
                    self.structured_layout.addWidget(rf)
                if payload.get("shop_line"):
                    sh = QLabel(payload["shop_line"])
                    sh.setWordWrap(True)
                    sh.setStyleSheet(f"background: {SUCCESS_BG}; color: {SUCCESS_HEX}; border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: 700;")
                    self.structured_layout.addWidget(sh)
                self._add_owned_augments_row(payload)
            show_collab_shortcut = bool(
                not compact
                and (self.on_open_s19_tab or self.on_open_s19_tools)
                and mode in ("comps", "locked")
            )
            if (payload.get("footer") or show_collab_shortcut) and not compact:
                foot_row = QHBoxLayout()
                # Leave right padding so the bottom-right resize grip never overlaps the collab shortcut button.
                foot_row.setContentsMargins(0, 0, 14 if show_collab_shortcut else 0, 0)
                foot_row.setSpacing(6)
                if payload.get("footer"):
                    ft = QLabel(payload["footer"])
                    ft.setWordWrap(True)
                    ft.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                    foot_row.addWidget(ft, 1)
                else:
                    foot_row.addStretch(1)
                if show_collab_shortcut:
                    gid = payload.get("collab_group_id") or (payload.get("sona_plan") or {}).get("collab_group_id")
                    has_collab = bool(payload.get("has_collab_pool") or (payload.get("sona_plan") or {}).get("has_collab_pool"))
                    collab_lbl = f"🎵 合奏#{gid}" if gid else ("🎵 已选合奏" if has_collab else "🎵 选合奏")
                    collab_btn = _mini_btn(
                        collab_lbl,
                        lambda: (self.on_open_s19_tab("collab") if self.on_open_s19_tab else self.on_open_s19_tools()),
                        active=has_collab,
                        tooltip="快捷打开琴女合奏棋子选择（不切出游戏即可定本局合奏池并一键锁琴女）",
                    )
                    foot_row.addWidget(collab_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.structured_layout.addLayout(foot_row)

            # Deeply polish & activate the off-tree container BEFORE touching the visible overlay!
            eff_scale = self._effective_font_scale()
            if abs(eff_scale - 1.0) >= 0.01:
                _apply_font_scale_recursive(new_container, eff_scale)
            _show_layout_widgets(new_layout)
            new_layout.invalidate()
            new_layout.activate()
            if not compact and not payload.get("sona_plan") and (payload.get("smeech_live") or {}).get("show_on_card"):
                # Reserve the wrapped height before the shell sizes the solution rows.
                new_container.setMinimumHeight(max(0, new_layout.totalHeightForWidth(new_container.width())))

            self.setUpdatesEnabled(False)
            try:
                # A scroll area owns its widget and would delete it on setWidget.
                # Detach the old body explicitly and swap only while updates
                # are disabled, preserving upstream's off-tree build semantics.
                scroll_value = self.compact_scroll.verticalScrollBar().value()
                old_idx = self.shell_layout.indexOf(old_container)
                if self.compact_scroll.widget() is old_container:
                    self.compact_scroll.takeWidget()
                if compact:
                    if old_idx >= 0:
                        self.shell_layout.removeWidget(old_container)
                    self.compact_scroll.setWidget(new_container)
                else:
                    insert_idx = old_idx if old_idx >= 0 else self.shell_layout.indexOf(self.compact_scroll)
                    self.shell_layout.insertWidget(insert_idx, new_container)
                # Reparenting can change the inherited palette in either mode.
                new_container.ensurePolished()
                self._reset_advice_body_background(new_container)
                self.structured_container = new_container
                if old_container is not None:
                    old_container.hide()
                    self.shell_layout.removeWidget(old_container)
                    old_container.setParent(None)
                    old_container.deleteLater()
                if show and (self.detail_pinned or was_popup_visible):
                    refreshed = refreshed_popup or self._find_updated_detail(payload)
                    if refreshed:
                        self._active_detail = refreshed
                        self.detail_popup.show_for(None, self, refreshed, self._catalog, pinned=self.detail_pinned)
                    elif keep_existing_popup:
                        pass
                    elif not self.detail_pinned:
                        self._hide_popup_now()
                self._apply_collapse_layout()
                if compact:
                    reset_scroll = (
                        mode != previous_payload.get("mode") or
                        bool(payload.get("pending_aug_pick")) != bool(previous_payload.get("pending_aug_pick"))
                    )
                    self.compact_scroll.verticalScrollBar().setValue(0 if reset_scroll else scroll_value)
            finally:
                self.setUpdatesEnabled(True)
        self._set_visible(show)

    def hide_overlay(self):
        self._set_visible(False)

    def close_overlay(self):
        self.detail_pinned = False
        self._hide_popup_now()
        PinnedRecipeTooltip.hide_if_open()
        self.detail_popup.close()
        self.close()
