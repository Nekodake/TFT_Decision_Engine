"""Main PySide6 application shell for Scheme B (曜石毛玻璃)."""
from collections import Counter
from contextvars import copy_context
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import traceback

from PIL import Image
import numpy as np
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCursor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout,
    QMenu, QProgressBar, QSizePolicy, QSystemTrayIcon, QVBoxLayout, QWidget,
)
from .localized import QComboBox, QLabel, QMainWindow, QPushButton, refresh_all_qt_i18n
from ..i18n import LANGUAGE_ORDER, get_language, set_language, ui_text

from .. import APP_VERSION, RELEASES_URL, capture, check_latest_release, diagnostics as debug
from ..augment_pillar import (
    augment_icon_directory, fetch_augment_icons, match_pillar_icon_to_modal_choices,
)
from ..autostart import is_autostart_enabled, set_autostart_enabled, sync_autostart_entry
from ..board_directions import BoardScanStabilizer, DirectionStabilizer, recommend_directions
from ..board_scanner import FastBoardScanner
from ..calibration import DEFAULT_CALIBRATION, auto_calibrate_from_frame, load_calibration, shop_strip_rect, ui_scale
from ..comp_library import CompLibrary
from ..custom_comps import clone_from_existing_comp, delete_custom_comp, upsert_custom_comp
from ..daily_update import DailyCompUpdater
from ..data import (
    DATA, DataStore, apply_metatft_rank, atomic_json,
    fetch_metatft_rank_stats, metatft_rank_label, normalize_metatft_rank,
)
from ..hotkeys import CaptureHotkey, load_hotkey_config
from ..jcc_data import (
    JCC_GUIDE_PROVIDER, JCC_PROVIDER, apply_jcc_snapshot, fetch_dataj_snapshot,
    fetch_jcc_rankings_mirror, load_local_jcc_snapshot, restore_cached_guides, save_local_jcc_snapshot,
)
from ..lookup import compare_augments, find_comp
from ..match_history import (
    DEFAULT_HISTORY_PATH,
    MatchHistoryStore,
    MatchSessionRecorder,
    parse_stage_tuple as _parse_stage_tuple,
)
from ..match_timeline import MatchTimeline
from ..model_api import ModelSettings
from ..models import GameState
from ..overlay_model import (
    DEFAULT_OVERLAY_PREFS, _is_sona_comp_record, active_pool_ids, build_overlay_payload,
    load_comp_pool, load_overlay_prefs, save_comp_pool, save_overlay_prefs,
)
from ..recap import RecapRecognizer
from ..single_instance import SingleInstanceGuard, WM_TDE_ACTIVATE, activate_existing_window
from ..unit_identity import fetch_jcc_portraits, fetch_portraits, jcc_reference_directory, reference_directory
from ..visual_attributes import ItemIcons, base_item_id, fetch_items, item_directory
from .calibration_dialog import QtCalibrationDialog
from .custom_comp_editor import QtCustomCompEditorDialog
from .dialogs import (
    QtAugmentHelperDialog, QtChangelogDialog, QtCompDetailDialog, QtCompPoolDialog,
    QtDiagnosticsDialog, QtQuickAddAugmentDialog, QtSettingsDialog, QtSmeechSnapshotDialog,
    QtSponsorsDialog, QtTimelineDialog, QtUpdateDialog, QtWelcomeGuideDialog,
)
from .overlay import QtAdviceOverlay
from .quick_lookup import QUICK_LOOKUP_TITLE, QtQuickLookupOverlay, QtQuickLookupPanel
from .s19_tools import QtS19ToolsDialog
from .shop_highlight import QtShopHighlightOverlay, _client_screen_rect
from .theme import (
    APP_QSS, BG_HEX, FG_SOFT_HEX, GOLD_BRIGHT_HEX, GOLD_HEX,
    MENU_QSS, MUTED_HEX, SURFACE_HEX, app_icon, apply_dark_titlebar,
    apply_overlay_capture_visibility, brand_pixmap,
    qfont, set_overlay_allow_capture, set_windows_app_id,
)
from .widgets import PillToggle, SegmentedSwitch


ASSISTANT_TITLES = ("云铲决策助手", "云顶决策助手", "云顶即时建议", QUICK_LOOKUP_TITLE)


_AUGMENT_SCAN_STAGES = frozenset({"1-4", "2-1", "2-2", "3-1", "3-2", "3-3", "4-1", "4-2", "4-3"})


def _is_empty_lobby_frame(scan):
    """Return True when a scan contains zero in-game HUD/board/shop/augment signals (loading/lobby)."""
    if not isinstance(scan, dict):
        return True
    return (
        scan.get("stage") is None
        and scan.get("level") is None
        and scan.get("gold") is None
        and not any(scan.get("shop_units") or ())
        and not (scan.get("traits") or ())
        and not (scan.get("equipped_items") or ())
        and not (scan.get("inventory_items") or ())
        and not (scan.get("recap_units") or ())
        and not (scan.get("augment_choices") or ())
    )


def _is_suspected_scout_frame(prev_scan, new_scan):
    """Detect a sudden single-frame disjoint board caused by scouting an opponent's arena."""
    if not isinstance(prev_scan, dict) or not isinstance(new_scan, dict):
        return False
    if new_scan.get("augment_choices"):
        return False
    prev_stage = prev_scan.get("stage")
    new_stage = new_scan.get("stage")
    if not prev_stage or not new_stage or prev_stage != new_stage:
        return False
    prev_traits = {t.get("id") for t in (prev_scan.get("traits") or ()) if t.get("id") and t.get("active")}
    new_traits = {t.get("id") for t in (new_scan.get("traits") or ()) if t.get("id") and t.get("active")}
    if len(prev_traits) >= 2 and len(new_traits) >= 2 and not (prev_traits & new_traits):
        return True
    # Viewing an opponent's board hides the bottom shop/level/gold bar; even 1 disjoint active trait
    # (or 2+ sudden bench items) with no shop HUD is a clear scout frame.
    no_shop_hud = (
        new_scan.get("level") is None
        and new_scan.get("gold") is None
        and not any(new_scan.get("shop_units") or ())
    )
    if no_shop_hud and len(prev_traits) >= 2 and len(new_traits) >= 1 and not (prev_traits & new_traits):
        return True
    # When scouting an opponent who shares a common trait (e.g. Bodyguard/Mage), the bottom shop HUD
    # still vanishes while the right-side recap suddenly switches to the opponent's champions.
    if no_shop_hud:
        prev_recap = {u.get("id") for u in (prev_scan.get("recap_units") or ()) if isinstance(u, dict) and u.get("id")}
        new_recap = {u.get("id") for u in (new_scan.get("recap_units") or ()) if isinstance(u, dict) and u.get("id")}
        if len(prev_recap) >= 3 and len(new_recap) >= 3 and len(new_recap - prev_recap) >= 2:
            return True
    prev_eq = {base_item_id(x) for x in (prev_scan.get("equipped_items") or ()) if x and "Component_" not in x}
    new_eq = {base_item_id(x) for x in (new_scan.get("equipped_items") or ()) if x and "Component_" not in x}
    if len(prev_eq) >= 2 and len(new_eq) >= 2 and not (prev_eq & new_eq):
        return True
    return False


def _has_mid_late_board_evidence(scan):
    """Return True when a frame clearly belongs to a mid/late board (cannot be Stage 1 of a new match)."""
    if not isinstance(scan, dict):
        return False
    lv = scan.get("level")
    if isinstance(lv, int) and lv >= 5:
        return True
    has_completed_eq = any(
        x and "Component_" not in str(x)
        for x in (scan.get("equipped_items") or ())
    )
    active_traits = sum(1 for t in (scan.get("traits") or ()) if t.get("active"))
    if active_traits >= 3 or (has_completed_eq and active_traits >= 2):
        return True
    return False


def is_new_match_transition(prev_scan, new_scan):
    """Return True when a live scan clearly indicates the player entered a new TFT match."""
    if not prev_scan or not new_scan:
        return False
    prev_st = _parse_stage_tuple(prev_scan.get("stage"))
    new_st = _parse_stage_tuple(new_scan.get("stage"))
    prev_lv = prev_scan.get("level")
    new_lv = new_scan.get("level")
    # Returning to Stage 1-x after reaching Stage 2-1+ or Level 5+ is a new match,
    # ONLY when the frame has no mid/late board evidence (blocks single-frame 4-1 -> 1-1 OCR misreads!).
    if new_st is not None and new_st[0] == 1:
        if _has_mid_late_board_evidence(new_scan):
            return False
        if (prev_st is not None and prev_st >= (2, 1)) or (isinstance(prev_lv, int) and prev_lv >= 5):
            return True
    # Jumping from Stage 3-1+ / Level 6+ directly to Stage 2-1 / 2-2 at low level (<=4) also means a new match.
    if new_st in ((2, 1), (2, 2)) and isinstance(new_lv, int) and new_lv <= 4:
        if _has_mid_late_board_evidence(new_scan):
            return False
        if (prev_st is not None and prev_st >= (3, 1)) or (isinstance(prev_lv, int) and prev_lv >= 6):
            return True
    # Even if Stage 1 OCR missed "1-1"/"1-2", dropping from Stage 2-2+ / Level 5+ to Level 1-3 is a new match,
    # ONLY when the frame has no mid/late board signals (prevents single-frame carousel/VFX false resets at Stage 5+).
    if new_st is None and isinstance(new_lv, int) and 1 <= new_lv <= 3:
        if (prev_st is not None and prev_st >= (2, 2)) or (isinstance(prev_lv, int) and prev_lv >= 5):
            has_completed_eq = any(
                x and "Component_" not in str(x)
                for x in (new_scan.get("equipped_items") or ())
            )
            active_traits = sum(1 for t in (new_scan.get("traits") or ()) if t.get("active"))
            new_gold = new_scan.get("gold")
            if not has_completed_eq and active_traits <= 1 and not (isinstance(new_gold, int) and new_gold >= 15):
                return True
    return False


def _diagnostic_match_id(reason=None):
    log = debug.get_log()
    if log is None:
        return None
    if reason is not None:
        log.new_match(reason)
    return log.match_id


def _upgrade_from_copies(copies):
    if copies >= 9:
        return 3
    return 2 if copies >= 3 else 0


