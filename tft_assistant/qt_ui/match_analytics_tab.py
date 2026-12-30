"""Standalone Tab 2 widget for QtTimelineDialog: match history, tagging, and clues."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ..i18n import ui_text
from ..match_history import MatchHistoryStore, compute_ocr_rates, summarize_history
from .dialogs import _clear_layout
from .localized import QLabel, QPushButton
from .theme import (
    FG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_SOFT_BG,
    MUTED_HEX, SUCCESS_BG, SUCCESS_HEX, WARN_HEX, qfont,
)
from .widgets import GlassCard, SegmentedSwitch, pill_badge

_JCC_ACCENT = "#74C0FC"
_JCC_BG = "rgba(116, 192, 252, 0.14)"
_JCC_BORDER = "rgba(116, 192, 252, 0.38)"
_BAD_HEX = "#F28B82"


def _lbl(
    text: str,
    style: str = "",
    *,
    wrap: bool = False,
    align=None,
    bold: int | None = None,
) -> QLabel:
    w = QLabel(text)
    if wrap:
        w.setWordWrap(True)
    if align is not None:
        w.setAlignment(align)
    if bold is not None:
        w.setFont(qfont(bold, True))
    if style:
        w.setStyleSheet(style)
    return w


def _ghost_btn(text: str, slot, *, tip: str = "", style: str = "") -> QPushButton:
    btn = QPushButton(text)
    btn.setProperty("variant", "ghost")
    if tip:
        btn.setToolTip(tip)
    if style:
        btn.setStyleSheet(style)
    btn.clicked.connect(slot)
    return btn


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100:.0f}%" if val is not None else "—"


def _fmt_short_time(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00")).astimezone()
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return str(iso_str)[:16]


def _placement_colors(place: int) -> tuple[str, str, str]:
    if place == 1:
        return GOLD_BRIGHT_HEX, "rgba(229, 197, 122, 0.20)", "rgba(245, 220, 155, 0.55)"
    if place <= 4:
        return SUCCESS_HEX, SUCCESS_BG, "rgba(72, 199, 142, 0.45)"
    return _BAD_HEX, "rgba(242, 139, 130, 0.14)", "rgba(242, 139, 130, 0.40)"


def _resolve_entity_name(entity_id: str, catalog=None) -> str:
    if catalog and entity_id:
        try:
            resolved = catalog.name(entity_id)
            if resolved:
                return ui_text(str(resolved))
        except Exception:
            pass
    return ui_text(str(entity_id))


def _comp_display_name(match: dict, catalog=None) -> str:
    sm = match.get("summary") or {}
    cid = sm.get("final_comp")
    raw_name = sm.get("final_comp_name")
    if catalog and cid:
        try:
            resolved = catalog.name(cid)
            if resolved and resolved != cid:
                return ui_text(resolved)
        except Exception:
            pass
    if raw_name:
        return ui_text(str(raw_name))
    return ui_text(f"灵活过渡 · {sm.get('peak_stage') or '?'}")


def _format_bleed_summary(wb: dict | None) -> str:
    if not isinstance(wb, dict) or not wb.get("drop"):
        return "本局未捕获到完整血量变化"
    extras: list[str] = []
    if isinstance(wb.get("lv"), int):
        extras.append(f"Lv{wb['lv']}")
    if isinstance(wb.get("gold"), int):
        extras.append(f"{wb['gold']}金")
    if isinstance(wb.get("parts"), int) and wb["parts"] >= 3:
        extras.append(f"囤{wb['parts']}散件")
    if wb.get("econ_trait_active"):
        extras.append("经济羁绊卖血期")
    base = f"最大掉血波次：{wb['from_stage']}→{wb['to_stage']} (-{wb['drop']}血)"
    return f"{base} · {'/'.join(extras)}" if extras else base


class MatchAnalyticsTab(QWidget):
    """Local match history, 1-click placement tagging, OCR health, and transparent clues."""

    history_changed = Signal()

    def __init__(
        self,
        store: MatchHistoryStore,
        *,
        client_mode: str = "tft",
        catalog_getter=None,
        on_open_calibration=None,
        parent=None,
    ):
        super().__init__(parent)
        self.store = store
        self.client_mode = "jcc" if str(client_mode or "").lower() == "jcc" else "tft"
        self._catalog_getter = catalog_getter
        self._on_open_calibration = on_open_calibration
        self._editing_match_id: str | None = None
        self._confirm_delete_id: str | None = None
        self._skipped_ids: set[str] = set()
        self._show_all_matches = False
        self._clues_expanded = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 0)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        host.setObjectName("matchAnalyticsHost")
        host.setStyleSheet("#matchAnalyticsHost { background: transparent; }")
        self._body = QVBoxLayout(host)
        self._body.setContentsMargins(2, 2, 8, 8)
        self._body.setSpacing(9)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 2, 4, 0)
        self._foot_hint = _lbl(
            "全部战绩统计仅保存在本地，随时可一键删除或导出。",
            f"color: {MUTED_HEX}; font-size: 11px;",
        )
        foot.addWidget(self._foot_hint, 1)
        self._export_btn = _ghost_btn(
            "导出统计 (CSV/JSON)",
            self._export_clicked,
            tip="仅导出白名单纯数字战绩统计（不含账号与截图），可用于备份或复盘",
        )
        foot.addWidget(self._export_btn)
        outer.addLayout(foot)
        self.refresh()

    def _accent(self) -> tuple[str, str, str]:
        if self.client_mode == "jcc":
            return _JCC_ACCENT, _JCC_BG, _JCC_BORDER
        return GOLD_BRIGHT_HEX, GOLD_SOFT_BG, "rgba(229, 197, 122, 0.36)"

    def _set_client(self, mode: str) -> None:
        self.client_mode = "jcc" if str(mode or "").lower() == "jcc" else "tft"
        self._editing_match_id = None
        self._confirm_delete_id = None
        self._show_all_matches = False
        self.refresh()

    def _set_placement(self, match_id: str, place: int | None) -> None:
        self.store.set_placement(match_id, place)
        self._editing_match_id = None
        self._skipped_ids.discard(match_id)
        self.history_changed.emit()
        self.refresh()

    def _skip_untagged(self, match_id: str) -> None:
        self._skipped_ids.add(match_id)
        self.refresh()

    def _start_edit(self, match_id: str) -> None:
        self._editing_match_id = match_id
        self.refresh()

    def _toggle_show_all(self) -> None:
        self._show_all_matches = not self._show_all_matches
        self.refresh()

    def _toggle_clues(self) -> None:
        self._clues_expanded = not self._clues_expanded
        self.refresh()

    def _toggle_excluded(self, match_id: str, currently_excluded: bool) -> None:
        self.store.set_excluded(match_id, not currently_excluded)
        self.history_changed.emit()
        self.refresh()

    def _delete_clicked(self, match_id: str) -> None:
        if self._confirm_delete_id == match_id:
            self.store.delete_match(match_id)
            self._confirm_delete_id = None
            self.history_changed.emit()
        else:
            self._confirm_delete_id = match_id
        self.refresh()

    def _export_clicked(self) -> None:
        default_path = str(Path.home() / "Desktop" / f"tde_matches_{self.client_mode}.json")
        dest_str, flt = QFileDialog.getSaveFileName(
            self,
            ui_text("导出统计 (CSV/JSON)"),
            default_path,
            "JSON (*.json);;CSV (*.csv)",
        )
        if not dest_str:
            return
        is_csv = "csv" in flt.lower() or dest_str.lower().endswith(".csv")
        fmt = "csv" if is_csv else "json"
        self.store.export_sanitized(dest_str, client_mode=self.client_mode, fmt=fmt)
        self._foot_hint.setText(f"已导出脱敏统计：{Path(dest_str).name}")

    def _placement_row(
        self,
        match_id: str,
        *,
        width: int = 26,
        spacing: int = 4,
        pad_v: int = 1,
        radius: int = 5,
        prefix: str = "",
        allow_clear: bool = False,
    ) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(spacing)
        if prefix:
            row.addWidget(_lbl(prefix, f"color: {FG_SOFT_HEX}; font-size: 11px;"))
        for p in range(1, 9):
            col, bg, bd = _placement_colors(p)
            btn = QPushButton(str(p))
            btn.setFixedWidth(width)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ color: {col}; background: {bg}; border: 1px solid {bd}; "
                f"border-radius: {radius}px; padding: {pad_v}px 0; "
                "font-size: 10.5px; font-weight: 700; }"
            )
            btn.clicked.connect(lambda _=False, x=match_id, pl=p: self._set_placement(x, pl))
            row.addWidget(btn)
        if allow_clear:
            clear_btn = _ghost_btn(
                "清除",
                lambda _=False, x=match_id: self._set_placement(x, None),
                style="font-size: 10px; padding: 1px 6px;",
            )
            row.addWidget(clear_btn)
        row.addStretch(1)
        return row

    def refresh_i18n(self) -> None:
        self._foot_hint.refresh_i18n()
        self._export_btn.refresh_i18n()
        self.refresh()

    def refresh(self) -> None:
        _clear_layout(self._body)
        accent, accent_bg, accent_border = self._accent()
        catalog = self._catalog_getter() if callable(self._catalog_getter) else None
        matches = self.store.list_matches(client_mode=self.client_mode, limit=200)
        summary = summarize_history(matches, client_mode=None)

        self._add_scope_bar(accent_border)
        self._add_kpi_strip(summary, accent)
        self._add_quick_tag_bar(matches, catalog, accent)
        self._add_insights_card(summary)
        self._add_match_list(matches, catalog, accent, accent_bg, accent_border)
        self._add_clues_drawer(summary, catalog)
        self._body.addStretch(1)

    def _add_scope_bar(self, accent_border: str) -> None:
        # Keep full "金铲铲之战" label so TW/MY i18n compound guard prevents item mis-translation.
        scope_row = QHBoxLayout()
        scope_row.setSpacing(8)
        self.scope_switch = SegmentedSwitch(
            {"tft": "云顶之弈", "jcc": "金铲铲之战"},
            self.client_mode,
        )
        if self.client_mode == "jcc":
            self.scope_switch.setStyleSheet(
                "SegmentedSwitch { background-color: rgba(116, 192, 252, 0.08); "
                f"border: 1px solid {accent_border}; border-radius: 14px; }}"
            )
        self.scope_switch.changed.connect(self._set_client)
        scope_row.addWidget(self.scope_switch)
        scope_row.addWidget(
            _lbl("仅切换战绩视角，不影响主界面当前游戏模式", f"color: {MUTED_HEX}; font-size: 11px;"),
            1,
        )
        self._body.addLayout(scope_row)

    def _add_kpi_strip(self, summary: dict, accent: str) -> None:
        ocr_rate = summary["ocr_health"]["overall_rate"]
        avg_s = f"{summary['avg_placement']:.2f}" if summary["avg_placement"] is not None else "—"
        kpis = [
            ("已记录对局", str(summary["included_matches"]), "已排除标记为「不计入统计」的对局与无效空局"),
            ("平均名次 / 前四", f"{avg_s} / {_fmt_pct(summary['top4_rate'])}", "仅统计已手动标记 1–8 名次的对局"),
            ("首选阵容采纳", _fmt_pct(summary["dir_top1_rate"]), "最终锁阵与当时首选推荐一致的比例（灵活转阵也会计入分母）"),
            ("首选海克斯采纳", _fmt_pct(summary["aug_top1_rate"]), "海克斯三选一中实际选中推荐第一的比例"),
            ("识别正常率", _fmt_pct(ocr_rate), "基于阶段/等级/金币/血量原始识别率统计（关闭右侧输出统计不影响此项）"),
        ]
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(7)
        low_ocr = ocr_rate is not None and ocr_rate < 0.85
        for idx, (label, val, tip) in enumerate(kpis):
            card = GlassCard(radius=9, active=(idx == 0), clickable=False)
            card.setToolTip(ui_text(tip))
            cl = QVBoxLayout(card)
            cl.setContentsMargins(8, 7, 8, 7)
            cl.setSpacing(2)
            if idx < 2:
                color = accent
            elif idx == 4 and low_ocr:
                color = WARN_HEX
            else:
                color = FG_HEX
            cl.addWidget(_lbl(val, f"color: {color};", align=Qt.AlignmentFlag.AlignCenter, bold=12))
            cl.addWidget(
                _lbl(label, f"color: {MUTED_HEX}; font-size: 10.5px;", align=Qt.AlignmentFlag.AlignCenter)
            )
            if idx == 4 and low_ocr and self._on_open_calibration:
                cal_btn = _ghost_btn(
                    "去校准画面",
                    self._on_open_calibration,
                    tip="若识别率偏低，请先确认游戏为无边框模式、展开右侧输出统计，或前往校准画面",
                    style=f"color: {WARN_HEX}; font-size: 10px; padding: 1px 4px;",
                )
                cl.addWidget(cal_btn)
            kpi_row.addWidget(card, 1)
        self._body.addLayout(kpi_row)

    def _add_quick_tag_bar(self, matches: list[dict], catalog, accent: str) -> None:
        untagged = [
            m for m in matches
            if m.get("placement") is None
            and not m.get("excluded_from_tuning")
            and m.get("match_id") not in self._skipped_ids
        ]
        if not untagged:
            return
        mid = str(untagged[0]["match_id"])
        extra = f"（还有 {len(untagged)} 局未标名次）" if len(untagged) > 1 else ""
        qcard = GlassCard(radius=10, active=True, clickable=False)
        ql = QVBoxLayout(qcard)
        ql.setContentsMargins(12, 8, 12, 8)
        ql.setSpacing(6)
        qtop = QHBoxLayout()
        title = f"刚刚结束的对局 · {_comp_display_name(untagged[0], catalog)}  {extra}"
        qtop.addWidget(_lbl(title, f"color: {accent}; font-size: 11.5px; font-weight: 700;"), 1)
        skip_btn = _ghost_btn(
            "跳过",
            lambda _=False, m=mid: self._skip_untagged(m),
            style="padding: 2px 8px; font-size: 10.5px;",
        )
        qtop.addWidget(skip_btn)
        ql.addLayout(qtop)
        ql.addLayout(
            self._placement_row(mid, width=30, spacing=5, pad_v=3, radius=6, prefix="一键标记名次：")
        )
        self._body.addWidget(qcard)

    def _add_insights_card(self, summary: dict) -> None:
        if summary["included_matches"] <= 0:
            return
        parts: list[str] = []
        if summary["recent5_top4_rate"] is not None:
            parts.append(f"近 5 局前四率 {_fmt_pct(summary['recent5_top4_rate'])}")
        if summary["top_comps"]:
            best_comp = summary["top_comps"][0]
            avg_txt = ""
            if best_comp["avg_placement"] is not None:
                avg_txt = f" · 平均{best_comp['avg_placement']:.2f}名"
            parts.append(f"常用：{ui_text(best_comp['name'])}（{best_comp['count']}局{avg_txt}）")
        if summary["worst_bleed_stage"]:
            parts.append(f"高频大掉血波次：{summary['worst_bleed_stage']}")

        fallback = "标记每局 1–8 名次后，将在此实时显示你的前四率、常用阵容与失血节奏。"
        icard = GlassCard(radius=9, clickable=False)
        il = QVBoxLayout(icard)
        il.setContentsMargins(12, 8, 12, 8)
        il.addWidget(_lbl("  ·  ".join(parts) or fallback, f"color: {FG_SOFT_HEX}; font-size: 11.5px;", wrap=True))
        self._body.addWidget(icard)

    def _add_match_list(
        self, matches: list[dict], catalog, accent: str, accent_bg: str, accent_border: str
    ) -> None:
        if not matches:
            empty_msg = "暂无历史对局记录。正常打完一局（达到 2-3 或完成一轮海克斯）后会自动归档在此。"
            self._body.addWidget(
                _lbl(
                    empty_msg,
                    f"color: {MUTED_HEX}; padding: 32px 14px; font-size: 12px;",
                    wrap=True,
                    align=Qt.AlignmentFlag.AlignCenter,
                )
            )
            return
        visible = matches if self._show_all_matches else matches[:8]
        for match in visible:
            self._body.addWidget(self._build_match_card(match, catalog, accent, accent_bg, accent_border))
        if len(matches) > 8:
            txt = "收起历史列表" if self._show_all_matches else f"展开全部 {len(matches)} 局"
            self._body.addWidget(_ghost_btn(txt, self._toggle_show_all))

    def _add_clues_drawer(self, summary: dict, catalog=None) -> None:
        clues = summary["clues"]
        toggle_text = "收起算法改进线索 ▾" if self._clues_expanded else "展开算法改进线索 ▸"
        self._body.addWidget(
            _ghost_btn(
                toggle_text,
                self._toggle_clues,
                style=f"color: {MUTED_HEX}; font-size: 11px; text-align: left; padding: 3px 6px;",
            )
        )
        if not self._clues_expanded:
            return
        ccard = GlassCard(radius=9, clickable=False)
        cly = QVBoxLayout(ccard)
        cly.setContentsMargins(12, 8, 12, 8)
        cly.setSpacing(4)
        aug_over = (
            "、".join(f"{_resolve_entity_name(k, catalog)}×{v}" for k, v in clues["aug_override_top4"])
            or "暂无"
        )
        aug_trap = (
            "、".join(f"{_resolve_entity_name(k, catalog)}×{v}" for k, v in clues["aug_trap_bot4"])
            or "暂无"
        )
        lines = (
            f"吃分局否决首选海克斯：{aug_over}",
            f"掉分局胶着首选踩坑（≤1.2分差）：{aug_trap}",
            f"吃分局锁榜外阵容（排除同行避让）：{len(clues['dir_override_top4'])} 局"
            f"（同行避让换阵：{summary['contested_pivots']} 局）",
            f"命令行完整报告：python scripts/analyze_matches.py --client {self.client_mode}",
        )
        for line in lines:
            cly.addWidget(_lbl(line, f"color: {FG_SOFT_HEX}; font-size: 11px;", wrap=True))
        self._body.addWidget(ccard)

    def _build_match_card(
        self, match: dict, catalog, accent: str, accent_bg: str, accent_border: str
    ) -> GlassCard:
        mid = str(match["match_id"])
        sm = match.get("summary") or {}
        excluded = bool(match.get("excluded_from_tuning"))
        place = match.get("placement") if isinstance(match.get("placement"), int) else None
        card = GlassCard(
            radius=9,
            active=(not excluded and place is not None and place <= 4),
            clickable=False,
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(11, 8, 11, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(7)
        top.addWidget(
            _lbl(_comp_display_name(match, catalog), f"color: {MUTED_HEX if excluded else accent};", bold=10)
        )
        lv_lbl = f"Lv{sm['peak_level']}" if isinstance(sm.get("peak_level"), int) else ""
        meta_parts = [sm.get("peak_stage") or "?", lv_lbl, _fmt_short_time(match.get("ended_at"))]
        meta_text = " · ".join(x for x in meta_parts if x)
        top.addWidget(_lbl(meta_text, f"color: {MUTED_HEX}; font-size: 10.5px;"))
        if isinstance(sm.get("lock_rank"), int):
            top.addWidget(pill_badge(f"锁阵#{sm['lock_rank']}", color=accent, bg=accent_bg, border=accent_border))
        if match.get("status") == "incomplete":
            top.addWidget(
                pill_badge("未完局", color=MUTED_HEX, bg="rgba(255,255,255,0.06)", border="rgba(255,255,255,0.16)")
            )
        top.addStretch(1)

        if place is not None and self._editing_match_id != mid:
            col, bg, bd = _placement_colors(place)
            pbtn = QPushButton(f"#{place}")
            pbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            pbtn.setToolTip(ui_text("点击修改名次"))
            pbtn.setStyleSheet(
                f"QPushButton {{ color: {col}; background: {bg}; border: 1px solid {bd}; "
                "border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 700; }"
            )
            pbtn.clicked.connect(lambda _=False, x=mid: self._start_edit(x))
            top.addWidget(pbtn)

        top.addWidget(
            _ghost_btn(
                "已排除" if excluded else "不计入",
                lambda _=False, x=mid, e=excluded: self._toggle_excluded(x, e),
                tip="将该局排除在统计之外（例如娱乐局或测试局）",
                style=f"color: {WARN_HEX if excluded else MUTED_HEX}; font-size: 10px; padding: 2px 6px;",
            )
        )
        armed = self._confirm_delete_id == mid
        top.addWidget(
            _ghost_btn(
                "确认删除" if armed else "×",
                lambda _=False, x=mid: self._delete_clicked(x),
                tip="点击两次确认删除本局记录",
                style=f"color: {_BAD_HEX if armed else MUTED_HEX}; font-size: 10.5px; padding: 2px 6px;",
            )
        )
        lay.addLayout(top)

        info = [_format_bleed_summary(sm.get("worst_bleed"))]
        ocr_rate = compute_ocr_rates(match.get("ocr"))["overall_rate"]
        if ocr_rate is not None:
            info.append(f"识别率 {_fmt_pct(ocr_rate)}")
        lay.addWidget(_lbl("  |  ".join(info), f"color: {FG_SOFT_HEX}; font-size: 10.5px;", wrap=True))

        if place is None or self._editing_match_id == mid:
            lay.addLayout(self._placement_row(mid, allow_clear=(place is not None)))
        return card
