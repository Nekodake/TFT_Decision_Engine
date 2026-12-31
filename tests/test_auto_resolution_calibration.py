"""Regression coverage for edge-anchored HUD geometry and transient shop calibration."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from tft_assistant.board_scanner import FastBoardScanner, _reference_view, _text_crops
from tft_assistant.calibration import (
    DEFAULT_CALIBRATION, auto_calibrate_from_frame, compute_preview_boxes,
    detect_shop_strip_geometry, get_geometry, reference_rect, sanitize_calibration,
    shop_strip_rect, ui_scale,
)
from tft_assistant.recap import portrait_rows


SIZES = ((2560, 1359), (2560, 1600), (3440, 1440), (5120, 1440), (1600, 1200))
SAMPLE = Path(os.environ.get("JCC_AUDIT_SAMPLE", Path.home() / (
    ".gemini/antigravity/brain/d457049e-88d1-4ff2-96d2-04adc6a1428b/scratch/audit_1630/sample_1500s.jpg"
)))


def shop_frame(mode, size, scale=1., dx=0, dy=0, count=5):
    w, h = size
    s = min(h, w * 9 / 16) * scale
    g = get_geometry(mode)
    center = w / 2 + g["shop_center_cx"] * s + dx
    step = g["shop_step_h"] * s
    half = g["shop_card_w_h"] * s / 2
    y = round(h - (1 - g["shop_strip_y"]) * s + dy)
    z = y + round(g["shop_strip_h"] * s)
    im = Image.new("RGB", size, "#191a1b")
    draw = ImageDraw.Draw(im)
    for i in range(count):
        cx = center + (i - 2) * step
        a, b = round(cx - half), round(cx + half)
        draw.rectangle((a, y, b-1, z-1), fill=(105, 85, 145), outline="white", width=3)
        draw.rectangle((a+3, z-30, b-4, z-4), fill="#302940")
    return im, center, step, y, z


class HudAnchors(unittest.TestCase):
    def test_original_16_9_pixels(self):
        # Golden preview rectangles from both unmodified client profiles.
        original = {
            ("tft", 1080): [(768, 9, 845, 41), (242, 866, 361, 922), (901, 866, 1012, 922),
                            (102, 268, 207, 778), (478, 928, 1484, 1077), (481, 1040, 624, 1074),
                            (1286, 1040, 1429, 1074), (1208, 456, 1543, 575)],
            ("tft", 1440): [(1024, 12, 1126, 55), (322, 1155, 481, 1230), (1201, 1155, 1349, 1230),
                            (135, 357, 276, 1037), (637, 1237, 1978, 1436), (642, 1387, 832, 1431),
                            (1715, 1387, 1905, 1431), (1611, 608, 2058, 766)],
            ("jcc", 1080): [(756, 37, 822, 73), (390, 866, 463, 905), (1027, 868, 1109, 907),
                            (147, 184, 268, 670), (585, 919, 1602, 1065), (585, 1030, 732, 1065),
                            (1406, 1030, 1553, 1065), (1221, 460, 1535, 505)],
            ("jcc", 1440): [(1009, 49, 1096, 98), (520, 1155, 618, 1207), (1369, 1158, 1479, 1210),
                            (196, 245, 357, 893), (781, 1225, 2137, 1419), (780, 1374, 976, 1420),
                            (1875, 1374, 2071, 1420), (1628, 613, 2046, 674)],
        }
        for (mode, h), expected in original.items():
            boxes = compute_preview_boxes(h * 16 // 9, h, {}, client_mode=mode)
            self.assertEqual([boxes[i]["rect"] for i in (0, 1, 2, 3, 4, 5, 9, 12)], expected)

    def test_legacy_half_pixel_rounding(self):
        cfg = dict.fromkeys(DEFAULT_CALIBRATION, .0032)
        cfg["shop_w_scale"] = 1.
        boxes = compute_preview_boxes(1920, 1080, cfg)
        self.assertEqual([boxes[i]["rect"] for i in (1, 2, 4, 5, 10)], [
            (245, 870, 364, 926), (904, 870, 1015, 926), (484, 931, 1490, 1080),
            (487, 1043, 630, 1077), (377, 459, 712, 578),
        ])

    def test_all_anchors_match_reference_viewport(self):
        for mode in ("jcc", "tft"):
            for w, h in SIZES:
                with self.subTest(mode=mode, size=(w, h)):
                    s = min(h, w * 9 // 16)
                    ref_w = s * 16 // 9
                    self.assertEqual(ui_scale(w, h), s)
                    ref = compute_preview_boxes(ref_w, s, {}, client_mode=mode)
                    boxes = compute_preview_boxes(w, h, {}, client_mode=mode)
                    for i, (base, box) in enumerate(zip(ref, boxes)):
                        dx = 0 if i == 3 else (w - ref_w) / 2
                        dy = 0 if i in (0, 3) else (h - s) / (2 if i >= 10 else 1)
                        for observed, value, shift in zip(box["rect"], base["rect"], (dx, dy, dx, dy)):
                            self.assertAlmostEqual(observed, value + shift, delta=1)
                    for field in ("stage_rect", "stage_alt_rect", "stage_s1_rect"):
                        rect = get_geometry(mode)[field]
                        expected = tuple(round(v*s if i % 2 else w/2+(v-.5)*s*16/9)
                                         for i, v in enumerate(rect))
                        self.assertEqual(reference_rect(w, h, rect), expected)

    def test_full_ocr_crops_follow_preview(self):
        for w, h in SIZES:
            im = Image.new("RGB", (w, h))
            boxes = compute_preview_boxes(w, h, {}, client_mode="jcc")
            draw = ImageDraw.Draw(im)
            for i in (0, 5, 6, 7, 8, 9):
                a, b, c, d = boxes[i]["rect"]
                draw.rectangle((a, b, c-1, d-1), fill=(180+i,)*3)
            with patch("tft_assistant.board_scanner._enhance_shop_label", side_effect=lambda x: x):
                crops = _text_crops(im, DEFAULT_CALIBRATION, False, "jcc")
            for i, field in [(0, "stage")] + [(i+4, f"shop_{i}") for i in range(1, 6)]:
                self.assertTrue(np.all(crops[field] == 180+i), (w, h, field))

    def test_legacy_readers_get_center_and_top_views(self):
        im = Image.new("RGB", (1600, 1200))
        im.putpixel((0, 150), (255, 0, 0))
        self.assertEqual(_reference_view(im).size, (1600, 900))
        self.assertEqual(_reference_view(im).getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(_reference_view(im, anchor="top").getpixel((0, 150)), (255, 0, 0))

    def test_right_recap_panel_and_tabs(self):
        for w, h in SIZES:
            s = min(h, w*9/16)
            im = Image.new("RGB", (w, h))
            draw = ImageDraw.Draw(im)
            for k in range(3):
                x = round(w - (.160 - k*.052)*s)
                draw.rectangle((x, round(.602*s), x+round(.009*s), round(.611*s)), fill="white")
            draw.rectangle((round(w-.182*s), round(.649*s), round(w-.11*s), round(.653*s)), fill="gold")
            x = round(w - .1765*s)
            for i in range(8):
                y = round((.207 + i*.0508)*s)
                draw.rectangle((x, y, x+round(.019*s), y+round(.025*s)), fill="white")
                draw.rectangle((x+round(.05*s), y, x+round(.09*s), y+round(.025*s)), fill="cyan")
            rows, error = portrait_rows(im, "jcc")
            self.assertIsNone(error, (w, h, error))
            self.assertEqual(len(rows), 8)
            self.assertEqual(rows[0][:3], [x, round(.207*s), round(.0385*s)])


class VisualCalibration(unittest.TestCase):
    def test_shift_scale_and_bounded_legacy_settings(self):
        for mode in ("jcc", "tft"):
            for size in SIZES:
                for scale, dx, dy in ((.93, -30, -16), (1.08, 26, -9)):
                    with self.subTest(mode=mode, size=size, scale=scale):
                        im, center, step, y, z = shop_frame(mode, size, scale, dx, dy)
                        fit = detect_shop_strip_geometry(im, mode)
                        self.assertAlmostEqual(fit["step_x"], step, delta=.6)
                        self.assertEqual((fit["shop_y0"], fit["shop_y1"]), (y, z))
                        cal = auto_calibrate_from_frame(im, mode, {"trait_dx": .01})
                        self.assertEqual(cal["trait_dx"], .01)
                        self.assertEqual(set(sanitize_calibration(cal)), set(DEFAULT_CALIBRATION))
                        self.assertAlmostEqual(cal["shop_w_scale"], scale, delta=.003)
                        self.assertAlmostEqual(cal["hud_dx"]*ui_scale(*size), dx, delta=1)
                        self.assertAlmostEqual(cal["hud_dy"]*ui_scale(*size), dy, delta=1)
                        x0, y0, sw, sh = shop_strip_rect(0, 0, *size, cal, client_mode=mode)
                        self.assertAlmostEqual(x0 + sw/2, center, delta=1)
                        self.assertAlmostEqual(y0, y, delta=1)
                        self.assertAlmostEqual(y0 + sh, z, delta=2)

    def test_letterbox_and_pillarbox(self):
        frame, center, _, y, _ = shop_frame("jcc", (1280, 720))
        for mx, my in [(0, 80), (320, 0), (120, 45)]:
            image = Image.new("RGB", (1280 + 2*mx, 720 + 2*my))
            image.paste(frame, (mx, my))
            fit = detect_shop_strip_geometry(image, "jcc")
            self.assertEqual(fit["content_rect"], (mx, my, 1280+mx, 720+my))
            cal = auto_calibrate_from_frame(image, "jcc")
            x, top, width, _ = shop_strip_rect(0, 0, *image.size, cal, client_mode="jcc")
            self.assertAlmostEqual(x + width/2, center+mx, delta=1)
            self.assertEqual(top, y+my)
            boxes = compute_preview_boxes(*image.size, cal, client_mode="jcc")
            self.assertEqual(boxes[4]["rect"][:2], (x, top))

    def test_reject_dark_closed_drag_carousel_and_noise(self):
        size = (1280, 720)
        drag = shop_frame("tft", size)[0].point(lambda v: int(v*.32))
        noise = Image.fromarray(np.random.default_rng(10).integers(0, 256, (720, 1280, 3), dtype=np.uint8))
        carousel = shop_frame("tft", size, dy=-240)[0]
        for im in (drag, noise, carousel, Image.new("RGB", size), shop_frame("tft", size, count=3)[0],
                   shop_frame("tft", size, dx=70)[0], shop_frame("tft", size, scale=.74)[0]):
            self.assertIsNone(auto_calibrate_from_frame(im))

    def test_worker_cache_and_manual_priority(self):
        from tft_assistant.qt_ui import app
        state = SimpleNamespace(_auto_calibrations={}, game_client="tft")
        scan = app.QtApp._frame_calibration
        im = Image.new("RGB", (1280, 720))
        measured = dict(DEFAULT_CALIBRATION, shop_dx=.012)
        with patch.object(app, "load_calibration", return_value=DEFAULT_CALIBRATION) as load, \
             patch.object(app, "auto_calibrate_from_frame", side_effect=[None, measured, None, None]) as detect:
            self.assertEqual(scan(state, im, "tft"), DEFAULT_CALIBRATION)
            self.assertEqual(scan(state, im, "tft"), measured)
            self.assertEqual(scan(state, im, "tft"), measured)
            scan(state, im, "jcc")
            scan(state, Image.new("RGB", (1600, 900)), "tft")
            self.assertEqual(detect.call_count, 4)
            self.assertEqual(list(state._auto_calibrations), [("tft", 1280, 720)])
            window = SimpleNamespace(handle=1)
            with patch.object(app, "_client_screen_rect", side_effect=[(0, 0, 1280, 720), (0, 0, 1600, 900)]):
                self.assertEqual(app.QtApp._effective_calibration(state, window), measured)
                self.assertEqual(app.QtApp._effective_calibration(state, window), DEFAULT_CALIBRATION)
            load.return_value = dict(DEFAULT_CALIBRATION, aug_dy=.03)
            self.assertEqual(scan(state, im, "tft"), load.return_value)
            self.assertEqual(app.QtApp._effective_calibration(state, window), load.return_value)
            self.assertEqual(detect.call_count, 4)


@unittest.skipUnless(SAMPLE.is_file(), "Set JCC_AUDIT_SAMPLE to the 1500s audit screenshot")
class RealJccFrame(unittest.TestCase):
    def test_real_shifted_and_scaled_geometry(self):
        with Image.open(SAMPLE) as source:
            im = source.crop((0, 31, 2560, 1390))
        for ratio in (.92, 1.06):
            shifted = Image.new("RGB", im.size, "#252525")
            shifted.paste(im.resize((round(2560*ratio), round(1359*ratio))),
                          (round(1280*(1-ratio))+25, round(1359*(1-ratio))-16))
            cal = auto_calibrate_from_frame(shifted, "jcc")
            self.assertAlmostEqual(cal["shop_w_scale"], ratio, delta=.005)
            self.assertAlmostEqual(cal["hud_dy"]*1359, -16, delta=2)
            self.assertAlmostEqual(cal["hud_dx"]*1359, 25, delta=6)

    def test_real_scan_and_quick_shop(self):
        from tft_assistant.data import DataStore
        from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot
        with Image.open(SAMPLE) as source:
            im = source.crop((0, 31, 2560, 1390)).convert("RGB")
        base = DataStore().load()
        scanner = FastBoardScanner(apply_jcc_snapshot(base, load_local_jcc_snapshot(base.season)))
        cal = auto_calibrate_from_frame(im, "jcc")
        self.assertIsNotNone(cal)
        # Slot four contains the empty helmet placeholder.
        expected = ["DA_RenataGlasc19", "DA_RenataGlasc19", "DA_Amumu19", None, "DA_19_Ahri"]
        for config in (DEFAULT_CALIBRATION, cal):
            result = scanner.scan(im, calibration=config)
            self.assertEqual((result["stage"], result["level"], result["gold"]), ("4-5", 9, 10))
            self.assertEqual(sum(t["active"] for t in result["traits"]), 9)
            self.assertEqual(len(result["recap_units"]), 8)
            self.assertEqual(result["shop_units"], expected)
            self.assertEqual(scanner.scan_shop_only(im, config)["shop_units"], expected)


class CalibrationDialogAsyncTests(unittest.TestCase):
    def test_live_capture_never_hides_modal_dialog_or_minimizes_parent_and_runs_async(self):
        import time
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.calibration_dialog import QtCalibrationDialog

        qapp = QApplication.instance() or QApplication([])
        fake_win = SimpleNamespace(handle=12345, title="金铲铲之战")
        fake_scanner = SimpleNamespace(
            scan=lambda img, calibration=None: {
                "elapsed_ms": 12.5,
                "stage": "3-2",
                "level": 6,
                "gold": 40,
                "traits": [{"name": "五杀摇滚", "count": 3}],
                "shop_units": ["DA_Gnar19", None, None, None, None],
                "augment_choices": [],
            }
        )
        fake_catalog = SimpleNamespace(name=lambda cid: "纳尔" if cid == "DA_Gnar19" else cid)
        minimized = []
        fake_app = SimpleNamespace(
            game_client="jcc",
            windows=[fake_win],
            window_picker=SimpleNamespace(currentIndex=lambda: 0),
            ranking_catalog=fake_catalog,
            catalog=fake_catalog,
            refresh_windows=lambda: None,
            isVisible=lambda: True,
            showMinimized=lambda: minimized.append(True),
            _get_board_scanner=lambda _cat: fake_scanner,
            update_overlay=lambda: None,
            set_status=lambda _msg: None,
        )
        dlg = QtCalibrationDialog(fake_app)
        self.addCleanup(dlg.close)
        dlg.show()
        qapp.processEvents()

        captured_flags = []
        sample_img = Image.new("RGB", (1920, 1080), "#202530")

        def fake_capture(win_obj, foreground_only=False):
            captured_flags.append(foreground_only)
            return sample_img

        with patch("tft_assistant.qt_ui.calibration_dialog.capture.capture", side_effect=fake_capture):
            dlg._capture_live_game()
            self.assertFalse(minimized)
            self.assertTrue(dlg.isVisible())
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and "3-2" not in dlg.result_label.text():
                qapp.processEvents()
                time.sleep(0.02)

        self.assertEqual(captured_flags, [False])
        self.assertFalse(minimized)
        self.assertIn("3-2", dlg.result_label.text())
        self.assertIn("纳尔", dlg.result_label.text())
        self.assertFalse(dlg._worker_busy)
