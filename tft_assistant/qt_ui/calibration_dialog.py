"""Visual coordinate self-check and multi-resolution calibration wizard."""
from __future__ import annotations

import queue
import threading

from PIL import Image
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout,
    QSlider, QVBoxLayout, QWidget,
)
from .localized import QDialog, QLabel, QPushButton

from .. import capture
from ..calibration import (
    DEFAULT_CALIBRATION,
    compute_preview_boxes,
    load_calibration,
    reset_calibration,
    save_calibration,
)
from .theme import (
    BG_HEX,
    FG_HEX,
    FG_SOFT_HEX,
    GOLD_BRIGHT_HEX,
    GOLD_HEX,
    MUTED_HEX,
    SUCCESS_HEX,
    SURFACE_HEX,
    WARN_HEX,
    app_icon,
    apply_dark_titlebar,
    brand_pixmap,
    qfont,
)
from .widgets import GlassCard, pill_badge


def _pil_to_pixmap(pil_img: Image.Image) -> QPixmap:
    rgba = pil_img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())


class _CalibrationCanvas(QWidget):
    """Displays a game screenshot overlaid with live-updating detection boxes."""

    def __init__(self, parent=None, *, client_mode: str = "tft"):
        super().__init__(parent)
        self._client_mode = "jcc" if client_mode == "jcc" else "tft"
        self._pixmap: QPixmap | None = None
        self._scaled_cache: tuple[int, int, int, QPixmap] | None = None
        self._img_size: tuple[int, int] = (1920, 1080)
        self._cfg: dict[str, float] = dict(DEFAULT_CALIBRATION)
        self.setMinimumSize(640, 380)

    def set_image(self, pil_img: Image.Image):
        self._img_size = pil_img.size
        self._pixmap = _pil_to_pixmap(pil_img)
        self._scaled_cache = None
        self.update()

    def set_calibration(self, cfg: dict[str, float]):
        self._cfg = dict(cfg)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(12, 14, 20))

        iw, ih = self._img_size
        cw, ch = self.width() - 12, self.height() - 12
        if iw <= 0 or ih <= 0 or cw <= 20 or ch <= 20:
            painter.end()
            return

        scale = min(cw / iw, ch / ih)
        dw, dh = iw * scale, ih * scale
        ox = (self.width() - dw) / 2.0
        oy = (self.height() - dh) / 2.0
        target = QRectF(ox, oy, dw, dh)

        if self._pixmap is not None:
            tw, th = max(1, round(dw)), max(1, round(dh))
            cache = self._scaled_cache
            if cache is None or cache[0] != tw or cache[1] != th or cache[2] != id(self._pixmap):
                scaled = self._pixmap.scaled(
                    tw, th,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._scaled_cache = (tw, th, id(self._pixmap), scaled)
            else:
                scaled = cache[3]
            painter.drawPixmap(round(ox), round(oy), scaled)
            painter.fillRect(target, QColor(8, 10, 15, 58))
        else:
            painter.fillRect(target, QColor(20, 24, 34))
            painter.setPen(QPen(QColor(229, 197, 122, 65), 1.0))
            painter.drawRect(target)
            painter.setPen(QColor(MUTED_HEX))
            painter.setFont(qfont(11, False))
            painter.drawText(
                target,
                Qt.AlignmentFlag.AlignCenter,
                "点击上方「截取当前游戏画面」或「加载本地游戏截图」\n即可预览各识别框是否严丝合缝对准你的分辨率",
            )

        boxes = compute_preview_boxes(iw, ih, self._cfg, client_mode=self._client_mode)
        for box in boxes:
            x0, y0, x1, y1 = box["rect"]
            rx = ox + x0 * scale
            ry = oy + y0 * scale
            rw = max(2.0, (x1 - x0) * scale)
            rh = max(2.0, (y1 - y0) * scale)
            col = QColor(box["color"])
            fill = QColor(col.red(), col.green(), col.blue(), 26 if box["group"] != "shop_txt" else 42)
            painter.fillRect(QRectF(rx, ry, rw, rh), fill)
            painter.setPen(QPen(col, 1.8 if box["group"] in ("shop", "hud") else 1.3))
            painter.drawRect(QRectF(rx, ry, rw, rh))

            # Tag label
            if box["group"] != "shop_txt":
                painter.setFont(qfont(8, True))
                lbl_w = max(44, len(box["label"]) * 12 + 10)
                lbl_y = max(oy, ry - 16)
                painter.fillRect(QRectF(rx, lbl_y, lbl_w, 15), QColor(12, 14, 20, 215))
                painter.setPen(col)
                painter.drawText(QRectF(rx + 4, lbl_y, lbl_w - 4, 15), Qt.AlignmentFlag.AlignVCenter, box["label"])
        painter.end()


class QtCalibrationDialog(QDialog):
    """Multi-resolution coordinate self-check and fine-tuning dialog."""

    _SLIDER_SPECS = [
        ("shop_dx", "商店条 左右偏移", -60, 60, 1000.0, "%"),
        ("shop_dy", "商店条 上下偏移", -50, 50, 1000.0, "%"),
        ("shop_w_scale", "商店条 宽度缩放", 85, 115, 100.0, "%"),
        ("hud_dx", "等级/金币 左右偏移", -60, 60, 1000.0, "%"),
        ("hud_dy", "等级/金币 上下偏移", -50, 50, 1000.0, "%"),
        ("aug_dy", "海克斯标题 上下偏移", -60, 60, 1000.0, "%"),
        ("trait_dx", "左侧羁绊 左右偏移", -50, 50, 1000.0, "%"),
    ]

    def __init__(self, app_ref, *, initial_image: Image.Image | None = None, parent=None):
        super().__init__(parent)
        self.app_ref = app_ref
        self.client_mode = getattr(app_ref, "game_client", "tft") if app_ref else "tft"
        self.cfg = load_calibration(client_mode=self.client_mode)
        self._image: Image.Image | None = None
        self._sliders: dict[str, tuple[QSlider, QLabel, float, str]] = {}
        self._worker_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._worker_busy = False
        self._closed = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(45)
        self._poll_timer.timeout.connect(self._drain_worker_events)

        self.setObjectName("CalibrationDialog")
        mode_tag = "金铲铲官方 PC 端" if self.client_mode == "jcc" else "云顶之弈 PC 端"
        self.setWindowTitle(f"画面坐标自检与多分辨率校准（{mode_tag}） · TDE")
        self.setWindowIcon(app_icon())
        self.resize(1120, 720)
        self.setMinimumSize(940, 620)
        self.setStyleSheet(f"QDialog#CalibrationDialog {{ background-color: {BG_HEX}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top bar
        header = QFrame()
        header.setObjectName("CalibHeader")
        header.setStyleSheet(
            f"QFrame#CalibHeader {{ background-color: {SURFACE_HEX}; "
            "border-bottom: 1px solid rgba(229, 197, 122, 0.24); }"
        )
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 10, 18, 10)
        hl.setSpacing(8)

        lp = brand_pixmap(22)
        if lp:
            ic = QLabel()
            ic.setPixmap(lp)
            ic.setFixedSize(22, 22)
            hl.addWidget(ic)
        title = QLabel("画面坐标自检与校准")
        title.setFont(qfont(13, True))
        title.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        hl.addWidget(title)
        hl.addStretch(1)

        self._cap_btn = QPushButton("截取当前游戏画面")
        self._cap_btn.setProperty("variant", "gold")
        self._cap_btn.clicked.connect(self._capture_live_game)
        hl.addWidget(self._cap_btn)

        open_btn = QPushButton("加载本地截图")
        open_btn.clicked.connect(self._load_local_image)
        hl.addWidget(open_btn)

        self._test_btn = QPushButton("运行识别自检")
        self._test_btn.setProperty("variant", "gold")
        self._test_btn.clicked.connect(self.run_self_check)
        hl.addWidget(self._test_btn)

        reset_btn = QPushButton("恢复默认")
        reset_btn.setProperty("variant", "ghost")
        reset_btn.clicked.connect(self._reset_defaults)
        hl.addWidget(reset_btn)

        save_btn = QPushButton("保存并生效")
        save_btn.setProperty("variant", "primary")
        save_btn.clicked.connect(self._save_and_apply)
        hl.addWidget(save_btn)
        root.addWidget(header)

        # Body: left preview canvas + right controls & live self-check report
        body = QHBoxLayout()
        body.setContentsMargins(16, 14, 16, 14)
        body.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)

        legend = QHBoxLayout()
        legend.setSpacing(6)
        for text, col in (
            ("阶段", "#5CC8FF"),
            ("等级/金币", "#F5DC9B"),
            ("左侧羁绊", "#C084FC"),
            ("底部商店5格", "#48C78E"),
            ("海克斯标题", "#F4B860"),
        ):
            legend.addWidget(pill_badge(text, color=col, bg="rgba(255,255,255,0.05)", border=col))
        legend.addStretch(1)
        self.res_label = QLabel("参考比例 16:9")
        self.res_label.setStyleSheet(f"color: {MUTED_HEX}; font-size: 11px;")
        legend.addWidget(self.res_label)
        left_col.addLayout(legend)

        self.canvas = _CalibrationCanvas(client_mode=self.client_mode)
        self.canvas.set_calibration(self.cfg)
        left_col.addWidget(self.canvas, 1)
        body.addLayout(left_col, 7)

        # Right panel
        right_col = QVBoxLayout()
        right_col.setSpacing(10)

        ctrl_card = GlassCard(radius=11, clickable=False)
        cl = QVBoxLayout(ctrl_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(7)
        chdr = QLabel("坐标微调（拖动实时预览对齐）")
        chdr.setFont(qfont(10, True))
        chdr.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        cl.addWidget(chdr)

        for key, label, lo, hi, div, unit in self._SLIDER_SPECS:
            row = QVBoxLayout()
            row.setSpacing(2)
            top = QHBoxLayout()
            nl = QLabel(label)
            nl.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
            top.addWidget(nl)
            top.addStretch(1)
            vl = QLabel("")
            vl.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px; font-weight: 700;")
            top.addWidget(vl)
            row.addLayout(top)

            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(round(self.cfg[key] * div))
            sl.valueChanged.connect(lambda val, k=key: self._on_slider_changed(k, val))
            row.addWidget(sl)
            cl.addLayout(row)
            self._sliders[key] = (sl, vl, div, unit)
            self._update_val_label(key)
        right_col.addWidget(ctrl_card)

        # Self-check result card
        check_card = GlassCard(radius=11, clickable=False)
        kl = QVBoxLayout(check_card)
        kl.setContentsMargins(12, 10, 12, 10)
        kl.setSpacing(6)
        khdr = QLabel("实时识别自检结果")
        khdr.setFont(qfont(10, True))
        khdr.setStyleSheet(f"color: {GOLD_BRIGHT_HEX};")
        kl.addWidget(khdr)

        self.result_label = QLabel("加载或截取一张游戏画面后，点击「运行识别自检」查看各项读数是否精准。")
        self.result_label.setWordWrap(True)
        self.result_label.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
        kl.addWidget(self.result_label)
        right_col.addWidget(check_card, 1)

        self.status_hint = QLabel("")
        self.status_hint.setWordWrap(True)
        self.status_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
        right_col.addWidget(self.status_hint)

        body.addLayout(right_col, 4)
        root.addLayout(body, 1)

        apply_dark_titlebar(self)
        if initial_image is not None:
            self.set_preview_image(initial_image)

    def _update_val_label(self, key: str):
        _, vl, _, unit = self._sliders[key]
        v = self.cfg[key]
        if key == "shop_w_scale":
            vl.setText(f"{round(v * 100)}%")
        else:
            pct = v * 100.0
            vl.setText(f"{pct:+.1f}{unit}")

    def _on_slider_changed(self, key: str, raw_val: int):
        _, _, div, _ = self._sliders[key]
        self.cfg[key] = round(raw_val / div, 4)
        self._update_val_label(key)
        self.canvas.set_calibration(self.cfg)

    def set_preview_image(self, pil_img: Image.Image):
        self._image = pil_img.convert("RGB")
        w, h = self._image.size
        self.res_label.setText(f"当前画面：{w} × {h}  (宽高比 {w / max(1, h):.2f})")
        self.canvas.set_image(self._image)

    def _load_local_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏截图", "", "图片 (*.png *.jpg *.jpeg *.bmp)")
        if not path:
            return
        try:
            with Image.open(path) as im:
                self.set_preview_image(im.copy())
            self.status_hint.setText("已载入截图，点击「运行识别自检」可立即测试当前框位。")
            self.status_hint.setStyleSheet(f"color: {FG_SOFT_HEX}; font-size: 11px;")
        except Exception as err:
            self.status_hint.setText(f"读取图片失败：{err}")
            self.status_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px;")

    def closeEvent(self, event):
        self._closed = True
        self._poll_timer.stop()
        super().closeEvent(event)

    def _set_busy(self, busy: bool, *, cap_text: str = "截取当前游戏画面", test_text: str = "运行识别自检"):
        self._worker_busy = busy
        self._cap_btn.setEnabled(not busy)
        self._test_btn.setEnabled(not busy)
        self._cap_btn.setText(cap_text)
        self._test_btn.setText(test_text)

    def _drain_worker_events(self):
        if self._closed:
            self._poll_timer.stop()
            return
        while True:
            try:
                kind, payload = self._worker_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "capture_ok":
                self.set_preview_image(payload)
                self.status_hint.setText("已抓取当前游戏画面，正在后台运行识别自检…")
                self.status_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
                self._set_busy(False)
                self.run_self_check()
            elif kind == "capture_err":
                self._set_busy(False)
                self.status_hint.setText(f"抓取失败：{payload}（请确保游戏窗口未最小化，或使用「加载本地截图」）")
                self.status_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px;")
            elif kind == "check_ok":
                self._set_busy(False)
                self.result_label.setText(payload)
                self.result_label.setStyleSheet(f"color: {FG_HEX}; font-size: 11.5px;")
                self.status_hint.setText("✓ 识别自检完成。")
                self.status_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
            elif kind == "check_err":
                self._set_busy(False)
                self.result_label.setText(f"自检出错：{payload}")
                self.result_label.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px;")
        if not self._worker_busy and self._worker_queue.empty():
            self._poll_timer.stop()

    def _capture_live_game(self):
        if not self.app_ref or self._worker_busy:
            return
        self.app_ref.refresh_windows()
        idx = self.app_ref.window_picker.currentIndex()
        win_obj = self.app_ref.windows[idx] if 0 <= idx < len(self.app_ref.windows) else None
        if not win_obj:
            game_name = "《金铲铲之战》" if self.client_mode == "jcc" else "《云顶之弈》"
            self.status_hint.setText(f"未检测到{game_name}游戏窗口，请先打开游戏或点击「加载本地截图」。")
            self.status_hint.setStyleSheet(f"color: {WARN_HEX}; font-size: 11px;")
            return
        # Capture asynchronously via PrintWindow without hiding this modal dialog or
        # minimizing its parent window (which causes a Windows Qt6 modal UI freeze).
        self._set_busy(True, cap_text="正在抓取…")
        self.status_hint.setText("正在后台抓取游戏画面，请稍候…")
        self.status_hint.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px;")
        self._poll_timer.start()

        def _worker(target=win_obj):
            try:
                img = capture.capture(target, foreground_only=False)
                self._worker_queue.put(("capture_ok", img))
            except Exception as err:
                self._worker_queue.put(("capture_err", str(err)))

        threading.Thread(target=_worker, name="calib.capture", daemon=True).start()

    def run_self_check(self):
        if self._worker_busy:
            return
        if self._image is None:
            self.result_label.setText("请先「截取当前游戏画面」或「加载本地截图」。")
            return
        catalog = (self.app_ref.ranking_catalog or self.app_ref.catalog) if self.app_ref else None
        if not catalog:
            self.result_label.setText("赛季资料尚未加载，无法运行识别自检。")
            return
        img_copy = self._image.copy()
        cfg_copy = dict(self.cfg)
        self._set_busy(True, test_text="自检中…")
        self.result_label.setText("正在后台运行 OCR 与坐标自检（首次加载模型约需 1~2 秒）…")
        self.result_label.setStyleSheet(f"color: {GOLD_BRIGHT_HEX}; font-size: 11px;")
        self._poll_timer.start()

        def _worker():
            try:
                scanner = self.app_ref._get_board_scanner(catalog)
                scan = scanner.scan(img_copy, calibration=cfg_copy)
                shop_names = [catalog.name(u) if u else "—" for u in (scan.get("shop_units") or [])]
                trait_names = [f"{t['name']}({t['count']})" for t in (scan.get("traits") or [])[:6]]
                augs = [catalog.name(a) for a in (scan.get("augment_choices") or []) if a]
                layout_tag = "金铲铲官方 PC 端" if self.client_mode == "jcc" else "标准排位 / 匹配布局"
                lines = [
                    f"• 画面模式：{layout_tag}   |   耗时：{scan.get('elapsed_ms', 0):.0f} ms",
                    f"• 阶段：{scan.get('stage') or '未读到'}   |   等级：{scan.get('level') if scan.get('level') is not None else '未读到'}   |   金币：{scan.get('gold') if scan.get('gold') is not None else '未读到'}",
                    f"• 左侧羁绊：{'、'.join(trait_names) if trait_names else '未检测到激活羁绊'}",
                    f"• 底部商店：{' / '.join(shop_names)}",
                    f"• 海克斯三选一：{' / '.join(augs) if augs else '当前画面非海克斯选择界面'}",
                ]
                self._worker_queue.put(("check_ok", "\n".join(lines)))
            except Exception as err:
                self._worker_queue.put(("check_err", str(err)))

        threading.Thread(target=_worker, name="calib.check", daemon=True).start()

    def _reset_defaults(self):
        self.cfg = reset_calibration(client_mode=self.client_mode)
        for key, (sl, _, div, _) in self._sliders.items():
            sl.blockSignals(True)
            sl.setValue(round(self.cfg[key] * div))
            sl.blockSignals(False)
            self._update_val_label(key)
        self.canvas.set_calibration(self.cfg)
        self.status_hint.setText("✓ 已恢复默认坐标配置。")
        self.status_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")

    def _save_and_apply(self):
        self.cfg = save_calibration(self.cfg, client_mode=self.client_mode)
        if self.app_ref:
            self.app_ref.update_overlay()
            self.app_ref.set_status("已保存画面坐标校准配置并立即生效。")
        self.status_hint.setText("✓ 坐标校准已保存并立即生效！")
        self.status_hint.setStyleSheet(f"color: {SUCCESS_HEX}; font-size: 11px; font-weight: 700;")
