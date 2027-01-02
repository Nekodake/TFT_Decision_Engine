"""Scheme B Frosted Glass Quick Lookup panel and F7 topmost floating window."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout,
    QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)
from .localized import QComboBox, QLabel, QLineEdit, QPushButton

from ..board_directions import recommend_directions
from ..comp_library import CompLibrary, core_gear, secondary_gear
from ..custom_comps import CUSTOM_PROVIDER, encode_tde_share_code
from ..data import METATFT_RANK_ORDER, METATFT_RANK_TIERS, metatft_rank_label, normalize_metatft_rank
from ..hotkeys import CAPTURE_HOTKEY, QUICK_LOOKUP_HOTKEY
from ..overlay_model import (
    _unlocked_unit_ids_from_scan,
    build_comp_tempo_plan, build_comp_unlock_hints, build_late_cap_and_emblem_hint,
    gear_alternatives, item_irreplaceable_note, resolve_early_board, resolve_positioning,
)
from ..s19_mechanics import build_comp_tactical_tips
from ..team_planner import encode_team_code
from .theme import (
    BG_HEX, FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_HEX, MUTED_HEX,
    SUCCESS_BG, SUCCESS_HEX, WARN_BG, WARN_HEX,
    app_icon, apply_dark_titlebar, detach_and_activate_topmost, qfont,
)
from .widgets import (
    ChampionPortrait, ComponentTile, GlassCard, HexBoardWidget,
    PillToggle, QtIconCache, SegmentedSwitch, bind_item_recipe_tooltip,
    format_item_recipe_tooltip, pill_badge,
)


QUICK_LOOKUP_TITLE = "云顶高胜率快查"
SOURCES = {"metatft": "MetaTFT 胜率榜", "academy": "TFT Academy 专家榜", "custom": "我的阵容"}
JCC_SOURCES = {"metatft": "dataj 大数据", "academy": "DataTFT 攻略榜", "custom": "我的阵容"}
GOALS = {"win": "吃鸡优先", "top4": "前四优先", "placement": "均衡排序"}


def _is_guide_provider(provider: str | None) -> bool:
    p = str(provider or "")
    return p == "TFT Academy" or "攻略" in p


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _metrics(entry):
    if entry["provider"] == CUSTOM_PROVIDER:
        return [("来源", "我的阵容"), ("节奏", entry["pace_badge"]),
                ("棋子", f"{len(entry.get('units') or [])} 名"), ("配装", f"{len(entry.get('gear') or [])} 位")]
    if _is_guide_provider(entry["provider"]):
        stats = entry.get("stats") or {}
        if type(stats.get("avg")) in (float, int):
            t4 = f"{stats['top4']:.1%}" if type(stats.get("top4")) in (float, int) else "—"
            wr = f"{stats['win']:.1%}" if type(stats.get("win")) in (float, int) else "—"
            pr = f"{stats['pick_rate']:.2f}" if type(stats.get("pick_rate")) in (float, int) else "—"
            return [
                ("专家评级", entry["tier"] or "—"),
                ("均名", f"{stats['avg']:.2f}"),
                ("前四 / 吃鸡", f"{t4} / {wr}"),
                ("登场率", pr),
            ]
        difficulty = str(entry["difficulty"] or "")
        difficulty = {"EASY": "简单", "MEDIUM": "中等", "HARD": "困难"}.get(difficulty.upper(), difficulty)
        return [("专家评级", entry["tier"]), ("难度", difficulty or "未提供"),
                ("节奏", entry["pace_badge"]), ("胜率 / 样本", "未提供")]
    stats = entry["stats"]
    return [(title, format(stats[key], fmt) if type(stats.get(key)) in (float, int) else "—")
            for title, key, fmt in (("吃鸡率", "win", ".1%"), ("前四率", "top4", ".1%"),
                                    ("均名", "avg", ".2f"), ("样本", "count", ","))]


def _styled_btn(text, callback, variant=None):
    btn = QPushButton(text)
    if variant:
        btn.setProperty("variant", variant)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback:
        btn.clicked.connect(callback)
    else:
        btn.setEnabled(False)
    return btn


class QtQuickLookupPanel(QWidget):
    """Scheme B Frosted Obsidian Glass composition lookup & board direction view."""

    def __init__(self, catalog, *, request_update=None, select_target=None, get_target=None,
                 open_library=None, open_augments=None, open_s19_tools=None,
                 on_scan_game=None, on_scan_image=None,
                 on_toggle_auto_scan=None, on_clear_scan=None, get_owned_augments=None,
                 on_pick_augment=None, on_clear_augments=None, get_excluded_comps=None,
                 on_exclude_comp=None, on_clear_excluded=None, on_copy_code=None,
                 get_allowed_comps=None, get_comp_pool=None, on_toggle_pool_comp=None,
                 on_open_pool=None, on_new_custom_comp=None, on_edit_custom_comp=None,
                 on_clone_to_custom=None, on_delete_custom_comp=None,
                 on_goal_changed=None, initial_goal="placement",
                 on_rank_changed=None, initial_rank="all",
                 on_before_action=None, parent=None):
        super().__init__(parent)
        self.request_update = request_update
        self.select_target = select_target
        self.get_target = get_target
        self.open_library = open_library
        self.open_augments = open_augments
        self.open_s19_tools = open_s19_tools
        self.on_scan_game = on_scan_game
        self.on_scan_image = on_scan_image
        self.on_toggle_auto_scan = on_toggle_auto_scan
        self.on_clear_scan = on_clear_scan
        self.get_owned_augments = get_owned_augments
        self.on_pick_augment = on_pick_augment
        self.on_clear_augments = on_clear_augments
        self.get_excluded_comps = get_excluded_comps
        self.on_exclude_comp = on_exclude_comp
        self.on_clear_excluded = on_clear_excluded
        self.on_copy_code = on_copy_code
        self.get_allowed_comps = get_allowed_comps
        self.get_comp_pool = get_comp_pool
        self.on_toggle_pool_comp = on_toggle_pool_comp
        self.on_open_pool = on_open_pool
        self.on_new_custom_comp = on_new_custom_comp
        self.on_edit_custom_comp = on_edit_custom_comp
        self.on_clone_to_custom = on_clone_to_custom
        self.on_delete_custom_comp = on_delete_custom_comp
        self.on_goal_changed = on_goal_changed
        self.on_rank_changed = on_rank_changed
        self.on_before_action = on_before_action

        self.catalog = None
        self.library = None
        self.icon_cache = QtIconCache()
        self.owned_components = {}
        self.component_tiles = {}
        self.board_scan = None
        self.direction_result = None
        self.visible_entries = []
        self.card_widgets = []
        self.selected_id = None
        self._detail_board_tabs: dict[str, str] = {}
        self._last_detail_args = None
        self.detail_data = None
        self.target_button = None

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.render_list)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(14, 10, 14, 10)
        root_layout.setSpacing(8)

        # Row 1: Source & Goal segmented switches + action pills
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self.source_switch = SegmentedSwitch(SOURCES, "metatft")
        self.source_switch.changed.connect(self.change_source)
        top_row.addWidget(self.source_switch)

        init_goal = initial_goal if initial_goal in GOALS else "placement"
        self.goal_switch = SegmentedSwitch(GOALS, init_goal)
        self.goal_switch.changed.connect(self._handle_goal_changed)
        top_row.addWidget(self.goal_switch)

        self.rank_combo = QComboBox()
        self.rank_combo.setObjectName("MetaTftRankCombo")
        self.rank_combo.setMinimumWidth(86)
        self.rank_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.rank_combo.setToolTip("切换云顶之弈 MetaTFT 统计段位（全分段 / 翡翠+ / 钻石+ / 大师+ / 宗师+）")
        for rk in METATFT_RANK_ORDER:
            self.rank_combo.addItem(METATFT_RANK_TIERS[rk]["label"], rk)
        self._set_rank_combo_value(initial_rank)
        self.rank_combo.currentIndexChanged.connect(self._handle_rank_changed)
        top_row.addWidget(self.rank_combo)
        top_row.addStretch(1)

        if self.on_toggle_auto_scan:
            self.auto_scan_toggle = PillToggle("自动巡检(5s)")
            self.auto_scan_toggle.toggled.connect(self.on_toggle_auto_scan)
            top_row.addWidget(self.auto_scan_toggle)
        else:
            self.auto_scan_toggle = None

        if self.on_scan_game:
            self.scan_button = _styled_btn(f"扫描盘面 ({CAPTURE_HOTKEY})", self._scan_game, variant="primary")
            top_row.addWidget(self.scan_button)
        else:
            self.scan_button = None
        self.update_button = _styled_btn("更新榜单", request_update, variant="ghost")
        top_row.addWidget(self.update_button)
        root_layout.addLayout(top_row)

        # Row 2: Search input + Component icons
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.search_entry = QLineEdit()
        self.search_entry.setPlaceholderText("⌕  搜阵容 / 棋子 / 装备 / 羁绊 / 特殊强化")
        self.search_entry.textChanged.connect(lambda _: self._search_timer.start(120))
        self.search_entry.returnPressed.connect(self.render_list)
        filter_row.addWidget(self.search_entry, 1)
        filter_row.addWidget(_styled_btn("清空", self._clear_search, variant="ghost"))

        self.parts_label = QLabel("散件 左+/右-")
        self.parts_label.setFixedWidth(84)
        self.parts_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.parts_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        filter_row.addWidget(self.parts_label)

        self.parts_layout = QHBoxLayout()
        self.parts_layout.setSpacing(3)
        filter_row.addLayout(self.parts_layout)
        filter_row.addWidget(_styled_btn("清散件", self.clear_components, variant="ghost"))
        root_layout.addLayout(filter_row)

        # Row 3: Snapshot count + Top-15/All switch (aligned below search box) + daily update status
        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)

        left_meta = QHBoxLayout()
        left_meta.setSpacing(8)
        self.count_label = QLabel("")
        self.count_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        left_meta.addWidget(self.count_label)
        left_meta.addStretch(1)

        self.top15_label = QPushButton("吃鸡率前15")
        self.top15_label.setProperty("variant", "ghost")
        self.top15_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top15_label.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; padding: 1px 4px; "
            f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700; }}"
        )
        self.top15_label.clicked.connect(lambda: self.all_toggle.setChecked(False))
        left_meta.addWidget(self.top15_label)

        self.all_toggle = PillToggle("全部")
        self.all_toggle.toggled.connect(lambda _: self.render_list())
        left_meta.addWidget(self.all_toggle)
        meta_row.addLayout(left_meta, 1)

        self.update_status_label = QLabel("每天北京时间00:00后更新 · 未运行时下次启动补更新")
        self.update_status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.update_status_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        meta_row.addWidget(self.update_status_label, 1)
        root_layout.addLayout(meta_row)

        # Dynamic board/augment recommendation banner
        self.board_banner = GlassCard(radius=12, active=True, clickable=False)
        self.board_banner_layout = QVBoxLayout(self.board_banner)
        self.board_banner_layout.setContentsMargins(12, 9, 12, 9)
        self.board_banner_layout.setSpacing(6)
        self.board_banner.hide()
        root_layout.addWidget(self.board_banner)
        self.sort_by_board = True

        # Main Split Panes
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_inner = QWidget()
        self.list_inner.setObjectName("scrollInner")
        self.list_inner.setStyleSheet("#scrollInner { background: transparent; }")
        self.list_layout = QVBoxLayout(self.list_inner)
        self.list_layout.setContentsMargins(0, 2, 6, 6)
        self.list_layout.setSpacing(8)
        self.list_scroll.setWidget(self.list_inner)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_inner = QWidget()
        self.detail_inner.setObjectName("detailInner")
        self.detail_inner.setStyleSheet("#detailInner { background: transparent; }")
        self.detail_layout = QVBoxLayout(self.detail_inner)
        self.detail_layout.setContentsMargins(6, 2, 6, 8)
        self.detail_layout.setSpacing(10)
        self.detail_scroll.setWidget(self.detail_inner)

        splitter.addWidget(self.list_scroll)
        splitter.addWidget(self.detail_scroll)
        splitter.setSizes([560, 620])
        root_layout.addWidget(splitter, 1)

        if catalog:
            self.replace_catalog(catalog)

    def source(self):
        return self.source_switch.value()

    def goal(self):
        return self.goal_switch.value()

    def set_goal(self, goal, *, render=True):
        if goal not in GOALS:
            return
        self.goal_switch.set_value(goal, emit=False)
        if render:
            self.render_list(keep_selection=True)

    def _handle_goal_changed(self, goal):
        if self.on_goal_changed:
            self.on_goal_changed(goal)
        else:
            self.render_list()

    def rank(self):
        data = self.rank_combo.currentData() if hasattr(self, "rank_combo") else "all"
        return normalize_metatft_rank(data)

    def _set_rank_combo_value(self, rank_key):
        norm = normalize_metatft_rank(rank_key)
        self.rank_combo.blockSignals(True)
        idx = self.rank_combo.findData(norm)
        if idx >= 0:
            self.rank_combo.setCurrentIndex(idx)
        self.rank_combo.blockSignals(False)

    def set_rank(self, rank_key):
        self._set_rank_combo_value(rank_key)

    def _handle_rank_changed(self, _index):
        rk = self.rank()
        if self.on_rank_changed:
            self.on_rank_changed(rk)

    def _update_rank_visibility(self):
        is_jcc = bool(self.catalog and self.catalog.pack.get("client_mode") == "jcc")
        active_source = self.library.source if self.library else self.source()
        show_rank = bool(not is_jcc and active_source == "metatft")
        self.rank_combo.setVisible(show_rank)

    def set_auto_scan_checked(self, checked):
        if self.auto_scan_toggle is not None:
            self.auto_scan_toggle.blockSignals(True)
            self.auto_scan_toggle.setChecked(bool(checked))
            self.auto_scan_toggle.blockSignals(False)

    def set_update_status(self, text):
        self.update_status_label.setText(text)

    def _clear_search(self):
        self.search_entry.clear()
        self.render_list()
        self.search_entry.setFocus()

    def _scan_game(self):
        if self.on_before_action:
            self.on_before_action()
        if self.on_scan_game:
            self.on_scan_game()

    def _scan_image(self):
        if self.on_before_action:
            self.on_before_action()
        if self.on_scan_image:
            self.on_scan_image()

    def offer_catalog(self, catalog):
        if catalog is None or catalog is self.catalog:
            return
        if self.catalog and catalog.snapshot and catalog.snapshot == self.catalog.snapshot:
            return
        self.replace_catalog(catalog)

    def replace_catalog(self, catalog):
        same_season = self.catalog and catalog and self.catalog.season == catalog.season
        previous = self.source()
        preferred = previous if (same_season and self.library and self.library.has_metatft) else "metatft"
        self.catalog = catalog
        is_jcc = bool(catalog and catalog.pack.get("client_mode") == "jcc")
        self.source_switch.set_labels(JCC_SOURCES if is_jcc else SOURCES)
        self.icon_cache.sync(catalog)
        self.library = CompLibrary(catalog, preferred) if catalog else None
        if catalog:
            available = tuple(self.library.available_sources) + ("custom",)
            if preferred not in available and available:
                self.library = CompLibrary(catalog, available[0])
            self.source_switch.set_enabled_keys(available)
        else:
            self.source_switch.set_enabled_keys(())
        self.source_switch.set_value(self.library.source if self.library else "metatft", emit=False)
        if catalog and not is_jcc and catalog.pack.get("metatft_rank"):
            self._set_rank_combo_value(catalog.pack.get("metatft_rank"))
        self._update_rank_visibility()
        if not same_season:
            self.owned_components.clear()
            self.board_scan = None
            self.direction_result = None
            self.search_entry.clear()
            self.goal_switch.set_value("win", emit=False)
            self.all_toggle.setChecked(False)
        self._build_component_bar()
        self.render_list(keep_selection=bool(same_season and previous == self.source()))

    def change_source(self, source):
        if self.source_switch.value() != source:
            self.source_switch.set_value(source, emit=False)
        if self.catalog and (not self.library or source != self.library.source):
            self.library = CompLibrary(self.catalog, source)
            self._update_rank_visibility()
            self.render_list()
        else:
            self._update_rank_visibility()

    def _build_component_bar(self):
        _clear_layout(self.parts_layout)
        self.component_tiles.clear()
        items = self.catalog.entities["items"] if self.catalog else {}
        for identifier, info in items.items():
            if "Component_" not in identifier:
                continue
            tile = ComponentTile(identifier, info["name"], self.icon_cache)
            tile.changed.connect(self.change_component)
            tile.hovered_name.connect(self._on_part_hover)
            self.parts_layout.addWidget(tile)
            self.component_tiles[identifier] = tile
        self.owned_components = {k: v for k, v in self.owned_components.items() if k in self.component_tiles}
        self._sync_part_counts()

    def _on_part_hover(self, name):
        if name:
            self.parts_label.setText(name)
            self.parts_label.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
        else:
            self.parts_label.setText("散件 左+/右-")
            self.parts_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")

    def _sync_part_counts(self):
        for identifier, tile in self.component_tiles.items():
            tile.set_count(self.owned_components.get(identifier, 0))

    def change_component(self, identifier, delta):
        count = max(0, min(99, self.owned_components.get(identifier, 0) + delta))
        if count:
            self.owned_components[identifier] = count
        else:
            self.owned_components.pop(identifier, None)
        self._sync_part_counts()
        self.render_list()

    def clear_components(self):
        self.owned_components.clear()
        self._sync_part_counts()
        self.render_list()

    def apply_board_scan(self, scan):
        self.board_scan = scan
        self.sort_by_board = True
        self.render_list(keep_selection=False)

    def clear_board_scan(self):
        self.board_scan = None
        self.direction_result = None
        self.board_banner.hide()
        self.render_list(keep_selection=False)

    def _clear_scan_clicked(self):
        if self.on_clear_scan:
            self.on_clear_scan()
        else:
            self.clear_board_scan()

    def _jump_to_comp(self, comp_id):
        idx = next((i for i, row in enumerate(self.visible_entries) if row["id"] == comp_id), None)
        if idx is not None:
            self.select_entry(idx)
        elif self.library and comp_id in self.library.comps:
            self.selected_id = comp_id
            self.detail_data = self.library.details(comp_id)
            self._render_detail(self.detail_data, None, None)

    def _render_board_banner(self):
        aug_comp = self.board_scan.get("augment_comparison") if self.board_scan else None
        if aug_comp:
            _clear_layout(self.board_banner_layout)
            top = QHBoxLayout()
            elapsed = self.board_scan.get("elapsed_ms")
            speed = f" ({elapsed / 1000:.2f}s)" if type(elapsed) in (int, float) else ""
            stage = aug_comp.get("stage") or "?"
            target = f" · 目标：{aug_comp['target']}" if aug_comp.get("target") else ""
            title = QLabel(f"◆ 海克斯自动推荐 · {stage}{target}{speed}  —  {aug_comp['action']}")
            title.setFont(qfont(10, True))
            title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
            top.addWidget(title, 1)
            if self.open_augments:
                top.addWidget(_styled_btn("海克斯详情", self._open_augments))
            top.addWidget(_styled_btn("清除", self._clear_scan_clicked, variant="ghost"))
            self.board_banner_layout.addLayout(top)

            bottom = QHBoxLayout()
            bottom.setSpacing(6)
            owned_augs = set(self.get_owned_augments() or []) if self.get_owned_augments else set()
            ordered = list(aug_comp.get("ranked", [])) + [r for r in aug_comp.get("choices", []) if r.get("score") is None]
            for idx, row in enumerate(ordered[:3], 1):
                aug_id = row.get("id")
                name = row.get("name") or row.get("raw") or "未确认"
                tier = (row.get("rating") or {}).get("tier") or "无评级"
                tags = [f"{tier}级"]
                if row.get("required"):
                    tags.append("核心条件")
                elif row.get("related"):
                    tags.append("适配目标")
                unlocks = row.get("unlocks_comp")
                if unlocks:
                    tags.append(f"★{unlocks['unit'] or unlocks['name']}专属")
                is_owned = bool(aug_id and aug_id in owned_augs)
                prefix = "✓ 已选 " if is_owned else f"#{idx} "
                text = f"{prefix}{name}（{' · '.join(tags)}）"
                if aug_id and self.on_pick_augment:
                    cb = lambda _=False, aid=aug_id, ucid=(unlocks["id"] if unlocks else None): self.on_pick_augment(aid, ucid)
                elif unlocks:
                    cb = lambda _=False, cid=unlocks["id"]: self._open_detail("academy", cid)
                else:
                    cb = self._open_augments if self.open_augments else None
                bottom.addWidget(_styled_btn(text, cb, variant="primary" if (idx == 1 or is_owned) else "gold"))
            bottom.addStretch(1)
            self.board_banner_layout.addLayout(bottom)
            self.board_banner.show()
            return

        if not self.board_scan or not self.direction_result:
            self.board_banner.hide()
            return

        _clear_layout(self.board_banner_layout)
        top = QHBoxLayout()
        elapsed = self.board_scan.get("elapsed_ms")
        speed = f" ({elapsed / 1000:.2f}s · 零API)" if type(elapsed) in (int, float) else " (零API)"
        summary = QLabel("◆ 盘面识别" + speed + "  " + self.board_scan.get("summary", ""))
        summary.setWordWrap(True)
        summary.setStyleSheet(f"color: {FG_HEX}; font-size: 12px;")
        top.addWidget(summary, 1)
        sort_toggle = PillToggle("按盘面适配排序")
        sort_toggle.setChecked(self.sort_by_board)
        sort_toggle.toggled.connect(self._toggle_sort_by_board)
        top.addWidget(sort_toggle)
        top.addWidget(_styled_btn("清除", self._clear_scan_clicked, variant="ghost"))
        self.board_banner_layout.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        early = self.direction_result["stage_phase"] == "early"
        hl = QLabel(self.direction_result["headline"])
        hl.setFont(qfont(10, True))
        hl.setStyleSheet(f"color: {FG_HEX if early else GOLD_BRIGHT_HEX};")
        bottom.addWidget(hl)
        for idx, cand in enumerate(self.direction_result["candidates"][:3], 1):
            label = f"#{idx} {cand['name']} · 适配{cand['fit_pct']}%"
            bottom.addWidget(_styled_btn(label, lambda _=False, cid=cand["id"]: self._jump_to_comp(cid),
                                         variant="primary" if idx == 1 else "gold"))
        bottom.addStretch(1)
        self.board_banner_layout.addLayout(bottom)

        owned_augs = list(self.get_owned_augments() or []) if self.get_owned_augments else []
        excluded = list(self.get_excluded_comps() or []) if self.get_excluded_comps else []
        allowed_now = list(self.get_allowed_comps(self.source()) or []) if self.get_allowed_comps else []
        if (owned_augs and self.catalog) or excluded or allowed_now:
            ab = QHBoxLayout()
            if owned_augs and self.catalog:
                names = " / ".join(self.catalog.name(a) for a in owned_augs)
                al = QLabel(f"已选海克斯：{names}")
                al.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
                ab.addWidget(al)
                if self.on_clear_augments:
                    ab.addWidget(_styled_btn("清海克斯", self.on_clear_augments, variant="ghost"))
            if excluded:
                el = QLabel(f"已避同行 {len(excluded)} 套")
                el.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px; font-weight: 700;")
                ab.addWidget(el)
                if self.on_clear_excluded:
                    ab.addWidget(_styled_btn("恢复全部", self.on_clear_excluded, variant="ghost"))
            if allowed_now:
                pl = QLabel(f"自定义推荐池 {len(allowed_now)} 套")
                pl.setStyleSheet("color: #5CC8FF; font-size: 11px; font-weight: 700;")
                ab.addWidget(pl)
                if self.on_open_pool:
                    ab.addWidget(_styled_btn("调整池", self.on_open_pool, variant="ghost"))
            ab.addStretch(1)
            self.board_banner_layout.addLayout(ab)
        self.board_banner.show()

    def _toggle_sort_by_board(self, checked):
        self.sort_by_board = bool(checked)
        self.render_list()

    def render_list(self, keep_selection=False):
        self._search_timer.stop()
        academy = self.source() == "academy"
        custom = self.source() == "custom"
        supports_goal = bool(self.library and getattr(self.library, "supports_goal_sort", False))
        self.goal_switch.set_all_enabled(supports_goal)
        owned_augs = list(self.get_owned_augments() or []) if self.get_owned_augments else None
        excluded = list(self.get_excluded_comps() or []) if self.get_excluded_comps else None
        allowed = list(self.get_allowed_comps(self.source()) or []) if (self.get_allowed_comps and not custom) else None
        self.direction_result = (
            recommend_directions(self.board_scan, self.catalog, source=self.source(),
                                 goal=self.goal(), limit=5, owned_augments=owned_augs,
                                 excluded_comps=excluded, allowed_comps=allowed or None)
            if self.board_scan and self.catalog and self.library and not custom else None
        )
        self._render_board_banner()

        query = self.search_entry.text()
        show_all = self.all_toggle.isChecked()
        goal_title = "我的自建阵容" if custom else (f"{GOALS.get(self.goal(), '吃鸡率')}前15" if supports_goal else "专家榜前15")
        self.top15_label.setText(goal_title)
        self.top15_label.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; padding: 1px 4px; "
            f"color: {MUTED_HEX if show_all else GOLD_BRIGHT_HEX}; font-size: 12px; "
            f"font-weight: {'600' if show_all else '700'}; }}"
        )
        use_board_rank = bool(self.direction_result and self.sort_by_board)
        if self.library and use_board_rank:
            # Custom pool strictly scopes the top banner & live overlay recommendations,
            # while the quick-lookup browse list ("吃鸡优先前15" / "全部") keeps full Top-15 coverage.
            browse_result = (
                recommend_directions(self.board_scan, self.catalog, source=self.source(),
                                     goal=self.goal(), limit=5, owned_augments=owned_augs,
                                     excluded_comps=excluded, allowed_comps=None)
                if allowed else self.direction_result
            )
            pool = self.library.entries(self.goal(), query, show_all, self.owned_components or None, limit=None)
            by_id = browse_result["by_id"]
            if show_all or query.strip():
                g = self.goal()
                def _row_tie(row_id):
                    bm = by_id.get(row_id, {})
                    if g == "win":
                        return (-bm.get("win_rate", -1.0), -bm.get("strength", -1.0), bm.get("avg_placement", 9.0))
                    if g == "top4":
                        return (-bm.get("top4_rate", -1.0), bm.get("avg_placement", 9.0), -bm.get("strength", -1.0))
                    return (bm.get("avg_placement", 9.0), -bm.get("strength", -1.0), -bm.get("top4_rate", -1.0))
                ordered = sorted(
                    pool,
                    key=lambda r: (
                        r["id"] not in by_id,
                        -(by_id.get(r["id"], {}).get("fit_pct", -1)),
                        *_row_tie(r["id"]),
                        -(by_id.get(r["id"], {}).get("score", -1)),
                    ),
                )
            else:
                dedup_order = {cid: idx for idx, cid in enumerate(browse_result.get("deduped_ids") or [])}
                ordered = sorted([r for r in pool if r["id"] in dedup_order], key=lambda r: dedup_order[r["id"]])[:15]
            self.visible_entries = [{**row, "board_match": by_id.get(row["id"])} for row in ordered]
        else:
            rows = self.library.entries(self.goal(), query, show_all, self.owned_components or None) if self.library else []
            by_id = self.direction_result["by_id"] if self.direction_result else {}
            self.visible_entries = [{**row, "board_match": by_id.get(row["id"])} if row["id"] in by_id else row for row in rows]

        if self.library:
            scope = self.library.scope
            is_jcc = bool(self.catalog and self.catalog.pack.get("client_mode") == "jcc")
            mode = (
                "个人自建站位与笔记"
                if custom
                else (("按数据排序 · 攻略榜" if supports_goal else "按专家评级") if academy else "平滑排序 · 显示原始统计")
            )
            if use_board_rank:
                mode = "当前盘面适配优先 · " + mode
            elif self.owned_components:
                mode = "散件匹配优先 · " + mode
            age = "本地保存" if custom else ("快照待更新" if scope["stale"] else "本地快照")
            rank_seg = ""
            if not custom and not academy and not is_jcc:
                rlbl = scope.get("rank_label") or metatft_rank_label(self.rank())
                rank_seg = f"  ·  {rlbl}"
            self.count_label.setText(f"{len(self.visible_entries)} 套  ·  S{self.catalog.season}  {scope['patch']}{rank_seg}  ·  {age}  ·  {mode}")
        else:
            self.count_label.setText("请在「数据设置」中加载赛季数据")

        _clear_layout(self.list_layout)
        self.card_widgets = []
        if not self.visible_entries:
            if custom:
                empty = QLabel("你还没有自建阵容。点击下方按钮，像金铲铲一样自由摆站位、配三神装并写运营笔记！")
                empty.setWordWrap(True)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setStyleSheet(f"color: {FG_SOFT_HEX}; padding: 36px 18px 14px 18px; font-size: 12.5px;")
                self.list_layout.addWidget(empty)
                if self.on_new_custom_comp:
                    new_btn = _styled_btn("+ 新建自定义阵容", self.on_new_custom_comp, variant="primary")
                    self.list_layout.addWidget(new_btn, 0, Qt.AlignmentFlag.AlignCenter)
            else:
                msg = ("本地资料未就绪，请点击顶部「数据设置」加载资料。" if not self.library else
                       "没有匹配结果，试试清空搜索词或打开「全部」。")
                empty = QLabel(msg)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setStyleSheet(f"color: {MUTED_HEX}; padding: 48px 12px; font-size: 13px;")
                self.list_layout.addWidget(empty)
            self.list_layout.addStretch(1)
            _clear_layout(self.detail_layout)
            self.selected_id = self.detail_data = None
            return

        if custom and self.on_new_custom_comp:
            add_row = QHBoxLayout()
            add_row.setContentsMargins(0, 0, 0, 2)
            add_btn = _styled_btn("+ 新建自定义阵容", self.on_new_custom_comp, variant="primary")
            add_btn.setToolTip("新增一套独立自建阵容（支持无限多套，不会覆盖已有阵容）")
            add_row.addWidget(add_btn, 1)
            self.list_layout.addLayout(add_row)

        for index, entry in enumerate(self.visible_entries):
            card = self._build_comp_card(index, entry, academy)
            self.list_layout.addWidget(card)
            self.card_widgets.append(card)
        self.list_layout.addStretch(1)

        sel_idx = next((i for i, e in enumerate(self.visible_entries) if keep_selection and e["id"] == self.selected_id), 0)
        self.select_entry(sel_idx)
        if not keep_selection or not sel_idx:
            self.list_scroll.verticalScrollBar().setValue(0)

    def _build_comp_card(self, index, entry, academy):
        card = GlassCard(radius=12, active=(entry["id"] == self.selected_id))
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)

        # Row 1: Rank + Name + Badges
        top = QHBoxLayout()
        top.setSpacing(6)
        rk = QLabel(f"{index + 1:02d}")
        rk.setFont(qfont(11, True))
        rk.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if index < 3 else MUTED_HEX};")
        top.addWidget(rk)

        nm = QLabel(entry["name"])
        nm.setFont(qfont(11, True))
        nm.setStyleSheet(f"color: {FG_HEX};")
        top.addWidget(nm, 1)

        special = entry.get("special_condition")
        if special:
            top.addWidget(pill_badge(special["badge"], color=WARN_HEX, bg=WARN_BG, border="rgba(244,184,96,0.42)"))
        pool_state = self.get_comp_pool() if self.get_comp_pool else None
        if isinstance(pool_state, dict) and pool_state.get("enabled"):
            src_key = "academy" if academy else "metatft"
            if str(entry["id"]) in set(pool_state.get(src_key) or ()):
                top.addWidget(pill_badge("池内", color="#5CC8FF", bg="rgba(92,200,255,0.14)", border="rgba(92,200,255,0.42)"))
        cmatch = entry.get("component_match")
        if cmatch:
            top.addWidget(pill_badge(f"可合 {cmatch['craftable_count']} · 命中 {cmatch['component_hits']}"))
        bmatch = entry.get("board_match")
        if bmatch:
            top.addWidget(pill_badge(f"◆ {bmatch['fit_pct']}% · {bmatch['badge']}",
                                     color=SUCCESS_HEX, bg=SUCCESS_BG, border="rgba(72,199,142,0.42)"))
        top.addWidget(pill_badge(entry["pace_badge"]))
        cl.addLayout(top)

        if entry.get("chinese_subtitle") and not academy:
            sub = QLabel(entry["chinese_subtitle"])
            sub.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            cl.addWidget(sub)

        # Row 2: Metrics
        metrics = _metrics(entry)
        mrow = QHBoxLayout()
        mrow.setSpacing(14)
        if academy:
            stats = entry.get("stats") or {}
            if type(stats.get("avg")) in (float, int):
                t4 = f"   ·   前四 {stats['top4']:.1%}" if type(stats.get("top4")) in (float, int) else ""
                wr = f"   ·   吃鸡 {stats['win']:.1%}" if type(stats.get("win")) in (float, int) else ""
                m1 = QLabel(f"评级 {entry['tier']}   ·   均名 {stats['avg']:.2f}{t4}{wr}")
            else:
                m1 = QLabel(f"专家评级 {entry['tier']}   ·   难度 {metrics[1][1]}")
            m1.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700;")
            mrow.addWidget(m1)
            mrow.addStretch(1)
            m2_text = (
                f"登场 {stats['pick_rate']:.2f}"
                if type(stats.get("pick_rate")) in (float, int)
                else (entry.get("chinese_subtitle") or entry.get("provider") or "TFT Academy")
            )
            m2 = QLabel(m2_text)
            m2.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            mrow.addWidget(m2)
        else:
            colors = (GOLD_BRIGHT_HEX, FG_HEX, FG_SOFT_HEX, MUTED_HEX)
            for i, (label, val) in enumerate(metrics):
                lbl = QLabel(f"{label}  <b>{val}</b>")
                lbl.setStyleSheet(f"color: {colors[i]}; font-size: 12px;")
                mrow.addWidget(lbl)
            mrow.addStretch(1)
        cl.addLayout(mrow)

        # Row 3: Portraits (up to 8)
        prow = QHBoxLayout()
        prow.setSpacing(6)
        targets = {u["id"] for u in entry["three_star_targets"]}
        units = entry["units"]
        shown = units[:8]
        for u in shown:
            prow.addWidget(ChampionPortrait(u, self.icon_cache, size=42, is_star=u["id"] in targets))
        if len(units) > 8:
            more = QLabel(f"+{len(units) - 8}")
            more.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px; font-weight: 700;")
            prow.addWidget(more)
        prow.addStretch(1)
        cl.addLayout(prow)

        # Row 4: Core carry & tank gear
        gear_groups = list(core_gear(entry["gear"]))
        if gear_groups:
            for role, group in gear_groups:
                items = " / ".join(it["name"] for it in group["summary"]) or "配装未提供"
                line = QLabel(f"<b style='color:{GOLD_BRIGHT_HEX if role == '主C' else FG_SOFT_HEX};'>{role}</b>"
                              f"  {group['unit']['name']}   <span style='color:{FG_SOFT_HEX};'>{items}</span>")
                line.setStyleSheet("font-size: 12px;")
                cl.addWidget(line)
        else:
            ng = QLabel("核心装备未提供")
            ng.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            cl.addWidget(ng)

        card.clicked.connect(lambda i=index: self.select_entry(i))
        return card

    def select_entry(self, index):
        if not (0 <= index < len(self.visible_entries)):
            return
        entry = self.visible_entries[index]
        self.selected_id = entry["id"]
        for card, row in zip(self.card_widgets, self.visible_entries):
            card.set_active(row["id"] == self.selected_id)
        self.detail_data = self.library.details(self.selected_id)
        self._last_detail_args = (self.detail_data, entry.get("component_match"), entry.get("board_match"))
        self._render_detail(*self._last_detail_args)
        self.detail_scroll.verticalScrollBar().setValue(0)

    def _switch_detail_board_tab(self, comp_id: str, tab: str):
        self._detail_board_tabs[str(comp_id)] = tab
        if self._last_detail_args:
            pos = self.detail_scroll.verticalScrollBar().value()
            self._render_detail(*self._last_detail_args)
            self.detail_scroll.verticalScrollBar().setValue(pos)

    def _section_card(self, title, active=False, tone=None):
        card = GlassCard(radius=12, active=active, clickable=False, tone=tone)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 11, 14, 12)
        lay.setSpacing(7)
        h = QLabel(title)
        h.setFont(qfont(11, True))
        h.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        lay.addWidget(h)
        self.detail_layout.addWidget(card)
        return lay

    def _render_detail(self, details, match, board_match=None):
        _clear_layout(self.detail_layout)
        academy = _is_guide_provider(details["provider"])
        custom_comp = details["provider"] == CUSTOM_PROVIDER
        ref = details["reference"]

        heading = details["name"] + ("    ·    " + details["chinese_subtitle"] if details.get("chinese_subtitle") else "")
        header = self._section_card(heading, active=True)

        # Metric tiles
        tgrid = QHBoxLayout()
        tgrid.setSpacing(8)
        for idx, (label, val) in enumerate(_metrics(details)):
            tile = GlassCard(radius=10, clickable=False)
            tl = QVBoxLayout(tile)
            tl.setContentsMargins(8, 8, 8, 8)
            tl.setSpacing(2)
            v = QLabel(val)
            v.setAlignment(Qt.AlignmentFlag.AlignCenter)
            v.setFont(qfont(13, True))
            v.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if idx == 0 else FG_HEX};")
            l = QLabel(label)
            l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            l.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
            tl.addWidget(v)
            tl.addWidget(l)
            tgrid.addWidget(tile, 1)
        header.addLayout(tgrid)

        special = details.get("special_condition")
        if special:
            suffix = " · 参考 TFT Academy X 级条件，未拿到不建议硬玩" if special["inferred"] else " · 特殊条件阵容，拿到后再走该路线"
            warn = QLabel("⚠ " + special["label"] + suffix)
            warn.setWordWrap(True)
            warn.setStyleSheet(
                f"background: {WARN_BG}; color: {WARN_HEX}; border: 1px solid rgba(244,184,96,0.45); "
                "border-radius: 9px; padding: 7px 10px; font-size: 12px; font-weight: 700;"
            )
            header.addWidget(warn)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.target_button = _styled_btn("设为目标阵容", self.pin_target if self.select_target else None, variant="primary")
        actions.addWidget(self.target_button)
        self.refresh_target()
        if custom_comp:
            if self.on_edit_custom_comp:
                actions.addWidget(_styled_btn(
                    "编辑阵容",
                    lambda _=False, c=ref: self.on_edit_custom_comp(c),
                    variant="gold",
                ))
            if self.on_clone_to_custom:
                dup_btn = _styled_btn(
                    "复制副本",
                    lambda _=False, cid=details["id"]: self.on_clone_to_custom(cid, "custom"),
                    variant="ghost",
                )
                dup_btn.setToolTip("以当前自建阵容为模板复制一套独立新阵容，不影响原阵容")
                actions.addWidget(dup_btn)
            share_btn = _styled_btn("导出TDE码", None, variant="ghost")
            share_btn.setToolTip("复制 TDE1 完整分享码（含 4×7 站位、装备、前期与笔记，群友粘贴即可无损导入）")
            share_btn.clicked.connect(
                lambda _=False, c=ref, nm=details["name"], b=share_btn: self._copy_tde_share_code(c, nm, b)
            )
            actions.addWidget(share_btn)
            if self.on_delete_custom_comp:
                actions.addWidget(_styled_btn(
                    "删除",
                    lambda _=False, cid=details["id"]: self.on_delete_custom_comp(cid),
                    variant="ghost",
                ))
        if self.on_toggle_pool_comp:
            pool_state = self.get_comp_pool() if self.get_comp_pool else {}
            src_key = "custom" if custom_comp else ("academy" if academy else "metatft")
            in_pool = str(details["id"]) in set((pool_state or {}).get(src_key) or ())
            pool_btn = _styled_btn(
                "✓ 已在推荐池" if in_pool else "+ 加入推荐池",
                lambda _=False, cid=details["id"], sk=src_key: self.on_toggle_pool_comp(cid, sk),
                variant="gold" if in_pool else None,
            )
            pool_btn.setToolTip("加入或移出你的自定义推荐池（点击顶部「推荐池」可批量调整）")
            actions.addWidget(pool_btn)
        if not custom_comp and self.on_clone_to_custom:
            actions.addWidget(_styled_btn(
                "克隆微调",
                lambda _=False, cid=details["id"], s=self.source(): self.on_clone_to_custom(cid, s),
                variant="ghost",
            ))
        is_jcc_cat = bool(
            self.catalog
            and isinstance(getattr(self.catalog, "pack", None), dict)
            and self.catalog.pack.get("client_mode") == "jcc"
        )
        native_code = str(details.get("game_code") or "").strip()
        if is_jcc_cat:
            team_code = native_code or None
        else:
            team_code = native_code or (encode_team_code(details["units"], self.catalog.season, catalog=self.catalog) if self.catalog else None)
        if team_code:
            copy_btn = _styled_btn("复制阵容码", None, variant="gold")
            copy_btn.setToolTip(
                "复制金铲铲原生阵容码（游戏内「阵容 → 新建阵容 → 导入代码」直接粘贴）"
                if native_code else "复制游戏内小队规划器代码（Ctrl+V 直接导入）"
            )
            copy_btn.clicked.connect(lambda _=False, c=team_code, n=details["name"], b=copy_btn: self._copy_team_code(c, n, b))
            actions.addWidget(copy_btn)
        elif is_jcc_cat:
            no_code_btn = _styled_btn("暂无铲铲码", None, variant="ghost")
            no_code_btn.setEnabled(False)
            no_code_btn.setToolTip(
                "当前上游数据源暂未提供该阵容的金铲铲官方云端阵容码（金铲铲阵容码由游戏服务器生成，无法离线合成）；"
                "可切至「DataTFT 攻略榜」查看含码阵容，或对照下方站位与配装抄阵。"
            )
            actions.addWidget(no_code_btn)
        if self.on_exclude_comp:
            excl_set = set(self.get_excluded_comps() or ()) if self.get_excluded_comps else set()
            is_excl = str(details["id"]) in excl_set
            actions.addWidget(_styled_btn(
                "恢复该阵容" if is_excl else "有同行 · 排除",
                lambda _=False, cid=details["id"]: self.on_exclude_comp(cid),
                variant="ghost",
            ))
        actions.addWidget(_styled_btn("完整站位与散件计算", lambda: self._open_detail(self.source(), details["id"])))
        if not academy and details.get("related_academy"):
            rel = details["related_academy"]
            actions.addWidget(_styled_btn("相近专家攻略",
                                          lambda cid=rel["id"]: self._open_detail("academy", cid), variant="ghost"))
        actions.addStretch(1)
        header.addLayout(actions)

        if match:
            names = "、".join(match["craftable_names"]) or "暂时没有"
            ml = QLabel(f"散件命中 {match['component_hits']} 件   ·   可合成 {names}")
            ml.setWordWrap(True)
            ml.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700;")
            header.addWidget(ml)

        if board_match is None and self.direction_result:
            board_match = self.direction_result["by_id"].get(details["id"])
        if board_match:
            fit_box = self._section_card(f"◆ 当前盘面契合度  ·  {board_match['fit_pct']}%  ({board_match['badge']})", active=True)
            for reason in board_match["reasons"]:
                color = SUCCESS_HEX if reason.startswith(("成装", "已上场", "商店", "已选")) else FG_SOFT_HEX
                rl = QLabel("• " + reason)
                rl.setWordWrap(True)
                rl.setStyleSheet(f"color: {color}; font-size: 12px;")
                fit_box.addWidget(rl)
            if board_match["missing_units"]:
                missing = "、".join(self.catalog.name(u) for u in board_match["missing_units"])
                ms = QLabel("还缺棋子：" + missing)
                ms.setWordWrap(True)
                ms.setStyleSheet(f"color: {MUTED_HEX}; font-size: 12px;")
                fit_box.addWidget(ms)

        # Unified 3-stage Hex Board Showcase: 4-Lv Early / 6-Lv Mid / Final Board!
        board_info = resolve_positioning(details, self.catalog)
        early = resolve_early_board(details, self.catalog)
        has_final = bool(board_info and board_info.get("cells"))
        has_early = bool(early and (early.get("early_cells") or early.get("early_units")))
        has_mid = bool(early and (early.get("mid_cells") or early.get("mid_units")))
        tab_opts = {}
        if has_early:
            tab_opts["early"] = (early or {}).get("early_tab_label") or "4级前期"
        if has_mid:
            tab_opts["mid"] = (early or {}).get("mid_tab_label") or "6级中期"
        if has_final:
            tab_opts["final"] = "最终大成"

        cid_str = str(details.get("id") or self.selected_id or "")
        active_tab = self._detail_board_tabs.get(cid_str, "final" if has_final else next(iter(tab_opts), "final"))
        if active_tab not in tab_opts and tab_opts:
            active_tab = "final" if "final" in tab_opts else next(iter(tab_opts))

        if tab_opts:
            if active_tab == "final" and has_final:
                sec_title = board_info["source_label"]
            elif active_tab == "mid" and early:
                mid_title = early.get("mid_phase_title") or "6级中期过渡（3 阶段）"
                sec_title = f"{mid_title} · {early['source_label']}"
            else:
                early_title = early.get("early_phase_title") or "4级前期过渡（2 阶段）" if early else "站位"
                sec_title = f"{early_title} · {early['source_label']}" if early else "站位"
            bsec = self._section_card(sec_title)
            if len(tab_opts) >= 2:
                sw_row = QHBoxLayout()
                sw = SegmentedSwitch(tab_opts, active_tab)
                sw.changed.connect(lambda t, c=cid_str: self._switch_detail_board_tab(c, t))
                sw_row.addWidget(sw)
                sw_row.addStretch(1)
                bsec.addLayout(sw_row)

            if active_tab == "final" and has_final:
                bsec.addWidget(HexBoardWidget(board_info["cells"], self.icon_cache, height=204))
            elif early:
                is_mid = (active_tab == "mid")
                cells = early.get("mid_cells" if is_mid else "early_cells") or []
                units_phase = early.get("mid_units" if is_mid else "early_units") or []
                if cells:
                    bsec.addWidget(HexBoardWidget(cells, self.icon_cache, height=192))
                elif units_phase:
                    prow = QHBoxLayout()
                    prow.setSpacing(7)
                    for u in units_phase[:7]:
                        prow.addWidget(ChampionPortrait(u, self.icon_cache, size=38, is_star=(u.get("stars") == 3), show_name=True))
                    prow.addStretch(1)
                    bsec.addLayout(prow)

                traits = early.get("mid_traits" if is_mid else "early_traits") or []
                if traits:
                    tr_row = QHBoxLayout()
                    tr_row.setSpacing(6)
                    tl = QLabel("激活过渡羁绊：")
                    tl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11.5px;")
                    tr_row.addWidget(tl)
                    for tr in traits[:5]:
                        tr_row.addWidget(pill_badge(tr))
                    tr_row.addStretch(1)
                    bsec.addLayout(tr_row)

                transfers = early.get("holder_transfers") or []
                for tr in transfers[:2]:
                    hr = QHBoxLayout()
                    hr.setSpacing(6)
                    hl = QLabel("装备打工 · " + tr["text"])
                    hl.setWordWrap(True)
                    hl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700;")
                    hr.addWidget(hl, 1)
                    for it in (tr.get("items") or [])[:3]:
                        pix = self.icon_cache.get(it["id"], 24, item=True, radius=5)
                        if pix:
                            ic = QLabel()
                            ic.setPixmap(pix)
                            ic.setFixedSize(24, 24)
                            ic.setToolTip(it["name"])
                            hr.addWidget(ic)
                    bsec.addLayout(hr)

                stage_tip = early.get("stage3_tip" if is_mid else "stage2_tip") or ""
                if stage_tip:
                    st = QLabel(("3 阶段过渡思路：" if is_mid else "2 阶段过渡思路：") + stage_tip)
                    st.setWordWrap(True)
                    st.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
                    bsec.addWidget(st)
                if early.get("flex_units"):
                    fl = QLabel("高人口补强：" + " · ".join(u["name"] for u in early["flex_units"]))
                    fl.setWordWrap(True)
                    fl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 12px;")
                    bsec.addWidget(fl)

        role_gear_preview = list(core_gear(details.get("gear") or []))
        carry_preview = next((g["unit"]["id"] for r, g in role_gear_preview if r == "主C"), details.get("primary"))
        tank_preview = next((g["unit"]["id"] for r, g in role_gear_preview if r == "主坦"), None)

        # Prominent Gold-Framed Unlockable Champion Callout (placed right above Tempo Plan; hides already-unlocked champs)
        unlock_hints = build_comp_unlock_hints(
            details.get("units"), self.catalog,
            early_board=early, stage=(self.board_scan or {}).get("stage"),
            level=(self.board_scan or {}).get("level"),
            carry_id=carry_preview, unlocked_ids=_unlocked_unit_ids_from_scan(self.board_scan),
        )
        if unlock_hints:
            has_key = any(uh.get("is_key") or uh.get("urgent") for uh in unlock_hints)
            usec = self._section_card(
                f"★ 关键解锁条件（共 {len(unlock_hints)} 名）"
                if has_key else f"◆ 本阵解锁弈子提示（共 {len(unlock_hints)} 名）",
                tone="gold",
            )
            for uh in unlock_hints:
                urow = QHBoxLayout()
                urow.setSpacing(8)
                pix = self.icon_cache.get(uh.get("id"), 28, radius=6)
                if pix:
                    ic = QLabel()
                    ic.setPixmap(pix)
                    ic.setFixedSize(28, 28)
                    ic.setStyleSheet("border: 1.5px solid rgba(245, 220, 155, 0.85); border-radius: 6px;")
                    urow.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
                txt_col = QVBoxLayout()
                txt_col.setContentsMargins(0, 0, 0, 0)
                txt_col.setSpacing(2)
                role_tag = "主C · " if uh.get("is_carry") else (f"{uh['cost']}费核心 · " if uh.get("cost", 0) >= 4 else "")
                ul = QLabel(f"<b>{uh['name']}</b>（{role_tag}{uh['badge']}）：{uh['condition']}")
                ul.setWordWrap(True)
                ul.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if (uh.get('is_key') or uh.get('urgent')) else FG_HEX}; font-size: 12px;")
                txt_col.addWidget(ul)
                if uh.get("caution"):
                    caut = QLabel("⚠ " + uh["caution"])
                    caut.setWordWrap(True)
                    caut.setStyleSheet(f"color: {WARN_HEX}; font-size: 11.5px; font-weight: 700;")
                    txt_col.addWidget(caut)
                urow.addLayout(txt_col, 1)
                usec.addLayout(urow)

        # Round-exact Tempo Plan (Leveling + Rolling + Seraphine 2-1~2-3 unlock reminder)
        tempo = build_comp_tempo_plan(
            details.get("pace_badge", ""),
            details.get("guide_title", ""),
            units=details.get("units"),
            three_star_ids=[u["id"] for u in details.get("three_star_targets") or [] if u.get("id")],
            catalog=self.catalog,
            stage=(self.board_scan or {}).get("stage"),
        )
        tplan = self._section_card("◆ 简要运营要点（人口与 D 牌节点）", active=bool(tempo.get("seraphine_alert")))
        if tempo.get("seraphine_alert"):
            sa = QLabel(tempo["seraphine_alert"])
            sa.setWordWrap(True)
            sa.setStyleSheet(
                f"background: {WARN_BG}; color: {GOLD_BRIGHT_HEX}; border: 1px solid rgba(244,184,96,0.48); "
                "border-radius: 7px; padding: 5px 8px; font-size: 12px; font-weight: 700;"
            )
            tplan.addWidget(sa)
        elif tempo.get("seraphine_note"):
            sn = QLabel("★ 萨勒芬妮解锁：" + tempo["seraphine_note"])
            sn.setWordWrap(True)
            sn.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700;")
            tplan.addWidget(sn)
        lv_lbl = QLabel("升人口：" + tempo["level_line"])
        lv_lbl.setWordWrap(True)
        lv_lbl.setStyleSheet(f"color: {FG_HEX}; font-size: 12px;")
        tplan.addWidget(lv_lbl)
        rl_lbl = QLabel("D牌时机：" + tempo["roll_line"])
        rl_lbl.setWordWrap(True)
        rl_lbl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
        tplan.addWidget(rl_lbl)
        late_cap = build_late_cap_and_emblem_hint(details, details.get("units"), early, carry_preview, tank_preview, self.catalog)
        for key in ("cap_line", "emblem_line", "flex_swap_line"):
            if late_cap.get(key):
                cl = QLabel(late_cap[key])
                cl.setWordWrap(True)
                if key == "flex_swap_line":
                    cl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11.5px; font-weight: 600;")
                else:
                    cl.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11.5px;")
                tplan.addWidget(cl)

        # Gameplay & Roster
        route = self._section_card("基本玩法   /   " + details["guide_title"])
        if details["required_conditions"]:
            rc = QLabel("前置条件：" + "、".join(details["required_conditions"]))
            rc.setWordWrap(True)
            rc.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px; font-weight: 700;")
            route.addWidget(rc)
        guide_lbl = QLabel(details["guide"])
        guide_lbl.setWordWrap(True)
        guide_lbl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
        route.addWidget(guide_lbl)
        for tip in details["tips"]:
            tl = QLabel(f"<b>{tip['stage'] or '提示'}</b>  {tip['tip']}")
            tl.setWordWrap(True)
            tl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
            route.addWidget(tl)
        roster_lbl = QLabel("阵容：" + " · ".join(u["name"] for u in details["units"]))
        roster_lbl.setWordWrap(True)
        roster_lbl.setStyleSheet(f"color: {FG_HEX}; font-size: 12px;")
        route.addWidget(roster_lbl)
        targets_txt = "、".join(u["name"] for u in details["three_star_targets"])
        tg = QLabel("追三：" + (targets_txt or "来源未标注核心追三棋子"))
        tg.setWordWrap(True)
        tg.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if targets_txt else MUTED_HEX}; font-size: 12px;")
        route.addWidget(tg)
        if details["traits"]:
            tr = QLabel("羁绊：" + " / ".join(details["traits"]))
            tr.setWordWrap(True)
            tr.setStyleSheet(f"color: {MUTED_HEX}; font-size: 12px;")
            route.addWidget(tr)

        if ref.get("early_units") or ref.get("flex_units"):
            trans = self._section_card("前期过渡与升人口补强")
            for label, key in (("过渡", "early_units"), ("补强", "flex_units")):
                if ref.get(key):
                    t = QLabel(label + "：" + " · ".join(self.catalog.name(u["id"]) for u in ref[key]))
                    t.setWordWrap(True)
                    t.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
                    trans.addWidget(t)

        # S19 In-Game Tactical Details (Illbeats, Mundo contract, Heartsteel bias, etc.)
        role_gear_list = list(core_gear(details.get("gear") or []))
        carry_uid = next((g["unit"]["id"] for r, g in role_gear_list if r == "主C"), details.get("primary"))
        tank_uid = next((g["unit"]["id"] for r, g in role_gear_list if r == "主坦"), None)
        tactical_tips = build_comp_tactical_tips(
            [u["id"] for u in details.get("units") or [] if u.get("id")],
            primary_id=carry_uid,
            tank_id=tank_uid,
            max_tips=4,
        )
        if tactical_tips:
            tsec = self._section_card("◆ 局内机制细节", active=True)
            for tip in tactical_tips:
                tl = QLabel("▸ " + tip)
                tl.setWordWrap(True)
                tl.setStyleSheet(f"color: {FG_HEX}; font-size: 12px;")
                tsec.addWidget(tl)

        # Core & Overflow Gear (compact 3-icon view; hover icon for item name & recipe)
        gear_sec = self._section_card("核心三神装与装备富余分配")
        if not details["gear"]:
            ng = QLabel("暂无配装数据")
            ng.setStyleSheet(f"color: {MUTED_HEX}; font-size: 12px;")
            gear_sec.addWidget(ng)
        else:
            builds = {b["unit"]["id"]: b["items"] for b in details["source_builds"]} if (academy or custom_comp) else {}
            overflow_list = secondary_gear(details["gear"])

            def _add_gear_row(section_title, labeled_groups, is_primary_row):
                if not labeled_groups:
                    return
                sh = QLabel(section_title)
                sh.setStyleSheet(f"color: {GOLD_HEX if is_primary_row else MUTED_HEX}; font-size: 11px; font-weight: 700;")
                gear_sec.addWidget(sh)
                ggrid = QGridLayout()
                ggrid.setHorizontalSpacing(10)
                ggrid.setVerticalSpacing(8)
                for idx, (role, group) in enumerate(labeled_groups[:2]):
                    unit = group["unit"]
                    items = builds.get(unit["id"], group["summary"])
                    ucard = GlassCard(radius=9, clickable=False)
                    uv = QVBoxLayout(ucard)
                    uv.setContentsMargins(10, 7, 10, 7)
                    uv.setSpacing(5)
                    ul = QHBoxLayout()
                    ul.setSpacing(6)
                    ul.addWidget(ChampionPortrait(unit, self.icon_cache, size=30, show_name=False))
                    ul.addWidget(pill_badge(
                        role,
                        color=GOLD_BRIGHT_HEX if role == "主C" else (FG_HEX if is_primary_row else FG_SOFT_HEX),
                        bg="rgba(229, 197, 122, 0.16)" if role == "主C" else "rgba(255, 255, 255, 0.07)",
                        border="rgba(229, 197, 122, 0.36)" if role == "主C" else "rgba(255, 255, 255, 0.15)",
                    ))
                    uh = QLabel(unit["name"])
                    uh.setFont(qfont(10, True))
                    uh.setStyleSheet(f"color: {GOLD_BRIGHT_HEX if role == '主C' else FG_HEX};")
                    ul.addWidget(uh)
                    ul.addStretch(1)
                    alts = gear_alternatives(group, items[:3], limit=3) if is_primary_row else []
                    for item in items[:3]:
                        pix = self.icon_cache.get(item["id"], 28, item=True, radius=6)
                        if pix:
                            ic = QLabel()
                            ic.setPixmap(pix)
                            ic.setFixedSize(28, 28)
                            comp_parts = [p for p in (item.get("components") or []) if p.get("id")]
                            recipe = " + ".join(part["name"] for part in comp_parts)
                            extras = []
                            if item["condition"]:
                                extras.append(f"条件：{item['condition']}")
                            core_note = item_irreplaceable_note(item["id"])
                            if core_note:
                                extras.append(core_note)
                            slot_alts = [
                                (a["name"] + "(次选)" if a.get("degraded") else a["name"])
                                for a in alts if a.get("replaces_id") == item["id"]
                            ]
                            if slot_alts:
                                extras.append("可平替：" + " / ".join(slot_alts))
                            tip = format_item_recipe_tooltip(
                                self.icon_cache, item["name"],
                                component_ids=[p["id"] for p in comp_parts[:2]],
                                recipe=recipe,
                                extra_lines=extras,
                            )
                            bind_item_recipe_tooltip(ic, tip)
                            craft_hit = bool(match and item["name"] in match["craftable_names"])
                            if craft_hit:
                                ic.setStyleSheet(f"border: 1.5px solid {SUCCESS_HEX}; border-radius: 6px;")
                            ul.addWidget(ic)
                    uv.addLayout(ul)
                    if alts:
                        ar = QHBoxLayout()
                        ar.setSpacing(5)
                        al = QLabel("平替（缺→换）")
                        al.setStyleSheet(f"color: {MUTED_HEX}; font-size: 10px;")
                        ar.addWidget(al)
                        ar.addStretch(1)
                        for alt in alts[:3]:
                            pix = self.icon_cache.get(alt["id"], 20, item=True, radius=4)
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
                            rep_pix = self.icon_cache.get(rep_id, 17, item=True, radius=4) if rep_id else None
                            if rep_pix:
                                pair = QFrame()
                                pair.setStyleSheet(
                                    "QFrame { background: rgba(255,255,255,0.045); "
                                    "border: 1px solid rgba(229,197,122,0.24); border-radius: 6px; }"
                                )
                                pair.setToolTip(tip)
                                pl = QHBoxLayout(pair)
                                pl.setContentsMargins(3, 2, 3, 2)
                                pl.setSpacing(3)
                                ri = QLabel()
                                ri.setPixmap(rep_pix)
                                ri.setFixedSize(17, 17)
                                ri.setStyleSheet("border: none; background: transparent;")
                                pl.addWidget(ri)
                                arr = QLabel("→")
                                arr.setStyleSheet(f"color: {GOLD_HEX}; font-size: 10px; font-weight: 700; border: none; background: transparent;")
                                pl.addWidget(arr)
                                ai = QLabel()
                                ai.setPixmap(pix)
                                ai.setFixedSize(20, 20)
                                ai.setStyleSheet("border: none; background: transparent;")
                                pl.addWidget(ai)
                                bind_item_recipe_tooltip(pair, tip)
                                ar.addWidget(pair)
                            else:
                                ic = QLabel()
                                ic.setPixmap(pix)
                                ic.setFixedSize(21, 21)
                                bind_item_recipe_tooltip(ic, tip)
                                ar.addWidget(ic)
                        uv.addLayout(ar)
                    ggrid.addWidget(ucard, idx // 2, idx % 2)
                gear_sec.addLayout(ggrid)

            _add_gear_row("核心优先（主C / 主坦）", role_gear_list, True)
            _add_gear_row("装备富余推荐（养副C / 副坦）", overflow_list, False)

        if ref.get("carousel_priority") or ref.get("recommended_augments") or details["augments_tip"]:
            choices = self._section_card("选秀与推荐海克斯")
            for label, key in (("选秀优先", "carousel_priority"), ("推荐海克斯", "recommended_augments")):
                if ref.get(key):
                    cl = QLabel(label + "：" + " / ".join(self.catalog.name(k) for k in ref[key]))
                    cl.setWordWrap(True)
                    cl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
                    choices.addWidget(cl)
            if details["augments_tip"]:
                at = QLabel(details["augments_tip"])
                at.setWordWrap(True)
                at.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 12px;")
                choices.addWidget(at)

        self.detail_layout.addStretch(1)

    def refresh_target(self):
        if self.target_button and self.detail_data and self.get_target:
            is_cur = str(self.get_target() or "") == str(self.selected_id or "")
            self.target_button.setText("★ 已设为目标阵容" if is_cur else "设为目标阵容")

    def pin_target(self):
        if not self.select_target or not self.selected_id:
            return
        cur = str(self.get_target() or "") if self.get_target else ""
        self.select_target(None if cur == str(self.selected_id) else self.selected_id)
        self.refresh_target()

    def set_hotkey_labels(self, capture_key):
        if self.scan_button is not None:
            self.scan_button.setText(f"扫描盘面 ({capture_key})")

    def _copy_team_code(self, code, name, btn):
        if self.on_copy_code:
            self.on_copy_code(code, name)
        else:
            QApplication.clipboard().setText(code)
        btn.setText("✓ 已复制阵容码")
        QTimer.singleShot(1500, lambda b=btn: b.setText("复制阵容码") if b and not b.isHidden() else None)

    def _copy_tde_share_code(self, comp_ref, name, btn):
        code = encode_tde_share_code(comp_ref, catalog=self.catalog)
        QApplication.clipboard().setText(code)
        btn.setText("✓ 已复制TDE码")
        QTimer.singleShot(1500, lambda b=btn: b.setText("导出TDE码") if b and not b.isHidden() else None)

    def _open_detail(self, source, identifier):
        if self.on_before_action:
            self.on_before_action()
        if self.open_library:
            self.open_library(source, identifier)

    def _open_augments(self):
        if self.on_before_action:
            self.on_before_action()
        if self.open_augments:
            self.open_augments()

    def _open_s19_tools(self):
        if self.on_before_action:
            self.on_before_action()
        if self.open_s19_tools:
            self.open_s19_tools("collab")


class QtQuickLookupOverlay(QWidget):
    """F7 topmost floating quick-lookup window; independent of main window minimize state."""

    def __init__(self, catalog, **actions):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("QuickLookupOverlay")
        self.setWindowTitle(f"{QUICK_LOOKUP_TITLE}  ·  {QUICK_LOOKUP_HOTKEY} / Esc 收起")
        self.setWindowIcon(app_icon())
        self.setStyleSheet(f"QWidget#QuickLookupOverlay {{ background-color: {BG_HEX}; }}")
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else None
        w = min(1180, geo.width() - 48) if geo else 1120
        h = min(760, geo.height() - 80) if geo else 720
        self.resize(w, h)
        self.setMinimumSize(900, 520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = QtQuickLookupPanel(catalog, on_before_action=self.hide, **actions)
        lay.addWidget(self.panel)

        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.activated.connect(self.hide)
        apply_dark_titlebar(self)
        self.apply_client_theme(
            (getattr(catalog, "pack", None) or {}).get("client_mode", "tft")
        )

    def apply_client_theme(self, mode: str):
        if str(mode or "").strip().lower() == "jcc":
            self.setStyleSheet(
                "QWidget#QuickLookupOverlay { "
                "background: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                "stop:0 #112338, stop:0.30 #0C1726, stop:1 #090E16); }"
            )
        else:
            self.setStyleSheet(f"QWidget#QuickLookupOverlay {{ background-color: {BG_HEX}; }}")

    def closeEvent(self, event):
        event.ignore()
        self.hide()

    def show_overlay(self):
        self.panel.refresh_target()
        apply_dark_titlebar(self)
        self.showNormal()
        detach_and_activate_topmost(self)
        self.raise_()
        self.activateWindow()
        self.panel.search_entry.setFocus()
        self.panel.search_entry.selectAll()

    def toggle(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_overlay()

    def offer_catalog(self, catalog):
        self.panel.offer_catalog(catalog)

    def replace_catalog(self, catalog):
        self.panel.replace_catalog(catalog)
        self.apply_client_theme(
            (getattr(catalog, "pack", None) or {}).get("client_mode", "tft")
        )

    def apply_board_scan(self, scan):
        self.panel.apply_board_scan(scan)

    def clear_board_scan(self):
        self.panel.clear_board_scan()