class QtApp(QMainWindow):
    """Main PySide6 window hosting Frosted Obsidian Glass quick lookup & in-game overlay."""

    def __init__(self, resume=None, auto_capture=False, *, start_hotkeys=True):
        super().__init__()
        self.setWindowTitle("云铲决策助手 · TDE")
        self.setWindowIcon(app_icon())
        self.resize(1280, 840)
        self.setMinimumSize(1060, 680)
        self.setStyleSheet(f"QMainWindow {{ background-color: {BG_HEX}; }}")

        self.store = DataStore()
        self.catalog = None
        self.ranking_catalog = None
        self.saved_target = None
        self.state = GameState()
        self.decisions = []
        self.owned_augments = []
        self.worth_wait_unit = None
        self._aug_round_burst_until = 0.0
        self._aug_burst_stage = None
        self.unlocked_champions = set()
        self.gwen_salvage_encounter = False
        self.excluded_comps = set()
        self.timeline = MatchTimeline()

        prefs = load_overlay_prefs()
        self.overlay_prefs = dict(prefs)
        self.overlay_force_list = False
        self.overlay_opacity = prefs["opacity"]
        self.shop_highlight_enabled = prefs["shop_highlight"]
        self.shop_sound_enabled = prefs["shop_sound"]
        self.recording_mode = bool(prefs.get("recording_mode", False))
        self.overlay_compat_mode = bool(prefs.get("overlay_compat_mode", False))
        self.hover_detail_popup = bool(prefs.get("hover_detail_popup", True))
        self.overlay_font_scale = str(prefs.get("overlay_font_scale") or "normal").strip().lower()
        self.overlay_scale = float(prefs.get("overlay_scale", 1.0))
        self.game_client = "jcc" if str(prefs.get("game_client") or "tft").strip().lower() == "jcc" else "tft"
        self.metatft_rank = normalize_metatft_rank(prefs.get("metatft_rank", "all"))
        self.comp_pool = load_comp_pool(client_mode=self.game_client)
        self._tft_catalog = None
        self._jcc_snapshot = None
        self.minimize_to_tray = bool(prefs.get("minimize_to_tray", False))
        self.launch_at_startup = bool(prefs.get("launch_at_startup", False) or is_autostart_enabled())
        self.overlay_prefs["launch_at_startup"] = self.launch_at_startup
        if self.launch_at_startup:
            sync_autostart_entry(True, minimized=True)
        self._force_quit = False
        self._tray_hint_shown = False
        self._tray_icon = None
        set_overlay_allow_capture(self.recording_mode)
        self.overlay_enabled = True
        self.overlay_manual_show = False
        self._last_game_active_ts = 0.0
        self._capture_hidden_overlay = False
        self.auto_board_scan = bool(prefs.get("auto_board_scan", True))
        self.hotkey_config = load_hotkey_config()
        self._start_hotkeys = start_hotkeys
        self.closed = False
        self.busy = False
        self.capture_inflight = False
        self.capture_generation = 0

        self.recap_recognizer = None
        self.item_icons = None
        self.board_scanner = None
        self.board_scanner_warming = False
        self._auto_calibrations = {}
        self.board_scan_busy = False
        self.board_scan_results = queue.Queue()
        self.shop_scan_busy = False
        self.shop_scan_results = queue.Queue()
        self.aug_reroll_busy = False
        self.aug_reroll_results = queue.Queue()
        self.armory_scan_busy = False
        self.armory_scan_results = queue.Queue()
        self._last_shop_fingerprint = None
        self._last_shop_activity_ts = 0.0
        self._last_armory_trigger_ts = 0.0
        self._pvp_confirmed_count = 0
        self.detected_layout = "pvp"
        self.last_board_scan = None
        self.last_board_scan_time = 0.0
        self._sticky_smeech_plan = None
        self.last_board_direction_top = None
        self.last_direction_result = None
        self.last_direction_sig = None
        self.scan_stabilizer = BoardScanStabilizer()
        self.direction_stabilizer = DirectionStabilizer()
        self.match_history = MatchHistoryStore()
        self.match_recorder = MatchSessionRecorder(client_mode=self.game_client, match_id=_diagnostic_match_id())
        self.last_augment_comparison = None
        self._active_aug_session = None
        self._last_auto_aug_round = None
        self._pending_aug_pick = None
        self._pillar_confirm_votes = {}
        self._user_removed_augments = set()
        self._recent_modal_choices = set()
        self._match_peak_stage = None
        self._match_peak_level = None
        self.stage1_bought_counts = {}
        self._prev_stage1_shop = None
        self._stage1_counted_slots = {}
        # Full-match instant 2-star / 3-star inference (shop buy counter + external board copies + manual click)
        self.match_bought_counts = {}
        self.recent_bought_units = {}
        self.external_unit_copies = {}
        self.inferred_unit_stars = {}
        self.manual_unit_stars = {}
        self._prev_match_shop = None
        self._prev_match_upgrade_slots = [False] * 5
        self._match_counted_slots = {}
        self._match_flickered_slots = set()
        self._match_pending_vanish = {}
        self.manual_owned_items = Counter()
        self.manual_ignored_items = set()
        self._empty_scan_streak = 0
        self._saw_lobby_gap = False
        self._pending_new_match_streak = 0
        self._pending_new_hwnd = False
        self._last_game_hwnd = None
        self._pending_scout_ts = 0.0
        self.last_auto_board_attempt = 0.0
        self._last_window_refresh = 0.0

        self.comp_updater = DailyCompUpdater(self.store)
        self.comp_update_results = queue.Queue()
        self.comp_update_running = False
        self.jcc_sync_results = queue.Queue()
        self.jcc_sync_running = False
        self.rank_sync_results = queue.Queue()
        self.rank_sync_running = False
        self.asset_sync_results = queue.Queue()
        self.asset_sync_running = False
        self.release_check_results = queue.Queue()
        self._latest_release_url = RELEASES_URL
        self._latest_release_info = None
        self._update_dialog = None
        self.windows = []
        self.augment_dialog = None
        self.s19_tools_dialog = None
        self._quick_aug_dlg = None
        self._smeech_snap_dlg = None
        self.active_collab_units = []
        self.active_collab_group_id = None
        self.collab_shop_highlight = False
        self.sona_phase_override = None
        self.sona_track_override = None
        self.smeech_highlight_units = []
        self.smeech_snapshot_units = []
        self.smeech_manual_unlocked = False

        try:
            strategy_config = json.loads((DATA / "config/strategy.json").read_text(encoding="utf-8"))
            saved_goal = strategy_config.get("goal", "placement")
            self.saved_target = strategy_config.get("target")
            self.state.comp_goal = saved_goal if saved_goal in ("placement", "win", "top4") else "placement"
        except (OSError, ValueError, AttributeError):
            pass

        try:
            self.settings = ModelSettings.load()
        except (OSError, ValueError):
            self.settings = ModelSettings()

        recorder = debug.get_log()
        if recorder:
            try:
                recorder.save_images = json.loads((DATA / "debug_settings.json").read_text(encoding="utf-8")).get("save_images") is True
            except (OSError, ValueError, AttributeError):
                pass

        self._build_ui()
        self._apply_client_theme(self.game_client)
        apply_dark_titlebar(self)
        self.refresh_windows()

        self.hotkey = CaptureHotkey(bindings=self.hotkey_config) if start_hotkeys else None
        self._apply_hotkey_labels()
        try:
            self.set_catalog(self.store.load())
        except (OSError, ValueError, KeyError) as error:
            self.set_status("本地数据未就绪，请点击顶部「数据设置」加载赛季数据：" + str(error))

        if resume and self.catalog:
            try:
                state = GameState.from_dict(json.loads(Path(resume).read_text(encoding="utf-8")))
                self.catalog.validate_state(state)
                state.comp_goal = self.state.comp_goal
                self.state = state
            except (OSError, ValueError, KeyError):
                debug.record("state.resume_failed")
        elif self.catalog:
            self._restore_active_match_state()

        self.overlay = self._create_overlay()
        self.overlay.set_client_mode(self.game_client)
        self.shop_highlight = QtShopHighlightOverlay()

        self._drain_timer = QTimer(self)
        self._drain_timer.setInterval(50)
        self._drain_timer.timeout.connect(self.drain)
        self._drain_timer.start()

        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(1000)
        self._auto_timer.timeout.connect(self.auto_tick)
        self._auto_timer.start()

        self._shop_timer = QTimer(self)
        self._shop_timer.setInterval(100)
        self._shop_timer.timeout.connect(self.shop_tick)
        self._shop_timer.start()

        self._aug_cursor_timer = QTimer(self)
        self._aug_cursor_timer.setInterval(30)
        self._aug_cursor_timer.timeout.connect(self._poll_augment_cursor)
        self._aug_cursor_timer.start()

        self._update_timer = QTimer(self)
        self._update_timer.setInterval(60000)
        self._update_timer.timeout.connect(self.comp_update_tick)
        self._update_timer.start()

        QTimer.singleShot(800, self.prepare_board_scanner)
        QTimer.singleShot(2000, self.comp_update_tick)
        if start_hotkeys and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QTimer.singleShot(1100, self._maybe_show_welcome)
            QTimer.singleShot(3500, self._start_release_check)
        debug.record("strategy.ui_started", version=APP_VERSION, comp_goal=self.state.comp_goal,
                     hotkeys=self.hotkey_config)

    def _build_ui(self):
        central = QWidget(self)
        central.setObjectName("MainCentral")
        self.central_widget = central
        self.setCentralWidget(central)
        main_lay = QVBoxLayout(central)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        # Header Bar
        header_frame = QFrame()
        header_frame.setObjectName("MainHeaderBar")
        self.header_frame = header_frame
        header_frame.setStyleSheet(
            f"QFrame#MainHeaderBar {{ background-color: {SURFACE_HEX}; border-bottom: 1px solid rgba(229, 197, 122, 0.22); }}"
        )
        hl = QHBoxLayout(header_frame)
        hl.setContentsMargins(14, 9, 14, 9)
        hl.setSpacing(6)

        logo_pix = brand_pixmap(26)
        if logo_pix:
            logo_lbl = QLabel()
            logo_lbl.setPixmap(logo_pix)
            logo_lbl.setFixedSize(26, 26)
            hl.addWidget(logo_lbl)

        brand = QLabel("云铲决策助手" if logo_pix else "◆ 云铲决策助手")
        brand.setFont(qfont(13, True))
        brand.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; border: none; background: transparent;")
        brand.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        hl.addWidget(brand)

        self.version_log_btn = QPushButton(f"v{APP_VERSION}")
        self.version_log_btn.setProperty("variant", "ghost")
        self.version_log_btn.setToolTip(f"TDE v{APP_VERSION} · 点击查看各版本更新日志（本地内置，无需访问 GitHub）")
        self.version_log_btn.setStyleSheet(
            f"color: {MUTED_HEX}; font-size: 11px; padding: 3px 7px; border-radius: 7px;"
        )
        self.version_log_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.version_log_btn.clicked.connect(lambda: self.open_changelog_dialog())
        hl.addWidget(self.version_log_btn)

        self.client_switch = SegmentedSwitch({"tft": "云", "jcc": "铲"}, initial=self.game_client, verbatim=True)
        self.client_switch.setToolTip("一键切换端游/手游数据源：云 = 云顶之弈 PC 端 / 铲 = 金铲铲之战 PC 端（dataj.cc + DataTFT）")
        self.client_switch.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        for _k, _b in self.client_switch._buttons.items():
            _b.setMinimumWidth(30)
            _b.setStyleSheet("padding: 4px 10px; font-weight: 700;")
        self.client_switch.changed.connect(self.set_game_client)
        hl.addWidget(self.client_switch)

        self.update_badge_btn = QPushButton("")
        self.update_badge_btn.setProperty("variant", "gold")
        self.update_badge_btn.setToolTip("点击查看新版详情并一键在线升级")
        self.update_badge_btn.clicked.connect(lambda: self.open_update_dialog(self._latest_release_info))
        self.update_badge_btn.hide()
        hl.addWidget(self.update_badge_btn)
        hl.addStretch(1)

        self.overlay_toggle = PillToggle("悬浮窗")
        self.overlay_toggle.setToolTip("显示 / 隐藏游戏内小建议悬浮窗（快捷键 F7）")
        self.overlay_toggle.setChecked(True)
        self.overlay_toggle.toggled.connect(self.overlay_toggled)
        hl.addWidget(self.overlay_toggle)

        self.opacity_button = QPushButton(f"透明{int(round(self.overlay_opacity * 100))}%")
        self.opacity_button.setProperty("variant", "ghost")
        self.opacity_button.setToolTip("循环切换游戏内悬浮窗透明度")
        self.opacity_button.setStyleSheet("padding: 4px 7px;")
        self.opacity_button.clicked.connect(self.cycle_overlay_opacity)
        hl.addWidget(self.opacity_button)

        s19_btn = QPushButton("工具箱")
        s19_btn.setProperty("variant", "gold")
        s19_btn.setStyleSheet("padding: 4px 9px;")
        s19_btn.setToolTip("S19 赛季机制工具箱：史密奇 9 羁绊 / 琴女合奏 / 32 解锁表 / 神器·光明·成装双源榜 / 纹章转阵")
        s19_btn.clicked.connect(lambda: self.show_s19_tools("artifacts"))
        hl.addWidget(s19_btn)

        self.pool_button = QPushButton("推荐池")
        self.pool_button.setStyleSheet("padding: 4px 8px;")
        self.pool_button.setToolTip("自由调整盘面推荐池（只从你挑好的常用阵容中推荐）")
        self.pool_button.clicked.connect(self.show_comp_pool)
        hl.addWidget(self.pool_button)

        custom_btn = QPushButton("自建")
        custom_btn.setStyleSheet("padding: 4px 8px;")
        custom_btn.setToolTip("自建阵容：像金铲铲一样自由摆 4×7 蜂巢站位、配装并填写运营笔记")
        custom_btn.clicked.connect(lambda: self.show_custom_comp_editor())
        hl.addWidget(custom_btn)

        self.timeline_btn = QPushButton("复盘")
        self.timeline_btn.setStyleSheet("padding: 4px 8px;")
        self.timeline_btn.setToolTip("查看本局复盘、标记上局名次与历史诊断")
        self.timeline_btn.clicked.connect(self.show_timeline)
        hl.addWidget(self.timeline_btn)

        aug_btn = QPushButton("海克斯")
        aug_btn.setStyleSheet("padding: 4px 8px;")
        aug_btn.setToolTip("海克斯自查与三选一对比工具")
        aug_btn.clicked.connect(self.show_augment_helper)
        hl.addWidget(aug_btn)

        set_btn = QPushButton("设置")
        set_btn.setStyleSheet("padding: 4px 8px;")
        set_btn.clicked.connect(self.show_settings)
        hl.addWidget(set_btn)

        log_btn = QPushButton("日志")
        log_btn.setProperty("variant", "ghost")
        log_btn.setStyleSheet("padding: 4px 7px;")
        log_btn.clicked.connect(self.show_diagnostics)
        hl.addWidget(log_btn)
        main_lay.addWidget(header_frame)

        # Startup Comp-Pool Tip Banner (visible whenever full 100+ comp pool is active; auto-hides once configured)
        self._pool_tip_dismissed = False
        self.pool_tip_bar = QFrame()
        self.pool_tip_bar.setStyleSheet(
            "QFrame { background-color: rgba(229, 197, 122, 0.10); "
            "border-bottom: 1px solid rgba(229, 197, 122, 0.28); }"
        )
        ptl = QHBoxLayout(self.pool_tip_bar)
        ptl.setContentsMargins(16, 6, 16, 6)
        ptl.setSpacing(10)
        pt_lbl = QLabel("提示：建议先将常用阵容设置到「推荐池」，否则全量榜单参与推荐可能会过于杂乱。")
        pt_lbl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11.5px; font-weight: 600;")
        pt_lbl.setWordWrap(True)
        ptl.addWidget(pt_lbl, 1)
        pt_btn = QPushButton("立即设置推荐池")
        pt_btn.setProperty("variant", "gold")
        pt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pt_btn.clicked.connect(self.show_comp_pool)
        ptl.addWidget(pt_btn)
        pt_close = QPushButton("×")
        pt_close.setProperty("variant", "ghost")
        pt_close.setFixedWidth(28)
        pt_close.setToolTip("本次暂不提示")
        pt_close.clicked.connect(self._dismiss_pool_tip)
        ptl.addWidget(pt_close)
        main_lay.addWidget(self.pool_tip_bar)
        self.pool_tip_bar.setVisible(not bool(self.comp_pool.get("enabled")))

        # Center Quick Lookup Panel
        self._panel_actions = dict(
            request_update=lambda: self.update_comp_rankings(manual=True),
            select_target=self.set_target_comp,
            get_target=lambda: self.state.target_comp,
            open_library=self.show_comp_library,
            open_augments=self.show_augment_helper,
            open_s19_tools=self.show_s19_tools,
            on_scan_game=lambda: self.scan_current_board(trigger="button"),
            on_scan_image=self.scan_board_image,
            on_toggle_auto_scan=self.auto_board_scan_changed,
            on_clear_scan=self.clear_board_scan,
            get_owned_augments=lambda: list(self.owned_augments),
            on_pick_augment=self.record_owned_augment,
            on_clear_augments=self.clear_owned_augments,
            get_excluded_comps=lambda: list(self.excluded_comps),
            on_exclude_comp=self.toggle_exclude_comp,
            on_clear_excluded=self.clear_excluded_comps,
            on_copy_code=self.copy_team_code,
            get_allowed_comps=self._active_allowed_comps,
            get_comp_pool=lambda: dict(self.comp_pool),
            on_toggle_pool_comp=self.toggle_pool_comp,
            on_open_pool=self.show_comp_pool,
            on_new_custom_comp=lambda: self.show_custom_comp_editor(),
            on_edit_custom_comp=self.show_custom_comp_editor,
            on_clone_to_custom=self.clone_comp_to_editor,
            on_delete_custom_comp=self._delete_custom_comp,
            on_goal_changed=self.set_comp_goal,
            initial_goal=self.state.comp_goal,
            on_rank_changed=self.set_metatft_rank,
            initial_rank=self.metatft_rank,
        )
        self.quick_lookup = QtQuickLookupPanel(self.ranking_catalog, **self._panel_actions)
        main_lay.addWidget(self.quick_lookup, 1)
        self.quick_lookup_overlay = QtQuickLookupOverlay(self.ranking_catalog, **self._panel_actions)
        self.quick_lookup.set_auto_scan_checked(self.auto_board_scan)
        self.quick_lookup_overlay.panel.set_auto_scan_checked(self.auto_board_scan)

        # Footer Bar
        footer_frame = QFrame()
        footer_frame.setObjectName("MainFooterBar")
        self.footer_frame = footer_frame
        footer_frame.setStyleSheet(
            f"QFrame#MainFooterBar {{ background-color: {SURFACE_HEX}; border-top: 1px solid rgba(229, 197, 122, 0.20); }}"
        )
        fl = QHBoxLayout(footer_frame)
        fl.setContentsMargins(16, 7, 16, 7)
        fl.setSpacing(8)

        wl = QLabel("游戏窗口")
        wl.setStyleSheet(f"color: {GOLD_HEX}; font-size: 12px; font-weight: 700;")
        fl.addWidget(wl)

        self.window_picker = QComboBox()
        self.window_picker.setFixedWidth(240)
        fl.addWidget(self.window_picker)

        ref_btn = QPushButton("刷新")
        ref_btn.setProperty("variant", "ghost")
        ref_btn.clicked.connect(self.refresh_windows)
        fl.addWidget(ref_btn)

        self.progress = QProgressBar()
        self.progress.setFixedWidth(68)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        fl.addWidget(self.progress)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 12px;")
        fl.addWidget(self.status_label, 1)

        self.sponsors_btn = QPushButton("赞助致谢")
        self.sponsors_btn.setProperty("variant", "ghost")
        self.sponsors_btn.setToolTip("查看开源项目赞助致谢名单与爱发电支持主页")
        self.sponsors_btn.setStyleSheet(f"color: {GOLD_HEX}; font-size: 11.5px; padding: 3px 10px;")
        self.sponsors_btn.clicked.connect(lambda: self.open_sponsors_dialog())
        fl.addWidget(self.sponsors_btn)

        new_btn = QPushButton("新对局")
        new_btn.setProperty("variant", "ghost")
        new_btn.clicked.connect(self.new_state)
        fl.addWidget(new_btn)
        main_lay.addWidget(footer_frame)

    def _apply_hotkey_labels(self):
        cap = self.hotkey_config.get("capture", "F8")
        ql = self.hotkey_config.get("quick_lookup", "F7")
        self.overlay_toggle.setText("悬浮窗")
        self.overlay_toggle.setToolTip(f"显示 / 隐藏游戏内小建议悬浮窗（快捷键 {ql}）")
        self.quick_lookup.set_hotkey_labels(cap)
        self.quick_lookup_overlay.panel.set_hotkey_labels(cap)
        self.set_status(f"按 {ql} 显/隐小建议悬浮窗 · 按 {cap} 扫描当前盘面")

    def reload_hotkeys(self, cfg):
        self.hotkey_config = dict(cfg)
        if self.hotkey is not None:
            self.hotkey.close()
            self.hotkey = None
        if self._start_hotkeys and not self.closed:
            self.hotkey = CaptureHotkey(bindings=self.hotkey_config)
        self._apply_hotkey_labels()
        debug.record("hotkey.reloaded", hotkeys=self.hotkey_config)

    def pause_hotkeys(self):
        if self.hotkey is not None:
            self.hotkey.close()
            self.hotkey = None

    def resume_hotkeys(self):
        if self._start_hotkeys and self.hotkey is None and not self.closed:
            self.hotkey = CaptureHotkey(bindings=self.hotkey_config)

    def set_status(self, text):
        self.status_label.setText(text)

    def _set_busy_bar(self, active):
        self.progress.setRange(0, 0 if active else 1)
        self.progress.setValue(0)
        if getattr(self, "overlay", None):
            self.overlay.set_refreshing(bool(active))

    def _create_overlay(self):
        return QtAdviceOverlay(
            self._close_overlay,
            on_lock_comp=self.set_overlay_lock_comp,
            on_pick_augment=self.record_owned_augment,
            on_toggle_list=self.set_overlay_force_list,
            on_exclude_comp=self.toggle_exclude_comp,
            on_clear_excluded=self.clear_excluded_comps,
            on_copy_code=self.copy_team_code,
            on_open_s19_tools=lambda: self.show_s19_tools("smeech", from_overlay=True),
            on_open_s19_tab=lambda tab: self.show_s19_tools(tab, from_overlay=True),
            on_set_sona_phase=self.set_sona_phase,
            on_scale_changed=lambda s: self.set_overlay_scale(s, from_overlay=True),
            on_capture_smeech_snapshot=self.capture_smeech_snapshot,
            on_edit_smeech_snapshot=self.open_smeech_snapshot_editor,
            on_clear_smeech_snapshot=self.clear_smeech_snapshot,
            on_toggle_smeech_unlocked=self.toggle_smeech_manual_unlocked,
            on_toggle_shop_hl_smeech=self.toggle_shop_hl_smeech,
            on_toggle_sona_track=self.toggle_sona_track,
            on_set_sona_track=self.set_sona_track,
            on_exit_augment=self.exit_augment_view,
            on_reset_initial=self.reset_overlay_to_initial,
            on_refresh=lambda: self.scan_current_board(trigger="overlay"),
            on_toggle_owned_item=self.toggle_manual_item,
            on_adjust_stage1_bought=self.adjust_stage1_bought,
            on_switch_auto_augment=self.switch_auto_augment,
            on_dismiss_pending_aug=self.dismiss_pending_aug_pick,
            on_add_augment=self.open_manual_augment_picker,
            on_toggle_unit_star=self.toggle_manual_unit_star,
            on_pick_worth_wait_unit=self.set_worth_wait_unit,
            on_disable_comp_pool=self.disable_comp_pool_from_overlay,
            on_switch_client_mode=self.set_game_client,
            compat_mode=self.overlay_compat_mode,
        )

    def set_catalog(self, catalog):
        if catalog.pack.get("client_mode") != "jcc":
            if not catalog.pack.get("_rank_overlay") or self._tft_catalog is None:
                self._tft_catalog = catalog
            if self.game_client == "jcc":
                snap = self._jcc_snapshot or load_local_jcc_snapshot(catalog.season)
                if snap is not None:
                    self._jcc_snapshot = snap
                    catalog = apply_jcc_snapshot(self._tft_catalog, snap)
                else:
                    QTimer.singleShot(150, lambda: self.sync_jcc_rankings(manual=False))
            else:
                catalog = apply_metatft_rank(self._tft_catalog, self.metatft_rank)
                if catalog.pack.get("metatft_rank_fallback"):
                    QTimer.singleShot(150, self.sync_metatft_rank_stats)
        prev_cat = self.catalog
        prev_mode = "jcc" if (prev_cat and prev_cat.pack.get("client_mode") == "jcc") else "tft"
        new_mode = "jcc" if catalog.pack.get("client_mode") == "jcc" else "tft"
        same_assets = bool(
            prev_cat
            and prev_cat.season == catalog.season
            and prev_cat.snapshot == catalog.snapshot
            and prev_mode == new_mode
        )
        self.catalog = catalog
        self.ranking_catalog = catalog
        if not same_assets:
            self.recap_recognizer = None
            self.item_icons = None
            self.board_scanner = None
        prev_target = self.state.target_comp
        prev_season = self.state.season
        if self.state.season != catalog.season or self.state.patch != catalog.patch:
            self.state = GameState(season=catalog.season, patch=catalog.patch)
            if prev_season == catalog.season and prev_target and find_comp(catalog, prev_target):
                self.state.target_comp = prev_target
        if self.state.target_comp and not find_comp(catalog, self.state.target_comp):
            self.state.target_comp = None
        # Do not auto-relock a previous match's saved target on fresh startup; keep every new session unlocked.
        self.saved_target = None
        self.state.catalog_snapshot = catalog.snapshot
        client_mode = "jcc" if catalog.pack.get("client_mode") == "jcc" else "tft"
        debug.record("catalog.loaded", season=catalog.season, patch=catalog.patch, snapshot=catalog.snapshot,
                     client_mode=client_mode)
        self.comp_pool = load_comp_pool(season=catalog.season, client_mode=client_mode)
        self.last_direction_result = None
        self.last_direction_sig = None
        if hasattr(self, "direction_stabilizer"):
            self.direction_stabilizer.reset()
        self.quick_lookup.replace_catalog(catalog)
        self.quick_lookup_overlay.replace_catalog(catalog)
        if self.s19_tools_dialog is not None:
            self.s19_tools_dialog.replace_catalog(catalog)
        self._refresh_pool_button()
        if catalog.pack.get("client_mode") == "jcc":
            has_guides = bool((catalog.pack.get("academy") or {}).get("comps"))
            src_lbl = f"{JCC_PROVIDER} + {JCC_GUIDE_PROVIDER}" if has_guides else JCC_PROVIDER
            self.set_update_status(f"金铲铲端 S{catalog.season} ({catalog.patch}) · {src_lbl}")
        else:
            self.set_update_status(self.comp_updater.describe(catalog))
        self._ensure_visual_assets(catalog)

    def _apply_client_theme(self, mode=None):
        """Apply obsidian-gold theme for TFT PC and dark-black with soft pale-blue tint for JCC."""
        eff = "jcc" if str(mode or self.game_client or "tft").strip().lower() == "jcc" else "tft"
        if eff == "jcc":
            jcc_bg = (
                "qlineargradient(x1:0, y1:0, x2:0, y2:1, "
                "stop:0 #112338, stop:0.30 #0C1726, stop:1 #090E16)"
            )
            self.setStyleSheet(
                f"QMainWindow, QWidget#MainCentral {{ background: {jcc_bg}; }}"
            )
            if getattr(self, "header_frame", None) is not None:
                self.header_frame.setStyleSheet(
                    "QFrame#MainHeaderBar { "
                    "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                    "stop:0 #13273E, stop:0.5 #101E30, stop:1 #122235); "
                    "border-bottom: 1px solid rgba(116, 192, 252, 0.36); }"
                )
            if getattr(self, "footer_frame", None) is not None:
                self.footer_frame.setStyleSheet(
                    "QFrame#MainFooterBar { "
                    "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                    "stop:0 #101E30, stop:1 #0D1827); "
                    "border-top: 1px solid rgba(116, 192, 252, 0.28); }"
                )
        else:
            self.setStyleSheet(
                f"QMainWindow, QWidget#MainCentral {{ background-color: {BG_HEX}; }}"
            )
            if getattr(self, "header_frame", None) is not None:
                self.header_frame.setStyleSheet(
                    f"QFrame#MainHeaderBar {{ background-color: {SURFACE_HEX}; "
                    "border-bottom: 1px solid rgba(229, 197, 122, 0.22); }"
                )
            if getattr(self, "footer_frame", None) is not None:
                self.footer_frame.setStyleSheet(
                    f"QFrame#MainFooterBar {{ background-color: {SURFACE_HEX}; "
                    "border-top: 1px solid rgba(229, 197, 122, 0.20); }"
                )
        if getattr(self, "overlay", None) is not None:
            self.overlay.set_client_mode(eff)
        if getattr(self, "quick_lookup_overlay", None) is not None:
            self.quick_lookup_overlay.apply_client_theme(eff)
        if getattr(self, "s19_tools_dialog", None) is not None:
            self.s19_tools_dialog._apply_client_theme()

    def _is_default_history_blocked(self) -> bool:
        try:
            return (
                (os.environ.get("QT_QPA_PLATFORM") == "offscreen" or "unittest" in sys.modules)
                and self.match_history.path.resolve() == DEFAULT_HISTORY_PATH.resolve()
            )
        except OSError:
            return False

    def _archive_current_match(self, *, end_reason: str = "auto_new_match", status: str = "completed") -> bool:
        if not self.match_recorder.has_meaningful_data():
            return False
        if self._is_default_history_blocked():
            return False
        try:
            self.match_history.upsert(self.match_recorder.build_record(end_reason=end_reason, status=status))
            self._refresh_timeline_badge()
            return True
        except OSError:
            return False

    def _refresh_timeline_badge(self):
        btn = getattr(self, "timeline_btn", None)
        if btn is None:
            return
        if self._is_default_history_blocked():
            btn.setText("复盘")
            return
        try:
            has_untagged = self.match_history.latest_untagged(client_mode=self.game_client) is not None
        except OSError:
            has_untagged = False
        btn.setText("复盘·待标" if has_untagged else "复盘")

    def set_game_client(self, mode):
        mode = "jcc" if str(mode or "").strip().lower() == "jcc" else "tft"
        if getattr(self, "game_client", None) and self.game_client != mode:
            self._archive_current_match(end_reason="client_switch", status="incomplete")
            self.match_recorder.reset(client_mode=mode, match_id=_diagnostic_match_id("client_switch"))
        self.game_client = mode
        if hasattr(self, "client_switch") and self.client_switch.value() != mode:
            self.client_switch.set_value(mode, emit=False)
        self.overlay_prefs["game_client"] = mode
        self._persist_overlay_flags()
        self._apply_client_theme(mode)
        base = self._tft_catalog or self.catalog
        if not base:
            return
        if mode == "tft":
            self.set_catalog(base)
            self.refresh_windows()
            rlbl = metatft_rank_label(self.metatft_rank)
            self.set_status(f"已切换至云顶之弈端（MetaTFT {rlbl} + TFT Academy）。")
            debug.record("client_mode.switched", mode="tft", metatft_rank=self.metatft_rank)
            return
        snap = self._jcc_snapshot or load_local_jcc_snapshot(base.season)
        if snap is not None:
            self._jcc_snapshot = snap
            self.set_catalog(apply_jcc_snapshot(base, snap))
            self.refresh_windows()
            has_guides = bool(isinstance(snap.get("guides"), dict) and snap["guides"].get("comps"))
            src_lbl = f"{JCC_PROVIDER} + {JCC_GUIDE_PROVIDER}" if has_guides else JCC_PROVIDER
            self.set_status(
                f"已切换至金铲铲端 · S{snap.get('season', base.season)} ({snap.get('patch', base.patch)}) · {src_lbl}。"
            )
            debug.record("client_mode.switched", mode="jcc", patch=snap.get("patch"))
        else:
            self.refresh_windows()
            self.set_status("正在拉取国服金铲铲榜单数据…")
            self.sync_jcc_rankings(manual=True)

    def set_metatft_rank(self, rank_key):
        """Switch and persist TFT PC MetaTFT rank tier filter (all / emerald / diamond / master / gm)."""
        norm = normalize_metatft_rank(rank_key)
        self.metatft_rank = norm
        self.overlay_prefs["metatft_rank"] = norm
        self._persist_overlay_flags()
        self.quick_lookup.set_rank(norm)
        self.quick_lookup_overlay.panel.set_rank(norm)
        if self.game_client != "tft" or not (self._tft_catalog or self.catalog):
            return
        base = self._tft_catalog or self.catalog
        ranked = apply_metatft_rank(base, norm)
        self.set_catalog(ranked)
        if self.last_board_scan and (self.ranking_catalog or self.catalog):
            cat = self.ranking_catalog or self.catalog
            raw_src = self.quick_lookup.source()
            src = raw_src if raw_src in ("metatft", "academy") else "metatft"
            goal = self.state.comp_goal
            allowed = self._active_allowed_comps(src)
            eff_scan = self._with_manual_overrides(self.last_board_scan)
            raw_rec = recommend_directions(
                eff_scan, cat, source=src, goal=goal, limit=3,
                owned_augments=self.owned_augments, excluded_comps=self.excluded_comps,
                allowed_comps=allowed,
            )
            self.direction_stabilizer.reset()
            self.last_direction_result = self.direction_stabilizer.apply(
                raw_rec, source=src, goal=goal, excluded_comps=self.excluded_comps,
                allowed_comps=allowed,
            )
            self.last_direction_sig = None
        self.update_overlay()
        rlbl = metatft_rank_label(norm)
        if ranked.pack.get("metatft_rank_fallback"):
            self.set_status(f"正在后台拉取 MetaTFT「{rlbl}」段位统计数据…")
            self.sync_metatft_rank_stats()
        else:
            self.set_status(f"已切换云顶 MetaTFT 统计段位：{rlbl}（榜单与盘面推荐已同步并保存）。")
        debug.record("metatft_rank.changed", rank=norm, fallback=bool(ranked.pack.get("metatft_rank_fallback")))

    def sync_metatft_rank_stats(self):
        base = self._tft_catalog
        if not base or self.closed or self.rank_sync_running:
            return
        self.rank_sync_running = True
        raw_stats = (base.pack.get("raw") or {}).get("stats") or {}
        cid = raw_stats.get("cluster_id")
        tft_set = raw_stats.get("tft_set") or f"TFTSet{base.season}"
        qid = raw_stats.get("queue_id")

        def run():
            try:
                rank_stats = fetch_metatft_rank_stats(
                    expected_cluster_id=cid,
                    expected_set=tft_set,
                    expected_queue=qid,
                )
                if rank_stats:
                    self.rank_sync_results.put((rank_stats, None))
                    return
                # Cluster rolled over or direct MetaTFT unreachable: refresh full rankings (live + CDN mirror)
                # so comps_data, comps_stats, and stats_by_rank share a consistent cluster_id.
                refreshed = self.store.refresh_comps(base, allow_mirror=True)
                ref_ranks = ((refreshed.pack.get("raw") or {}).get("stats_by_rank") or {})
                if isinstance(ref_ranks, dict) and ref_ranks:
                    self.rank_sync_results.put((refreshed, None))
                    return
                self.rank_sync_results.put((None, "未获取到分段位统计数据"))
            except Exception as err:
                self.rank_sync_results.put((None, str(err)))

        threading.Thread(target=run, name="metatft.rank_sync", daemon=True).start()

    def drain_rank_sync(self):
        try:
            payload, error = self.rank_sync_results.get_nowait()
        except queue.Empty:
            return
        self.rank_sync_running = False
        if error or payload is None:
            if error:
                debug.record("metatft_rank.sync_failed", error=error)
            return
        if isinstance(payload, dict):
            base = self._tft_catalog
            if not base or not payload:
                return
            base.pack.setdefault("raw", {})["stats_by_rank"] = payload
            target_base = base
        else:
            target_base = payload
        if self.game_client == "tft":
            self.set_catalog(target_base)
            self.update_overlay()
            rlbl = metatft_rank_label(self.metatft_rank)
            self.set_status(f"云顶 MetaTFT「{rlbl}」段位统计已就绪。")

    def sync_jcc_rankings(self, manual=False):
        base = self._tft_catalog or self.catalog
        if not base or self.closed or self.jcc_sync_running:
            return
        self.jcc_sync_running = True
        self.set_update_status("正在后台更新金铲铲国服双源榜单（dataj.cc + datatft.com）…")
        season = base.season

        def run():
            try:
                snap = fetch_jcc_rankings_mirror(season=season, timeout=6.0)
                if snap is None:
                    snap = fetch_dataj_snapshot(base)
                if isinstance(snap, dict) and not (isinstance(snap.get("guides"), dict) and snap["guides"].get("comps")):
                    prev_snap = load_local_jcc_snapshot(season)
                    if prev_snap and isinstance(prev_snap.get("guides"), dict) and prev_snap["guides"].get("comps"):
                        restore_cached_guides(snap, prev_snap["guides"])
                save_local_jcc_snapshot(snap, season=season)
                self.jcc_sync_results.put((snap, None))
            except Exception as err:
                self.jcc_sync_results.put((None, str(err)))

        threading.Thread(target=run, name="jcc.rankings_sync", daemon=True).start()

    def drain_jcc_sync(self):
        try:
            snap, error = self.jcc_sync_results.get_nowait()
        except queue.Empty:
            return
        self.jcc_sync_running = False
        if error or not snap:
            self._jcc_auto_sync_cooldown_until = time.monotonic() + 900.0
            self.set_update_status(f"金铲铲榜单拉取失败：{error or '未知错误'}")
            return
        self._jcc_auto_sync_cooldown_until = time.monotonic() + 3600.0
        self._jcc_snapshot = snap
        base = self._tft_catalog or self.catalog
        if self.game_client == "jcc" and base:
            self.set_catalog(apply_jcc_snapshot(base, snap))
            self.set_status(
                f"金铲铲榜单已更新 · S{snap.get('season', base.season)} ({snap.get('patch', base.patch)}) · {len(snap.get('comps') or [])} 套阵容。"
            )

    def _ensure_visual_assets(self, catalog):
        """On fresh installs without cached icons, fetch Data Dragon portraits & item icons in background."""
        if not catalog or self.asset_sync_running or self.closed:
            return
        try:
            is_jcc = catalog.pack.get("client_mode") == "jcc"
            p_dir = reference_directory(catalog)
            jp_dir = jcc_reference_directory(catalog) if is_jcc else None
            i_dir = item_directory(catalog)
            a_dir = augment_icon_directory(catalog)
            need_portraits = not p_dir.is_dir() or len(list(p_dir.glob("*.png"))) < 20
            need_jcc_portraits = bool(
                is_jcc
                and (catalog.pack.get("jcc_hero_portraits") or {})
                and (jp_dir is None or not jp_dir.is_dir() or len(list(jp_dir.glob("*.png"))) < 20)
            )
            need_items = not i_dir.is_dir() or len(list(i_dir.glob("*.png"))) < 20
            need_augments = not a_dir.is_dir() or len(list(a_dir.glob("*.png"))) < 50
        except Exception:
            return
        if not need_portraits and not need_jcc_portraits and not need_items and not need_augments:
            return
        self.asset_sync_running = True
        self.set_status("正在后台缓存英雄头像、装备与海克斯图标，请稍候…")
        context = copy_context()

        def run():
            try:
                if need_portraits:
                    fetch_portraits(catalog)
                if need_jcc_portraits:
                    fetch_jcc_portraits(catalog)
                if need_items:
                    fetch_items(catalog)
                if need_augments:
                    fetch_augment_icons(catalog)
                self.asset_sync_results.put((catalog.snapshot, None))
            except Exception as err:
                self.asset_sync_results.put((catalog.snapshot, str(err)))

        threading.Thread(target=lambda: context.run(run), name="assets.bootstrap", daemon=True).start()

    def drain_asset_sync(self):
        try:
            snap, error = self.asset_sync_results.get_nowait()
        except queue.Empty:
            return
        self.asset_sync_running = False
        if error:
            debug.record("assets.bootstrap_failed", error=error)
            return
        if self.closed or not self.catalog or self.catalog.snapshot != snap:
            return
        self.item_icons = None
        self.recap_recognizer = None
        self.board_scanner = None
        self.quick_lookup.icon_cache.snapshot = None
        self.quick_lookup.replace_catalog(self.catalog)
        if self.overlay:
            self.overlay.icon_cache.snapshot = None
        self.set_status("英雄头像与装备图标已缓存完成。")
        debug.record("assets.bootstrap_ready", snapshot=snap)

    def set_update_status(self, text):
        self.quick_lookup.set_update_status(text)
        self.quick_lookup_overlay.panel.set_update_status(text)

    def save_strategy(self):
        atomic_json(DATA / "config/strategy.json", {"goal": self.state.comp_goal, "target": self.saved_target})

    def set_comp_goal(self, goal):
        """Switch and persist comp recommendation sorting preference (win / top4 / placement)."""
        if goal not in ("win", "top4", "placement"):
            return
        self.state.comp_goal = goal
        self.save_strategy()
        self.quick_lookup.set_goal(goal, render=True)
        self.quick_lookup_overlay.panel.set_goal(goal, render=True)
        self.last_direction_sig = None
        if self.last_board_scan and (self.ranking_catalog or self.catalog):
            cat = self.ranking_catalog or self.catalog
            raw_src = self.quick_lookup.source()
            src = raw_src if raw_src in ("metatft", "academy") else "metatft"
            allowed = self._active_allowed_comps(src)
            eff_scan = self._with_manual_overrides(self.last_board_scan)
            raw_rec = recommend_directions(
                eff_scan, cat, source=src, goal=goal, limit=3,
                owned_augments=self.owned_augments, excluded_comps=self.excluded_comps,
                allowed_comps=allowed,
            )
            self.direction_stabilizer.reset()
            self.last_direction_result = self.direction_stabilizer.apply(
                raw_rec, source=src, goal=goal, excluded_comps=self.excluded_comps,
                allowed_comps=allowed,
            )
            self.last_direction_sig = (
                src, goal, tuple(self.owned_augments), tuple(sorted(self.excluded_comps)),
                tuple(sorted(allowed or ())),
                tuple(self.last_board_scan.get("shop_units") or ()),
                tuple(sorted(self.manual_owned_items.items())),
                tuple(sorted(self.manual_ignored_items)),
            )
        self.update_overlay()
        lbl = {"win": "吃鸡优先", "top4": "前四优先", "placement": "均衡排序"}[goal]
        self.set_status(f"已切换阵容排序偏好：{lbl}（盘面推荐与悬浮窗已同步并自动保存）。")
        debug.record("strategy.goal_changed", goal=goal)

    def _active_match_state_path(self) -> Path:
        return DATA / "active_match_state.json"

    def _save_active_match_state(self):
        """Persist active-match owned augments, unlocked champions & encounter so mid-match restarts keep context."""
        try:
            p = self._active_match_state_path()
            # Never let unit tests overwrite the user's real active_match_state.json
            if (
                (os.environ.get("QT_QPA_PLATFORM") == "offscreen" or "unittest" in sys.modules)
                and p.resolve() == (DATA / "active_match_state.json").resolve()
            ):
                return
            if not self.owned_augments and not self.unlocked_champions and not self.gwen_salvage_encounter:
                if p.exists():
                    p.unlink()
                return
            atomic_json(p, {
                "season": self.catalog.season if self.catalog else None,
                "owned_augments": list(self.owned_augments),
                "unlocked_champions": sorted(self.unlocked_champions),
                "gwen_salvage_encounter": bool(self.gwen_salvage_encounter),
                "stage": (self.last_board_scan or {}).get("stage"),
                "match_recorder": self.match_recorder.export_active_state(),
                "updated_at": time.time(),
            })
        except OSError:
            pass

    def _restore_active_match_state(self):
        """Restore owned augments & unlocked champions if TDE was restarted within 45 minutes during the same match."""
        if not self.catalog:
            return
        try:
            p = self._active_match_state_path()
            if (
                (os.environ.get("QT_QPA_PLATFORM") == "offscreen" or "unittest" in sys.modules)
                and p.resolve() == (DATA / "active_match_state.json").resolve()
            ):
                return
            if not p.is_file():
                return
            payload = json.loads(p.read_text(encoding="utf-8"))
            if payload.get("season") != self.catalog.season:
                return
            age = time.time() - float(payload.get("updated_at") or 0.0)
            if age < 0 or age > 45 * 60:
                return
            if self.match_recorder.restore_active_state(payload.get("match_recorder")):
                log = debug.get_log()
                if log is not None:
                    log.match = self.match_recorder.match_id
            valid_augs = (self.catalog.entities.get("augments") or {})
            restored = [aid for aid in (payload.get("owned_augments") or ()) if aid in valid_augs][:4]
            if restored:
                self.owned_augments = restored
                self.state.augments = list(restored)
                debug.record("augment.restored_after_restart", owned=restored, age_s=round(age, 1))
            valid_champs = (self.catalog.entities.get("champions") or {})
            restored_ulk = {uid for uid in (payload.get("unlocked_champions") or ()) if uid in valid_champs}
            if restored_ulk:
                self.unlocked_champions.update(restored_ulk)
            if payload.get("gwen_salvage_encounter"):
                self.gwen_salvage_encounter = True
            saved_stage = _parse_stage_tuple(payload.get("stage"))
            if saved_stage is not None:
                self._match_peak_stage = saved_stage
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _persist_overlay_flags(self):
        # Always preserve fresh on-disk window coordinates saved by overlay drag-release so toggling
        # a setting never overwrites the user's saved overlay / compact position with stale startup coords.
        disk_prefs = load_overlay_prefs()
        prefs = dict(disk_prefs)
        for k, v in self.overlay_prefs.items():
            if k in ("x", "y", "compact_x", "compact_y", "collapsed"):
                continue
            prefs[k] = v
        prefs["opacity"] = self.overlay_opacity
        prefs["shop_highlight"] = self.shop_highlight_enabled
        prefs["shop_sound"] = self.shop_sound_enabled
        prefs["auto_board_scan"] = self.auto_board_scan
        prefs["recording_mode"] = self.recording_mode
        prefs["hover_detail_popup"] = self.hover_detail_popup
        prefs["overlay_font_scale"] = self.overlay_font_scale
        prefs["overlay_scale"] = self.overlay_scale
        prefs["game_client"] = self.game_client
        self.overlay_prefs = save_overlay_prefs(prefs)

    def set_overlay_scale(self, scale, *, from_overlay=False):
        from ..overlay_model import clamp_overlay_scale
        val = clamp_overlay_scale(scale)
        self.overlay_scale = val
        self.overlay_prefs["overlay_scale"] = val
        self._persist_overlay_flags()
        if not from_overlay and self.overlay is not None:
            self.overlay.set_overlay_scale(val, persist=False)
        self.set_status(f"悬浮窗大小已调整为 {round(val * 100)}%（可拖拽悬浮窗右下角自由缩放，双击恢复 100%）。")
        debug.record("overlay.scale_changed", scale=val, from_overlay=bool(from_overlay))

    def set_overlay_font_scale(self, mode):
        val = str(mode or "normal").strip().lower()
        if val not in ("normal", "large", "xlarge"):
            val = "normal"
        self.overlay_font_scale = val
        self.overlay_prefs["overlay_font_scale"] = val
        self._persist_overlay_flags()
        if self.overlay is not None:
            self.overlay.set_font_scale(val)
        labels = {"normal": "标准", "large": "舒适大字 (118%)", "xlarge": "超大字 (135%)"}
        self.set_status(f"悬浮窗字号已切换为「{labels[val]}」，即时生效。")
        debug.record("overlay.font_scale_changed", mode=val)

    def set_recording_mode(self, enabled):
        self.recording_mode = bool(enabled)
        self.overlay_prefs["recording_mode"] = self.recording_mode
        set_overlay_allow_capture(self.recording_mode)
        if self.overlay:
            apply_overlay_capture_visibility(self.overlay, self.recording_mode)
            apply_overlay_capture_visibility(getattr(self.overlay, "detail_popup", None), self.recording_mode)
        if self.shop_highlight:
            apply_overlay_capture_visibility(self.shop_highlight, self.recording_mode)
        self._persist_overlay_flags()
        if self.recording_mode:
            self.set_status("已开启「录屏演示 / NVIDIA 即时重放兼容模式」：已关闭防截屏保护（解决 NVIDIA 提示受保护程序自动关回放），建议悬浮窗停靠右上角。")
        else:
            self.set_status("已关闭「录屏演示 / NVIDIA 兼容模式」：悬浮窗已恢复防截屏隐藏（若导致 NVIDIA 即时重放关闭，请开启此项或关闭 NVIDIA 桌面捕获）。")
        debug.record("overlay.recording_mode_changed", enabled=self.recording_mode)

    def set_overlay_compat_mode(self, enabled):
        val = bool(enabled)
        changed = (val != self.overlay_compat_mode)
        self.overlay_compat_mode = val
        self.overlay_prefs["overlay_compat_mode"] = val
        self._persist_overlay_flags()
        if changed and self.overlay is not None:
            was_visible = bool(self.overlay.visible)
            was_pinned = bool(self.overlay.detail_pinned)
            was_collapsed = bool(self.overlay.collapsed)
            old_compact_id = getattr(self.overlay, "_compact_comp_id", None)
            old_compact_short = bool(getattr(self.overlay, "_compact_short", False))
            old_pos = self.overlay.pos()
            old_overlay = self.overlay
            old_overlay.close_overlay()
            old_overlay.deleteLater()
            self.overlay = self._create_overlay()
            self.overlay.collapsed = was_collapsed
            self.overlay.collapse_btn.setText("▾" if was_collapsed else "—")
            self.overlay.move(old_pos)
            self.overlay.detail_pinned = was_pinned
            self.overlay._sync_pin_button()
            if old_compact_id:
                self.overlay._compact_comp_id = old_compact_id
                self.overlay._compact_short = old_compact_short
            if was_visible:
                self.update_overlay()
        if self.overlay_compat_mode:
            self.set_status("已开启「悬浮窗防闪烁兼容模式」：关闭每像素透明分层并禁用扫描隐藏，专治老显卡/MPO 持续闪烁。")
        else:
            self.set_status("已关闭「悬浮窗防闪烁兼容模式」：恢复圆角毛玻璃透明悬浮窗。")
        debug.record("overlay.compat_mode_changed", enabled=self.overlay_compat_mode)

    def set_hover_detail_popup(self, enabled):
        val = bool(enabled)
        self.hover_detail_popup = val
        self.overlay_prefs["hover_detail_popup"] = val
        self._persist_overlay_flags()
        if self.overlay is not None:
            self.overlay.set_hover_detail_enabled(val)
        self.update_overlay()
        if val:
            self.set_status("已开启「鼠标悬浮展开详情」：鼠标移到悬浮窗卡片上即可自动展开右侧详情。")
        else:
            self.set_status("已关闭「鼠标悬浮展开详情」：现在仅右键点击卡片或点击悬浮窗上方「展开详情」按钮打开详情。")
        debug.record("overlay.hover_detail_changed", enabled=val)

    def set_overlay_pref(self, key, enabled):
        val = bool(enabled)
        if key == "shop_highlight":
            self.set_shop_highlight(val)
            return
        if key == "shop_sound":
            self.set_shop_sound(val)
            return
        if key == "auto_board_scan":
            self.auto_board_scan_changed(val)
            return
        if key == "recording_mode":
            self.set_recording_mode(val)
            return
        if key == "overlay_compat_mode":
            self.set_overlay_compat_mode(val)
            return
        if key == "hover_detail_popup":
            self.set_hover_detail_popup(val)
            return
        if key == "launch_at_startup":
            self.set_launch_at_startup(val)
            return
        if key == "minimize_to_tray":
            self.set_minimize_to_tray(val)
            return
        self.overlay_prefs[key] = val
        self._last_shop_fingerprint = None
        self._persist_overlay_flags()
        self.update_overlay()
        debug.record("prefs.toggled", key=key, enabled=val)

    def set_launch_at_startup(self, enabled):
        val = bool(enabled)
        ok = set_autostart_enabled(val, minimized=True)
        if not ok and sys.platform == "win32":
            self.set_status("未能写入 Windows 开机自启动项（请检查安全软件拦截）。")
            return
        self.launch_at_startup = val
        self.overlay_prefs["launch_at_startup"] = val
        self._persist_overlay_flags()
        if val:
            self._init_system_tray()
            self.set_status("已开启「开机自动启动」：下次开机将静默启动至右下角系统托盘。")
        else:
            self.set_status("已关闭「开机自动启动」。")
        debug.record("prefs.autostart_changed", enabled=val)

    def set_minimize_to_tray(self, enabled):
        val = bool(enabled)
        self.minimize_to_tray = val
        self.overlay_prefs["minimize_to_tray"] = val
        self._persist_overlay_flags()
        if val:
            self._init_system_tray()
            self.set_status("已开启「关闭最小化到系统托盘」：点击右上角关闭将隐藏至右下角托盘，右键托盘可彻底退出。")
        else:
            self.set_status("已关闭「最小化到系统托盘」：点击关闭按钮将直接退出程序。")
        debug.record("prefs.minimize_to_tray_changed", enabled=val)

    def _build_tray_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(MENU_QSS)
        self._tray_action_raw = []
        for raw_label, slot in (
            ("打开主窗口", self.restore_from_tray),
            ("显示 / 隐藏游戏内悬浮窗", self.toggle_advice_overlay),
            ("立即更新今日榜单", lambda: self.update_comp_rankings(manual=True)),
            ("检查软件更新", lambda: (self.restore_from_tray(), self.open_update_dialog())),
        ):
            act = QAction(ui_text(raw_label), self)
            act.triggered.connect(slot)
            menu.addAction(act)
            self._tray_action_raw.append((act, raw_label))

        menu.addSeparator()
        act_quit = QAction(ui_text("彻底退出 TDE"), self)
        act_quit.triggered.connect(self.force_quit)
        menu.addAction(act_quit)
        self._tray_action_raw.append((act_quit, "彻底退出 TDE"))
        return menu

    def _refresh_tray_i18n(self):
        if getattr(self, "_tray_icon", None) is not None:
            self._tray_icon.setToolTip(ui_text(f"云铲决策助手 · TDE v{APP_VERSION}"))
        for act, raw_label in getattr(self, "_tray_action_raw", ()):
            act.setText(ui_text(raw_label))

    def _init_system_tray(self):
        if self._tray_icon is not None:
            if not self._tray_icon.isVisible():
                self._tray_icon.show()
            return
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip(ui_text(f"云铲决策助手 · TDE v{APP_VERSION}"))
        menu = self._build_tray_menu()
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_menu = menu
        self._tray_icon = tray

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_from_tray()

    def restore_from_tray(self):
        self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.update()

    def nativeEvent(self, eventType, message):
        try:
            if eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_TDE_ACTIVATE:
                    QTimer.singleShot(0, self.restore_from_tray)
                    return True, 0
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def force_quit(self):
        self._force_quit = True
        self.close()

    def reset_overlay_prefs(self):
        for k, v in DEFAULT_OVERLAY_PREFS.items():
            if k in (
                "x", "y", "opacity", "collapsed", "welcome_seen",
                "launch_at_startup", "minimize_to_tray", "language",
            ):
                continue
            self.overlay_prefs[k] = v
        self.shop_highlight_enabled = bool(DEFAULT_OVERLAY_PREFS["shop_highlight"])
        self.shop_sound_enabled = bool(DEFAULT_OVERLAY_PREFS["shop_sound"])
        self.set_recording_mode(bool(DEFAULT_OVERLAY_PREFS["recording_mode"]))
        self.set_overlay_compat_mode(bool(DEFAULT_OVERLAY_PREFS["overlay_compat_mode"]))
        self.set_hover_detail_popup(bool(DEFAULT_OVERLAY_PREFS["hover_detail_popup"]))
        self.auto_board_scan_changed(bool(DEFAULT_OVERLAY_PREFS["auto_board_scan"]))
        self._last_shop_fingerprint = None
        self._persist_overlay_flags()
        self.update_overlay()
        self.set_status("已恢复全部商店高亮与提醒开关为默认设置。")

    def set_shop_highlight(self, enabled):
        self.shop_highlight_enabled = bool(enabled)
        self.overlay_prefs["shop_highlight"] = self.shop_highlight_enabled
        self._last_shop_fingerprint = None
        self._persist_overlay_flags()
        self.update_overlay()
        self.set_status("已开启商店底部核心卡穿透高亮框。" if enabled else "已关闭商店底部高亮框。")

    def set_shop_sound(self, enabled):
        self.shop_sound_enabled = bool(enabled)
        self.overlay_prefs["shop_sound"] = self.shop_sound_enabled
        self._persist_overlay_flags()
        self.set_status("已开启刷到核心卡轻提示音。" if enabled else "已关闭商店提示音。")

    def reset_overlay_position(self):
        if self.overlay:
            self.overlay.reset_position()
        self.set_status("已重置悬浮窗位置回棋盘右上角（右侧预留详情弹窗区）并保存。")

    def copy_team_code(self, code, name=""):
        QApplication.clipboard().setText(code)
        if str(code or "").startswith("【阵容码】"):
            self.set_status(f"已复制「{name}」金铲铲原生阵容码（金铲铲「阵容 → 新建阵容 → 导入代码」粘贴导入）。")
        else:
            self.set_status(f"已复制「{name}」小队规划器阵容码（切回游戏 Ctrl+V 直接导入）。")
        debug.record("team_planner.copied", name=name, code=code)

    def set_target_comp(self, identifier):
        catalog = self.ranking_catalog or self.catalog
        comp = find_comp(catalog, identifier) if (catalog and identifier) else None
        if identifier and not comp:
            self.set_status("该阵容已不在当前资料中，请刷新阵容列表。")
            return
        self.state.target_comp = str(identifier) if comp else None
        self._last_shop_fingerprint = None
        if comp and self.collab_shop_highlight:
            from ..s19_mechanics import SONA_ID
            is_sona_target = bool(
                SONA_ID in (comp.get("units") or ())
                or "琴女" in str(comp.get("name") or "")
                or "娑娜" in str(comp.get("name") or "")
            )
            if not is_sona_target:
                self.collab_shop_highlight = False
        if self.state.target_comp:
            self.excluded_comps.discard(self.state.target_comp)
        self.saved_target = {"id": str(identifier), "season": catalog.season, "patch": catalog.patch} if comp else None
        self.save_strategy()
        self.quick_lookup.refresh_target()
        self.quick_lookup_overlay.panel.refresh_target()
        # Re-evaluate active augment comparison immediately when user locks/switches/unlocks target comp
        if isinstance(self.last_board_scan, dict) and self.last_board_scan.get("augment_choices") and catalog:
            stage = self.last_board_scan.get("stage")
            active_target = self._active_augment_target(catalog, scan=self.last_board_scan)
            comp_res = compare_augments(
                catalog, self.last_board_scan["augment_choices"], stage, active_target,
                bridge_academy=True, scan=self.last_board_scan, owned_augments=self.owned_augments,
                allowed_comps=self._active_allowed_comps(),
            )
            self.last_board_scan["augment_comparison"] = comp_res
            self.last_augment_comparison = comp_res
            self.quick_lookup.apply_board_scan(self.last_board_scan)
            self.quick_lookup_overlay.apply_board_scan(self.last_board_scan)
        if self.augment_dialog and self.augment_dialog.isVisible():
            self.augment_dialog.set_target(self.state.target_comp)
        self.set_status("目标阵容：" + (comp["name"] + " · 悬浮窗已切换锁阵专注模式" if comp else "保持灵活（Top 3 推荐）"))
        if comp and getattr(self, "match_recorder", None) is not None:
            self.match_recorder.observe_target_change(
                self.state.target_comp,
                comp.get("name"),
                (self.last_board_scan or {}).get("stage"),
                self.last_board_scan,
                self.last_direction_result,
                excluded_comps=self.excluded_comps,
                pool_active=bool(self._active_allowed_comps()),
                source=self.quick_lookup.source() if hasattr(self, "quick_lookup") else None,
                goal=self.state.comp_goal,
            )
        debug.record("strategy.target_selected", comp_id=identifier, season=catalog.season if catalog else None)
        self.update_overlay()

    def set_overlay_lock_comp(self, comp_id):
        if str(comp_id or "") != str(self.state.target_comp or ""):
            self.sona_phase_override = None
            self.sona_track_override = None
            self.smeech_highlight_units = []
            self.smeech_snapshot_units = []
            self.smeech_manual_unlocked = False
        self.overlay_force_list = False
        self.set_target_comp(comp_id)

    def _live_smeech_snapshot_info(self):
        from ..s19_mechanics import SMEECH_ID, load_s19_mechanics
        mech = load_s19_mechanics()
        champs = mech.get("champions") or {}
        live = self._get_live_board_for_tools() or {}
        source = str(live.get("source") or "empty")
        raw = [u for u in (live.get("units") or ()) if u in champs and u != SMEECH_ID]
        # NEVER strip high-confidence Output Stats ("recap") units against left-rail traits,
        # because Page-2 scrolled 1/2 traits are hidden on the left rail and would wrongly drop real board units!
        if source != "recap":
            scan = self.last_board_scan or {}
            live_tids = {t.get("id") for t in (scan.get("traits") or ()) if isinstance(t, dict) and t.get("id")}
            if live_tids and len(raw) > 1:
                consistent = [
                    u for u in raw
                    if (set((champs[u].get("traits") or ())) & live_tids) or u in self.active_collab_units
                ]
                if consistent:
                    raw = consistent
        lv = live.get("level")
        if isinstance(lv, int) and 4 <= lv <= 10:
            raw = raw[:lv]
        dedup = list(dict.fromkeys(raw))
        if not dedup:
            source = "empty"
        return dedup, source

    def _refresh_live_recap_now(self):
        """Synchronously capture a fresh frame from the game window and refresh recap_units before snapshotting."""
        try:
            if not self.catalog or not hasattr(self, "window_picker"):
                return
            target = self.resolve_capture_target(self.window_picker.currentText())
            if not target or not capture.is_foreground(target):
                return
            img = capture.capture(target, foreground_only=True)
            if img is None:
                return
            if self.recap_recognizer is None:
                self.recap_recognizer = RecapRecognizer(self.catalog)
            res = self.recap_recognizer.read(img, side="self")
            matched = [
                {
                    "id": r["id"],
                    "name": r.get("name") or self.catalog.name(r["id"]),
                    "score": r.get("score"),
                    "stars": r.get("stars"),
                    "stars_known": bool(r.get("stars_known")),
                }
                for r in (res.get("rows") or ())
                if isinstance(r, dict) and r.get("status") == "matched" and r.get("id")
            ]
            if matched:
                if not isinstance(self.last_board_scan, dict):
                    self.last_board_scan = {}
                self.last_board_scan["recap_units"] = matched
        except Exception:
            pass

    def _live_smeech_snapshot_candidates(self):
        units, _ = self._live_smeech_snapshot_info()
        return units

    def capture_smeech_snapshot(self):
        # Grab a fresh frame right when the player clicks Snapshot instead of relying on a stale 5s-old cache!
        self._refresh_live_recap_now()
        units, source = self._live_smeech_snapshot_info()
        if not units:
            self.set_status("暂未识别到场上棋子（请先打开游戏右侧【输出统计】），已为你打开「改棋子」浮窗。")
            self.open_smeech_snapshot_editor()
            return
        self.smeech_snapshot_units = list(units)
        self.sona_phase_override = "smeech"
        self._last_shop_fingerprint = None
        self.update_overlay()
        cat = self.ranking_catalog or self.catalog
        names = "、".join(cat.name(u) for u in units[:9]) if cat else ""
        lv_now = (self.last_board_scan or {}).get("level")
        short_note = (
            f"（当前 {lv_now} 级，输出统计一屏最多 8 人或新上场卡未结算，可点「✎改棋子」补齐）"
            if isinstance(lv_now, int) and len(units) < lv_now
            else ""
        )
        src_note = (
            "来自实时【输出统计】"
            if source == "recap"
            else "按左侧羁绊推断，打开【输出统计】后重拍更准"
        )
        self.set_status(f"已拍下史密奇盘面快照（{len(units)}人·{src_note}：{names}）{short_note}")

    def clear_smeech_snapshot(self):
        self.smeech_snapshot_units = []
        self.smeech_highlight_units = []
        self._last_shop_fingerprint = None
        self.update_overlay()
        self.set_status("已解除史密奇盘面快照锁定，恢复自动跟随盘面。")

    def apply_smeech_snapshot(self, units, highlight_units=None):
        self.smeech_snapshot_units = list(dict.fromkeys(str(u) for u in (units or []) if u))
        if highlight_units is not None:
            self.smeech_highlight_units = list(dict.fromkeys(str(u) for u in highlight_units if u))
        if self.smeech_snapshot_units and not self.smeech_manual_unlocked:
            self.sona_phase_override = "smeech"
        self._last_shop_fingerprint = None
        self.update_overlay()
        cat = self.ranking_catalog or self.catalog
        hl_txt = ""
        if self.smeech_highlight_units and cat:
            hl_txt = " · 商店高亮补牌：" + " + ".join(cat.name(u) for u in self.smeech_highlight_units[:4])
        self.set_status(f"已锁定史密奇盘面快照（{len(self.smeech_snapshot_units)}人）{hl_txt}。")

    def set_sona_track(self, track):
        if track not in ("ap", "ad"):
            return
        if self.sona_track_override == track:
            return
        self.sona_track_override = track
        self._last_shop_fingerprint = None
        self.update_overlay()
        lbl = "物理过渡（借合奏过渡泽丽95 → 10级琴女泽丽）" if track == "ad" else "法系过渡（法装打工过渡 → 9级泽丽+史密奇 → 10级琴女泽丽）"
        self.set_status(f"琴女路线已切换为「{lbl}」，站位、大成名单与商店高亮已同步更新。")

    def toggle_sona_track(self):
        from ..s19_mechanics import detect_sona_track
        if self.sona_track_override in ("ap", "ad"):
            cur = self.sona_track_override
        else:
            scan = self.last_board_scan or {}
            comp_items = [
                iid for iid in (
                    list(scan.get("equipped_items") or [])
                    + list(scan.get("bench_equipped_items") or [])
                    + list(scan.get("inventory_items") or [])
                )
                if iid and "component" not in str(iid).casefold()
            ]
            cur = detect_sona_track(self.active_collab_units, completed_items=comp_items)
        self.set_sona_track("ad" if cur == "ap" else "ap")

    def toggle_smeech_manual_unlocked(self):
        self.smeech_manual_unlocked = not self.smeech_manual_unlocked
        if self.smeech_manual_unlocked:
            self.smeech_snapshot_units = []
            self.smeech_highlight_units = []
            # Keep phase_override=None so Lv9 auto-shows ③9级 and leveling to Lv10 auto-advances to ④10级!
            self.sona_phase_override = None
            catalog = self.ranking_catalog or self.catalog
            comp = find_comp(catalog, self.state.target_comp) if catalog else None
            if _is_sona_comp_record(comp):
                self.set_status("已标记史密奇解锁！9级自动显示过桥阵，升10级自动切换琴女大成。")
            else:
                self.set_status("已标记史密奇解锁，已隐藏史密奇解锁建议。")
        else:
            self.sona_phase_override = None
            self.set_status("已取消史密奇手动解锁标记。")
        self._last_shop_fingerprint = None
        self.update_overlay()

    def toggle_shop_hl_smeech(self):
        """Quick 1-click toggle for Smeech unlock helper shop highlights (persisted in overlay.json)."""
        new_val = not bool(self.overlay_prefs.get("shop_hl_smeech", True))
        self.overlay_prefs["shop_hl_smeech"] = new_val
        save_overlay_prefs({"shop_hl_smeech": new_val})
        self._last_shop_fingerprint = None
        self.update_overlay()
        self.set_status("已开启史密奇解锁牌商店高亮。" if new_val else "已关闭史密奇解锁牌商店高亮（仅高亮阵容核心卡）。")

    def open_smeech_snapshot_editor(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            return
        if self._smeech_snap_dlg is not None and self._smeech_snap_dlg.isVisible():
            self._smeech_snap_dlg.raise_()
            self._smeech_snap_dlg.activateWindow()
            return
        if self.smeech_snapshot_units:
            init_units = list(self.smeech_snapshot_units)
            init_source = "snapshot"
        else:
            init_units, init_source = self._live_smeech_snapshot_info()
        dlg = QtSmeechSnapshotDialog(
            catalog,
            initial_units=init_units,
            initial_source=init_source,
            collab_units=self.active_collab_units,
            get_live_units=self._live_smeech_snapshot_candidates,
            get_live_info=self._live_smeech_snapshot_info,
            on_apply=self.apply_smeech_snapshot,
            on_clear=self.clear_smeech_snapshot,
            floating=True,
            parent=None,
        )
        self._smeech_snap_dlg = dlg
        if self.overlay is not None and self.overlay.isVisible():
            sr = (QApplication.screenAt(self.overlay.pos()) or QApplication.primaryScreen()).availableGeometry()
            ox, oy, ow = self.overlay.x(), self.overlay.y(), self.overlay.width()
            px = ox + ow + 10 if ox + ow + 10 + dlg.width() <= sr.right() else max(sr.left() + 8, ox - dlg.width() - 10)
            py = max(sr.top() + 8, min(oy, sr.bottom() - dlg.height() - 8))
            dlg.move(px, py)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def set_sona_phase(self, phase):
        if phase and self.sona_phase_override == phase:
            self.sona_phase_override = None
            self.set_status("琴女阶段已切回自动跟随等级与解锁进度。")
        else:
            self.sona_phase_override = phase
        self._last_shop_fingerprint = None
        self.update_overlay()

    def set_smeech_highlight_units(self, units):
        self.smeech_highlight_units = list(dict.fromkeys(str(u) for u in (units or []) if u))
        self._last_shop_fingerprint = None
        self.update_overlay()
        if self.smeech_highlight_units:
            cat = self.ranking_catalog or self.catalog
            names = "、".join(cat.name(u) for u in self.smeech_highlight_units[:5]) if cat else ""
            self.set_status(f"已同步史密奇解锁补牌到商店高亮：{names}。")

    def _find_best_sona_comp_id(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            return None
        from ..s19_mechanics import SONA_ID
        pools = []
        src = self.quick_lookup.source() if hasattr(self, "quick_lookup") else "metatft"
        if src == "academy":
            pools.append((catalog.pack.get("academy") or {}).get("comps") or [])
            pools.append(catalog.pack.get("comps") or [])
        else:
            pools.append(catalog.pack.get("comps") or [])
            pools.append((catalog.pack.get("academy") or {}).get("comps") or [])
        for pool in pools:
            best = None
            for comp in pool:
                if not isinstance(comp, dict) or not comp.get("id"):
                    continue
                units = comp.get("units") or []
                nm = str(comp.get("name") or "")
                has_sona = SONA_ID in units or "琴女" in nm or "娑娜" in nm
                if not has_sona:
                    continue
                priority = 0 if ("琴女" in nm or "娑娜" in nm) else 1
                avg = float(comp.get("avg") or 9.0)
                score = (priority, avg)
                if best is None or score < best[0]:
                    best = (score, str(comp["id"]))
            if best is not None:
                return best[1]
        return None

    def activate_sona_collab_plan(self, units, group_id=None, target_comp_id=None):
        self.active_collab_units = list(units or [])
        self.active_collab_group_id = group_id
        self.collab_shop_highlight = bool(self.active_collab_units)
        self.sona_phase_override = None
        self._last_shop_fingerprint = None
        catalog = self.ranking_catalog or self.catalog
        chosen_cid = None
        if target_comp_id and catalog and find_comp(catalog, str(target_comp_id)):
            chosen_cid = str(target_comp_id)
        if not chosen_cid:
            chosen_cid = self._find_best_sona_comp_id()
        if chosen_cid:
            self.overlay_force_list = False
            self.set_target_comp(chosen_cid)
            gid = f"#{group_id} " if group_id else ""
            comp_obj = find_comp(catalog, chosen_cid) if catalog else None
            if target_comp_id and comp_obj:
                self.set_status(f"已锁定测试阵容「{comp_obj.get('name', chosen_cid)}」并同步 {gid}合奏池商店高亮。")
            else:
                self.set_status(f"已锁定琴女阵容并同步 {gid}合奏池，悬浮窗已启用四阶段动态路线指引。")
        else:
            self.update_overlay()
            self.set_status("已开启本局合奏池商店高亮。")

    def set_overlay_force_list(self, flag):
        self.overlay_force_list = bool(flag)
        self.update_overlay()

    def toggle_exclude_comp(self, comp_id):
        cid = str(comp_id or "")
        if not cid:
            return
        catalog = self.ranking_catalog or self.catalog
        comp = find_comp(catalog, cid) if catalog else None
        name = comp["name"] if comp else cid
        if cid in self.excluded_comps:
            self.excluded_comps.remove(cid)
            self.set_status(f"已恢复阵容「{name}」参与推荐。")
        else:
            self.excluded_comps.add(cid)
            if self.state.target_comp == cid:
                self.set_target_comp(None)
            self.set_status(f"已标记「{name}」有同行并排除，已自动重排最优转阵备选。")
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        debug.record("comp.excluded_updated", excluded=sorted(self.excluded_comps))

    def clear_excluded_comps(self):
        self.excluded_comps.clear()
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        self.set_status("已恢复全部被排除的同行阵容。")
        debug.record("comp.excluded_updated", excluded=[])

    def _active_allowed_comps(self, source=None):
        src = source or (self.quick_lookup.source() if hasattr(self, "quick_lookup") else "metatft")
        return active_pool_ids(self.comp_pool, src, self.ranking_catalog or self.catalog)

    def _dismiss_pool_tip(self):
        self._pool_tip_dismissed = True
        if hasattr(self, "pool_tip_bar"):
            self.pool_tip_bar.hide()

    def _current_client_mode(self):
        cat = self.ranking_catalog or self.catalog
        if cat is not None and isinstance(getattr(cat, "pack", None), dict):
            if cat.pack.get("client_mode") == "jcc":
                return "jcc"
            if cat.pack.get("client_mode") == "tft":
                return "tft"
        return "jcc" if str(getattr(self, "game_client", "tft") or "").strip().lower() == "jcc" else "tft"

    def _pool_counts_for_current_client(self):
        cat = self.ranking_catalog or self.catalog
        mode = self._current_client_mode()
        raw_mt = list(self.comp_pool.get("metatft") or ())
        raw_ac = list(self.comp_pool.get("academy") or ())
        raw_cu = list(self.comp_pool.get("custom") or ())
        if cat is not None and isinstance(getattr(cat, "pack", None), dict):
            valid_mt = {str(c.get("id")) for c in (cat.pack.get("comps") or []) if c.get("id")}
            valid_ac = {str(c.get("id")) for c in ((cat.pack.get("academy") or {}).get("comps") or []) if c.get("id")}
            if valid_mt:
                raw_mt = [cid for cid in raw_mt if str(cid) in valid_mt]
            if valid_ac:
                raw_ac = [cid for cid in raw_ac if str(cid) in valid_ac]
        else:
            is_jcc = mode == "jcc"
            raw_mt = [cid for cid in raw_mt if str(cid).lower().startswith("jcc_") == is_jcc]
            raw_ac = [cid for cid in raw_ac if str(cid).lower().startswith("jcc_") == is_jcc]
        return len(raw_mt), len(raw_ac), len(raw_cu)

    def _refresh_pool_button(self):
        if not hasattr(self, "pool_button"):
            return
        mode = self._current_client_mode()
        client_lbl = "金铲铲" if mode == "jcc" else "云顶"
        enabled = bool(self.comp_pool.get("enabled"))
        mt_cnt, ac_cnt, cu_cnt = self._pool_counts_for_current_client()
        total = mt_cnt + ac_cnt + cu_cnt
        if enabled and total > 0:
            self.pool_button.setText(f"推荐池({total})")
            self.pool_button.setProperty("variant", "gold")
            self.pool_button.setToolTip(
                f"{client_lbl}端自定义推荐池生效中（共 {total} 套，与另一端独立保存）"
            )
        else:
            self.pool_button.setText("推荐池")
            self.pool_button.setProperty("variant", "")
            self.pool_button.setToolTip(
                f"自由调整{client_lbl}端盘面推荐池（与另一端独立保存，只从挑好的常用阵容中推荐）"
            )
        self.pool_button.style().unpolish(self.pool_button)
        self.pool_button.style().polish(self.pool_button)
        if hasattr(self, "pool_tip_bar"):
            self.pool_tip_bar.setVisible((not enabled) and (not getattr(self, "_pool_tip_dismissed", False)))

    def apply_comp_pool(self, pool):
        mode = self._current_client_mode()
        payload = dict(pool or {})
        payload["client_mode"] = mode
        self.comp_pool = save_comp_pool(payload)
        self.last_direction_result = None
        self.last_direction_sig = None
        self.direction_stabilizer.reset()
        self._refresh_pool_button()
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        if self.comp_pool.get("enabled"):
            mt_n, ac_n, cu_n = self._pool_counts_for_current_client()
            if mode == "jcc":
                self.set_status(f"金铲铲自定义推荐池已生效（dataj 大数据 {mt_n} 套 · DataTFT 攻略 {ac_n} 套 · 自建 {cu_n} 套）。")
            else:
                self.set_status(f"云顶自定义推荐池已生效（MetaTFT {mt_n} 套 · 专家榜 {ac_n} 套 · 自建 {cu_n} 套）。")
        else:
            client_lbl = "金铲铲" if mode == "jcc" else "云顶"
            self.set_status(f"已切换回{client_lbl}全量推荐池（从全部榜单自动推荐）。")
        debug.record("comp_pool.updated", client_mode=mode, enabled=self.comp_pool.get("enabled"),
                     metatft=len(self.comp_pool.get("metatft") or ()),
                     academy=len(self.comp_pool.get("academy") or ()),
                     custom=len(self.comp_pool.get("custom") or ()))

    def disable_comp_pool_from_overlay(self):
        pool = dict(self.comp_pool or {})
        pool["enabled"] = False
        self.apply_comp_pool(pool)

    def show_comp_pool(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            self.set_status("请先加载当前赛季资料。")
            return
        QtCompPoolDialog(
            catalog, self.comp_pool,
            initial_source=self.quick_lookup.source(),
            initial_goal=self.quick_lookup.goal(),
            on_save=self.apply_comp_pool,
            parent=self,
        ).exec()

    def show_custom_comp_editor(self, comp_data=None):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            self.set_status("请先加载当前赛季资料。")
            return
        QtCustomCompEditorDialog(
            catalog,
            comp_data=comp_data,
            on_save=self._save_custom_comp,
            on_delete=self._delete_custom_comp,
            on_copy_code=self.copy_team_code,
            parent=self,
        ).exec()

    def clone_comp_to_editor(self, comp_id, source="auto"):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            return
        draft = clone_from_existing_comp(catalog, comp_id, source=source)
        self.show_custom_comp_editor(draft)

    def _refresh_custom_views(self, select_id=None, switch_to_custom=False):
        if switch_to_custom:
            self.quick_lookup.source_switch.set_value("custom", emit=False)
            self.quick_lookup.library = CompLibrary(self.ranking_catalog or self.catalog, "custom")
        elif self.quick_lookup.source() == "custom" and (self.ranking_catalog or self.catalog):
            self.quick_lookup.library = CompLibrary(self.ranking_catalog or self.catalog, "custom")
        if select_id:
            self.quick_lookup.selected_id = str(select_id)
        self.quick_lookup.render_list(keep_selection=True)
        if self.quick_lookup_overlay.panel.source() == "custom" and (self.ranking_catalog or self.catalog):
            self.quick_lookup_overlay.panel.library = CompLibrary(self.ranking_catalog or self.catalog, "custom")
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()

    def _save_custom_comp(self, entry, lock_after=False):
        catalog = self.ranking_catalog or self.catalog
        saved = upsert_custom_comp(entry, catalog=catalog)
        self._refresh_custom_views(select_id=saved["id"], switch_to_custom=True)
        if lock_after:
            self.set_overlay_lock_comp(saved["id"])
            self.set_status(f"已保存自建阵容「{saved['name']}」并锁定为当前目标（商店高亮与详情已同步）。")
        else:
            self.set_status(f"已保存自建阵容「{saved['name']}」（可在「我的阵容」中查看或一键锁阵）。")
        debug.record("custom_comp.saved", comp_id=saved["id"], name=saved["name"], units=len(saved["units"]), lock=lock_after)

    def _delete_custom_comp(self, comp_id):
        cid = str(comp_id or "")
        if not cid:
            return
        if delete_custom_comp(cid):
            if self.state.target_comp == cid:
                self.set_target_comp(None)
            cur_custom = list(self.comp_pool.get("custom") or ())
            if cid in cur_custom:
                cur_custom = [x for x in cur_custom if x != cid]
                mode = self._current_client_mode()
                self.comp_pool = save_comp_pool({**self.comp_pool, "client_mode": mode, "custom": cur_custom})
                self._refresh_pool_button()
            self._refresh_custom_views(switch_to_custom=False)
            self.set_status("已删除该自建阵容。")
            debug.record("custom_comp.deleted", comp_id=cid)

    def toggle_pool_comp(self, comp_id, source=None):
        cid = str(comp_id or "")
        if not cid:
            return
        raw_src = source or self.quick_lookup.source()
        if cid.startswith("custom:") or raw_src == "custom":
            src = "custom"
        elif raw_src == "academy":
            src = "academy"
        else:
            src = "metatft"
        catalog = self.ranking_catalog or self.catalog
        comp = find_comp(catalog, cid) if catalog else None
        name = comp["name"] if comp else cid
        mode = self._current_client_mode()
        updated = {
            "enabled": bool(self.comp_pool.get("enabled")),
            "season": catalog.season if catalog else self.comp_pool.get("season"),
            "client_mode": mode,
            "metatft": list(self.comp_pool.get("metatft") or ()),
            "academy": list(self.comp_pool.get("academy") or ()),
            "custom": list(self.comp_pool.get("custom") or ()),
        }
        bucket = updated[src]
        if cid in bucket:
            bucket.remove(cid)
            action_msg = f"已将「{name}」移出自定义推荐池。"
        else:
            bucket.append(cid)
            updated["enabled"] = True
            action_msg = f"已将「{name}」加入自定义推荐池并自动启用（当前 {len(bucket)} 套）。"
        self.apply_comp_pool(updated)
        self.set_status(action_msg)

    def set_overlay_opacity(self, opacity):
        self.overlay_opacity = round(min(1.0, max(0.65, float(opacity))), 2)
        if self.overlay:
            self.overlay.set_opacity(self.overlay_opacity)
        self.opacity_button.setText(f"透明{int(round(self.overlay_opacity * 100))}%")

    def cycle_overlay_opacity(self):
        steps = (0.94, 0.85, 0.76, 1.0)
        cur = self.overlay.opacity if self.overlay else self.overlay_opacity
        idx = min(range(len(steps)), key=lambda i: abs(steps[i] - cur))
        nxt = steps[(idx + 1) % len(steps)]
        self.set_overlay_opacity(nxt)
        self.set_status(f"已调整悬浮窗透明度为 {int(round(nxt * 100))}%（自动保存）。")

    def open_manual_augment_picker(self):
        """Open a non-modal always-on-top searchable picker beside the overlay so it never hides behind the game or freezes clicks."""
        catalog = self.ranking_catalog or self.catalog
        if not catalog or self.closed:
            return
        if self._quick_aug_dlg is not None:
            try:
                self._quick_aug_dlg.close()
                self._quick_aug_dlg.deleteLater()
            except RuntimeError:
                pass
            self._quick_aug_dlg = None
        dlg = QtQuickAddAugmentDialog(
            catalog,
            owned_ids=self.owned_augments,
            on_pick=self.record_owned_augment,
            floating=True,
            parent=None,
        )
        self._quick_aug_dlg = dlg
        # Position cleanly beside the in-game overlay (clamped to screen) so the user sees it immediately in-game.
        anchor = self.overlay if (self.overlay is not None and self.overlay.visible) else self
        scr = QApplication.screenAt(anchor.frameGeometry().center()) or QApplication.primaryScreen()
        if scr is not None:
            sr = scr.availableGeometry()
            ag = anchor.frameGeometry()
            dw, dh = dlg.width(), dlg.height()
            if ag.left() - dw - 12 >= sr.left():
                px = ag.left() - dw - 12
            elif ag.right() + dw + 12 <= sr.right():
                px = ag.right() + 12
            else:
                px = max(sr.left() + 12, min(sr.right() - dw - 12, ag.center().x() - dw // 2))
            py = max(sr.top() + 12, min(sr.bottom() - dh - 12, ag.top()))
            dlg.move(px, py)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.search_input.setFocus()

    def record_owned_augment(self, aug_id, unlocks_comp_id=None):
        catalog = self.ranking_catalog or self.catalog
        if not aug_id or not catalog:
            return
        if aug_id in self.owned_augments:
            self.owned_augments.remove(aug_id)
            self._user_removed_augments.add(aug_id)
            msg = f"已取消海克斯记录：{catalog.name(aug_id)}"
        else:
            self._user_removed_augments.discard(aug_id)
            self.owned_augments.append(aug_id)
            if len(self.owned_augments) > 4:
                self.owned_augments = self.owned_augments[-4:]
            msg = f"已记录本局海克斯：{catalog.name(aug_id)}"
            if unlocks_comp_id and find_comp(catalog, unlocks_comp_id):
                comp = find_comp(catalog, unlocks_comp_id)
                msg += f" · 已自动解锁专属路线「{comp['name']}」"
            # Picking an augment completes the augment round: return overlay immediately to comp advice.
            self.last_augment_comparison = None
            self._active_aug_session = None
            self._pending_aug_pick = None
            if isinstance(self.last_board_scan, dict):
                self.last_board_scan.pop("augment_comparison", None)
                self.last_board_scan.pop("augment_choices", None)
        self.state.augments = list(self.owned_augments)
        if getattr(self, "match_recorder", None) is not None:
            self.match_recorder.sync_owned_augments(self.owned_augments, stage=(self.last_board_scan or {}).get("stage"))
        self._save_active_match_state()
        self.last_direction_sig = None
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        self.set_status(msg)
        debug.record("augment.owned_updated", owned=list(self.owned_augments), unlocks_comp=unlocks_comp_id)

    def switch_auto_augment(self, old_id, new_id):
        """1-click correction to replace an auto-captured augment with another choice from the same round."""
        catalog = self.ranking_catalog or self.catalog
        if not new_id or not catalog:
            return
        if old_id and old_id != new_id:
            self._user_removed_augments.add(old_id)
        self._user_removed_augments.discard(new_id)
        if old_id in self.owned_augments:
            idx = self.owned_augments.index(old_id)
            self.owned_augments[idx] = new_id
        elif new_id not in self.owned_augments:
            self.owned_augments.append(new_id)
        if isinstance(self._last_auto_aug_round, dict):
            self._last_auto_aug_round["picked"] = new_id
            self._last_auto_aug_round["via"] = "manual"
        self.state.augments = list(self.owned_augments)
        if getattr(self, "match_recorder", None) is not None:
            self.match_recorder.sync_owned_augments(self.owned_augments, stage=(self.last_board_scan or {}).get("stage"))
        self._save_active_match_state()
        self.last_direction_sig = None
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        self.set_status(f"已更正本轮海克斯为：{catalog.name(new_id)}")
        debug.record("augment.auto_switched", old=old_id, new=new_id)

    def toggle_manual_unit_star(self, unit_id, is_three_star=False):
        """1-click toggle on an overlay roster portrait to mark 2★/3★ (stop shop highlight) or resume highlighting."""
        if not unit_id:
            return
        catalog = self.ranking_catalog or self.catalog
        uname = catalog.name(unit_id) if catalog else str(unit_id)
        target_star = 3 if is_three_star else 2
        eff_stars = 0
        if isinstance(self.last_board_scan, dict):
            m_map = self.last_board_scan.get("manual_unit_stars") or {}
            if unit_id in m_map:
                eff_stars = int(m_map[unit_id] or 0)
            else:
                eff_stars = int((self.last_board_scan.get("unit_stars") or {}).get(unit_id, 0) or 0)
                for u in (self.last_board_scan.get("recap_units") or ()):
                    if isinstance(u, dict) and u.get("id") == unit_id and u.get("stars_known"):
                        eff_stars = max(eff_stars, int(u.get("stars") or 0))
        if eff_stars >= target_star:
            self.manual_unit_stars[unit_id] = 1
            self.set_status(f"已恢复【{uname}】商店高亮。")
        else:
            self.manual_unit_stars[unit_id] = target_star
            star_lbl = "三星" if target_star >= 3 else "二星"
            self.set_status(f"已手动标记【{uname}】已{star_lbl}（立即停止商店高亮）。")
        if isinstance(self.last_board_scan, dict):
            self._inject_unit_star_overrides(self.last_board_scan)
        self.update_overlay()

    def _inject_unit_star_overrides(self, scan_dict):
        """Merge shop-inferred 2★/3★ stars and manual portrait overrides into a scan dict."""
        if not isinstance(scan_dict, dict):
            return
        merged = dict(scan_dict.get("unit_stars") or {})
        for uid, st in getattr(self, "inferred_unit_stars", {}).items():
            if uid and isinstance(st, int) and st >= 2:
                merged[uid] = max(int(merged.get(uid, 0) or 0), st)
        if merged:
            scan_dict["unit_stars"] = merged
        manual = dict(getattr(self, "manual_unit_stars", {}) or {})
        if manual:
            scan_dict["manual_unit_stars"] = manual
        else:
            scan_dict.pop("manual_unit_stars", None)
        bought = dict(getattr(self, "match_bought_counts", {}) or {})
        if bought:
            scan_dict["match_bought_counts"] = bought
        else:
            scan_dict.pop("match_bought_counts", None)
        recent_map = getattr(self, "recent_bought_units", None) or {}
        if recent_map:
            now_m = time.monotonic()
            fresh_recent = [uid for uid, ts in recent_map.items() if uid and (now_m - float(ts or 0.0)) <= 150.0]
            if fresh_recent:
                scan_dict["recent_bought_units"] = fresh_recent
            else:
                scan_dict.pop("recent_bought_units", None)
        else:
            scan_dict.pop("recent_bought_units", None)

    def _record_external_board_copies(self, scan_dict):
        """Credit 1 external copy (orb/carousel/augment) when a unit appears on board with 0 shop purchases."""
        if not isinstance(scan_dict, dict):
            return
        from ..overlay_model import _infer_board_ids
        board_ids = _infer_board_ids(scan_dict)
        if not board_ids:
            return
        ext = getattr(self, "external_unit_copies", None)
        if ext is None:
            ext = {}
            self.external_unit_copies = ext
        bought = getattr(self, "match_bought_counts", None) or {}
        for uid in board_ids:
            if uid and bought.get(uid, 0) == 0 and uid not in ext:
                ext[uid] = 1

    def _track_match_shop_purchases(self, shop_units, shop_upgrade_ready=None):
        """Infer upgrades from purchased and external copies. Click flashes can mimic upgrade glows."""
        if not shop_units:
            return False
        cur = list(shop_units[:5])
        cur.extend([None] * (5 - len(cur)))
        base = getattr(self, "_prev_match_shop", None)
        if not any(cur):
            # The baseline retains previously purchased slots for flicker rollback.
            # Only a complete observation of the last one or two cards can empty the shop.
            remaining = sum(1 for i, uid in enumerate(base or ()) if uid and i not in self._match_counted_slots)
            if len(shop_units) < 5 or not 1 <= remaining <= 2:
                return False
        # A replacement indicates a new roll, even if other slots also vanished.
        if not base or len(base) != 5 or any(a and b and a != b for a, b in zip(base, cur)):
            self._prev_match_shop = list(cur)
            self._prev_match_upgrade_slots = [False] * 5
            self._match_counted_slots = {}
            self._match_flickered_slots = set()
            self._match_pending_vanish = {}
            return False

        # Fill in previously unreadable slots
        for idx, (a, b) in enumerate(zip(base, cur)):
            if a is None and b is not None:
                base[idx] = b

        changed_stars = False
        flickered = getattr(self, "_match_flickered_slots", None)
        if flickered is None:
            flickered = set()
            self._match_flickered_slots = flickered
        pending_vanish = getattr(self, "_match_pending_vanish", None)
        if pending_vanish is None:
            pending_vanish = {}
            self._match_pending_vanish = pending_vanish

        # Clear pending vanish if slot reappeared cleanly
        for idx in list(pending_vanish):
            if cur[idx] is not None:
                pending_vanish.pop(idx, None)

        # Recompute after rollback because two identical cards can reappear in either order.
        ext_copies = getattr(self, "external_unit_copies", None) or {}
        for idx in list(self._match_counted_slots):
            uid = self._match_counted_slots[idx]
            if cur[idx] == uid:
                rem = self.match_bought_counts.get(uid, 0) - 1
                if rem <= 0:
                    self.match_bought_counts.pop(uid, None)
                    if hasattr(self, "recent_bought_units"):
                        self.recent_bought_units.pop(uid, None)
                else:
                    self.match_bought_counts[uid] = rem
                inferred = _upgrade_from_copies(rem + int(ext_copies.get(uid, 0) or 0))
                if inferred == 0:
                    self.inferred_unit_stars.pop(uid, None)
                else:
                    self.inferred_unit_stars[uid] = inferred
                del self._match_counted_slots[idx]
                # Quarantine this slot on the current roll so repeated single-frame OCR flickers require 2 frames
                flickered.add(idx)
                changed_stars = True

        # Count newly bought (vanished) shop slots at most once per roll
        for idx, (a, b) in enumerate(zip(base, cur)):
            if a and b is None and idx not in self._match_counted_slots:
                if idx in flickered:
                    if pending_vanish.get(idx) != a:
                        pending_vanish[idx] = a
                        continue
                    pending_vanish.pop(idx, None)
                prev_inf = int(self.inferred_unit_stars.get(a, 0) or 0)
                self._match_counted_slots[idx] = a
                new_cnt = self.match_bought_counts.get(a, 0) + 1
                self.match_bought_counts[a] = new_cnt
                if hasattr(self, "recent_bought_units"):
                    self.recent_bought_units[a] = time.monotonic()
                ext_n = int(ext_copies.get(a, 0) or 0)
                new_star = _upgrade_from_copies(new_cnt + ext_n)
                if new_star > prev_inf:
                    self.inferred_unit_stars[a] = new_star
                    changed_stars = True
                    debug.record(
                        "shop.unit_star_inferred",
                        unit=a,
                        stars=new_star,
                        bought=new_cnt,
                        external=ext_n,
                        via="buy_count_plus_ext" if ext_n > 0 else "buy_count",
                    )
        return changed_stars

    def toggle_manual_item(self, item_id):
        """Toggle manual owned/unowned correction for a core completed item."""
        catalog = self.ranking_catalog or self.catalog
        biid = base_item_id(item_id) if item_id else None
        if not biid:
            return
        scan = self.last_board_scan or {}
        scanned = Counter(
            base_item_id(x) for x in (
                list(scan.get("equipped_items") or [])
                + list(scan.get("bench_equipped_items") or [])
                + list(scan.get("inventory_items") or [])
            ) if x and "Component_" not in x
        )
        currently_owned = (
            (biid not in self.manual_ignored_items and scanned.get(biid, 0) > 0)
            or self.manual_owned_items.get(biid, 0) > 0
        )
        nm = catalog.name(biid) if catalog else biid
        if currently_owned:
            if self.manual_owned_items.get(biid, 0) > 0:
                self.manual_owned_items[biid] -= 1
                if self.manual_owned_items[biid] <= 0:
                    del self.manual_owned_items[biid]
            else:
                self.manual_ignored_items.add(biid)
            self.set_status(f"已取消「{nm}」已有标记，恢复计入装备缺口。")
        else:
            self.manual_ignored_items.discard(biid)
            self.manual_owned_items[biid] += 1
            self.set_status(f"已手动标记已有成装「{nm}」，已从缺口与选秀抢件中扣除。")
        self.last_direction_sig = None
        self.update_overlay()
        debug.record("item.manual_toggled", item=biid, manual_owned=dict(self.manual_owned_items),
                     manual_ignored=sorted(self.manual_ignored_items))

    def adjust_stage1_bought(self, uid, delta):
        """Adjust Stage 1 tracked bench purchase count (+1 on left-click, -1 on right-click)."""
        if not uid:
            return
        cur = int(self.stage1_bought_counts.get(uid, 0))
        nxt = max(0, min(9, cur + int(delta)))
        if nxt <= 0:
            self.stage1_bought_counts.pop(uid, None)
        else:
            self.stage1_bought_counts[uid] = nxt
        if isinstance(self.last_board_scan, dict):
            self.last_board_scan["stage1_owned_counts"] = dict(self.stage1_bought_counts)
        self.update_overlay()
        cat = self.ranking_catalog or self.catalog
        nm = cat.name(uid) if cat else uid
        self.set_status(f"已调整 1 阶段备战记录：{nm} ×{nxt}" if nxt > 0 else f"已移除 1 阶段备战记录：{nm}")

    def dismiss_pending_aug_pick(self):
        self._pending_aug_pick = None
        self.update_overlay()

    def _cursor_inside_own_overlay(self, px, py) -> bool:
        """Check whether physical screen point (px, py) falls inside TDE's own overlay or detail popup."""
        if not self.overlay:
            return False
        user = getattr(getattr(ctypes, "windll", None), "user32", None)
        for w in (self.overlay, getattr(self.overlay, "detail_popup", None)):
            if not w or not w.isVisible():
                continue
            try:
                if user is not None:
                    rect = wintypes.RECT()
                    if user.GetWindowRect(wintypes.HWND(int(w.winId())), ctypes.byref(rect)):
                        if rect.left <= px <= rect.right and rect.top <= py <= rect.bottom:
                            return True
                        continue
                dpr = float(w.devicePixelRatioF() or 1.0)
                fg = w.frameGeometry()
                scr = w.screen()
                sg = scr.geometry() if scr else None
                ox, oy = (sg.x(), sg.y()) if sg else (0, 0)
                left = ox + (fg.left() - ox) * dpr
                top = oy + (fg.top() - oy) * dpr
                right = left + fg.width() * dpr
                bottom = top + fg.height() * dpr
                if left <= px <= right and top <= py <= bottom:
                    return True
            except Exception:
                continue
        return False

    def _trigger_post_augment_click_scan(self):
        """Fast follow-up scan right after player clicks an augment card or reroll button."""
        if self.closed or self._active_aug_session is None or self.board_scan_busy:
            return
        self.scan_current_board(trigger="auto")

    def _trigger_augment_reroll_fast_scan(self, reroll_ts=None):
        """Ultra-fast augment-only OCR refresh (~80-150ms) right after clicking a reroll button."""
        if self.closed or self._active_aug_session is None or self.aug_reroll_busy:
            return
        scanner = self.board_scanner
        if scanner is None:
            self._trigger_post_augment_click_scan()
            return
        idx = self.window_picker.currentIndex()
        win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
        if not win_obj or not capture.is_foreground(win_obj):
            return
        self.aug_reroll_busy = True
        generation = self.capture_generation
        cal = dict(self._effective_calibration(win_obj))
        context = copy_context()

        def run():
            try:
                img = capture.capture(win_obj, foreground_only=True)
                if img is None:
                    self.aug_reroll_results.put((None, generation, reroll_ts, "no_frame"))
                    return
                res = scanner.scan_augment_choices_only(img, calibration=cal)
                self.aug_reroll_results.put((res, generation, reroll_ts, None))
            except Exception as err:
                self.aug_reroll_results.put((None, generation, reroll_ts, str(err)))

        threading.Thread(target=lambda: context.run(run), name="augment.reroll_fast_scan", daemon=True).start()

    def drain_aug_reroll_scan(self):
        try:
            while True:
                res, generation, reroll_ts, error = self.aug_reroll_results.get_nowait()
                self.aug_reroll_busy = False
                if generation != self.capture_generation or self.closed or error or not isinstance(res, dict):
                    continue
                if self._active_aug_session is None:
                    continue
                new_choices = list(res.get("augment_choices") or [])
                if not new_choices or sum(1 for c in new_choices if c) < 2:
                    continue
                prev_choices = list(self._active_aug_session.get("choices") or [])
                if new_choices != prev_choices:
                    self._active_aug_session["choices"] = list(new_choices)
                    if res.get("modal_augment_icons"):
                        self._active_aug_session["modal_icons"] = list(res["modal_augment_icons"])
                    self._recent_modal_choices.update(c for c in new_choices if c)
                    if isinstance(self.last_board_scan, dict):
                        self.last_board_scan["augment_choices"] = list(new_choices)
                        self.last_board_scan["augment_readings"] = list(res.get("augment_readings") or [])
                        self.last_board_scan["aug_raw"] = dict(res.get("aug_raw") or {})
                    self.last_board_scan_time = time.monotonic()
                    self.last_direction_sig = None
                    cat = self.ranking_catalog or self.catalog
                    debug.record(
                        "augment.reroll_fast_scan",
                        elapsed_ms=res.get("elapsed_ms", 0.0),
                        choices=[cat.name(c) if (c and cat) else None for c in new_choices],
                    )
                    self.update_overlay()
        except queue.Empty:
            pass

    def _trigger_armory_fast_scan(self):
        """Ultra-fast (<20ms) anvil/armory-only detector when shop disappears into a 3-5 choice armory."""
        if self.closed or self.armory_scan_busy or not self.auto_board_scan:
            return
        scanner = self.board_scanner
        if scanner is None or not hasattr(scanner, "scan_armory_only"):
            self._trigger_armory_scan()
            return
        idx = self.window_picker.currentIndex()
        win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
        if not win_obj or not capture.is_foreground(win_obj):
            return
        self.armory_scan_busy = True
        generation = self.capture_generation
        context = copy_context()

        def run():
            try:
                img = capture.capture(win_obj, foreground_only=True)
                if img is None:
                    self.armory_scan_results.put((None, generation, "no_frame"))
                    return
                res = scanner.scan_armory_only(img)
                self.armory_scan_results.put((res, generation, None))
            except Exception as err:
                self.armory_scan_results.put((None, generation, str(err)))

        threading.Thread(target=lambda: context.run(run), name="armory.fast_scan", daemon=True).start()

    def drain_armory_scan(self):
        try:
            while True:
                res, generation, error = self.armory_scan_results.get_nowait()
                self.armory_scan_busy = False
                if generation != self.capture_generation or self.closed or error or not isinstance(res, dict):
                    continue
                ac = list(res.get("armory_choices") or [])
                if len(ac) < 2:
                    continue
                if self.last_board_scan is None:
                    continue
                if self.last_board_scan.get("augment_choices"):
                    continue
                # Guard against race where normal 5-card shop already returned before the fast scan finished.
                if sum(1 for u in (self.last_board_scan.get("shop_units") or ()) if u) >= 3:
                    continue
                prev_ac = list(self.last_board_scan.get("armory_choices") or [])
                if ac != prev_ac or res.get("armory_kind") != self.last_board_scan.get("armory_kind"):
                    self.last_board_scan["armory_choices"] = ac
                    self.last_board_scan["armory_kind"] = res.get("armory_kind")
                    self.last_board_scan["artifact_choices"] = list(res.get("artifact_choices") or [])
                    self.last_board_scan_time = time.monotonic()
                    self.last_direction_sig = None
                    debug.record(
                        "armory.fast_detected",
                        kind=res.get("armory_kind"),
                        choices=ac,
                        elapsed_ms=res.get("elapsed_ms", 0.0),
                    )
                    self.update_overlay()
        except queue.Empty:
            pass

    def _poll_augment_cursor(self):
        if self.closed or self._active_aug_session is None:
            return
        idx = self.window_picker.currentIndex()
        win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
        if win_obj and capture.is_foreground(win_obj):
            self._sample_augment_cursor_slot(win_obj)

    def _sample_augment_cursor_slot(self, win_obj=None):
        """Read-only Win32 physical-pixel click & stable-hover capture while 3-augment modal is open."""
        session = self._active_aug_session
        if not session or session.get("click_locked"):
            return
        if win_obj is None:
            idx = self.window_picker.currentIndex()
            win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
        if not win_obj:
            return
        try:
            user = ctypes.windll.user32
            pt = wintypes.POINT()
            if not user.GetCursorPos(ctypes.byref(pt)):
                return
            async_state = int(user.GetAsyncKeyState(0x01))
            # Prime/flush stale edge bit once when an augment session begins so earlier pre-modal clicks
            # never trigger a false pick, then catch BOTH held (0x8000) and fast 50ms edge clicks (0x0001)!
            if not session.get("key_primed"):
                session["key_primed"] = True
                lbtn_pressed = False
                lbtn_edge = False
            else:
                lbtn_pressed = bool(async_state & 0x8000)
                lbtn_edge = bool(async_state & 0x0001)
            if self._cursor_inside_own_overlay(pt.x, pt.y):
                return
            rect = wintypes.RECT()
            origin = wintypes.POINT(0, 0)
            hwnd = getattr(win_obj, "handle", None)
            if (
                hwnd
                and user.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect))
                and user.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin))
                and rect.right > 0
                and rect.bottom > 0
            ):
                cx, cy, cw, ch = origin.x, origin.y, rect.right, rect.bottom
            elif hwnd and user.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
                cx, cy, cw, ch = rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
            else:
                return
            rx = (pt.x - cx) / float(cw)
            scale = ui_scale(cw, ch)
            ry = .5 + (pt.y - cy - ch / 2) / scale
        except Exception:
            return
        now = time.monotonic()
        # Reroll button row below the 3 cards (ry ~ 0.70..0.87): clicking here triggers instant augment-only fast re-scan, never a pick.
        if 0.70 < ry <= 0.87 and 0.13 <= rx <= 0.87:
            if (lbtn_pressed or lbtn_edge) and (now - float(session.get("last_reroll_click_ts") or 0.0)) > 0.45:
                session["last_reroll_click_ts"] = now
                QTimer.singleShot(320, lambda ts=now: self._trigger_augment_reroll_fast_scan(ts))
                QTimer.singleShot(750, lambda ts=now: self._trigger_augment_reroll_fast_scan(ts))
                QTimer.singleShot(1250, lambda ts=now: self._trigger_augment_reroll_fast_scan(ts))
            return
        # Exclude top/bottom HUD chrome outside the 3 augment card bodies.
        if not (0.20 <= ry <= 0.68):
            session["hover_slot"] = None
            session["hover_started_ts"] = 0.0
            return
        from ..calibration import get_geometry
        g_aug = get_geometry(getattr(self, "game_client", "tft"))
        centers = g_aug.get("aug_centers") or (-0.312, 0.0, 0.312)
        half_w = float(g_aug.get("aug_half_w") or 0.145) + 0.025
        dx_h = (pt.x - (cx + cw / 2.0)) / scale
        slot = None
        best_dist = 1e9
        for s_idx, c_val in enumerate(centers[:3]):
            dist = abs(dx_h - float(c_val))
            if dist <= half_w and dist < best_dist:
                best_dist = dist
                slot = s_idx
        if slot is None:
            session["hover_slot"] = None
            session["hover_started_ts"] = 0.0
            return
        choices = session.get("choices") or []
        has_choice = (slot < len(choices) and bool(choices[slot]))
        if has_choice:
            session["last_hover_slot"] = slot
            session["last_hover_ts"] = now
            hist = session.setdefault("dwell_history", [])
            if hist and hist[-1]["slot"] == slot and (now - hist[-1]["end"]) <= 0.35:
                hist[-1]["end"] = now
            else:
                hist.append({"slot": slot, "start": now, "end": now})
                if len(hist) > 12:
                    del hist[:-12]
            # Track stable dwell on a card (>= 0.16s) as an anti-cheat-resilient fallback when GetAsyncKeyState is blocked.
            if session.get("hover_slot") != slot:
                session["hover_slot"] = slot
                session["hover_started_ts"] = now
            elif (now - float(session.get("hover_started_ts") or now)) >= 0.16:
                session["last_stable_slot"] = slot
                session["last_stable_ts"] = now
        if lbtn_pressed or lbtn_edge:
            # Lock on the first real card-body click (including fast 50ms clicks captured via lbtn_edge)
            # so post-close chessboard clicks/hovers can NEVER overwrite the picked slot.
            session["clicked_slot"] = slot
            session["clicked_ts"] = now
            session["click_locked"] = True
            QTimer.singleShot(650, self._trigger_post_augment_click_scan)

    def exit_augment_view(self):
        """Exit the augment 3-choice or artifact 4-choice view on the overlay and return to comp recommendations."""
        self.last_augment_comparison = None
        self._active_aug_session = None
        if isinstance(self.last_board_scan, dict):
            self.last_board_scan.pop("augment_comparison", None)
            self.last_board_scan.pop("augment_choices", None)
            self.last_board_scan.pop("artifact_choices", None)
            self.last_board_scan.pop("armory_choices", None)
            self.last_board_scan.pop("armory_kind", None)
        self.update_overlay()
        self.set_status("已退出选项界面，回到当前盘面阵容推荐。")

    def reset_overlay_to_initial(self):
        """Reset match progress and return the overlay cleanly to its initial ready state."""
        was_visible = bool(self.overlay and self.overlay.visible)
        self.new_state()
        if was_visible and self.overlay_enabled:
            self.overlay_manual_show = True
            self.update_overlay()
        self.set_status("悬浮窗已恢复初始状态（已清空上一局盘面、海克斯与锁阵目标）。")

    def clear_owned_augments(self):
        self.owned_augments.clear()
        self._last_auto_aug_round = None
        self.state.augments = []
        self._save_active_match_state()
        self.quick_lookup.render_list(keep_selection=True)
        self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        self.set_status("已清空本局已选海克斯记录。")

    def refresh_windows(self):
        mode = getattr(self, "game_client", "tft")
        self.windows = [w for w in capture.windows(client_mode=mode) if not w.title.startswith(ASSISTANT_TITLES)]
        self.window_picker.clear()
        for w in self.windows:
            self.window_picker.addItem(f"{w.title.strip()} · {w.width}×{w.height}")
        fg = capture.foreground_handle()
        candidates = [i for i, w in enumerate(self.windows) if capture.is_likely_game_window(w, client_mode=mode)]
        if not candidates:
            candidates = [i for i, w in enumerate(self.windows) if capture.is_likely_game_window(w)]
        if candidates:
            fg_hit = next((i for i in candidates if self.windows[i].handle == fg), None)
            self.window_picker.setCurrentIndex(fg_hit if fg_hit is not None else candidates[0])
        else:
            self.window_picker.setCurrentIndex(-1)

    def resolve_capture_target(self, selected):
        mode = getattr(self, "game_client", "tft")
        available = [w for w in capture.windows(client_mode=mode) if not w.title.startswith(ASSISTANT_TITLES)]
        target = capture.resolve_target(selected, available, capture.foreground_handle())
        if target:
            self.windows = available
            self.window_picker.clear()
            for w in available:
                self.window_picker.addItem(f"{w.title.strip()} · {w.width}×{w.height}")
            self.window_picker.setCurrentIndex(next(i for i, w in enumerate(available) if w.handle == target.handle))
        return target

    def _get_board_scanner(self, catalog):
        if self.board_scanner is None or self.board_scanner.catalog is not catalog:
            if self.recap_recognizer is None:
                self.recap_recognizer = RecapRecognizer(catalog)
            if self.item_icons is None:
                self.item_icons = ItemIcons(catalog)
            existing_ocr = getattr(self.board_scanner, "ocr", None)
            self.board_scanner = FastBoardScanner(catalog, ocr=existing_ocr, icons=self.item_icons, recap=self.recap_recognizer)
        return self.board_scanner

    def prepare_board_scanner(self):
        if self.closed or self.board_scanner_warming or not (self.ranking_catalog or self.catalog):
            return
        self.board_scanner_warming = True
        catalog = self.ranking_catalog or self.catalog
        context = copy_context()

        def warm():
            try:
                elapsed = self._get_board_scanner(catalog).warmup()
                debug.record("board.scanner_ready", elapsed_ms=elapsed)
            except Exception as err:
                debug.record("board.scanner_warmup_failed", error=str(err))

        threading.Thread(target=lambda: context.run(warm), name="board.warmup", daemon=True).start()

    def auto_board_scan_changed(self, checked):
        self.auto_board_scan = bool(checked)
        self.overlay_prefs["auto_board_scan"] = self.auto_board_scan
        self._persist_overlay_flags()
        self.quick_lookup.set_auto_scan_checked(self.auto_board_scan)
        self.quick_lookup_overlay.panel.set_auto_scan_checked(self.auto_board_scan)
        cap = self.hotkey_config.get("capture", "F8")
        if self.auto_board_scan:
            self.prepare_board_scanner()
            self.set_status("已开启盘面自动巡检（1 阶段每 3 秒 / 2 阶段起每 5 秒游戏前台静默扫描）。")
        else:
            self.set_status(f"已关闭自动巡检，可随时按 {cap} 或点击「扫描盘面」。")
        debug.record("board.auto_scan_changed", enabled=self.auto_board_scan)

    def clear_board_scan(self):
        self.last_board_scan = None
        self.last_board_scan_time = 0.0
        self._sticky_smeech_plan = None
        self.last_board_direction_top = None
        self.last_direction_result = None
        self.last_direction_sig = None
        self.scan_stabilizer.reset()
        self.direction_stabilizer.reset()
        self._match_peak_stage = None
        self._match_peak_level = None
        self.stage1_bought_counts.clear()
        self._prev_stage1_shop = None
        self._stage1_counted_slots.clear()
        self.match_bought_counts.clear()
        self.recent_bought_units.clear()
        self.external_unit_copies.clear()
        self.inferred_unit_stars.clear()
        self.manual_unit_stars.clear()
        self._prev_match_shop = None
        self._prev_match_upgrade_slots = [False] * 5
        self._match_counted_slots.clear()
        self._match_flickered_slots.clear()
        self._match_pending_vanish.clear()
        self.manual_owned_items.clear()
        self.manual_ignored_items.clear()
        self._active_aug_session = None
        self._last_auto_aug_round = None
        self._pending_aug_pick = None
        self._pillar_confirm_votes.clear()
        self._user_removed_augments.clear()
        self._recent_modal_choices.clear()
        self._pvp_confirmed_count = 0
        self._last_shop_activity_ts = 0.0
        self._last_armory_trigger_ts = 0.0
        self._empty_scan_streak = 0
        self._pending_scout_ts = 0.0
        self.last_augment_comparison = None
        self._last_shop_fingerprint = None
        self.quick_lookup.clear_board_scan()
        self.quick_lookup_overlay.clear_board_scan()
        self.update_overlay()
        self.set_status("已清除当前盘面，恢复纯胜率榜排序。")

    def scan_board_image(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog or self.board_scan_busy:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏截图", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        try:
            with Image.open(path) as img:
                frame = img.convert("RGB")
        except (OSError, ValueError) as err:
            self.set_status("截图无法读取：" + str(err))
            return
        self._start_board_scan(frame, catalog, restore=False, trigger="import")

    def scan_current_board(self, trigger="button"):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            self.set_status("请先加载当前赛季资料。")
            return
        if self.board_scan_busy:
            if trigger != "auto":
                self.set_status("正在扫描当前盘面，请稍候。")
            return
        selected = self.window_picker.currentIndex()
        if selected < 0:
            self.refresh_windows()
            selected = self.window_picker.currentIndex()
        if selected < 0:
            if trigger != "auto":
                self.set_status("未找到《云顶之弈》游戏窗口；可先点「导入图定阵」测试。")
            return
        target = self.resolve_capture_target(self.windows[selected])
        if target is None:
            self.refresh_windows()
            selected = self.window_picker.currentIndex()
            target = self.resolve_capture_target(self.windows[selected]) if 0 <= selected < len(self.windows) else None
        if target is None:
            if trigger != "auto":
                self.set_status("游戏窗口暂不可用，等待窗口恢复。")
            return
        if trigger == "button":
            self.quick_lookup_overlay.hide()
            self.showMinimized()
            try:
                capture.activate(target)
            except ValueError as err:
                self.set_status(str(err))
                self.showNormal()
                return
            QTimer.singleShot(350, lambda: self._capture_board_visible(target, catalog, trigger, restore=True))
        else:
            self._capture_board_visible(target, catalog, trigger, restore=False)

    def _handle_game_window_change(self, hwnd):
        """Mark HWND change for deferred verification so mid-match fullscreen/alt-tab reconnects never wipe state."""
        if not hwnd:
            return
        if self._last_game_hwnd is not None and hwnd != self._last_game_hwnd:
            if self.overlay_prefs.get("auto_new_match", True):
                had_state = bool(
                    self.state.target_comp or self.owned_augments or self.last_board_scan
                    or self._match_peak_stage is not None
                )
                if had_state:
                    self._pending_new_hwnd = True
                    debug.record("match.window_hwnd_changed", old_hwnd=self._last_game_hwnd, new_hwnd=hwnd)
        self._last_game_hwnd = hwnd

    def _overlay_overlaps_scan_zones(self, target, trigger="auto") -> bool:
        """Return True only if our visible overlay physically covers critical TFT scan strips."""
        if not self.overlay or not self.overlay.visible or target is None or not getattr(target, "handle", None):
            return False
        try:
            import ctypes
            from ctypes import wintypes
            user = ctypes.windll.user32
            g_rect = wintypes.RECT()
            o_rect = wintypes.RECT()
            pt = wintypes.POINT(0, 0)
            if not user.GetClientRect(wintypes.HWND(int(target.handle)), ctypes.byref(g_rect)):
                return False
            if not user.ClientToScreen(wintypes.HWND(int(target.handle)), ctypes.byref(pt)):
                return False
            if not user.GetWindowRect(wintypes.HWND(int(self.overlay.winId())), ctypes.byref(o_rect)):
                return False
            gw, gh = max(1, int(g_rect.right)), max(1, int(g_rect.bottom))
            ox0 = (o_rect.left - pt.x) / gw
            oy0 = (o_rect.top - pt.y) / gh
            ox1 = (o_rect.right - pt.x) / gw
            oy1 = (o_rect.bottom - pt.y) / gh
            if ox1 <= 0.0 or oy1 <= 0.0 or ox0 >= 1.0 or oy0 >= 1.0:
                return False
            zones = [
                (0.00, 0.06, 0.16, 0.84),  # left traits, item bench, augment pedestals
                (0.30, 0.00, 0.70, 0.055),  # top-center stage/level/gold HUD
                (0.15, 0.78, 0.85, 1.00),  # bottom shop & armory cards
            ]
            if self._should_scan_augments(trigger):
                zones.append((0.19, 0.28, 0.785, 0.73))  # center 3 augment cards (avoid 1080p right-edge overlay)
            for zx0, zy0, zx1, zy1 in zones:
                if ox0 < zx1 and ox1 > zx0 and oy0 < zy1 and oy1 > zy0:
                    return True
            return False
        except Exception:
            return False

    def _is_own_overlay_popup_foreground(self) -> bool:
        """Keep overlay steady when a transient QMenu/tooltip of our own process holds foreground."""
        try:
            import ctypes
            from ctypes import wintypes
            fg = capture.foreground_handle()
            if not fg:
                return False
            # Explicitly allow hiding when the user switches to TDE's main control window.
            if int(fg) == int(self.winId()):
                return False
            pid = wintypes.DWORD(0)
            ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(int(fg)), ctypes.byref(pid))
            return int(pid.value) == os.getpid()
        except Exception:
            return False

    def _capture_board_visible(self, target, catalog, trigger, restore=False):
        if self.closed or self.board_scan_busy:
            return
        self._handle_game_window_change(getattr(target, "handle", None))
        if trigger in ("hotkey", "overlay"):
            self.quick_lookup_overlay.hide()
            self.last_auto_board_attempt = time.monotonic()
        if not capture.is_foreground(target):
            if restore:
                self.showNormal()
            if trigger != "auto":
                self.set_status("请先切到《云顶之弈》游戏窗口再点击刷新或按快捷键扫描。")
            return
        user_reading_detail = bool(
            self.overlay is not None
            and (
                getattr(self.overlay, "detail_pinned", False)
                or getattr(getattr(self.overlay, "detail_popup", None), "visible", False)
            )
        )
        should_hide_for_scan = (
            not self.recording_mode
            and not self.overlay_compat_mode
            and self.overlay is not None
            and getattr(self.overlay, "excluded_from_capture", False) is not True
            and not (trigger == "auto" and user_reading_detail)
            and self._overlay_overlaps_scan_zones(target, trigger=trigger)
        )
        self._capture_hidden_overlay = bool(should_hide_for_scan)
        if should_hide_for_scan:
            self.overlay.hide_overlay()
        if trigger not in ("hotkey", "overlay"):
            self.quick_lookup_overlay.hide()
        self.capture_inflight = True
        try:
            image = capture.capture(target, foreground_only=True)
        except Exception as err:
            if restore:
                self.showNormal()
            if trigger != "auto":
                self.set_status("采集失败：" + str(err))
            return
        finally:
            self.capture_inflight = False
            if should_hide_for_scan and self.overlay is not None and not self.closed:
                restore_fn = getattr(self.overlay, "_set_visible", None)
                if callable(restore_fn):
                    restore_fn(True)
            self._capture_hidden_overlay = False
        self._start_board_scan(image, catalog, restore=restore, trigger=trigger)

    def _should_scan_augments(self, trigger):
        """Skip expensive 9-crop augment OCR during non-augment rounds on automatic scans."""
        if trigger != "auto":
            return True
        if self._active_aug_session is not None or self.last_augment_comparison is not None:
            return True
        cur_stage = str((self.last_board_scan or {}).get("stage") or "").strip()
        if not cur_stage:
            return True
        return cur_stage in _AUGMENT_SCAN_STAGES

    def _start_board_scan(self, image, catalog, restore=False, trigger="button"):
        self.board_scan_busy = True
        self._set_busy_bar(True)
        generation = self.capture_generation
        want_augs = self._should_scan_augments(trigger)
        if trigger != "auto":
            self.set_status("正在扫描当前盘面…")
        context = copy_context()

        def run():
            try:
                scanner = self._get_board_scanner(catalog)
                cal = self._frame_calibration(image, scanner.client_mode, cache=trigger != "import")
                scan = scanner.scan(image, calibration=cal, scan_augments=want_augs)
                self.board_scan_results.put((scan, catalog, generation, restore, trigger, None))
            except Exception as err:
                tb = traceback.format_exc()[-600:]
                self.board_scan_results.put((None, catalog, generation, restore, trigger, f"{err} || {tb}"))

        threading.Thread(target=lambda: context.run(run), name="board.scan", daemon=True).start()

    def _active_augment_target(self, catalog, scan=None):
        """Only adapt augments to a comp when the player has explicitly locked target_comp."""
        if self.state.target_comp and find_comp(catalog, self.state.target_comp):
            return self.state.target_comp
        return None

    def _frame_calibration(self, image, mode, *, cache=True):
        """Board worker only. Retry closed shops and keep imports out of the live cache."""
        manual = load_calibration(client_mode=mode)
        if manual != DEFAULT_CALIBRATION:
            return manual
        key = (mode, *image.size)
        if cache and key in self._auto_calibrations:
            return self._auto_calibrations[key]
        measured = auto_calibrate_from_frame(image, mode)
        if measured and cache:
            self._auto_calibrations[key] = measured
        return measured or manual

    def _effective_calibration(self, window=None):
        mode = getattr(self, "game_client", "tft")
        manual = load_calibration(client_mode=mode)
        if window and manual == DEFAULT_CALIBRATION:
            rect = _client_screen_rect(window.handle)
            if rect:
                return self._auto_calibrations.get((mode, *rect[2:]), manual)
        return manual

    def _track_stage1_shop_purchases(self, stage, shop_units):
        """Infer bought 1-2 cost bench/board units in Stage 1 via flicker-proof shop-slot diffs.

        Each slot within a given shop roll can be counted as purchased at most ONCE.
        If a slot flickers None on a single bad OCR frame and reappears as the same card on the
        next frame of the same shop roll, the transient increment is rolled back automatically.
        """
        st_tuple = _parse_stage_tuple(stage)
        if st_tuple is not None and st_tuple >= (2, 2):
            if self.stage1_bought_counts or self._prev_stage1_shop is not None or self._stage1_counted_slots:
                self.stage1_bought_counts.clear()
                self._prev_stage1_shop = None
                self._stage1_counted_slots.clear()
            return
        if st_tuple is None or st_tuple[0] != 1:
            return
        cur = list((shop_units or [])[:5])
        if len(cur) < 5:
            cur.extend([None] * (5 - len(cur)))
        if not any(cur):
            return
        base = self._prev_stage1_shop
        if base is None or len(base) != 5:
            self._prev_stage1_shop = list(cur)
            self._stage1_counted_slots.clear()
            return

        # Detect whether a brand-new shop roll appeared (any slot shows a different champion than baseline).
        replaced_new = sum(1 for a, b in zip(base, cur) if b is not None and a is not None and a != b)
        if replaced_new >= 1:
            self._prev_stage1_shop = list(cur)
            self._stage1_counted_slots.clear()
            return

        # Fill in any previously unseen (None) baseline slot that just became readable.
        for idx, (a, b) in enumerate(zip(base, cur)):
            if a is None and b is not None:
                base[idx] = b

        kept_same = sum(1 for a, b in zip(base, cur) if a and b and a == b)
        if kept_same < 1:
            return

        # Self-healing rollback: if a slot counted as bought reappears with the exact same card, undo flicker.
        for idx in list(self._stage1_counted_slots):
            uid = self._stage1_counted_slots[idx]
            if cur[idx] == uid:
                rem = self.stage1_bought_counts.get(uid, 0) - 1
                if rem <= 0:
                    self.stage1_bought_counts.pop(uid, None)
                else:
                    self.stage1_bought_counts[uid] = rem
                del self._stage1_counted_slots[idx]

        # Count newly vanished slots at most ONCE per shop roll.
        newly_bought = []
        for idx, (a, b) in enumerate(zip(base, cur)):
            if a and b is None and idx not in self._stage1_counted_slots:
                self._stage1_counted_slots[idx] = a
                self.stage1_bought_counts[a] = self.stage1_bought_counts.get(a, 0) + 1
                newly_bought.append(a)
        if newly_bought:
            debug.record("stage1.bench_purchase_inferred", bought=newly_bought, totals=dict(self.stage1_bought_counts))

    def _record_unlocked_champions(self, scan_dict):
        """Remember S19 unlockable champions once seen on board/recap or in the shop during this match."""
        if not isinstance(scan_dict, dict):
            return
        from ..s19_mechanics import load_s19_mechanics
        cmech = (load_s19_mechanics() or {}).get("champions") or {}
        seen_now = set()
        for row in (scan_dict.get("recap_units") or ()):
            if isinstance(row, dict) and row.get("id"):
                seen_now.add(str(row["id"]))
        for uid, st in (scan_dict.get("unit_stars") or {}).items():
            if uid and isinstance(st, int) and st >= 1:
                seen_now.add(str(uid))
        for uid in (scan_dict.get("shop_units") or ()):
            if uid:
                seen_now.add(str(uid))
        newly = [uid for uid in seen_now if uid not in self.unlocked_champions and isinstance((cmech.get(uid) or {}).get("unlock"), dict)]
        if newly:
            self.unlocked_champions.update(newly)
            if "DA_Smeech19" in newly:
                self.smeech_snapshot_units = []
                self.smeech_highlight_units = []
                if self.sona_phase_override == "smeech":
                    self.sona_phase_override = None
            self._save_active_match_state()
            debug.record("match.champions_unlocked", unlocked=newly)

    def set_language_mode(self, lang: str):
        """Switch UI presentation language live among zh_CN / zh_MY (TW Simplified) / zh_TW."""
        norm = set_language(lang, persist=True)
        self.overlay_prefs["language"] = norm
        refresh_all_qt_i18n()
        self._refresh_tray_i18n()
        # Force live re-render of overlay, detail popup, shop highlights, and quick lookup list
        if self.overlay is not None:
            self.overlay.structured_signature = None
            if getattr(self.overlay, "detail_popup", None) is not None:
                self.overlay.detail_popup.current_key = None
        if self.quick_lookup is not None:
            self.quick_lookup.render_list(keep_selection=True)
        if getattr(self, "quick_lookup_overlay", None) is not None and self.quick_lookup_overlay.isVisible():
            self.quick_lookup_overlay.panel.render_list(keep_selection=True)
        self.update_overlay()
        status_map = {
            "zh_MY": "已切换为台服简中（官方台服简体术语，如 亚索→犽宿）",
            "zh_TW": "已切換為台服繁中（官方繁體譯名）",
            "zh_CN": "已切换为国服简中",
        }
        self.set_status(status_map.get(norm, "已切换为国服简中"))

    def toggle_language(self):
        """Cycle UI presentation language live: zh_CN -> zh_MY -> zh_TW -> zh_CN."""
        cur = get_language()
        try:
            pos = LANGUAGE_ORDER.index(cur)
        except ValueError:
            pos = 0
        nxt = LANGUAGE_ORDER[(pos + 1) % len(LANGUAGE_ORDER)]
        self.set_language_mode(nxt)

    def set_worth_wait_unit(self, unit_id):
        """Pin or clear the champion granted by 'Worth the Wait' / 'Worth the Wait II'."""
        self.worth_wait_unit = str(unit_id) if unit_id else None
        if self.ranking_catalog and self.worth_wait_unit:
            nm = self.ranking_catalog.name(self.worth_wait_unit)
            self.set_status(f"值得等待已指定赠送弈子：{nm}，正在推荐对应阵容")
        elif self.worth_wait_unit is None:
            self.set_status("已清除值得等待手动指定，恢复自动识别")
        self.update_overlay()

    def _with_manual_overrides(self, scan_dict):
        out = dict(scan_dict or {})
        if self.manual_owned_items:
            out["manual_owned_items"] = list(self.manual_owned_items.elements())
        if self.manual_ignored_items:
            out["manual_ignored_items"] = sorted(self.manual_ignored_items)
        if self.unlocked_champions:
            merged = set(out.get("unlocked_units") or ()) | self.unlocked_champions
            out["unlocked_units"] = sorted(merged)
        if getattr(self, "gwen_salvage_encounter", False):
            out["gwen_salvage_encounter"] = True
        if getattr(self, "worth_wait_unit", None):
            out["worth_wait_unit"] = self.worth_wait_unit
        return out

    def _apply_board_scan(self, scan, catalog, restore, trigger):
        # 1) Loading-screen / lobby empty frame backoff (avoid wasting CPU & polluting logs)
        if trigger == "auto" and _is_empty_lobby_frame(scan):
            self._empty_scan_streak += 1
            if self._empty_scan_streak >= 2:
                self._saw_lobby_gap = True
                debug.record("board.idle_frame_skipped", streak=self._empty_scan_streak,
                             elapsed_ms=scan.get("elapsed_ms", 0))
                return
        else:
            self._empty_scan_streak = 0

        # 2) Scout (viewing opponent board) 2-frame anti-pollution guard on auto scans
        now_ts = time.monotonic()
        if trigger == "auto" and _is_suspected_scout_frame(self.last_board_scan, scan):
            if not self._pending_scout_ts or (now_ts - self._pending_scout_ts) > 12.0:
                self._pending_scout_ts = now_ts
                debug.record(
                    "board.scout_frame_ignored",
                    stage=scan.get("stage"),
                    traits=[t.get("name") for t in (scan.get("traits") or ()) if t.get("active")],
                )
                return
        self._pending_scout_ts = 0.0
        raw_scan_snapshot = dict(scan)

        # 2b) In Golden Spatula PC, dragging an item/unit or popping a loot orb temporarily fades out
        # the entire left trait rail while Stage/Level/Shop remain visible. Preserve previous traits
        # on that transient frame so recommendations never wipe or jump.
        if (
            self.game_client == "jcc"
            and trigger == "auto"
            and not (scan.get("traits") or ())
            and not (scan.get("augment_choices") or ())
            and isinstance(self.last_board_scan, dict)
            and scan.get("stage")
            and scan.get("stage") == self.last_board_scan.get("stage")
            and sum(1 for t in (self.last_board_scan.get("traits") or ()) if t.get("active")) >= 2
        ):
            scan = dict(scan)
            scan["traits"] = list(self.last_board_scan.get("traits") or ())

        prev_ref = dict(self.last_board_scan or {})
        if self._match_peak_stage is not None:
            cur_prev = _parse_stage_tuple(prev_ref.get("stage"))
            if cur_prev is None or self._match_peak_stage > cur_prev:
                prev_ref["stage"] = f"{self._match_peak_stage[0]}-{self._match_peak_stage[1]}"
        if isinstance(self._match_peak_level, int):
            prev_lv = prev_ref.get("level")
            if not isinstance(prev_lv, int) or self._match_peak_level > prev_lv:
                prev_ref["level"] = self._match_peak_level
        new_st_now = _parse_stage_tuple(scan.get("stage"))
        new_lv_now = scan.get("level")
        pending_new_hwnd = bool(getattr(self, "_pending_new_hwnd", False))
        lobby_returned_early = bool(
            (self._saw_lobby_gap or pending_new_hwnd)
            and not _has_mid_late_board_evidence(scan)
            and (
                (new_st_now is not None and new_st_now[0] == 1)
                or (isinstance(new_lv_now, int) and 1 <= new_lv_now <= 3)
                or (new_st_now == (2, 1) and isinstance(new_lv_now, int) and new_lv_now <= 4)
            )
            and (self.state.target_comp or self.owned_augments or self._match_peak_stage is not None)
        )
        raw_new_match = bool(
            self.overlay_prefs.get("auto_new_match", True)
            and (is_new_match_transition(prev_ref, scan) or lobby_returned_early)
        )
        if raw_new_match:
            reset_reason = "new_game_window" if pending_new_hwnd else "auto_new_match"
            # Without an explicit lobby gap or new OS game window handle, ALWAYS require 2 consecutive
            # confirming scans before wiping a live locked match (prevents single-frame Stage OCR glitches
            # such as 4-1 -> 1-1 while rolling the shop from unexpectedly unlocking the player's comp!).
            if not lobby_returned_early:
                self._pending_new_match_streak += 1
                debug.record(
                    "match.auto_reset_pending",
                    streak=self._pending_new_match_streak,
                    stage=scan.get("stage"),
                    level=scan.get("level"),
                    target_comp=self.state.target_comp,
                )
                if self._pending_new_match_streak >= 2:
                    self._pending_new_match_streak = 0
                    self._pending_new_hwnd = False
                    self._reset_match_progress(reason=reset_reason)
            else:
                self._pending_new_match_streak = 0
                self._pending_new_hwnd = False
                self._reset_match_progress(reason=reset_reason)
        else:
            self._pending_new_match_streak = 0
            if pending_new_hwnd and (new_st_now is not None or isinstance(new_lv_now, int)):
                self._pending_new_hwnd = False
                debug.record(
                    "match.window_hwnd_reattached_same_match",
                    stage=scan.get("stage"),
                    level=scan.get("level"),
                )
        # Hard invariant: Stage 1 (1-1..1-4) can never legitimately carry owned augments from a prior match.
        if new_st_now is not None and new_st_now[0] == 1 and (self.owned_augments or self.unlocked_champions):
            stale_augs = list(self.owned_augments)
            self.owned_augments = []
            self.worth_wait_unit = None
            self._aug_round_burst_until = 0.0
            self._aug_burst_stage = None
            self.state.augments = []
            self.unlocked_champions.clear()
            self._last_auto_aug_round = None
            self._pending_aug_pick = None
            self._save_active_match_state()
            debug.record("augment.stage1_stale_cleared", cleared=stale_augs, stage=scan.get("stage"))
        if new_st_now is not None or isinstance(new_lv_now, int):
            self._saw_lobby_gap = False
        st_tuple = _parse_stage_tuple(scan.get("stage"))
        if st_tuple is not None and (self._match_peak_stage is None or st_tuple > self._match_peak_stage):
            self._match_peak_stage = st_tuple
        lv_val = scan.get("level")
        if isinstance(lv_val, int) and (self._match_peak_level is None or lv_val > self._match_peak_level):
            self._match_peak_level = lv_val
        self.detected_layout = "pvp"
        raw_modal_icons = list(scan.pop("modal_augment_icons", None) or [])
        raw_pillar_patches = list(scan.pop("pillar_patches", None) or [])
        # Stabilize combat-VFX occlusions on live/auto scans while keeping augment & shop fresh
        stabilized = self.scan_stabilizer.stabilize(scan) if trigger in ("auto", "hotkey", "button", "overlay") else dict(scan)
        if stabilized.get("gwen_salvage_encounter") and not self.gwen_salvage_encounter:
            self.gwen_salvage_encounter = True
            self._save_active_match_state()
            debug.record("encounter.detected", encounter="gwen_salvage", stage=stabilized.get("stage"))
        if self.gwen_salvage_encounter:
            stabilized["gwen_salvage_encounter"] = True
        self._record_unlocked_champions(stabilized)
        if self.unlocked_champions:
            stabilized["unlocked_units"] = sorted(self.unlocked_champions)
        self._track_stage1_shop_purchases(stabilized.get("stage"), stabilized.get("shop_units"))
        if not (stabilized.get("augment_choices") or stabilized.get("armory_choices")):
            self._track_match_shop_purchases(stabilized.get("shop_units"), stabilized.get("shop_upgrade_ready"))
        self._record_external_board_copies(stabilized)
        self._inject_unit_star_overrides(stabilized)
        st_s = str(stabilized.get("stage") or "")
        if self.stage1_bought_counts and (st_s.startswith("1-") or st_s == "2-1"):
            stabilized["stage1_owned_counts"] = dict(self.stage1_bought_counts)
        self.last_board_scan = stabilized
        self.last_board_scan_time = time.monotonic()
        elapsed = stabilized.get("elapsed_ms", 0)
        if stabilized.get("augment_choices"):
            stage = stabilized.get("stage")
            choices = list(stabilized["augment_choices"])
            self._recent_modal_choices.update(c for c in choices if c)
            is_new_sess = (self._active_aug_session is None or self._active_aug_session.get("stage") != stage)
            # Preserve a previously confirmed slot when hovering a card enlarges/occludes its title
            # into a transient blank reading (never blocks real rerolls where a new ID or reroll click occurs).
            if not is_new_sess:
                prev_choices = list(self._active_aug_session.get("choices") or [])
                last_rr = float(self._active_aug_session.get("last_reroll_click_ts") or 0.0)
                if len(prev_choices) == len(choices) and (time.monotonic() - last_rr) > 4.0:
                    merged_choices = []
                    for prev_c, cur_c in zip(prev_choices, choices):
                        merged_choices.append(cur_c or prev_c)
                    if merged_choices != choices:
                        choices = merged_choices
                        stabilized["augment_choices"] = list(choices)
            # If the augment modal re-opens on the SAME stage shortly after an auto-capture, the player had
            # merely clicked "Hide Augments" to inspect the board — roll back that premature capture!
            if is_new_sess and isinstance(self._last_auto_aug_round, dict):
                prev_round = self._last_auto_aug_round
                if (
                    prev_round.get("stage") == stage
                    and (time.monotonic() - float(prev_round.get("ts") or 0.0)) <= 35.0
                ):
                    premature_id = prev_round.get("picked")
                    if premature_id and premature_id in self.owned_augments:
                        self.owned_augments.remove(premature_id)
                        self.state.augments = list(self.owned_augments)
                        self._save_active_match_state()
                        debug.record("augment.hide_modal_rollback", rolled_back=premature_id, stage=stage)
                    self._last_auto_aug_round = None
            rerolled = (not is_new_sess and list(self._active_aug_session.get("choices") or []) != choices)
            if is_new_sess or rerolled:
                try:
                    # Flush stale Win32 GetAsyncKeyState bit-0 before listening for the actual augment pick click.
                    ctypes.windll.user32.GetAsyncKeyState(0x01)
                except Exception:
                    pass
                self._active_aug_session = {
                    "choices": choices, "stage": stage,
                    "modal_icons": list(raw_modal_icons),
                    "expected_pillar_slot": len(self.owned_augments),
                    "last_hover_slot": None, "last_hover_ts": 0.0,
                    "hover_slot": None, "hover_started_ts": 0.0,
                    "last_stable_slot": None, "last_stable_ts": 0.0,
                    "clicked_slot": None, "clicked_ts": 0.0, "click_locked": False,
                    "last_reroll_click_ts": 0.0,
                }
            else:
                self._active_aug_session["choices"] = choices
                if raw_modal_icons:
                    self._active_aug_session["modal_icons"] = list(raw_modal_icons)
            target = self._active_augment_target(catalog, scan=stabilized)
            comparison = compare_augments(
                catalog, choices, stage, target,
                bridge_academy=True, scan=stabilized, owned_augments=self.owned_augments,
                allowed_comps=self._active_allowed_comps(),
            )
            stabilized["augment_comparison"] = comparison
            self.last_augment_comparison = comparison
            if trigger != "image":
                self.match_recorder.observe_augment_choices(
                    comparison, stage=stage, hp=stabilized.get("hp"),
                    target_id=target, owned_augments=self.owned_augments,
                )
            self.quick_lookup.apply_board_scan(stabilized)
            self.quick_lookup_overlay.apply_board_scan(stabilized)
            if self.augment_dialog and self.augment_dialog.isVisible():
                names = [catalog.name(cid) if cid else "" for cid in choices]
                self.augment_dialog.apply_choices(names, stage)
            if restore:
                self.showNormal()
                self.raise_()
            self.set_status(f"海克斯识别完成（{elapsed:.0f}ms）· {comparison['action']}")
            debug.record("board.augment_detected", trigger=trigger, elapsed_ms=elapsed, stage=stage,
                         target=target, choices=choices,
                         aug_raw=stabilized.get("aug_raw") or stabilized.get("augment_raw"),
                         action=comparison["action"])
            self.update_overlay()
            return

        # Augment modal just closed -> prefer confirmed card-body click; if anti-cheat blocked
        # GetAsyncKeyState, fall back to a fresh stable card-body dwell (<= 2.2s before close).
        if self._active_aug_session is not None:
            sess = self._active_aug_session
            self._active_aug_session = None
            now_c = time.monotonic()
            choices = list(sess.get("choices") or [])
            valid_choices = [c for c in choices if c]
            c_slot = sess.get("clicked_slot")
            c_ts = float(sess.get("clicked_ts") or 0.0)
            click_fresh = (c_slot is not None and (now_c - c_ts) <= 25.0)
            s_slot = sess.get("last_stable_slot")
            s_ts = float(sess.get("last_stable_ts") or 0.0)
            # Guard against post-close center-of-board mouse drift overwriting an outer card pick (slot 0 / 2 -> slot 1):
            # if the latest stable slot only started hovering within 0.65s of scan closure, prefer an earlier longer dwell.
            dwell_hist = list(sess.get("dwell_history") or ())
            if s_slot is not None and dwell_hist:
                latest_entry = next((e for e in reversed(dwell_hist) if e.get("slot") == s_slot), None)
                if latest_entry is not None and (now_c - float(latest_entry.get("start") or 0.0)) <= 0.65:
                    latest_dur = float(latest_entry.get("end") or 0.0) - float(latest_entry.get("start") or 0.0)
                    earlier = [
                        e for e in dwell_hist
                        if e is not latest_entry
                        and e.get("slot") != s_slot
                        and isinstance(e.get("slot"), int)
                        and 0 <= e["slot"] < len(choices)
                        and bool(choices[e["slot"]])
                        and (now_c - float(e.get("end") or 0.0)) <= 2.5
                        and (float(e.get("end") or 0.0) - float(e.get("start") or 0.0)) >= max(0.25, latest_dur + 0.10)
                    ]
                    if earlier:
                        best_prev = max(earlier, key=lambda e: (float(e["end"]) - float(e["start"]), float(e["end"])))
                        s_slot = best_prev["slot"]
                        s_ts = float(best_prev["end"])
            stable_age = round(now_c - s_ts, 2) if s_slot is not None else None
            hover_fresh = (s_slot is not None and (now_c - s_ts) <= 2.5)

            pillar_now = [a for a in (stabilized.get("pillar_augments") or ()) if a]
            pillar_hit = next(
                ((idx, c) for idx, c in enumerate(choices) if c and c in pillar_now and c not in self.owned_augments),
                None,
            )
            sess_modal_icons = list(sess.get("modal_icons") or [])
            exp_p_slot = sess.get("expected_pillar_slot")
            if exp_p_slot is None:
                exp_p_slot = len(self.owned_augments)
            icon_hit = (
                match_pillar_icon_to_modal_choices(
                    raw_pillar_patches, sess_modal_icons, choices, expected_slot=exp_p_slot
                )
                if (raw_pillar_patches and sess_modal_icons and len(raw_pillar_patches) > exp_p_slot)
                else None
            )

            picked = None
            picked_slot = None
            via = None
            if icon_hit is not None:
                picked_slot, picked, ic_sim, ic_mar = icon_hit
                via = "pillar_icon"
                debug.record("augment.pillar_icon_matched", picked=picked, slot=picked_slot,
                             sim=ic_sim, margin=ic_mar, stage=sess.get("stage"))
            elif click_fresh and c_slot < len(choices) and choices[c_slot]:
                picked, picked_slot, via = choices[c_slot], c_slot, "click"
            elif pillar_hit is not None:
                picked_slot, picked = pillar_hit
                via = "pillar"
            elif (not click_fresh) and hover_fresh and s_slot < len(choices) and choices[s_slot]:
                picked, picked_slot, via = choices[s_slot], s_slot, "hover_at_close"

            if picked:
                self._pending_aug_pick = None
                if picked not in self.owned_augments:
                    self.owned_augments.append(picked)
                    if len(self.owned_augments) > 4:
                        self.owned_augments = self.owned_augments[-4:]
                    self.state.augments = list(self.owned_augments)
                    self.match_recorder.sync_owned_augments(self.owned_augments, stage=sess.get("stage"))
                    self._save_active_match_state()
                    self._last_auto_aug_round = {
                        "picked": picked, "choices": valid_choices, "modal_choices": choices,
                        "stage": sess.get("stage"), "ts": now_c, "via": via,
                        "modal_icons": [] if via == "pillar_icon" else sess_modal_icons,
                        "expected_pillar_slot": exp_p_slot,
                    }
                    debug.record("augment.auto_captured", picked=picked, slot=picked_slot,
                                 via=via, hover_age=stable_age, choices=choices)
            else:
                if click_fresh:
                    debug.record("augment.auto_capture_unresolved_slot", slot=c_slot, choices=choices)
                else:
                    debug.record("augment.session_closed_unconfirmed", clicked_slot=c_slot,
                                 stable_slot=s_slot, hover_age=stable_age, choices=choices)
                if len(valid_choices) >= 2:
                    self._pending_aug_pick = {
                        "choices": valid_choices, "modal_choices": choices,
                        "stage": sess.get("stage"), "modal_icons": sess_modal_icons,
                        "expected_pillar_slot": exp_p_slot,
                    }

        # Confirm or auto-correct the just-picked augment via exact 2D icon comparison on the left pedestal!
        if raw_pillar_patches and not bool(stabilized.get("in_combat")):
            self._confirm_aug_pick_from_pillar_icons(raw_pillar_patches, catalog)

        # Left augment pedestal 2D icon+color auto-sync (prep-only for new adds so away-board combat never captures opponent's pillar!)
        self._sync_pillar_augments(
            stabilized.get("pillar_augments") or [],
            catalog,
            in_combat=bool(stabilized.get("in_combat")),
        )
        # Fast augment burst probing when entering 2-1 / 3-2 / 4-2 so quick 5s picks are never missed by 5s polling.
        _AUG_ROUND_EXPECTED = {"2-1": 1, "3-2": 2, "4-2": 3}
        st_now_aug = str(stabilized.get("stage") or "")
        exp_augs = _AUG_ROUND_EXPECTED.get(st_now_aug)
        if exp_augs is not None and len(self.owned_augments) < exp_augs and self._active_aug_session is None:
            if self._aug_burst_stage != st_now_aug:
                self._aug_burst_stage = st_now_aug
                self._aug_round_burst_until = time.monotonic() + 15.0
        elif self._active_aug_session is not None or (exp_augs is not None and len(self.owned_augments) >= exp_augs):
            self._aug_round_burst_until = 0.0

        self.last_augment_comparison = None
        self.quick_lookup.apply_board_scan(stabilized)
        self.quick_lookup_overlay.apply_board_scan(stabilized)
        if restore:
            self.showNormal()
            self.raise_()
        raw_src = self.quick_lookup.source()
        src = raw_src if raw_src in ("metatft", "academy") else "metatft"
        goal = self.quick_lookup.goal()
        allowed = self._active_allowed_comps(src)
        eff_scan = self._with_manual_overrides(stabilized)
        raw_rec = recommend_directions(
            eff_scan, catalog, source=src, goal=goal, limit=3,
            owned_augments=self.owned_augments, excluded_comps=self.excluded_comps,
            allowed_comps=allowed,
        )
        rec = self.direction_stabilizer.apply(
            raw_rec, source=src, goal=goal, excluded_comps=self.excluded_comps,
            allowed_comps=allowed,
        )
        self.last_direction_result = rec
        self.last_direction_sig = (src, goal, tuple(self.owned_augments), tuple(sorted(self.excluded_comps)),
                                   tuple(sorted(allowed or ())),
                                   tuple(stabilized.get("shop_units") or ()),
                                   tuple(sorted(self.manual_owned_items.items())),
                                   tuple(sorted(self.manual_ignored_items)))
        self.last_board_direction_top = rec["candidates"][0]["id"] if rec["candidates"] else None
        top = rec["candidates"][0]["name"] if rec["candidates"] else "先保留过渡"
        target_name = None
        if self.state.target_comp:
            tc = find_comp(catalog, self.state.target_comp)
            target_name = tc["name"] if tc else None
        self.timeline.record(
            stabilized, catalog=catalog, target_comp=target_name, top_comp=top, owned_augments=self.owned_augments
        )
        if trigger != "image":
            previous_peak = self.match_recorder.peak_stage
            self.match_recorder.observe_scan(
                raw_scan_snapshot,
                stabilized,
                direction_result=rec,
                target_comp=self.state.target_comp,
                target_name=target_name,
                excluded_comps=self.excluded_comps,
                pool_active=bool(allowed),
                source=src,
                goal=goal,
                client_mode=self.game_client,
                season=catalog.season if catalog else None,
                patch=catalog.patch if catalog else None,
            )
            peak = self.match_recorder.peak_stage
            if peak is not None and peak[0] >= 2 and peak != previous_peak:
                self._save_active_match_state()
        self.set_status(f"盘面扫描完成（{elapsed:.0f}ms）· {rec['headline']}（首选：{top}）")
        debug.record("board.scan_completed", trigger=trigger, elapsed_ms=elapsed, stage=stabilized.get("stage"),
                     level=stabilized.get("level"), gold=stabilized.get("gold"), hud_raw=stabilized.get("hud_raw"),
                     aug_raw=stabilized.get("aug_raw") or None,
                     shop=[catalog.name(u) if u else None for u in (stabilized.get("shop_units") or [])],
                     shop_raw=stabilized.get("shop_raw"),
                     traits=len(stabilized.get("traits", [])),
                     equipped=len(stabilized.get("equipped_items", [])),
                     equipped_names=[catalog.name(i) for i in (stabilized.get("equipped_items") or [])],
                     inv_names=[catalog.name(i) for i in (stabilized.get("inventory_items") or [])],
                     top=top)
        self.update_overlay()

    def _build_board_overlay_payload(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            return None
        if not self.last_board_scan and not self.state.target_comp:
            return None
        age = max(0, int(time.monotonic() - self.last_board_scan_time)) if self.last_board_scan else 0
        raw_src = self.quick_lookup.source()
        src = raw_src if raw_src in ("metatft", "academy") else "metatft"
        goal = self.quick_lookup.goal()
        allowed = self._active_allowed_comps(src)
        cur_sig = (src, goal, tuple(self.owned_augments), tuple(sorted(self.excluded_comps)),
                   tuple(sorted(allowed or ())),
                   tuple((self.last_board_scan or {}).get("shop_units") or ()),
                   tuple(sorted(self.manual_owned_items.items())),
                   tuple(sorted(self.manual_ignored_items)))
        dir_override = self.last_direction_result if (self.last_direction_result and self.last_direction_sig == cur_sig) else None
        eff_payload_scan = self._with_manual_overrides(self.last_board_scan or {})
        if self._sticky_smeech_plan is not None:
            eff_payload_scan = dict(eff_payload_scan)
            eff_payload_scan["_sticky_smeech_plan"] = self._sticky_smeech_plan
        payload = build_overlay_payload(
            eff_payload_scan,
            catalog,
            source=src,
            goal=goal,
            target_comp=self.state.target_comp,
            owned_augments=self.owned_augments,
            excluded_comps=self.excluded_comps,
            allowed_comps=allowed,
            library=self.quick_lookup.library,
            age_seconds=age,
            force_list=self.overlay_force_list,
            direction_override=dir_override,
            prefs=self.overlay_prefs,
            last_auto_aug_round=self._last_auto_aug_round,
            pending_aug_pick=self._pending_aug_pick,
            collab_units=self.active_collab_units,
            collab_group_id=self.active_collab_group_id,
            sona_phase_override=self.sona_phase_override,
            smeech_highlight_units=self.smeech_highlight_units,
            smeech_snapshot_units=self.smeech_snapshot_units,
            smeech_manual_unlocked=self.smeech_manual_unlocked,
            sona_track_override=self.sona_track_override,
        )
        sl_now = (payload or {}).get("smeech_live") if isinstance(payload, dict) else None
        if isinstance(sl_now, dict):
            if sl_now.get("unlocked"):
                self._sticky_smeech_plan = None
            elif sl_now.get("sticky_plan"):
                self._sticky_smeech_plan = sl_now["sticky_plan"]
        return payload

    def update_overlay(self):
        if not self.overlay or self.closed:
            return
        index = self.window_picker.currentIndex()
        win_obj = self.windows[index] if 0 <= index < len(self.windows) else None
        raw_active = bool(win_obj and capture.is_foreground(win_obj))
        now_ts = time.monotonic()
        if raw_active or self._is_dragging_overlay():
            self._last_game_active_ts = now_ts
            active = True
        elif self.overlay.visible and self._last_game_active_ts > 0.0:
            # 280ms focus-loss grace period + own-process popup immunity prevents
            # single-frame blink when IME / WeGame / toast / QMenu briefly grabs focus.
            active = (now_ts - self._last_game_active_ts) < 0.28 or self._is_own_overlay_popup_foreground()
        else:
            active = False
        if raw_active and self.overlay_manual_show:
            # Once the game window is in the foreground, hand visibility back to automatic tracking.
            self.overlay_manual_show = False
        hiding_for_capture = bool(self.capture_inflight and self._capture_hidden_overlay)
        should_show = bool((active or self.overlay_manual_show) and self.overlay_enabled and not hiding_for_capture)
        payload = self._build_board_overlay_payload()
        if payload:
            mismatch = None
            if win_obj is not None:
                is_tft_win = capture.is_tft_game_window(win_obj)
                is_jcc_win = capture.is_jcc_game_window(win_obj)
                cur_mode = self._current_client_mode()
                if cur_mode == "jcc" and is_tft_win and not is_jcc_win:
                    mismatch = {
                        "current": "jcc",
                        "detected": "tft",
                        "label": "当前为「铲」模式，但检测到《云顶之弈》窗口",
                        "btn": "切回云顶",
                    }
                elif cur_mode == "tft" and is_jcc_win and not is_tft_win:
                    mismatch = {
                        "current": "tft",
                        "detected": "jcc",
                        "label": "当前为「云」模式，但检测到《金铲铲之战》窗口",
                        "btn": "切回铲铲",
                    }
            payload["client_mismatch"] = mismatch
            self.overlay.update_structured(payload, should_show, catalog=self.ranking_catalog or self.catalog)
            if self.shop_highlight:
                slots = list(payload.get("shop_highlight_slots") or []) if self.shop_highlight_enabled else []
                sona_phase_now = (payload.get("sona_plan") or {}).get("active_phase")
                cur_lv_hl = (self.last_board_scan or {}).get("level")
                suppress_collab_hl = bool(
                    sona_phase_now in ("smeech", "lv9", "lv10")
                    or (isinstance(cur_lv_hl, int) and cur_lv_hl >= 8)
                )
                if self.collab_shop_highlight and self.active_collab_units and self.last_board_scan and not suppress_collab_hl:
                    cat = self.ranking_catalog or self.catalog
                    existing_slots = {s.get("slot") for s in slots}
                    collab_set = set(self.active_collab_units)
                    for idx, uid in enumerate((self.last_board_scan.get("shop_units") or [])[:5]):
                        if uid and uid in collab_set and idx not in existing_slots:
                            slots.append({
                                "slot": idx,
                                "id": uid,
                                "name": f"♪{cat.name(uid)}" if cat else uid,
                                "style": "collab",
                                "tag": "♪ 合奏",
                                "priority": False,
                            })
                allow_smeech_hl_now = (
                    bool(self.overlay_prefs.get("shop_hl_smeech", True))
                    and not self.smeech_manual_unlocked
                    and not (isinstance(cur_lv_hl, int) and cur_lv_hl >= 10)
                )
                if allow_smeech_hl_now and self.smeech_highlight_units and self.last_board_scan:
                    cat = self.ranking_catalog or self.catalog
                    existing_slots = {s.get("slot") for s in slots}
                    now_m_hl = time.monotonic()
                    recent_bought_hl = {
                        uid for uid, ts in (getattr(self, "recent_bought_units", None) or {}).items()
                        if (now_m_hl - float(ts or 0.0)) <= 150.0
                    }
                    sm_set = set(self.smeech_highlight_units) - recent_bought_hl
                    for idx, uid in enumerate((self.last_board_scan.get("shop_units") or [])[:5]):
                        if uid and uid in sm_set and idx not in existing_slots:
                            slots.append({
                                "slot": idx,
                                "id": uid,
                                "name": f"🔓{cat.name(uid)}" if cat else uid,
                                "style": "smeech",
                                "tag": "🔓 史密奇",
                                "priority": False,
                            })
                self.shop_highlight.update_highlights(
                    win_obj.handle if win_obj else None,
                    slots,
                    enabled=self.shop_highlight_enabled or self.collab_shop_highlight or bool(allow_smeech_hl_now and self.smeech_highlight_units),
                    sound=self.shop_sound_enabled,
                    game_active=bool(active and self.overlay_enabled and not hiding_for_capture),
                    calibration=self._effective_calibration(win_obj),
                    client_mode=getattr(self, "game_client", "tft"),
                )
        else:
            cap = self.hotkey_config.get("capture", "F8")
            ql = self.hotkey_config.get("quick_lookup", "F7")
            hint = f"按 {cap} 扫描当前盘面，或在主界面锁定目标阵容 · 按 {ql} 隐藏"
            self.overlay.update(hint, should_show)
            if self.shop_highlight:
                self.shop_highlight.update_highlights(None, [], enabled=False, game_active=False)

    def _sync_overlay_toggle(self, checked):
        self.overlay_toggle.blockSignals(True)
        self.overlay_toggle.setChecked(bool(checked))
        self.overlay_toggle.blockSignals(False)

    def _close_overlay(self):
        self.overlay_enabled = False
        self.overlay_manual_show = False
        self._sync_overlay_toggle(False)
        if self.overlay:
            self.overlay.hide_overlay()
        if self.shop_highlight:
            self.shop_highlight.update_highlights(None, [], enabled=False, game_active=False)
        ql = self.hotkey_config.get("quick_lookup", "F7")
        self.set_status(f"已隐藏小建议悬浮窗，按 {ql} 或点击顶部「小建议悬浮窗」可随时重新打开。")

    def overlay_toggled(self, checked):
        self.overlay_enabled = bool(checked)
        if self.overlay_enabled:
            if not self.overlay:
                self.overlay = self._create_overlay()
            self.overlay_manual_show = True
            ql = self.hotkey_config.get("quick_lookup", "F7")
            self.set_status(f"已显示小建议悬浮窗（按 {ql} 可随时显/隐，切入游戏后自动置顶防闪烁）。")
            self.update_overlay()
        else:
            self.overlay_manual_show = False
            if self.overlay:
                self.overlay.hide_overlay()
            if self.shop_highlight:
                self.shop_highlight.update_highlights(None, [], enabled=False, game_active=False)
            ql = self.hotkey_config.get("quick_lookup", "F7")
            self.set_status(f"已隐藏小建议悬浮窗，按 {ql} 可随时重新显示。")

    def toggle_advice_overlay(self):
        """Toggle the compact in-game advice overlay via F7 / custom hotkey."""
        if not self.overlay:
            self.overlay = self._create_overlay()
        currently_shown = bool(self.overlay_enabled and self.overlay.visible)
        if currently_shown:
            self._close_overlay()
            return
        self.overlay_enabled = True
        self.overlay_manual_show = True
        self._sync_overlay_toggle(True)
        if self.overlay.collapsed:
            self.overlay.toggle_collapsed()
        self.update_overlay()
        ql = self.hotkey_config.get("quick_lookup", "F7")
        self.set_status(f"已呼出小建议悬浮窗（再按 {ql} 隐藏）。")

    def toggle_quick_lookup(self):
        self.toggle_advice_overlay()

    def show_comp_library(self, source="auto", initial_comp=None):
        catalog = self.ranking_catalog or self.catalog
        if not catalog or not initial_comp:
            return
        dlg = QtCompDetailDialog(
            catalog, initial_comp, source=source,
            select_target=self.set_target_comp, get_target=lambda: self.state.target_comp, parent=self,
        )
        dlg.exec()

    def show_augment_helper(self):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            self.set_status("请先加载当前赛季资料。")
            return
        if self.augment_dialog is None or not self.augment_dialog.isVisible():
            self.augment_dialog = QtAugmentHelperDialog(
                catalog, self.state.target_comp,
                on_target=self.set_target_comp,
                on_capture=lambda: self.scan_current_board(trigger="button"),
                on_pick_augment=self.record_owned_augment,
                get_scan=lambda: self.last_board_scan,
                get_owned_augments=lambda: list(self.owned_augments),
                parent=self,
            )
            self.augment_dialog.show()
        else:
            self.augment_dialog.raise_()
            self.augment_dialog.activateWindow()

    def _get_live_board_for_tools(self):
        scan = self.last_board_scan or {}
        from ..overlay_model import _confirmed_unit_stars
        stars_now = _confirmed_unit_stars(scan)
        recap_ids = [
            (u.get("id") if isinstance(u, dict) else str(u or ""))
            for u in (scan.get("recap_units") or ())
        ]
        recap_ids = [u for u in dict.fromkeys(recap_ids) if u]
        if recap_ids:
            return {
                "units": recap_ids,
                "unit_stars": stars_now,
                "source": "recap",
                "has_recap": True,
                "level": scan.get("level"),
                "stage": scan.get("stage"),
            }
        # Secondary verified source: user-confirmed live Smeech snapshot from overlay.
        snap_ids = [u for u in dict.fromkeys(getattr(self, "smeech_snapshot_units", None) or ()) if u]
        if snap_ids:
            return {
                "units": snap_ids,
                "unit_stars": stars_now,
                "source": "snapshot",
                "has_recap": True,
                "level": scan.get("level"),
                "stage": scan.get("stage"),
            }
        # Strict isolation: NEVER guess from trait backtracking or cumulative sold `owned_units` /
        # `match_bought_counts`, which injects champions that are neither on board nor on bench.
        explicit_board = [u for u in dict.fromkeys(scan.get("board_units") or ()) if u]
        if explicit_board:
            return {
                "units": explicit_board,
                "unit_stars": stars_now,
                "source": "board",
                "has_recap": True,
                "level": scan.get("level"),
                "stage": scan.get("stage"),
            }
        return {
            "units": [],
            "unit_stars": stars_now,
            "source": "no_recap" if scan else "empty",
            "has_recap": False,
            "level": scan.get("level"),
            "stage": scan.get("stage"),
        }

    def _get_collab_state(self):
        return {
            "units": list(self.active_collab_units),
            "group_id": self.active_collab_group_id,
            "highlight": bool(self.collab_shop_highlight),
        }

    def _set_collab_highlight(self, units, enabled, group_id=None):
        self.active_collab_units = list(units or [])
        self.active_collab_group_id = group_id
        self.collab_shop_highlight = bool(enabled) and bool(self.active_collab_units)
        self._last_shop_fingerprint = None
        self.update_overlay()
        if self.collab_shop_highlight:
            gid = f"#{group_id} " if group_id else ""
            self.set_status(f"已开启本局 {gid}合奏牌商店穿透高亮（{len(self.active_collab_units)} 张合奏弈子）。")
        else:
            self.set_status("已关闭本局合奏牌商店高亮。")

    def show_s19_tools(self, initial_tab="smeech", *, from_overlay=False):
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            self.set_status("请先加载当前赛季资料。")
            return
        stay_top = bool(from_overlay or (self.overlay is not None and self.overlay.visible and not self.isActiveWindow()))
        if self.s19_tools_dialog is None or not self.s19_tools_dialog.isVisible():
            self.s19_tools_dialog = QtS19ToolsDialog(
                catalog,
                get_live_board=self._get_live_board_for_tools,
                get_collab_state=self._get_collab_state,
                on_set_collab_highlight=self._set_collab_highlight,
                on_activate_sona_plan=self.activate_sona_collab_plan,
                on_set_smeech_highlight=self.set_smeech_highlight_units,
                on_copy_code=self.copy_team_code,
                get_target_comp=lambda: self.state.target_comp,
                on_lock_comp=self.set_overlay_lock_comp,
                initial_tab=initial_tab,
                parent=None if stay_top else self,
            )
            if stay_top:
                self.s19_tools_dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.s19_tools_dialog.show()
            self.s19_tools_dialog.raise_()
            self.s19_tools_dialog.activateWindow()
        else:
            self.s19_tools_dialog.tab_switch.set_value(initial_tab, emit=True)
            if stay_top:
                self.s19_tools_dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                self.s19_tools_dialog.show()
            self.s19_tools_dialog.raise_()
            self.s19_tools_dialog.activateWindow()

    def show_timeline(self):
        QtTimelineDialog(
            self.timeline,
            parent=self,
            app_ref=self,
            history_store=self.match_history,
            client_mode=self.game_client,
        ).exec()
        self._refresh_timeline_badge()

    def show_settings(self):
        self.pause_hotkeys()
        try:
            QtSettingsDialog(self, parent=self).exec()
        finally:
            self.resume_hotkeys()

    def show_calibration(self):
        QtCalibrationDialog(self, parent=self).exec()

    def show_diagnostics(self):
        QtDiagnosticsDialog(self, parent=self).exec()

    def show_welcome_guide(self, force=False):
        if not force and self.overlay_prefs.get("welcome_seen"):
            return
        dlg = QtWelcomeGuideDialog(
            self,
            on_open_calibration=self.show_calibration,
            on_open_pool=self.show_comp_pool,
            parent=self,
        )
        dlg.exec()
        if not self.overlay_prefs.get("welcome_seen"):
            self.overlay_prefs["welcome_seen"] = True
            self._persist_overlay_flags()

    def _maybe_show_welcome(self):
        if self.closed or not self.isVisible() or self.overlay_prefs.get("welcome_seen"):
            return
        self._welcome_dialog = QtWelcomeGuideDialog(
            self,
            on_open_calibration=self.show_calibration,
            on_open_pool=self.show_comp_pool,
            parent=self,
        )
        self._welcome_dialog.finished.connect(self._mark_welcome_seen)
        self._welcome_dialog.show()
        self._welcome_dialog.raise_()

    def _mark_welcome_seen(self):
        if not self.overlay_prefs.get("welcome_seen"):
            self.overlay_prefs["welcome_seen"] = True
            self._persist_overlay_flags()

    def _start_release_check(self):
        if self.closed:
            return
        context = copy_context()

        def run():
            info = check_latest_release()
            if info:
                self.release_check_results.put(info)

        threading.Thread(target=lambda: context.run(run), name="release.check", daemon=True).start()

    def drain_release_check(self):
        try:
            info = self.release_check_results.get_nowait()
        except queue.Empty:
            return
        if self.closed or not isinstance(info, dict):
            return
        tag = info.get("tag") or ""
        if tag:
            self._latest_release_info = dict(info)
            self._latest_release_url = info.get("url") or RELEASES_URL
            self.update_badge_btn.setText(f"★ 新版 {tag}")
            self.update_badge_btn.show()
            debug.record("release.update_available", latest=tag, current=APP_VERSION)

    def open_changelog_dialog(self, *, parent=None):
        if self.closed:
            return
        dlg = QtChangelogDialog(
            on_check_update=lambda: self.open_update_dialog(self._latest_release_info),
            parent=parent or self,
        )
        dlg.exec()

    def open_sponsors_dialog(self, *, parent=None):
        if self.closed:
            return
        dlg = QtSponsorsDialog(parent=parent or self)
        dlg.exec()

    def open_update_dialog(self, release_info=None, *, parent=None):
        if self.closed:
            return
        dlg = QtUpdateDialog(
            release_info=release_info,
            on_apply_and_quit=self._apply_update_and_quit,
            parent=parent or self,
        )
        self._update_dialog = dlg
        dlg.exec()

    def _apply_update_and_quit(self, script_path):
        from ..updater import is_frozen_portable, launch_updater_script
        debug.record("release.apply_update", script=str(script_path))
        launch_updater_script(script_path)
        self.force_quit()
        app_inst = QApplication.instance()
        if app_inst is not None:
            QTimer.singleShot(120, app_inst.quit)
        if is_frozen_portable() and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QTimer.singleShot(450, lambda: os._exit(0))

    def diagnostic_context(self):
        return {
            "state": self.state.to_dict(),
            "owned_augments": list(self.owned_augments),
            "excluded_comps": sorted(self.excluded_comps),
            "timeline_count": len(self.timeline.entries),
            "status": self.status_label.text(),
            "catalog": {k: v for k, v in self.catalog.pack.items() if k != "raw"} if self.catalog else None,
        }

    def _jcc_snapshot_due(self, max_age_hours: float = 6.0) -> bool:
        if time.monotonic() < float(getattr(self, "_jcc_auto_sync_cooldown_until", 0.0) or 0.0):
            return False
        snap = getattr(self, "_jcc_snapshot", None)
        if not isinstance(snap, dict):
            base = self._tft_catalog or self.catalog
            if base is not None:
                snap = load_local_jcc_snapshot(base.season)
                self._jcc_snapshot = snap
        if not isinstance(snap, dict):
            return True
        fetched_at = str(snap.get("fetched_at") or "").strip()
        if not fetched_at:
            return True
        try:
            dt = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
            age_h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
            return age_h >= max_age_hours
        except (ValueError, TypeError):
            return True

    def comp_update_tick(self):
        if self.closed or not self.ranking_catalog or self.comp_update_running:
            return
        if self.game_client == "jcc":
            # JCC mode uses its own snapshot freshness (6h) so the TFT daily updater never loops every 60s.
            if not self.jcc_sync_running and self._jcc_snapshot_due():
                self.sync_jcc_rankings(manual=False)
            return
        self.set_update_status(self.comp_updater.describe(self.ranking_catalog))
        if self.comp_updater.due(self.ranking_catalog):
            self.update_comp_rankings(manual=False)

    def update_comp_rankings(self, manual=False):
        if self.game_client == "jcc":
            self.sync_jcc_rankings(manual=manual)
            return
        if not self.ranking_catalog or self.closed or self.comp_update_running:
            return
        catalog = self.ranking_catalog
        self.comp_update_running = True
        self.set_update_status("正在后台更新公开榜单 · 保留现有资料，不调用模型API…")
        context = copy_context()

        def run():
            try:
                result = self.comp_updater.run(catalog, force=manual)
                self.comp_update_results.put((catalog.snapshot, result, None))
            except Exception as err:
                self.comp_update_results.put((catalog.snapshot, None, str(err)))

        threading.Thread(target=lambda: context.run(run), name="library.daily_update", daemon=True).start()

    def drain_comp_updates(self):
        try:
            prev_snap, result, error = self.comp_update_results.get_nowait()
        except queue.Empty:
            return
        self.comp_update_running = False
        if error:
            self.set_update_status(self.comp_updater.describe(self.ranking_catalog) + " · " + error)
            return
        if not result or result.status != "updated":
            suffix = " · 另一个助手窗口正在更新" if (result and result.status == "locked") else ""
            self.set_update_status(self.comp_updater.describe(self.ranking_catalog) + suffix)
            return
        if not self.ranking_catalog or self.ranking_catalog.snapshot != prev_snap:
            return
        upgraded = self.catalog and (result.catalog.patch != self.catalog.patch or result.catalog.version != self.catalog.version)
        self.ranking_catalog = result.catalog
        if upgraded and not self.busy:
            self.set_catalog(result.catalog)
            self.set_update_status(self.comp_updater.describe(self.ranking_catalog) + f" · 已自动升级至 {result.catalog.patch}")
            return
        sync_src = (result.catalog.pack or {}).get("rankings_sync_source")
        done_msg = " · 已通过国内高速镜像更新至最新榜单" if sync_src == "mirror" else " · 已更新至最新公开榜单"
        self.set_update_status(self.comp_updater.describe(self.ranking_catalog) + done_msg)
        self.quick_lookup.offer_catalog(result.catalog)
        self.quick_lookup_overlay.offer_catalog(result.catalog)

    def _is_dragging_overlay(self) -> bool:
        return bool(getattr(self.overlay, "_dragging", False))

    def drain(self):
        if self._is_dragging_overlay():
            return
        try:
            while True:
                scan, catalog, generation, restore, trigger, error = self.board_scan_results.get_nowait()
                self.board_scan_busy = False
                self._set_busy_bar(False)
                if generation != self.capture_generation or self.closed:
                    continue
                if error:
                    err_msg, _, err_tb = str(error).partition(" || ")
                    if restore:
                        self.showNormal()
                    if trigger != "auto":
                        self.set_status("盘面扫描未完成：" + err_msg)
                    debug.record("board.scan_failed", trigger=trigger, reason=err_msg, tb=err_tb or None)
                elif scan:
                    self._apply_board_scan(scan, catalog, restore, trigger)
        except queue.Empty:
            pass

        if self.hotkey is not None:
            try:
                for _ in range(8):
                    event = self.hotkey.events.get_nowait()
                    if event["event"] == "capture":
                        self.scan_current_board(trigger="hotkey")
                    elif event["event"] == "quick_lookup":
                        self.toggle_advice_overlay()
                    elif event["event"] == "quick_lookup_unavailable":
                        ql = self.hotkey_config.get("quick_lookup", "F7")
                        self.set_status(f"{ql} 不可用，可在「设置」更换快捷键或点击顶部「小建议悬浮窗」。")
            except queue.Empty:
                pass

        self.drain_shop_scan()
        self.drain_aug_reroll_scan()
        self.drain_armory_scan()
        self.drain_comp_updates()
        self.drain_jcc_sync()
        self.drain_rank_sync()
        self.drain_asset_sync()
        self.drain_release_check()
        self.update_overlay()

    def _confirm_aug_pick_from_pillar_icons(self, pillar_patches, catalog):
        """Post-pick visual confirmation: match the newly appeared pedestal icon against the 3 cached modal card icons."""
        if not pillar_patches or not catalog:
            return
        # Case A: Pending unconfirmed augment round -> auto-capture as soon as icon appears on pedestal
        if isinstance(self._pending_aug_pick, dict):
            pend = self._pending_aug_pick
            m_icons = list(pend.get("modal_icons") or [])
            p_choices = list(pend.get("modal_choices") or pend.get("choices") or [])
            exp_slot = int(pend.get("expected_pillar_slot") if pend.get("expected_pillar_slot") is not None else len(self.owned_augments))
            if m_icons and p_choices and len(pillar_patches) > exp_slot:
                hit = match_pillar_icon_to_modal_choices(pillar_patches, m_icons, p_choices, expected_slot=exp_slot)
                if hit is not None:
                    slot_i, cid, sim, margin = hit
                    self._pending_aug_pick = None
                    if cid not in self.owned_augments:
                        self.owned_augments.append(cid)
                        if len(self.owned_augments) > 4:
                            self.owned_augments = self.owned_augments[-4:]
                        self.state.augments = list(self.owned_augments)
                        if getattr(self, "match_recorder", None) is not None:
                            self.match_recorder.sync_owned_augments(self.owned_augments, stage=pend.get("stage"))
                        self._save_active_match_state()
                    self._last_auto_aug_round = {
                        "picked": cid, "choices": p_choices, "stage": pend.get("stage"),
                        "ts": time.monotonic(), "via": "pillar_icon", "modal_icons": [],
                    }
                    debug.record("augment.pillar_icon_confirmed", picked=cid, slot=slot_i, sim=sim, margin=margin)
                    self.set_status(f"已通过海克斯柱子图标确认本轮所选强化符文：{catalog.name(cid)}。")
                    return

        # Case B: Recently auto-captured via hover/click -> verify against actual pedestal icon and auto-correct if mismatched!
        if isinstance(self._last_auto_aug_round, dict):
            rnd = self._last_auto_aug_round
            if rnd.get("via") == "pillar_icon":
                return
            m_icons = list(rnd.get("modal_icons") or [])
            r_choices = list(rnd.get("modal_choices") or rnd.get("choices") or [])
            exp_slot = int(rnd.get("expected_pillar_slot") if rnd.get("expected_pillar_slot") is not None else max(0, len(self.owned_augments) - 1))
            if not m_icons or not r_choices or len(pillar_patches) <= exp_slot:
                return
            if (time.monotonic() - float(rnd.get("ts") or 0.0)) > 90.0:
                rnd["modal_icons"] = []
                return
            hit = match_pillar_icon_to_modal_choices(pillar_patches, m_icons, r_choices, expected_slot=exp_slot)
            if hit is None:
                return
            slot_i, cid, sim, margin = hit
            old_picked = rnd.get("picked")
            if cid == old_picked:
                rnd["via"] = "pillar_icon"
                rnd["modal_icons"] = []
                debug.record("augment.pillar_icon_verified", picked=cid, slot=slot_i, sim=sim, margin=margin)
                return
            if old_picked and old_picked in self.owned_augments and cid not in self.owned_augments:
                idx = self.owned_augments.index(old_picked)
                self.owned_augments[idx] = cid
                self.state.augments = list(self.owned_augments)
                if getattr(self, "match_recorder", None) is not None:
                    self.match_recorder.sync_owned_augments(self.owned_augments, stage=rnd.get("stage"))
                self._save_active_match_state()
                rnd["picked"] = cid
                rnd["via"] = "pillar_icon"
                rnd["modal_icons"] = []
                debug.record(
                    "augment.pillar_icon_corrected",
                    old=old_picked, new=cid, slot=slot_i, sim=sim, margin=margin,
                )
                self.set_status(
                    f"已根据海克斯柱子图标自动校正本轮强化符文：{catalog.name(old_picked)} → {catalog.name(cid)}。"
                )

    def _sync_pillar_augments(self, pillar_augs, catalog, *, in_combat=False):
        """Confirm and merge left-pedestal 2D-matched augments into owned_augments.

        During away-board combat, the left pedestal belongs to the opponent's arena, so new
        unseen augments are never appended while `in_combat=True`, and standard matches cap
        pillar auto-appends at 3 augments unless the augment appeared in a live modal roll.
        """
        if not pillar_augs or not catalog:
            return
        seen_now = set(pillar_augs)
        for old_id in list(self._pillar_confirm_votes):
            if old_id not in seen_now:
                del self._pillar_confirm_votes[old_id]

        def _base_family(aid: str) -> str:
            import re as _re
            return _re.sub(r"(?:PlusPlus|Plus|Prismatic|Gold|Prism|Silver|III|II|I|_)+$", "", str(aid or ""))

        changed = False
        for aid in pillar_augs:
            if not aid or aid in self._user_removed_augments:
                continue
            in_recent_modal = aid in self._recent_modal_choices
            # Never vote/append completely unseen augments during combat (away-board opponent pedestal!).
            if in_combat and not in_recent_modal and aid not in self.owned_augments:
                fam_c = _base_family(aid)
                has_same_fam = any(_base_family(old) == fam_c for old in self.owned_augments)
                if not has_same_fam:
                    continue
            self._pillar_confirm_votes[aid] = self._pillar_confirm_votes.get(aid, 0) + 1
            needed = 1 if in_recent_modal else 2
            if self._pillar_confirm_votes[aid] < needed:
                continue
            if aid in self.owned_augments:
                continue
            fam = _base_family(aid)
            existing_fam_idx = next(
                (i for i, old in enumerate(self.owned_augments) if _base_family(old) == fam),
                None,
            )
            if existing_fam_idx is not None:
                old_id = self.owned_augments[existing_fam_idx]
                # Never let same-icon pillar matching (e.g. Pandora's Items I/II/III share identical icon!)
                # overwrite a tier already confirmed via live modal OCR unless the new tier was also in the modal.
                if old_id in self._recent_modal_choices and not in_recent_modal:
                    continue
                self.owned_augments[existing_fam_idx] = aid
                debug.record("augment.pillar_tier_corrected", old=old_id, new=aid)
                changed = True
            elif (
                isinstance(self._last_auto_aug_round, dict)
                and self._last_auto_aug_round.get("via") == "hover_at_close"
                and any(_base_family(c) == fam for c in (self._last_auto_aug_round.get("choices") or ()))
                and self._last_auto_aug_round.get("picked") in self.owned_augments
                and self._last_auto_aug_round.get("picked") != aid
            ):
                wrong_id = self._last_auto_aug_round["picked"]
                w_idx = self.owned_augments.index(wrong_id)
                self.owned_augments[w_idx] = aid
                self._last_auto_aug_round = {**self._last_auto_aug_round, "picked": aid, "via": "pillar"}
                debug.record("augment.pillar_replaced_hover", old=wrong_id, new=aid, owned=list(self.owned_augments))
                changed = True
            else:
                # Never append a losing sibling from the same 3-choice augment round once a pick is confirmed.
                if (
                    isinstance(self._last_auto_aug_round, dict)
                    and self._last_auto_aug_round.get("via") != "hover_at_close"
                    and self._last_auto_aug_round.get("picked") in self.owned_augments
                    and aid in (self._last_auto_aug_round.get("choices") or ())
                ):
                    continue
                # Standard TFT/JCC augment cap by exact stage round:
                # 1-* -> 0, 2-1..3-1 -> 1, 3-2..4-1 -> 2, 4-2+ -> 3.
                # Prevents full-library pillar fallback or stale modal siblings from injecting a 4th ghost augment.
                st_cur = str((getattr(self, "last_board_scan", None) or {}).get("stage") or "")
                if st_cur.startswith("1-"):
                    st_cap = 0
                elif st_cur.startswith("2-") or st_cur == "3-1":
                    st_cap = 1
                elif st_cur.startswith("3-") or st_cur == "4-1":
                    st_cap = 2
                else:
                    st_cap = 3
                if (not in_combat or in_recent_modal) and len(self.owned_augments) < st_cap:
                    self.owned_augments.append(aid)
                    debug.record("augment.pillar_synced", added=aid, owned=list(self.owned_augments))
                    changed = True
        if changed:
            self._pending_aug_pick = None
            self.state.augments = list(self.owned_augments)
            self._save_active_match_state()
            self.last_direction_sig = None

    def shop_tick(self):
        """Track shop changes for Stage 1 openers, locked comps, collab highlights, and augment hover."""
        if self.closed or self._is_dragging_overlay():
            return
        # Passively track which augment card the cursor hovers over while the 3-augment screen is open.
        if self._active_aug_session is not None:
            idx = self.window_picker.currentIndex()
            win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
            if win_obj and capture.is_foreground(win_obj):
                self._sample_augment_cursor_slot(win_obj)
        if self.shop_scan_busy or self.board_scan_busy or self.busy or not self.overlay_enabled:
            return
        stage = str((self.last_board_scan or {}).get("stage") or "")
        opener_on = bool(self.overlay_prefs.get("opener_enabled", True)) and any(
            self.overlay_prefs.get(k, True) for k in ("opener_pair", "opener_econ", "opener_holder", "opener_frontline")
        )
        want_highlight = bool(
            (self.shop_highlight_enabled and (
                self.state.target_comp
                or (opener_on and stage.startswith("1-"))
                or (self.last_board_direction_top and stage and not stage.startswith("1-"))
            ))
            or self.collab_shop_highlight
        )
        # Keep lightweight fingerprint-gated shop tracking alive throughout Stages 1-3 even before comp lock,
        # so fast early-game purchases update match_bought_counts & armory triggers in 0.3s (zero visual side-effects).
        track_early_shop = bool(
            self.auto_board_scan and (not stage or stage.startswith(("1-", "2-", "3-")))
        )
        if not want_highlight and not track_early_shop:
            return
        catalog = self.ranking_catalog or self.catalog
        if not catalog:
            return
        index = self.window_picker.currentIndex()
        win_obj = self.windows[index] if 0 <= index < len(self.windows) else None
        if not win_obj or not capture.is_foreground(win_obj):
            return

        rect = _client_screen_rect(win_obj.handle)
        if not rect:
            return
        w, h = rect[2:]
        cal = self._effective_calibration(win_obj)
        x, y, sw, sh = shop_strip_rect(0, 0, w, h, cal, client_mode=self.game_client)
        rel_box = (x / w, y / h, (x + sw) / w, min(1., (y + sh) / h))
        try:
            strip_img, client_size = capture.capture_subrect(win_obj, rel_box)
        except Exception:
            return
        if strip_img is None or client_size != (w, h):
            return

        # Per-slot fingerprint across 5 equal slices so buying a single card isn't diluted across all 5 slots.
        fp = np.asarray(strip_img.convert("L").resize((80, 10)), dtype=np.int16)
        # Drag-to-sell dark veil guard: when the user drags a unit over the shop to sell it,
        # all 5 slots collapse into a uniform dark overlay ("出售以获得 X"); hide stale green boxes immediately.
        slot_means = [float(fp[:, i * 16:(i + 1) * 16].mean()) for i in range(5)]
        if max(slot_means) < 58.0 and float(np.percentile(fp, 90)) < 72.0:
            self._last_shop_fingerprint = fp
            if self.shop_highlight is not None:
                self.shop_highlight.update_highlights(None, [], enabled=False, game_active=False)
            return
        if self._last_shop_fingerprint is not None and self._last_shop_fingerprint.shape == fp.shape:
            diff = np.abs(fp - self._last_shop_fingerprint)
            max_slot_diff = max(float(diff[:, i * 16:(i + 1) * 16].mean()) for i in range(5))
            if max_slot_diff < 3.2:
                return
        self._last_shop_fingerprint = fp
        self.shop_scan_busy = True
        generation = self.capture_generation
        scan_meta = (fp, win_obj, rel_box)
        context = copy_context()

        def run():
            try:
                res = self._get_board_scanner(catalog).scan_shop_strip(
                    strip_img, client_size, rel_box, calibration=cal,
                )
                self.shop_scan_results.put((
                    res["shop_units"], res["shop_raw"], "pvp",
                    res["elapsed_ms"], generation, None, res.get("shop_upgrade_ready"),
                    scan_meta,
                ))
            except Exception as err:
                self.shop_scan_results.put((None, None, None, 0.0, generation, str(err), None, None))

        threading.Thread(target=lambda: context.run(run), name="shop.quick_scan", daemon=True).start()

    def _trigger_armory_scan(self):
        if self.closed or self.board_scan_busy or self.busy or not self.auto_board_scan:
            return
        self.last_auto_board_attempt = time.monotonic()
        self.scan_current_board(trigger="auto")

    def drain_shop_scan(self):
        try:
            while True:
                item_tuple = self.shop_scan_results.get_nowait()
                scan_meta = item_tuple[7] if len(item_tuple) >= 8 else None
                if len(item_tuple) >= 7:
                    shop_units, shop_raw, layout, elapsed, generation, error, shop_upgrade_ready = item_tuple[:7]
                else:
                    shop_units, shop_raw, layout, elapsed, generation, error = item_tuple[:6]
                    shop_upgrade_ready = None
                self.shop_scan_busy = False
                if generation != self.capture_generation or self.closed or error or shop_units is None:
                    continue
                # Fast D-roll anti-drift guard: verify the live shop strip hasn't changed while OCR ran.
                # Skip when the scanned shop is already empty (e.g. closed shop / combat / carousel) so moving
                # board pixels behind a closed shop never trigger a 35ms stale-discard spin loop.
                if scan_meta is not None and any(shop_units):
                    scanned_fp, scanned_win, scanned_rel_box = scan_meta
                    try:
                        if scanned_win is not None and capture.is_foreground(scanned_win):
                            live_strip, _ = capture.capture_subrect(scanned_win, scanned_rel_box)
                            if live_strip is not None:
                                live_fp = np.asarray(live_strip.convert("L").resize((80, 10)), dtype=np.int16)
                                if live_fp.shape == scanned_fp.shape:
                                    live_diff = np.abs(live_fp - scanned_fp)
                                    slot_diffs = [float(live_diff[:, i * 16:(i + 1) * 16].mean()) for i in range(5)]
                                    live_max = max(slot_diffs)
                                    changed_slots = sum(1 for d in slot_diffs if d >= 14.0)
                                    # Distinguish genuine D-roll (2+ slots changed >=14) or card purchase (slot blanked >=22)
                                    # from idle JCC 5-cost card shimmer / mouse hover.
                                    if changed_slots >= 2 or live_max >= 22.0:
                                        if self.last_board_scan is not None:
                                            if changed_slots >= 2:
                                                self.last_board_scan["shop_units"] = [None, None, None, None, None]
                                            else:
                                                # Single-slot purchase: immediately clear the blanked slot so no ghost
                                                # green highlight lingers over the empty grey silhouette!
                                                prev_sh = list(self.last_board_scan.get("shop_units") or [None] * 5)
                                                for s_i, s_d in enumerate(slot_diffs):
                                                    if s_d >= 22.0 and s_i < len(prev_sh):
                                                        prev_sh[s_i] = None
                                                self.last_board_scan["shop_units"] = prev_sh
                                            self.update_overlay()
                                        self._last_shop_fingerprint = None
                                        debug.record("shop.stale_frame_discarded", live_max_diff=round(live_max, 2), changed_slots=changed_slots)
                                        QTimer.singleShot(55, self.shop_tick)
                                        continue
                    except Exception:
                        pass
                self.detected_layout = "pvp"
                real_shop_count = sum(1 for u in shop_units if u)
                prev_real_count = 0
                if self.last_board_scan is None:
                    self.last_board_scan = {
                        "stage": None, "level": None, "gold": None,
                        "traits": [], "equipped_items": [], "inventory_items": [],
                        "inventory_components": {}, "recap_units": [],
                        "shop_units": list(shop_units),
                        "layout": "pvp",
                    }
                    self.last_board_scan_time = time.monotonic()
                    changed = True
                else:
                    prev = list(self.last_board_scan.get("shop_units") or [])
                    prev_real_count = sum(1 for u in prev if u)
                    changed = (prev != list(shop_units))
                    self.last_board_scan["shop_units"] = list(shop_units)
                    self.last_board_scan["layout"] = "pvp"
                # Only count real champion shop updates as active D-rolling (never combat VFX / hover / anvil flicker).
                if changed and real_shop_count >= 1:
                    self._last_shop_activity_ts = time.monotonic()
                # Instant Armory exit: once the normal shop (>=3 champions) reappears, close stale armory view immediately!
                if real_shop_count >= 3 and (
                    self.last_board_scan.get("armory_choices") or self.last_board_scan.get("artifact_choices")
                ):
                    self.last_board_scan.pop("armory_choices", None)
                    self.last_board_scan.pop("armory_kind", None)
                    self.last_board_scan.pop("artifact_choices", None)
                    changed = True
                # Instant Armory trigger:
                # 1) Normal shop suddenly vanishes into armory cards / non-champion labels (prev_real_count >= 2 -> 0)
                # 2) Direct Augment -> Armory transition (e.g. picking Radiant Relic / Portable Forge opens a 4/5-choice
                #    armory immediately while prev_real_count was already 0, producing >=2 fresh CJK item labels).
                if (
                    real_shop_count == 0
                    and not self.board_scan_busy
                    and not self.last_board_scan.get("armory_choices")
                ):
                    cjk_labels = sum(
                        1 for t in (shop_raw or ())
                        if isinstance(t, str) and sum("\u4e00" <= ch <= "\u9fff" for ch in t) >= 2
                    )
                    non_empty_raw = sum(
                        1 for t in (shop_raw or ())
                        if isinstance(t, str) and t.strip()
                    )
                    raw_sig = tuple(str(t or "").strip() for t in (shop_raw or ()))
                    prev_raw_sig = getattr(self, "_last_armory_raw_sig", None)
                    from_shop = prev_real_count >= 2
                    from_augment_modal = prev_real_count == 0 and cjk_labels >= 2 and raw_sig != prev_raw_sig
                    now_ts = time.monotonic()
                    if (from_shop or from_augment_modal) and (now_ts - self._last_armory_trigger_ts) >= 1.2:
                        self._last_armory_trigger_ts = now_ts
                        self._last_armory_raw_sig = raw_sig
                        QTimer.singleShot(120, self._trigger_armory_fast_scan)
                self._track_stage1_shop_purchases(self.last_board_scan.get("stage"), shop_units)
                prev_bought = dict(getattr(self, "match_bought_counts", None) or {})
                modal = self.last_board_scan.get("armory_choices") or getattr(self, "_active_aug_session", None)
                stars_changed = False if modal else self._track_match_shop_purchases(shop_units, shop_upgrade_ready)
                self._inject_unit_star_overrides(self.last_board_scan)
                cur_bought = getattr(self, "match_bought_counts", None) or {}
                if stars_changed or cur_bought != prev_bought:
                    changed = True
                    cur_stg = str((self.last_board_scan or {}).get("stage") or "")
                    if not cur_stg or cur_stg.startswith(("1-", "2-", "3-")):
                        self.last_direction_sig = None
                self._record_unlocked_champions({"shop_units": shop_units})
                if self.unlocked_champions:
                    self.last_board_scan["unlocked_units"] = sorted(self.unlocked_champions)
                if self.stage1_bought_counts and str(self.last_board_scan.get("stage") or "").startswith("1-"):
                    self.last_board_scan["stage1_owned_counts"] = dict(self.stage1_bought_counts)
                if changed:
                    cat = self.ranking_catalog or self.catalog
                    debug.record(
                        "shop.quick_scan",
                        elapsed_ms=elapsed,
                        layout=self.detected_layout,
                        shop=[cat.name(u) if (u and cat) else None for u in shop_units],
                        raw=shop_raw,
                    )
        except queue.Empty:
            pass

    def auto_tick(self):
        if self._is_dragging_overlay():
            return
        clock = time.monotonic()
        if not self.closed and clock - self._last_window_refresh >= 3.0:
            idx = self.window_picker.currentIndex()
            win_obj = self.windows[idx] if 0 <= idx < len(self.windows) else None
            if win_obj is not None and not capture.is_alive(win_obj):
                self._saw_lobby_gap = True
            need_refresh = bool(idx < 0 or (win_obj is not None and not capture.is_alive(win_obj)))
            if not need_refresh and win_obj is not None and not capture.is_foreground(win_obj):
                # If another real TFT game window is now in the foreground (or current selection was a non-game window),
                # automatically reattach without forcing the player to open the main window dropdown.
                fg = capture.foreground_handle()
                if fg and fg != win_obj.handle:
                    mode = getattr(self, "game_client", "tft")
                    avail = [w for w in capture.windows(client_mode=mode) if not w.title.startswith(ASSISTANT_TITLES)]
                    if any(w.handle == fg and capture.is_likely_game_window(w, client_mode=mode) for w in avail):
                        need_refresh = True
            if need_refresh:
                self._last_window_refresh = clock
                self.refresh_windows()
        cur_stage = str((self.last_board_scan or {}).get("stage") or "")
        in_artifact_modal = bool(
            (self.last_board_scan or {}).get("armory_choices")
            or (self.last_board_scan or {}).get("artifact_choices")
        )
        in_aug_burst = bool(clock < getattr(self, "_aug_round_burst_until", 0.0))
        if self._active_aug_session is not None:
            # Fast polling while 3-augment modal is open: catches rerolls & modal-close in ~1s instead of 5s!
            has_blank_slot = any(not c for c in (self._active_aug_session.get("choices") or ()))
            scan_interval = 0.75 if has_blank_slot else 1.2
        elif in_artifact_modal or in_aug_burst:
            scan_interval = 1.2
        elif self._empty_scan_streak >= 3:
            scan_interval = 6.5
        elif cur_stage.startswith("1-"):
            scan_interval = 3.0
        else:
            scan_interval = 5.0
        if (self.auto_board_scan and not self.board_scan_busy and not self.busy
                and clock - self.last_auto_board_attempt >= scan_interval):
            # Yield briefly to active D-rolling so 5s scans never stall shop highlights,
            # but NEVER yield during an armory modal, augment burst window, or starve full scans past 6s!
            if (
                self._active_aug_session is None
                and not in_artifact_modal
                and not in_aug_burst
                and (clock - self._last_shop_activity_ts) < 2.0
                and (clock - self.last_board_scan_time) < 6.0
            ):
                return
            self.last_auto_board_attempt = clock
            self.scan_current_board(trigger="auto")

    def _reset_match_progress(self, reason="user_new_match"):
        """Reset per-match state (target comp, owned augments, excluded comps, collab, timeline)."""
        self._archive_current_match(end_reason=reason, status="completed")
        self.match_recorder.reset(
            match_id=_diagnostic_match_id(reason),
            client_mode=self.game_client,
            season=self.catalog.season if self.catalog else None,
            patch=self.catalog.patch if self.catalog else None,
            goal=self.state.comp_goal,
        )
        self.state = GameState(season=self.catalog.season, patch=self.catalog.patch,
                               catalog_snapshot=self.catalog.snapshot) if self.catalog else GameState()
        self.owned_augments = []
        self.worth_wait_unit = None
        self._aug_round_burst_until = 0.0
        self._aug_burst_stage = None
        self.unlocked_champions.clear()
        self.gwen_salvage_encounter = False
        self.excluded_comps.clear()
        self.active_collab_units = []
        self.active_collab_group_id = None
        self.collab_shop_highlight = False
        self.sona_phase_override = None
        self.sona_track_override = None
        self.smeech_highlight_units = []
        self.smeech_snapshot_units = []
        self.smeech_manual_unlocked = False
        self.detected_layout = "pvp"
        self.timeline.clear()
        self.overlay_force_list = False
        self.saved_target = None
        self.save_strategy()
        self.last_board_direction_top = None
        self.last_direction_result = None
        self.last_direction_sig = None
        self.scan_stabilizer.reset()
        self.direction_stabilizer.reset()
        self._match_peak_stage = None
        self._match_peak_level = None
        self.stage1_bought_counts.clear()
        self._prev_stage1_shop = None
        self._stage1_counted_slots.clear()
        self.match_bought_counts.clear()
        self.recent_bought_units.clear()
        self.external_unit_copies.clear()
        self.inferred_unit_stars.clear()
        self.manual_unit_stars.clear()
        self._prev_match_shop = None
        self._prev_match_upgrade_slots = [False] * 5
        self._match_counted_slots.clear()
        self._match_flickered_slots.clear()
        self._match_pending_vanish.clear()
        self.manual_owned_items.clear()
        self.manual_ignored_items.clear()
        self._active_aug_session = None
        self._last_auto_aug_round = None
        self._pending_aug_pick = None
        self._pillar_confirm_votes.clear()
        self._user_removed_augments.clear()
        self._recent_modal_choices.clear()
        self._pvp_confirmed_count = 0
        self._last_shop_activity_ts = 0.0
        self._last_armory_trigger_ts = 0.0
        self._empty_scan_streak = 0
        self._saw_lobby_gap = False
        self._pending_new_match_streak = 0
        self._pending_new_hwnd = False
        self._pending_scout_ts = 0.0
        self._save_active_match_state()
        self.last_augment_comparison = None
        self._last_shop_fingerprint = None
        if self.shop_highlight:
            self.shop_highlight.update_highlights(None, [], enabled=False, game_active=False)
        self.quick_lookup.refresh_target()
        self.quick_lookup_overlay.panel.refresh_target()
        if reason in ("auto_new_match", "new_game_window"):
            self.set_status("检测到新对局开始，已自动解锁上局锁阵并重置本局状态。")

    def new_state(self):
        self.capture_generation += 1
        self._reset_match_progress(reason="user_new_match")
        self.clear_board_scan()
        self.set_status("已开始新对局，已清空上次盘面、海克斯记录、同行排除、复盘时间线与目标阵容。")

    def closeEvent(self, event):
        if (
            self.minimize_to_tray
            and not self._force_quit
            and not self.closed
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        ):
            self._init_system_tray()
            if self._tray_icon is not None and self._tray_icon.isVisible():
                event.ignore()
                self.hide()
                if not self._tray_hint_shown:
                    self._tray_hint_shown = True
                    self._tray_icon.showMessage(
                        "云铲决策助手 · TDE",
                        "已最小化到系统托盘继续后台运行，点击托盘图标可随时恢复，右键可彻底退出。",
                        QSystemTrayIcon.MessageIcon.Information,
                        2800,
                    )
                debug.record("app.minimized_to_tray")
                return

        self.closed = True
        try:
            self._archive_current_match(end_reason="app_close", status="incomplete")
        except Exception:
            pass
        try:
            self._persist_overlay_flags()
        except Exception:
            pass
        self._drain_timer.stop()
        self._auto_timer.stop()
        self._shop_timer.stop()
        self._aug_cursor_timer.stop()
        self._update_timer.stop()
        self.capture_generation += 1
        if self._tray_icon is not None:
            self._tray_icon.hide()
            self._tray_icon.deleteLater()
            self._tray_icon = None
        if self.hotkey is not None:
            self.hotkey.close()
        if self.overlay:
            self.overlay.close_overlay()
        if self.shop_highlight:
            self.shop_highlight.close()
        if self.augment_dialog:
            self.augment_dialog.close()
        if self.s19_tools_dialog:
            self.s19_tools_dialog.close()
        if self._quick_aug_dlg:
            self._quick_aug_dlg.close()
        if self._smeech_snap_dlg:
            self._smeech_snap_dlg.close()
        self.quick_lookup_overlay.deleteLater()
        debug.record("app.closing", state=self.state.to_dict())
        super().closeEvent(event)
        QApplication.quit()


def main(resume=None, auto_capture=False, start_minimized=False):
    guard = SingleInstanceGuard()
    if not guard.acquire():
        activate_existing_window("云铲决策助手")
        recorder = debug.get_log()
        if recorder:
            debug.record("app.duplicate_instance_blocked")
            recorder.close()
        return

    recorder = debug.get_log() or debug.configure(DATA / "logs")
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass
    set_windows_app_id()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(APP_QSS)
    try:
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QToolTip
        tip_pal = QToolTip.palette()
        tip_pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#101622"))
        tip_pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#F5F7FA"))
        QToolTip.setPalette(tip_pal)
    except Exception:
        pass
    window = QtApp(resume=resume, auto_capture=auto_capture)
    if window.minimize_to_tray or window.launch_at_startup or start_minimized:
        window._init_system_tray()
    if start_minimized and window._tray_icon is not None and window._tray_icon.isVisible():
        window.hide()
    else:
        window.show()
    try:
        app.exec()
    finally:
        debug.record("app.stopped")
        recorder.close()
        guard.release()
