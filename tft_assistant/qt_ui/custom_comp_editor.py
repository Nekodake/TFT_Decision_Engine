"""Interactive 4x7 hex positioning, equipment, and tempo-notes custom composition editor."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout,
    QScrollArea, QTextEdit, QToolTip, QVBoxLayout, QWidget,
)
from .localized import QComboBox, QDialog, QLabel, QLineEdit, QPushButton

from ..comp_library import CompLibrary
from ..custom_comps import (
    PACE_CHOICES, clone_from_existing_comp, encode_tde_share_code,
    import_comp_from_code, normalize_custom_comp,
)
from ..data import normalized
from ..i18n import ui_text
from ..s19_mechanics import evaluate_board_traits, load_s19_mechanics
from ..team_planner import encode_team_code
from .theme import (
    BG_HEX, COST_COLORS, FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_HEX,
    MUTED_HEX, SUCCESS_HEX, WARN_HEX, apply_dark_titlebar, qfont,
)
from .widgets import (
    ChampionPortrait, GlassCard, PillToggle, QtIconCache, SegmentedSwitch, pill_badge,
)


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class InteractiveHexBoardWidget(QWidget):
    """Interactive 4x7 hex board supporting click-to-select/move, drag-and-drop swap, and right-click remove."""

    selection_changed = Signal(int)   # selected board_index (-1 if none)
    board_changed = Signal()

    def __init__(self, catalog, icon_cache, *, height=264, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.icon_cache = icon_cache
        self.cells: dict[int, dict] = {}  # board_index -> {"id", "board_index", "stars", "items"}
        self.selected_index: int = -1
        self._hover_index: int = -1
        self._drag_origin: int = -1
        self._dragging: bool = False
        self._press_pos: QPointF | None = None
        self._centers: dict[int, tuple[float, float, float]] = {}  # idx -> (cx, cy, radius)
        self.setMinimumHeight(height)
        self.setFixedHeight(height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_cells(self, position_units):
        self.cells = {}
        for row in (position_units or []):
            bidx = row.get("board_index")
            uid = row.get("id")
            if isinstance(bidx, int) and 0 <= bidx < 28 and uid:
                self.cells[bidx] = {
                    "id": uid,
                    "board_index": bidx,
                    "stars": 3 if row.get("stars") == 3 else 2,
                    "items": list(row.get("items") or [])[:3],
                }
        if self.selected_index not in self.cells:
            self.selected_index = next(iter(self.cells), -1)
        self.update()
        self.selection_changed.emit(self.selected_index)
        self.board_changed.emit()

    def export_cells(self) -> list[dict]:
        return [dict(self.cells[idx], board_index=idx, items=list(self.cells[idx]["items"]))
                for idx in sorted(self.cells)]

    def placed_unit_ids(self) -> set[str]:
        return {entry["id"] for entry in self.cells.values()}

    def find_unit_index(self, uid: str) -> int:
        for idx, entry in self.cells.items():
            if entry["id"] == uid:
                return idx
        return -1

    def place_champion(self, uid: str, preferred_index: int | None = None) -> int:
        existing = self.find_unit_index(uid)
        if existing >= 0:
            self.selected_index = existing
            self.update()
            self.selection_changed.emit(existing)
            return existing
        if preferred_index is not None and 0 <= preferred_index < 28 and preferred_index not in self.cells:
            target = preferred_index
        else:
            # Fill intuitive front & back rows first
            order = (*range(0, 7), *range(21, 28), *range(7, 21))
            target = next((idx for idx in order if idx not in self.cells), -1)
        if target < 0:
            return -1
        self.cells[target] = {"id": uid, "board_index": target, "stars": 2, "items": []}
        self.selected_index = target
        self.update()
        self.selection_changed.emit(target)
        self.board_changed.emit()
        return target

    def remove_at(self, idx: int):
        if idx not in self.cells:
            return
        del self.cells[idx]
        if self.selected_index == idx:
            self.selected_index = next(iter(self.cells), -1)
            self.selection_changed.emit(self.selected_index)
        self.update()
        self.board_changed.emit()

    def _compute_geometry(self):
        w, h = float(self.width()), float(self.height())
        pad_x, pad_y = 14.0, 12.0
        avail_w = max(80.0, w - 2 * pad_x)
        avail_h = max(80.0, h - 2 * pad_y)
        r_w = avail_w / (7.5 * math.sqrt(3))
        r_h = avail_h / 6.5
        r = max(12.0, min(r_w, r_h))
        dx = math.sqrt(3) * r
        dy = 1.5 * r
        total_w = 7.5 * dx
        total_h = 3.0 * dy + 2.0 * r
        ox = (w - total_w) / 2.0 + dx * 0.5
        oy = (h - total_h) / 2.0 + r
        self._centers = {}
        for row in range(4):
            for col in range(7):
                idx = row * 7 + col
                cx = ox + col * dx + (dx * 0.5 if row % 2 == 1 else 0.0)
                cy = oy + row * dy
                self._centers[idx] = (cx, cy, r)
        return r

    def _hit_test(self, pos: QPointF) -> int:
        if not self._centers:
            self._compute_geometry()
        best_idx = -1
        best_d2 = 1e18
        px, py = pos.x(), pos.y()
        for idx, (cx, cy, r) in self._centers.items():
            d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 <= (r * 0.96) ** 2 and d2 < best_d2:
                best_d2 = d2
                best_idx = idx
        return best_idx

    def _move_or_swap(self, src: int, dst: int):
        if src == dst or src not in self.cells or not (0 <= dst < 28):
            return
        if dst in self.cells:
            self.cells[src], self.cells[dst] = self.cells[dst], self.cells[src]
            self.cells[src]["board_index"] = src
            self.cells[dst]["board_index"] = dst
        else:
            unit = self.cells.pop(src)
            unit["board_index"] = dst
            self.cells[dst] = unit
        self.selected_index = dst
        self.update()
        self.selection_changed.emit(dst)
        self.board_changed.emit()

    def mousePressEvent(self, event):
        idx = self._hit_test(event.position())
        if event.button() == Qt.MouseButton.RightButton:
            if idx in self.cells:
                self.remove_at(idx)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position()
            self._dragging = False
            if idx in self.cells:
                self._drag_origin = idx
                self.selected_index = idx
                self.update()
                self.selection_changed.emit(idx)
            elif idx >= 0 and self.selected_index in self.cells:
                # Click empty hex while a board unit is selected -> quick-move unit there
                self._drag_origin = -1
                self._move_or_swap(self.selected_index, idx)
            else:
                self._drag_origin = -1
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        idx = self._hit_test(event.position())
        if self._drag_origin >= 0 and self._press_pos is not None:
            if (event.position() - self._press_pos).manhattanLength() > 6:
                self._dragging = True
        if idx != self._hover_index:
            self._hover_index = idx
            if idx in self.cells and self.catalog:
                u = self.cells[idx]
                nm = self.catalog.name(u["id"])
                it_names = " / ".join(self.catalog.name(i) for i in u.get("items") or [])
                tip = f"{nm}{' ★★★（优先追三）' if u.get('stars') == 3 else ' ★★（默认追二）'}"
                if it_names:
                    tip += f"\n装备：{it_names}"
                tip += "\n左键拖拽换位 · 右键移出"
                self.setToolTip(tip)
                QToolTip.showText(event.globalPosition().toPoint(), ui_text(tip), self)
            else:
                self.setToolTip("点击空白格可移动当前选中棋子 · 右键已放棋子可移出")
                QToolTip.hideText()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin >= 0:
            if self._dragging:
                dst = self._hit_test(event.position())
                if dst >= 0 and dst != self._drag_origin:
                    self._move_or_swap(self._drag_origin, dst)
            self._drag_origin = -1
            self._dragging = False
            self._press_pos = None
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        self._hover_index = -1
        self.update()
        super().leaveEvent(event)

    @staticmethod
    def _hex_poly(cx: float, cy: float, r: float) -> QPolygonF:
        pts = []
        for k in range(6):
            ang = math.radians(60 * k - 30)
            pts.append(QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)))
        return QPolygonF(pts)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        # Board surface backdrop
        bg_rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(QPen(QColor(229, 197, 122, 48), 1.0))
        painter.setBrush(QColor(14, 17, 25, 225))
        painter.drawRoundedRect(bg_rect, 12, 12)

        r = self._compute_geometry()
        for idx in range(28):
            cx, cy, _ = self._centers[idx]
            poly = self._hex_poly(cx, cy, r - 1.5)
            path = QPainterPath()
            path.addPolygon(poly)

            cell = self.cells.get(idx)
            is_sel = idx == self.selected_index
            is_hov = idx == self._hover_index

            if cell is None:
                painter.setBrush(QColor(34, 42, 58, 175) if is_hov else QColor(24, 29, 41, 165))
                painter.setPen(QPen(QColor(229, 197, 122, 140 if is_hov else 42), 1.4 if is_hov else 1.0))
                painter.drawPath(path)
                continue

            uid = cell["id"]
            info = (self.catalog.entities["champions"].get(uid, {}) if self.catalog else {})
            cost = info.get("cost") or 1
            cost_color = QColor(COST_COLORS.get(cost, "#A6B0C0"))
            is_star = cell.get("stars") == 3

            # Draw clipped champion portrait inside hex
            painter.save()
            painter.setClipPath(path)
            pix = self.icon_cache.get(uid, round(r * 2.0), item=False, radius=0) if self.icon_cache else None
            if pix:
                painter.drawPixmap(round(cx - r), round(cy - r), round(r * 2), round(r * 2), pix)
            else:
                painter.fillPath(path, QColor(36, 44, 62))
                painter.setPen(QColor(FG_HEX))
                painter.setFont(qfont(8, True))
                name = ui_text(self.catalog.name(uid) if self.catalog else uid)
                painter.drawText(QRectF(cx - r, cy - 10, r * 2, 20), Qt.AlignmentFlag.AlignCenter, name[:3])
            painter.restore()

            # Hex border (cost color, or glowing bright gold if selected)
            border_color = QColor(GOLD_BRIGHT_HEX) if is_sel else (QColor("#FFD966") if is_star else cost_color)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border_color, 3.0 if is_sel else (2.4 if is_star else 1.9)))
            painter.drawPath(path)

            if is_sel:
                glow = QColor(GOLD_BRIGHT_HEX)
                glow.setAlpha(70)
                painter.setPen(QPen(glow, 5.5))
                painter.drawPath(path)

            # ★★★ golden badge at top of hex
            if is_star:
                pill = QRectF(cx - 17, cy - r + 1, 34, 12)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(16, 14, 10, 225))
                painter.drawRoundedRect(pill, 5, 5)
                painter.setPen(QColor("#FFD966"))
                painter.setFont(qfont(7, True))
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, "★★★")

            # Tiny equipped item icons along bottom of hex (up to 3)
            items = cell.get("items") or []
            if items and self.icon_cache:
                isz = max(12, min(15, round(r * 0.48)))
                total_iw = len(items) * (isz + 1) - 1
                ix0 = cx - total_iw / 2.0
                iy = cy + r - isz - 1
                for k, iid in enumerate(items[:3]):
                    ipix = self.icon_cache.get(iid, isz, item=True, radius=3)
                    if ipix:
                        rx = round(ix0 + k * (isz + 1))
                        painter.setPen(QPen(QColor(12, 14, 20, 230), 1.2))
                        painter.setBrush(QColor(12, 14, 20, 230))
                        painter.drawRoundedRect(QRectF(rx - 0.5, iy - 0.5, isz + 1, isz + 1), 3, 3)
                        painter.drawPixmap(rx, round(iy), isz, isz, ipix)

        # Drag feedback indicator
        if self._dragging and self._hover_index >= 0 and self._hover_index != self._drag_origin:
            cx, cy, _ = self._centers[self._hover_index]
            poly = self._hex_poly(cx, cy, r - 1.5)
            painter.setBrush(QColor(92, 200, 255, 55))
            painter.setPen(QPen(QColor("#5CC8FF"), 2.4))
            painter.drawPolygon(poly)

        painter.end()


class QtCustomCompEditorDialog(QDialog):
    """Golden-Spatula-style custom composition editor: 4x7 hex board, per-unit 3 items, early holders & notes."""

    def __init__(self, catalog, comp_data=None, *, on_save=None, on_delete=None, on_copy_code=None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.on_save = on_save
        self.on_delete = on_delete
        self.on_copy_code = on_copy_code
        self.icon_cache = QtIconCache()
        self.icon_cache.sync(catalog)
        self.mechanics = load_s19_mechanics()

        self._editing_id = str(comp_data["id"]) if (isinstance(comp_data, dict) and str(comp_data.get("id", "")).startswith("custom:")) else None
        initial = normalize_custom_comp(comp_data or {"name": ""}, catalog=catalog) if comp_data else None
        self._board_mode: str = "final"
        self._final_cells: list[dict] = list((initial or {}).get("position_units") or [])
        self._early_cells: list[dict] = self._hydrate_early_cells((initial or {}).get("early_units") or [])
        self.early_unit_ids: list[str] = [u["id"] for u in self._early_cells if u.get("id")]
        self._cost_filter = "all"
        self._item_cat_filter = "all"
        self._picker_tab = "champions"
        self._template_choices: list[tuple[str, str, str]] = []  # (label, source, comp_id)

        self.setWindowTitle("编辑自定义阵容 · TDE" if self._editing_id else "新建自定义阵容 · TDE")
        self.resize(1120, 760)
        self.setMinimumSize(940, 640)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Header Bar: Title + Clone Template + Import/Export Codes + Clear
        top = QHBoxLayout()
        top.setSpacing(6)
        title = QLabel("自定义阵容编辑器")
        title.setFont(qfont(13, True))
        title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        top.addWidget(title)
        top.addStretch(1)

        tpl_lbl = QLabel("从攻略克隆：")
        tpl_lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        top.addWidget(tpl_lbl)
        self.template_combo = QComboBox()
        self.template_combo.setFixedWidth(195)
        self._populate_templates()
        top.addWidget(self.template_combo)
        load_tpl_btn = QPushButton("载入")
        load_tpl_btn.setProperty("variant", "ghost")
        load_tpl_btn.clicked.connect(self._load_selected_template)
        top.addWidget(load_tpl_btn)

        self.import_code_btn = QPushButton("导入阵容码")
        self.import_code_btn.setProperty("variant", "gold")
        self.import_code_btn.setToolTip("粘贴云顶官方阵容码 (02...TFTSet19) 或 TDE 完整分享码 (TDE1:...) 直接导入")
        self.import_code_btn.clicked.connect(self._open_import_code_dialog)
        top.addWidget(self.import_code_btn)

        self.share_code_btn = QPushButton("导出TDE码")
        self.share_code_btn.setProperty("variant", "ghost")
        self.share_code_btn.setToolTip("生成 TDE1 完整分享码（含 4×7 站位、装备、前期过渡与笔记，发给群友一键无损导入）")
        self.share_code_btn.clicked.connect(self._copy_tde_share_code)
        top.addWidget(self.share_code_btn)

        self.copy_code_btn = QPushButton("复制游戏码")
        self.copy_code_btn.setProperty("variant", "ghost")
        self.copy_code_btn.setToolTip("生成云顶小队规划器阵容码（02...TFTSet19，游戏内 Ctrl+V 导入）")
        self.copy_code_btn.clicked.connect(self._copy_team_code)
        top.addWidget(self.copy_code_btn)

        clear_btn = QPushButton("清空")
        clear_btn.setProperty("variant", "ghost")
        clear_btn.clicked.connect(self._clear_board)
        top.addWidget(clear_btn)
        root.addLayout(top)

        # Main 2-column content
        mid = QHBoxLayout()
        mid.setSpacing(12)

        # Left column: Meta + Live Traits + Interactive Hex Board + Selected Unit Inspector + Notes
        left_col = QVBoxLayout()
        left_col.setSpacing(8)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        nl = QLabel("阵容名")
        nl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11.5px; font-weight: 700;")
        meta_row.addWidget(nl)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：我的赌狗德莱文 / 独家琴女九五…")
        if initial and comp_data and comp_data.get("name"):
            self.name_input.setText(initial["name"])
        meta_row.addWidget(self.name_input, 1)

        pl = QLabel("节奏")
        pl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11.5px; font-weight: 700;")
        meta_row.addWidget(pl)
        self.pace_combo = QComboBox()
        self.pace_combo.addItems(list(PACE_CHOICES))
        if initial and initial.get("pace_badge") in PACE_CHOICES:
            self.pace_combo.setCurrentText(initial["pace_badge"])
        else:
            self.pace_combo.setCurrentText("灵活运营")
        self.pace_combo.setFixedWidth(104)
        meta_row.addWidget(self.pace_combo)
        left_col.addLayout(meta_row)

        # Board mode switch: Final 4x7 Board vs Optional Early Transition 4x7 Board
        bmode_row = QHBoxLayout()
        bmode_row.setSpacing(8)
        self.board_mode_switch = SegmentedSwitch(
            {"final": "最终大成站位", "early": "前期过渡站位（可选）"},
            "final",
        )
        self.board_mode_switch.changed.connect(self._switch_board_mode)
        bmode_row.addWidget(self.board_mode_switch)
        self.board_mode_hint = QLabel("留空前期站位时，系统会自动按最终阵推演 4/6 人口过渡阵")
        self.board_mode_hint.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10.5px;")
        bmode_row.addWidget(self.board_mode_hint, 1)
        left_col.addLayout(bmode_row)

        # Live active S19 traits strip
        self.traits_label = QLabel("已激活羁绊：请从右侧英雄库点击添加棋子到下方 4×7 蜂巢棋盘")
        self.traits_label.setWordWrap(True)
        self.traits_label.setStyleSheet(
            f"background: rgba(255,255,255,0.04); border: 1px solid rgba(229,197,122,0.20); "
            f"border-radius: 8px; padding: 5px 9px; color: {FG_SOFT_HEX}; font-size: 11px;"
        )
        left_col.addWidget(self.traits_label)

        # Interactive 4x7 Hex Board
        self.board = InteractiveHexBoardWidget(catalog, self.icon_cache, height=256)
        self.board.selection_changed.connect(self._refresh_inspector)
        self.board.board_changed.connect(self._on_board_changed)
        left_col.addWidget(self.board)

        bhint = QLabel("操作：左键点击/拖拽换位 · 点击空位移动选中棋子 · 右键移出棋子 · 选中棋子后在右侧「装备库」点选装备")
        bhint.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10.5px;")
        left_col.addWidget(bhint)

        # Selected Unit Inspector Card
        self.inspector_card = GlassCard(radius=10, active=True, clickable=False)
        insp_lay = QHBoxLayout(self.inspector_card)
        insp_lay.setContentsMargins(10, 8, 10, 8)
        insp_lay.setSpacing(10)
        self.insp_portrait_box = QHBoxLayout()
        self.insp_portrait_box.setContentsMargins(0, 0, 0, 0)
        insp_lay.addLayout(self.insp_portrait_box)

        insp_info = QVBoxLayout()
        insp_info.setSpacing(4)
        self.insp_title = QLabel("未选中棋子")
        self.insp_title.setFont(qfont(10.5, True))
        self.insp_title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        insp_info.addWidget(self.insp_title)

        insp_ctrl = QHBoxLayout()
        insp_ctrl.setSpacing(8)
        self.star_toggle = PillToggle("★★★ 优先追三（未勾选默认追二）")
        self.star_toggle.setToolTip("棋子默认按追二星处理；勾选后标为金框 ★★★ 核心追三，并在商店中优先高亮")
        self.star_toggle.toggled.connect(self._toggle_selected_star)
        insp_ctrl.addWidget(self.star_toggle)
        self.remove_unit_btn = QPushButton("移出棋盘")
        self.remove_unit_btn.setProperty("variant", "ghost")
        self.remove_unit_btn.clicked.connect(lambda: self.board.remove_at(self.board.selected_index))
        insp_ctrl.addWidget(self.remove_unit_btn)
        insp_ctrl.addStretch(1)
        insp_info.addLayout(insp_ctrl)
        insp_lay.addLayout(insp_info, 1)

        # 3 clickable item slots for selected unit
        slots_col = QVBoxLayout()
        slots_col.setSpacing(3)
        sl_lbl = QLabel("该棋子配装（点图标卸下）")
        sl_lbl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
        slots_col.addWidget(sl_lbl)
        self.item_slots_row = QHBoxLayout()
        self.item_slots_row.setSpacing(6)
        slots_col.addLayout(self.item_slots_row)
        insp_lay.addLayout(slots_col)
        left_col.addWidget(self.inspector_card)

        # Tempo & Gameplay Notes Card
        notes_card = GlassCard(radius=10, clickable=False)
        nlay = QVBoxLayout(notes_card)
        nlay.setContentsMargins(10, 8, 10, 8)
        nlay.setSpacing(6)
        ntitle = QLabel("运营注释（锁阵后同步展示在悬浮窗与详情弹窗）")
        ntitle.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px; font-weight: 700;")
        notes_header = QHBoxLayout()
        notes_header.addWidget(ntitle, 1)
        self.smeech_helper_chk = QCheckBox("启用史密奇解锁悬浮窗")
        self.smeech_helper_chk.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11px;")
        self.smeech_helper_chk.setToolTip(
            "勾选后，即使最终阵容没有史密奇，锁阵悬浮窗也会显示史密奇 9 个非单人羁绊解锁建议和快照面板。"
            "最终阵容或过渡阵容包含史密奇时默认自动启用。"
        )
        self._load_board_options(initial or {})
        notes_header.addWidget(self.smeech_helper_chk)
        nlay.addLayout(notes_header)

        self.tempo_input = QLineEdit()
        self.tempo_input.setPlaceholderText("升人口 / D牌节点，如：2-1升4 → 3-2升6慢D追三星 → 三星后上8补五费")
        if initial and initial.get("tempo_note"):
            self.tempo_input.setText(initial["tempo_note"])
        nlay.addWidget(self.tempo_input)

        self.notes_edit = QTextEdit()
        self.notes_edit.setPlaceholderText("自由填写开局条件、海克斯偏好、站位对位、转职去向或后期变阵笔记…")
        self.notes_edit.setMinimumHeight(92)
        self.notes_edit.setStyleSheet(
            f"QTextEdit {{ background: rgba(255,255,255,0.045); border: 1px solid rgba(229,197,122,0.22); "
            f"border-radius: 8px; padding: 6px 8px; color: {FG_HEX}; font-size: 11.5px; }}"
        )
        if initial and initial.get("notes"):
            self.notes_edit.setPlainText(initial["notes"])
        nlay.addWidget(self.notes_edit, 1)
        left_col.addWidget(notes_card, 1)

        mid.addLayout(left_col, 6)

        # Right column: Tabbed Picker (英雄库 / 装备库 / 前期打工)
        right_card = GlassCard(radius=12, clickable=False)
        rlay = QVBoxLayout(right_card)
        rlay.setContentsMargins(10, 10, 10, 10)
        rlay.setSpacing(8)

        self.picker_switch = SegmentedSwitch(
            {"champions": "英雄库", "items": "装备库", "early": "前期打工"},
            "champions",
        )
        self.picker_switch.changed.connect(self._on_picker_tab_changed)
        rlay.addWidget(self.picker_switch)

        self.picker_search = QLineEdit()
        self.picker_search.setPlaceholderText("搜索英雄名 / 羁绊…")
        self.picker_search.textChanged.connect(lambda _: self._render_picker())
        rlay.addWidget(self.picker_search)

        self.subfilter_row = QHBoxLayout()
        self.subfilter_row.setSpacing(4)
        rlay.addLayout(self.subfilter_row)

        self.early_summary = QLabel("")
        self.early_summary.setWordWrap(True)
        self.early_summary.setStyleSheet("color: #5CC8FF; font-size: 11px; font-weight: 600;")
        self.early_summary.hide()
        rlay.addWidget(self.early_summary)

        self.picker_scroll = QScrollArea()
        self.picker_scroll.setWidgetResizable(True)
        self.picker_host = QWidget()
        self.picker_host.setObjectName("editorPickerHost")
        self.picker_host.setStyleSheet("#editorPickerHost { background: transparent; }")
        self.picker_grid = QGridLayout(self.picker_host)
        self.picker_grid.setContentsMargins(2, 2, 6, 2)
        self.picker_grid.setHorizontalSpacing(6)
        self.picker_grid.setVerticalSpacing(6)
        self.picker_scroll.setWidget(self.picker_host)
        rlay.addWidget(self.picker_scroll, 1)

        mid.addWidget(right_card, 4)
        root.addLayout(mid, 1)

        # Footer Bar
        foot = QHBoxLayout()
        foot.setSpacing(8)
        if self._editing_id and self.on_delete:
            del_btn = QPushButton("删除此阵容")
            del_btn.setProperty("variant", "ghost")
            del_btn.setStyleSheet("QPushButton { color: #FF8A8A; }")
            del_btn.clicked.connect(self._delete_current)
            foot.addWidget(del_btn)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11.5px;")
        foot.addWidget(self.status_label, 1)

        cancel_btn = QPushButton("取消")
        cancel_btn.setProperty("variant", "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        if self._editing_id:
            save_as_new_btn = QPushButton("另存为新阵容")
            save_as_new_btn.setProperty("variant", "ghost")
            save_as_new_btn.setToolTip("保留原阵容不变，以当前摆盘与配装新增一套独立自建阵容")
            save_as_new_btn.clicked.connect(lambda: self._save_current(lock_after=False, as_new=True))
            foot.addWidget(save_as_new_btn)

        save_lock_btn = QPushButton("保存并锁阵")
        save_lock_btn.setProperty("variant", "gold")
        save_lock_btn.clicked.connect(lambda: self._save_current(lock_after=True))
        foot.addWidget(save_lock_btn)

        save_btn = QPushButton("保存阵容")
        save_btn.setProperty("variant", "primary")
        save_btn.clicked.connect(lambda: self._save_current(lock_after=False))
        foot.addWidget(save_btn)
        root.addLayout(foot)

        self._rebuild_subfilters()
        if self._final_cells:
            self.board.set_cells(self._final_cells)
        else:
            self._refresh_inspector(-1)
            self._on_board_changed()
        self._render_picker()

    def _hydrate_early_cells(self, early_units: list[dict]) -> list[dict]:
        """Ensure every custom early_unit has a valid unique board_index for 4x7 hex editing."""
        used = set()
        cells = []
        open_order = (*range(0, 7), *range(21, 28), *range(7, 21))
        for eu in (early_units or []):
            if not isinstance(eu, dict) or not eu.get("id"):
                continue
            bidx = eu.get("board_index")
            if not isinstance(bidx, int) or not (0 <= bidx < 28) or bidx in used:
                bidx = next((idx for idx in open_order if idx not in used), None)
            if bidx is None:
                continue
            used.add(bidx)
            cells.append({
                "id": eu["id"],
                "board_index": bidx,
                "stars": 3 if eu.get("stars") == 3 else (2 if eu.get("stars") == 2 else 1),
                "items": list(eu.get("items") or [])[:3],
            })
        return cells

    def _sync_active_board_storage(self):
        exported = self.board.export_cells()
        if self._board_mode == "early":
            self._early_cells = exported
            self.early_unit_ids = [u["id"] for u in self._early_cells if u.get("id")]
        else:
            self._final_cells = exported

    def _switch_board_mode(self, mode: str):
        if mode not in ("final", "early") or mode == self._board_mode:
            return
        self._sync_active_board_storage()
        self._board_mode = mode
        if mode == "early":
            self.board_mode_hint.setText("正在编辑「前期过渡站位」：可自由摆 4~6 张低费卡并给打工卡穿过渡装")
            self.board.set_cells(self._early_cells)
        else:
            self.board_mode_hint.setText("留空前期站位时，系统会自动按最终阵推演 4/6 人口过渡阵")
            self.board.set_cells(self._final_cells)
        self._render_picker()

    def _populate_templates(self):
        self.template_combo.clear()
        self._template_choices = []
        self.template_combo.addItem("选择热门阵容克隆微调…")
        self._template_choices.append(("", "", ""))
        if not self.catalog:
            return
        for src, prefix in (("metatft", "统计"), ("academy", "专家")):
            try:
                lib = CompLibrary(self.catalog, src)
                for entry in lib.entries("win", "", False, limit=18):
                    lbl = f"[{prefix}] {entry['name']}"
                    self._template_choices.append((lbl, src, str(entry["id"])))
                    self.template_combo.addItem(lbl)
            except Exception:
                pass

    def _load_board_options(self, draft):
        self.smeech_helper_chk.setChecked(bool(draft.get("smeech_helper")))
        # Preserve transition data without a dedicated editor tab.
        self._transition_data = {
            key: draft[key] for key in ("mid_units", "early_tab_label", "mid_tab_label") if draft.get(key)
        }

    def _load_selected_template(self):
        idx = self.template_combo.currentIndex()
        if idx <= 0 or idx >= len(self._template_choices):
            return
        _, src, cid = self._template_choices[idx]
        draft = clone_from_existing_comp(self.catalog, cid, source=src)
        self._load_board_options(draft)
        if not self.name_input.text().strip():
            self.name_input.setText(draft["name"])
        if draft.get("pace_badge") in PACE_CHOICES:
            self.pace_combo.setCurrentText(draft["pace_badge"])
        self.tempo_input.setText(draft.get("tempo_note") or "")
        self.notes_edit.setPlainText(draft.get("notes") or "")
        self._final_cells = list(draft.get("position_units") or [])
        self._early_cells = self._hydrate_early_cells(draft.get("early_units") or [])
        self.early_unit_ids = [u["id"] for u in self._early_cells if u.get("id")]
        self.board.set_cells(self._early_cells if self._board_mode == "early" else self._final_cells)
        self._render_picker()
        self.status_label.setText(f"已载入模板「{draft['name']}」（含最终站位与前期过渡），可自由拖拽微调。")

    def _clear_board(self):
        self.smeech_helper_chk.setChecked(False)
        self.board.set_cells([])
        if self._board_mode == "early":
            self._early_cells = []
            self.early_unit_ids = []
        else:
            self._final_cells = []
        self._render_picker()

    def _copy_team_code(self):
        self._sync_active_board_storage()
        units = [{"id": u["id"]} for u in self._final_cells]
        if not units or not self.catalog:
            self.status_label.setText("请先在棋盘上放置至少 1 名棋子再复制阵容码。")
            return
        code = encode_team_code(units, self.catalog.season, catalog=self.catalog)
        if not code:
            self.status_label.setText("当前棋盘暂无法生成阵容码。")
            return
        name = self.name_input.text().strip() or "自建阵容"
        if self.on_copy_code:
            self.on_copy_code(code, name)
        else:
            QApplication.clipboard().setText(code)
        self.status_label.setText(f"已复制「{name}」小队规划器阵容码（游戏内 Ctrl+V 导入）。")
        self.status_label.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11.5px; font-weight: 600;")

    def _copy_tde_share_code(self):
        self._sync_active_board_storage()
        if not self._final_cells or not self.catalog:
            self.status_label.setText("请先在棋盘上放置至少 1 名棋子再导出 TDE 分享码。")
            self.status_label.setStyleSheet(f"color: {WARN_HEX}; font-size: 11.5px; font-weight: 600;")
            return
        payload = self.build_payload()
        code = encode_tde_share_code(payload, catalog=self.catalog)
        QApplication.clipboard().setText(code)
        self.status_label.setText(
            f"已复制「{payload['name']}」TDE 完整分享码（含 4×7 站位/装备/前期/笔记，群友粘贴即可无损导入）。"
        )
        self.status_label.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11.5px; font-weight: 600;")

    def apply_imported_code(self, code_text: str, *, auto_fill_items: bool = True) -> dict:
        """Decode a Riot TFT team code or TDE1 share code and populate the editor fields & hex board."""
        res = import_comp_from_code(code_text, self.catalog, auto_fill_items=auto_fill_items)
        if not res.get("ok"):
            return res
        draft = res["comp"]
        self._load_board_options(draft)
        if res.get("kind") == "tde_share" or not self.name_input.text().strip():
            self.name_input.setText(draft["name"])
        if draft.get("pace_badge") in PACE_CHOICES:
            self.pace_combo.setCurrentText(draft["pace_badge"])
        if res.get("kind") != "tft_planner":
            self.tempo_input.setText(draft.get("tempo_note") or "")
            self.notes_edit.setPlainText(draft.get("notes") or "")
        self._final_cells = list(draft.get("position_units") or [])
        self._early_cells = self._hydrate_early_cells(draft.get("early_units") or [])
        self.early_unit_ids = [u["id"] for u in self._early_cells if u.get("id")]
        self._board_mode = "final"
        self.board_mode_switch.set_value("final", emit=False)
        self.board_mode_hint.setText("留空前期站位时，系统会自动按最终阵推演 4/6 人口过渡阵")
        self.board.set_cells(self._final_cells)
        self._render_picker()
        self.status_label.setText(res.get("summary") or f"已导入阵容「{draft['name']}」。")
        self.status_label.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11.5px; font-weight: 600;")
        return res

    def _open_import_code_dialog(self):
        dlg = QtImportCompCodeDialog(self.catalog, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.imported_code_text is not None:
            self.apply_imported_code(dlg.imported_code_text, auto_fill_items=dlg.auto_fill_items)

    def _on_board_changed(self):
        self._sync_active_board_storage()
        placed = self.board.export_cells()
        uids = [u["id"] for u in placed]
        item_cnt = sum(len(u.get("items") or []) for u in placed)
        mode_lbl = "前期过渡" if self._board_mode == "early" else "最终大成"
        self.status_label.setText(
            f"当前({mode_lbl})：{len(placed)} 名棋子 · {item_cnt} 件装备 | 最终 {len(self._final_cells)} 人 · 前期 {len(self._early_cells)} 人"
        )
        if not uids:
            self.traits_label.setText("已激活羁绊：请从右侧「英雄库」点击添加棋子到 4×7 蜂巢棋盘")
            self.traits_label.setStyleSheet(
                f"background: rgba(255,255,255,0.04); border: 1px solid rgba(229,197,122,0.18); "
                f"border-radius: 8px; padding: 5px 9px; color: {MUTED_HEX}; font-size: 11px;"
            )
            return
        try:
            ev = evaluate_board_traits(uids, mechanics=self.mechanics)
            act = list(ev.get("non_unique_active") or []) + list(ev.get("unique_active") or [])
            act.sort(key=lambda r: (-r.get("count", 0), r.get("name", "")))
            if act:
                txt = "  ·  ".join(f"{t['count']} {t['name']}" for t in act[:9])
                self.traits_label.setText("◆ 激活羁绊：" + txt)
                self.traits_label.setStyleSheet(
                    f"background: rgba(229,197,122,0.10); border: 1px solid rgba(229,197,122,0.34); "
                    f"border-radius: 8px; padding: 5px 9px; color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;"
                )
            else:
                self.traits_label.setText("当前棋子尚未触发羁绊（继续添加同羁绊弈子）")
                self.traits_label.setStyleSheet(
                    f"background: rgba(255,255,255,0.04); border: 1px solid rgba(229,197,122,0.18); "
                    f"border-radius: 8px; padding: 5px 9px; color: {FG_SOFT_HEX}; font-size: 11px;"
                )
        except Exception:
            pass
        if self._picker_tab == "champions":
            self._render_picker(preserve_scroll=True)

    def _refresh_inspector(self, idx: int):
        _clear_layout(self.insp_portrait_box)
        _clear_layout(self.item_slots_row)
        cell = self.board.cells.get(idx)
        if not cell or not self.catalog:
            self.insp_title.setText("未选中棋子（点击棋盘上任意棋子即可配装或标三星）")
            self.star_toggle.setEnabled(False)
            self.star_toggle.blockSignals(True)
            self.star_toggle.setChecked(False)
            self.star_toggle.blockSignals(False)
            self.remove_unit_btn.setEnabled(False)
            for _ in range(3):
                empty = QLabel("+")
                empty.setFixedSize(32, 32)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setStyleSheet(
                    f"background: rgba(255,255,255,0.03); color: {MUTED_HEX}; "
                    "border: 1px dashed rgba(229,197,122,0.28); border-radius: 6px; font-size: 14px;"
                )
                self.item_slots_row.addWidget(empty)
            return

        uid = cell["id"]
        info = self.catalog.entities["champions"].get(uid, {})
        unit_obj = {"id": uid, "name": self.catalog.name(uid), "cost": info.get("cost") or 1}
        self.insp_portrait_box.addWidget(
            ChampionPortrait(unit_obj, self.icon_cache, size=44, is_star=(cell.get("stars") == 3), show_name=False)
        )
        r_idx, c_idx = divmod(idx, 7)
        self.insp_title.setText(f"{unit_obj['name']}  ·  {unit_obj['cost']}费  ·  第{r_idx + 1}排第{c_idx + 1}列")
        self.star_toggle.setEnabled(True)
        self.star_toggle.blockSignals(True)
        self.star_toggle.setChecked(cell.get("stars") == 3)
        self.star_toggle.blockSignals(False)
        self.remove_unit_btn.setEnabled(True)

        items = list(cell.get("items") or [])
        for slot_i in range(3):
            if slot_i < len(items):
                iid = items[slot_i]
                btn = QPushButton()
                btn.setFixedSize(32, 32)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                pix = self.icon_cache.get(iid, 28, item=True, radius=5)
                if pix:
                    btn.setIcon(pix)
                    btn.setIconSize(pix.size())
                btn.setToolTip(f"{self.catalog.name(iid)}（点击卸下）")
                btn.setStyleSheet(
                    "QPushButton { background: rgba(229,197,122,0.14); border: 1px solid rgba(229,197,122,0.55); "
                    "border-radius: 6px; padding: 1px; }"
                    "QPushButton:hover { border-color: #FF8A8A; background: rgba(255,96,96,0.18); }"
                )
                btn.clicked.connect(lambda _=False, si=slot_i: self._remove_item_from_selected(si))
                self.item_slots_row.addWidget(btn)
            else:
                empty = QLabel("+")
                empty.setFixedSize(32, 32)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setToolTip("在右侧「装备库」点选装备即可穿上")
                empty.setStyleSheet(
                    f"background: rgba(255,255,255,0.03); color: {MUTED_HEX}; "
                    "border: 1px dashed rgba(229,197,122,0.28); border-radius: 6px; font-size: 14px;"
                )
                self.item_slots_row.addWidget(empty)

    def _toggle_selected_star(self, checked):
        cell = self.board.cells.get(self.board.selected_index)
        if not cell:
            return
        cell["stars"] = 3 if checked else 2
        self.board.update()
        self._refresh_inspector(self.board.selected_index)

    def _equip_item_on_selected(self, item_id: str):
        cell = self.board.cells.get(self.board.selected_index)
        if not cell:
            self.status_label.setText("请先点击棋盘上的某个棋子，再点选右侧装备。")
            return
        if len(cell["items"]) >= 3:
            self.status_label.setText(f"{self.catalog.name(cell['id'])} 已满 3 件装备，点击下方装备格可卸下替换。")
            return
        cell["items"].append(item_id)
        self.board.update()
        self._refresh_inspector(self.board.selected_index)
        self._on_board_changed()

    def _remove_item_from_selected(self, slot_i: int):
        cell = self.board.cells.get(self.board.selected_index)
        if not cell or not (0 <= slot_i < len(cell["items"])):
            return
        cell["items"].pop(slot_i)
        self.board.update()
        self._refresh_inspector(self.board.selected_index)
        self._on_board_changed()

    def _toggle_early_unit(self, uid: str):
        if uid in self.early_unit_ids:
            self.early_unit_ids.remove(uid)
            self._early_cells = [c for c in self._early_cells if c.get("id") != uid]
        else:
            if len(self.early_unit_ids) >= 6:
                dropped = self.early_unit_ids.pop(0)
                self._early_cells = [c for c in self._early_cells if c.get("id") != dropped]
            self.early_unit_ids.append(uid)
            self._early_cells = self._hydrate_early_cells(self._early_cells + [{"id": uid, "stars": 1, "items": []}])
        if self._board_mode == "early":
            self.board.set_cells(self._early_cells)
        self._render_picker(preserve_scroll=True)
        self._on_board_changed()

    def _on_picker_tab_changed(self, tab: str):
        self._picker_tab = tab
        self.picker_search.blockSignals(True)
        self.picker_search.clear()
        self.picker_search.blockSignals(False)
        if tab == "champions":
            self.picker_search.setPlaceholderText("搜索英雄名 / 羁绊（点击放置到棋盘）…")
        elif tab == "items":
            self.picker_search.setPlaceholderText("搜索装备名 / 纹章（点击给选中棋子穿上）…")
        else:
            self.picker_search.setPlaceholderText("搜索 1~3 费打工过渡棋子（点击加入/移出）…")
        self._rebuild_subfilters()
        self._render_picker()

    def _rebuild_subfilters(self):
        _clear_layout(self.subfilter_row)
        if self._picker_tab in ("champions", "early"):
            costs = [("all", "全部"), ("1", "1费"), ("2", "2费"), ("3", "3费"), ("4", "4费"), ("5", "5费"), ("7", "7费")]
            for key, lbl in costs:
                b = QPushButton(lbl)
                b.setProperty("variant", "mini")
                b.setProperty("active", "true" if self._cost_filter == key else "false")
                b.clicked.connect(lambda _=False, k=key: self._set_cost_filter(k))
                self.subfilter_row.addWidget(b)
        else:
            cats = [("all", "全部成装"), ("craftable", "常规合成装"), ("emblem", "纹章转职")]
            for key, lbl in cats:
                b = QPushButton(lbl)
                b.setProperty("variant", "mini")
                b.setProperty("active", "true" if self._item_cat_filter == key else "false")
                b.clicked.connect(lambda _=False, k=key: self._set_item_filter(k))
                self.subfilter_row.addWidget(b)
        self.subfilter_row.addStretch(1)

    def _set_cost_filter(self, key: str):
        self._cost_filter = key
        self._rebuild_subfilters()
        self._render_picker()

    def _set_item_filter(self, key: str):
        self._item_cat_filter = key
        self._rebuild_subfilters()
        self._render_picker()

    def _swap_picker_host(self, host: QWidget, *, preserve_scroll: bool = False):
        """Detach the previous QScrollArea host and defer deletion via deleteLater() so clicking a card
        never frees the GlassCard C++ object synchronously inside its own mouseReleaseEvent."""
        vbar = self.picker_scroll.verticalScrollBar()
        prev_scroll = vbar.value() if preserve_scroll else 0
        old_host = self.picker_scroll.takeWidget()
        self.picker_scroll.setWidget(host)
        if old_host is not None and old_host is not host:
            old_host.hide()
            old_host.setParent(None)
            old_host.deleteLater()
        vbar.setValue(min(prev_scroll, vbar.maximum()) if preserve_scroll else 0)

    def _render_picker(self, *, preserve_scroll: bool = False):
        # Rebuild a clean host widget and attach it to QScrollArea AFTER populating all rows,
        # so QScrollArea computes the exact scrollable height instead of squeezing rows into the viewport.
        host = QWidget()
        host.setObjectName("editorPickerHost")
        host.setStyleSheet("#editorPickerHost { background: transparent; }")
        outer = QVBoxLayout(host)
        outer.setContentsMargins(2, 2, 6, 4)
        outer.setSpacing(0)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        outer.addLayout(grid)
        outer.addStretch(1)
        self.picker_host = host
        self.picker_grid = grid
        if not self.catalog:
            self._swap_picker_host(host, preserve_scroll=preserve_scroll)
            return
        query = normalized(self.picker_search.text())

        if self._picker_tab in ("champions", "early"):
            is_early = self._picker_tab == "early"
            if is_early:
                if self.early_unit_ids:
                    names = " · ".join(self.catalog.name(u) for u in self.early_unit_ids)
                    self.early_summary.setText(f"已选打工卡 ({len(self.early_unit_ids)}/6)：{names}")
                else:
                    self.early_summary.setText("提示：选填 1–3 阶段打工/过渡卡，锁阵后前期商店自动冰蓝高亮。")
                self.early_summary.show()
            else:
                self.early_summary.hide()

            champs_meta = (self.mechanics or {}).get("champions") or {}
            placed = self.board.placed_unit_ids()
            early_set = set(self.early_unit_ids)
            rows = []
            for uid, info in self.catalog.entities["champions"].items():
                cost = int(info.get("cost") or info.get("tier") or 1)
                if self._cost_filter != "all" and str(cost) != self._cost_filter:
                    continue
                nm = info.get("name", uid)
                en = (champs_meta.get(uid) or {}).get("en_name", "")
                if query and query not in normalized(nm + " " + en + " " + uid):
                    continue
                rows.append((cost, nm, uid))
            rows.sort(key=lambda r: (r[0], r[1]))

            cols = 4
            for i, (cost, nm, uid) in enumerate(rows):
                r, c = divmod(i, cols)
                is_active = (uid in early_set) if is_early else (uid in placed)
                card = GlassCard(radius=8, active=is_active, clickable=True)
                card.setFixedHeight(68)
                cl = QVBoxLayout(card)
                cl.setContentsMargins(4, 5, 4, 4)
                cl.setSpacing(2)
                cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cl.addWidget(
                    ChampionPortrait(
                        {"id": uid, "name": nm, "cost": cost},
                        self.icon_cache, size=38, owned=is_active, show_name=True,
                    ),
                    0, Qt.AlignmentFlag.AlignCenter,
                )
                if is_early:
                    card.clicked.connect(lambda u=uid: self._toggle_early_unit(u))
                else:
                    card.clicked.connect(lambda u=uid: self.board.place_champion(u))
                grid.addWidget(card, r, c)
            num_rows = max(1, (len(rows) + cols - 1) // cols)
            host.setMinimumHeight(num_rows * 74 + 12)
            self._swap_picker_host(host, preserve_scroll=preserve_scroll)
            return

        # Equipment picker
        self.early_summary.hide()
        recipes = (self.catalog.pack.get("academy") or {}).get("recipes") or self.catalog.pack.get("recipes", {})
        items = []
        for iid, info in self.catalog.entities["items"].items():
            if "Component_" in iid or "Radiant" in iid or "Consumable" in iid or "PrismaticQuest" in iid:
                continue
            if any(k in iid.casefold() for k in ("reforger", "remover", "duplicator", "chest", "tactician", "artifact")):
                continue
            nm = info.get("name", iid)
            is_emblem = ("emblem" in iid.casefold() or "纹章" in nm or "转职" in nm)
            has_recipe = len(recipes.get(iid) or []) == 2
            if not is_emblem and not has_recipe:
                continue
            if self._item_cat_filter == "craftable" and is_emblem:
                continue
            if self._item_cat_filter == "emblem" and not is_emblem:
                continue
            if query and query not in normalized(nm + " " + iid):
                continue
            items.append((is_emblem, nm, iid))
        items.sort(key=lambda r: (r[0], r[1]))

        cols = 2
        for i, (is_emblem, nm, iid) in enumerate(items):
            r, c = divmod(i, cols)
            card = GlassCard(radius=8, clickable=True)
            card.setFixedHeight(40)
            hl = QHBoxLayout(card)
            hl.setContentsMargins(7, 5, 7, 5)
            hl.setSpacing(6)
            pix = self.icon_cache.get(iid, 24, item=True, radius=5)
            if pix:
                ic = QLabel()
                ic.setPixmap(pix)
                ic.setFixedSize(24, 24)
                hl.addWidget(ic)
            lbl = QLabel(nm)
            lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if is_emblem else FG_HEX}; font-size: 11px; font-weight: 600;")
            hl.addWidget(lbl, 1)
            rec = recipes.get(iid) or []
            if len(rec) == 2:
                card.setToolTip(f"{nm}\n合成：{self.catalog.name(rec[0])} + {self.catalog.name(rec[1])}")
            card.clicked.connect(lambda item_id=iid: self._equip_item_on_selected(item_id))
            grid.addWidget(card, r, c)
        num_rows = max(1, (len(items) + cols - 1) // cols)
        host.setMinimumHeight(num_rows * 46 + 12)
        self._swap_picker_host(host, preserve_scroll=preserve_scroll)

    def build_payload(self, *, as_new: bool = False) -> dict:
        self._sync_active_board_storage()
        return normalize_custom_comp({
            "id": None if as_new else self._editing_id,
            "season": self.catalog.season if self.catalog else None,
            "name": self.name_input.text().strip() or "未命名自建阵容",
            "pace_badge": self.pace_combo.currentText(),
            "tempo_note": self.tempo_input.text().strip(),
            "notes": self.notes_edit.toPlainText().strip(),
            "smeech_helper": bool(self.smeech_helper_chk.isChecked()),
            **self._transition_data,
            "position_units": list(self._final_cells),
            "early_units": list(self._early_cells),
        }, catalog=self.catalog)

    def _save_current(self, *, lock_after=False, as_new=False):
        self._sync_active_board_storage()
        if not self._final_cells:
            self.status_label.setText("请至少在「最终大成站位」放置 1 名棋子后再保存。")
            self.status_label.setStyleSheet(f"color: {WARN_HEX}; font-size: 11.5px; font-weight: 700;")
            return
        entry = self.build_payload(as_new=as_new)
        if self.on_save:
            self.on_save(entry, lock_after=lock_after)
        self.accept()

    def _delete_current(self):
        if self._editing_id and self.on_delete:
            self.on_delete(self._editing_id)
        self.accept()


class QtImportCompCodeDialog(QDialog):
    """Compact modal dialog to paste & validate a Riot TFT team code or TDE1 full share code."""

    def __init__(self, catalog, *, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.imported_code_text: str | None = None
        self.auto_fill_items: bool = True

        self.setWindowTitle("导入阵容码 · TDE")
        self.resize(540, 320)
        self.setMinimumSize(460, 270)
        self.setStyleSheet(f"QDialog {{ background-color: {BG_HEX}; }}")
        apply_dark_titlebar(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QLabel("粘贴阵容码直接生成自定义阵容")
        hdr.setFont(qfont(12, True))
        hdr.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        lay.addWidget(hdr)

        desc = QLabel(
            "• 云顶官方阵容码（02...TFTSet19）：纯本地解码英雄并按前/后排自动摆盘\n"
            "• TDE 完整分享码（TDE1:...）：100% 无损导入站位、装备、前期过渡与笔记（云/铲通用）"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
        lay.addWidget(desc)

        self.code_edit = QTextEdit()
        self.code_edit.setPlaceholderText("在此粘贴 02...TFTSet19 或 TDE1:... 阵容码…")
        self.code_edit.setMinimumHeight(96)
        self.code_edit.setStyleSheet(
            f"QTextEdit {{ background: rgba(255,255,255,0.05); border: 1px solid rgba(229,197,122,0.28); "
            f"border-radius: 8px; padding: 8px; color: {FG_HEX}; font-size: 11.5px; }}"
        )
        lay.addWidget(self.code_edit, 1)

        # Auto-prefill when clipboard already holds a valid TDE1 or TFTSet code
        try:
            clip = (QApplication.clipboard().text() or "").strip()
            if clip and ("TDE1:" in clip or ("02" in clip and "TFTSet" in clip)):
                self.code_edit.setPlainText(clip)
        except Exception:
            pass

        self.auto_items_chk = QCheckBox("导入云顶官方阵容码时，自动为核心棋子预填热门三神装")
        self.auto_items_chk.setChecked(True)
        self.auto_items_chk.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
        lay.addWidget(self.auto_items_chk)

        self.err_label = QLabel("")
        self.err_label.setWordWrap(True)
        self.err_label.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px; font-weight: 600;")
        self.err_label.hide()
        lay.addWidget(self.err_label)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        paste_btn = QPushButton("从剪贴板粘贴")
        paste_btn.setProperty("variant", "ghost")
        paste_btn.clicked.connect(self._paste_clipboard)
        btns.addWidget(paste_btn)
        btns.addStretch(1)
        cancel_btn = QPushButton("取消")
        cancel_btn.setProperty("variant", "ghost")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)
        ok_btn = QPushButton("确认导入")
        ok_btn.setProperty("variant", "primary")
        ok_btn.clicked.connect(self._confirm)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

        self.code_edit.setFocus()

    def _paste_clipboard(self):
        try:
            txt = (QApplication.clipboard().text() or "").strip()
            if txt:
                self.code_edit.setPlainText(txt)
                self.err_label.hide()
        except Exception:
            pass

    def _confirm(self):
        txt = self.code_edit.toPlainText().strip()
        auto_items = self.auto_items_chk.isChecked()
        probe = import_comp_from_code(txt, self.catalog, auto_fill_items=auto_items)
        if not probe.get("ok"):
            self.err_label.setText(probe.get("error") or "无法解析该阵容码。")
            self.err_label.show()
            return
        self.imported_code_text = txt
        self.auto_fill_items = auto_items
        self.accept()
