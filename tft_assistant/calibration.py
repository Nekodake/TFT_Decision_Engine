"""Multi-resolution HUD / Shop / Augment coordinate calibration store and preview box calculator."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from .data import DATA, atomic_json

CALIBRATION_PATH = DATA / "config/calibration.json"
CALIBRATION_JCC_PATH = DATA / "config/calibration_jcc.json"
TOCKERS_SHOP_DX = -0.0341
TOCKERS_HUD_DX = -0.0380

# Centered reference-scaled bottom shop & HUD geometry (exact across 16:9, maximized windowed, 16:10, and 21:9).
SHOP_CENTER_CX = 0.0194
SHOP_STEP_H = 0.1863
SHOP_CARD_W_H = 0.1804
SHOP_NAME_W_H = 0.1320
SHOP_STRIP_W_H = 0.9313

# Per-client geometry tables (TFT PC exact; JCC PC baseline to be locked to exact pixels from JCC PC screenshots).
GEOMETRY_PROFILES: dict[str, dict] = {
    "tft": {
        "shop_center_cx": SHOP_CENTER_CX,
        "shop_step_h": SHOP_STEP_H,
        "shop_card_w_h": SHOP_CARD_W_H,
        "shop_name_w_h": SHOP_NAME_W_H,
        "shop_strip_w_h": SHOP_STRIP_W_H,
        "shop_strip_y": 0.8593,
        "shop_strip_h": 0.1380,
        "shop_name_y0": 0.963,
        "shop_name_y1": 0.994,
        "stage_rect": (0.400, 0.008, 0.440, 0.038),
        "stage_alt_rect": (0.358, 0.008, 0.405, 0.038),
        "stage_s1_rect": (0.426, 0.008, 0.490, 0.038),
        "level_hrect": (-0.665, 0.802, -0.555, 0.854),
        "level_alt_hrect": (-0.610, 0.802, -0.475, 0.854),
        "gold_hrect": (-0.055, 0.802, 0.048, 0.854),
        "trait_x0_h": 0.090,
        "trait_x1_h": 0.206,
        "trait_cnt_x0_h": 0.080,
        "trait_cnt_x1_h": 0.114,
        "trait_y0": 0.2595,
        "trait_step_y": 0.0487,
        "trait_preview_x0_h": 0.094,
        "trait_preview_x1_h": 0.192,
        "trait_preview_y0": 0.248,
        "trait_preview_y1": 0.720,
        "aug_centers": (-0.385, 0.0, 0.385),
        "aug_half_w": 0.155,
        "aug_y0": 0.422,
        "aug_y1": 0.532,
        "aug_up_y0": 0.402,
        "aug_up_y1": 0.484,
        "aug_lo_y0": 0.472,
        "aug_lo_y1": 0.532,
    },
    "jcc": {
        # Pixel-calibrated from real 16:9 Golden Spatula (WeGame jkchess_hd) PC client screenshots.
        "shop_center_cx": 0.1240,
        "shop_step_h": 0.1900,
        "shop_card_w_h": 0.1820,
        "shop_name_w_h": 0.1360,
        "shop_strip_w_h": 0.9420,
        "shop_strip_y": 0.8510,
        "shop_strip_h": 0.1350,
        "shop_name_y0": 0.9540,
        "shop_name_y1": 0.9860,
        "stage_rect": (0.394, 0.034, 0.428, 0.068),
        "stage_alt_rect": (0.365, 0.034, 0.402, 0.068),
        "stage_s1_rect": (0.428, 0.034, 0.462, 0.068),
        "level_hrect": (-0.528, 0.802, -0.460, 0.838),
        "level_alt_hrect": (-0.535, 0.800, -0.440, 0.842),
        "gold_hrect": (0.062, 0.804, 0.138, 0.840),
        "trait_x0_h": 0.138,
        "trait_x1_h": 0.248,
        "trait_cnt_x0_h": 0.134,
        "trait_cnt_x1_h": 0.161,
        "trait_y0": 0.1925,
        "trait_step_y": 0.0548,
        "trait_label_dy": (-0.0180, 0.0105),
        "trait_preview_x0_h": 0.136,
        "trait_preview_x1_h": 0.248,
        "trait_preview_y0": 0.170,
        "trait_preview_y1": 0.620,
        "aug_centers": (-0.388, 0.0, 0.387),
        "aug_half_w": 0.145,
        "aug_y0": 0.426,
        "aug_y1": 0.468,
        "aug_up_y0": 0.422,
        "aug_up_y1": 0.468,
        "aug_lo_y0": 0.430,
        "aug_lo_y1": 0.474,
    },
}


def get_geometry(client_mode: str = "tft") -> dict:
    mode = "jcc" if str(client_mode or "tft").strip().lower() == "jcc" else "tft"
    return GEOMETRY_PROFILES[mode]


def calibration_path_for(client_mode: str = "tft") -> Path:
    mode = "jcc" if str(client_mode or "tft").strip().lower() == "jcc" else "tft"
    return CALIBRATION_JCC_PATH if mode == "jcc" else CALIBRATION_PATH


DEFAULT_CALIBRATION: dict[str, float] = {
    "hud_dx": 0.0,
    "hud_dy": 0.0,
    "shop_dx": 0.0,
    "shop_dy": 0.0,
    "shop_w_scale": 1.0,
    "aug_dy": 0.0,
    "trait_dx": 0.0,
}

_BOUNDS: dict[str, tuple[float, float]] = {
    "hud_dx": (-0.06, 0.06),
    "hud_dy": (-0.05, 0.05),
    "shop_dx": (-0.06, 0.06),
    "shop_dy": (-0.05, 0.05),
    "shop_w_scale": (0.85, 1.15),
    "aug_dy": (-0.06, 0.06),
    "trait_dx": (-0.05, 0.05),
}

_CACHE: dict[str, dict[str, float]] = {}


def sanitize_calibration(raw: dict | None) -> dict[str, float]:
    out = dict(DEFAULT_CALIBRATION)
    if not isinstance(raw, dict):
        return out
    for key, (lo, hi) in _BOUNDS.items():
        val = raw.get(key)
        if isinstance(val, (int, float)):
            out[key] = round(max(lo, min(hi, float(val))), 4)
    return out


def load_calibration(path: Path | str | None = None, *, client_mode: str = "tft") -> dict[str, float]:
    target = Path(path) if path is not None else calibration_path_for(client_mode)
    key = str(target)
    if key in _CACHE:
        return dict(_CACHE[key])
    cfg = dict(DEFAULT_CALIBRATION)
    if target.is_file():
        try:
            cfg = sanitize_calibration(json.loads(target.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    _CACHE[key] = cfg
    return dict(cfg)


def save_calibration(cfg: dict, path: Path | str | None = None, *, client_mode: str = "tft") -> dict[str, float]:
    target = Path(path) if path is not None else calibration_path_for(client_mode)
    clean = sanitize_calibration(cfg)
    atomic_json(target, clean)
    _CACHE[str(target)] = dict(clean)
    return clean


def reset_calibration(path: Path | str | None = None, *, client_mode: str = "tft") -> dict[str, float]:
    return save_calibration(DEFAULT_CALIBRATION, path=path, client_mode=client_mode)


def clear_calibration_cache():
    _CACHE.clear()


def ui_scale(w: int, h: int) -> float:
    """Height of the largest 16:9 reference viewport that fits the client."""
    return min(h, w * 9.0 / 16.0)


def centered_rect(w, h, rect, *, anchor="center", dx=0., dy=0., ratio=1.):
    """X offsets in UI units, Y relative to the top, middle or bottom anchor."""
    s = ui_scale(w, h)
    y = (h - s * ratio) * {"top": 0., "center": .5, "bottom": 1.}[anchor]
    x0, y0, x1, y1 = rect
    # Preserve the legacy order of operations at half-pixel rounding boundaries.
    return (max(0, round(w / 2 + (x0 * ratio + dx) * s)), max(0, round(y + (y0 * ratio + dy) * s)),
            min(w, round(w / 2 + (x1 * ratio + dx) * s)), min(h, round(y + (y1 * ratio + dy) * s)))


def reference_rect(w, h, rect, *, anchor="top", dy=0.):
    """Convert legacy 16:9 fractions (stage and default modal boxes) to UI offsets."""
    x0, y0, x1, y1 = rect
    return centered_rect(w, h, ((x0 - .5) * 16/9, y0, (x1 - .5) * 16/9, y1),
                         anchor=anchor, dy=dy)


def bottom_hud_rect(w, h, rect, cal):
    return centered_rect(w, h, rect, anchor="bottom", dx=cal["hud_dx"], dy=cal["hud_dy"],
                         ratio=cal.get("ui_scale_ratio", 1.))


def shop_label_rects(w, h, g, cal):
    """Shared by full OCR, subrect OCR and the wizard. Legacy shop_dx is in widths."""
    s = ui_scale(w, h)
    sc = cal["shop_w_scale"]
    step = g["shop_step_h"] * sc
    start = g["shop_center_cx"] - (2 * step + g["shop_card_w_h"] / 2 * sc)
    dx = cal["shop_dx"] * w
    ratio = cal.get("ui_scale_ratio", 1.)
    top = h - s * ratio
    y0 = max(0, round(top + (g["shop_name_y0"] * ratio + cal["shop_dy"]) * s))
    y1 = min(h, round(top + (g["shop_name_y1"] * ratio + cal["shop_dy"]) * s))
    for i in range(5):
        left = start + i * step
        yield (max(0, round(w / 2 + left * s + dx)), y0,
               min(w, round(w / 2 + (left + g["shop_name_w_h"] * sc) * s + dx)), y1)


def content_bounds(w, h, cal):
    """Symmetric bars are runtime-only. Ignore them after a window resize."""
    if isinstance(cal, dict) and cal.get("frame_w") == w and cal.get("frame_h") == h:
        x, y = int(cal["margin_x"]), int(cal["margin_y"])
        return x, y, w - x, h - y
    return 0, 0, w, h


def _display_calibration(cfg, client_mode):
    if cfg is None:
        return load_calibration(client_mode=client_mode)
    cal = sanitize_calibration(cfg)
    # Live measurements never become new fields in saved calibration files.
    ratio = cfg.get("ui_scale_ratio") if isinstance(cfg, dict) else None
    if isinstance(ratio, (int, float)) and .85 <= ratio <= 1.15:
        cal["ui_scale_ratio"] = ratio
    return cal


def shop_strip_rect(
    cx: int, cy: int, cw: int, ch: int,
    cfg: dict[str, float] | None = None,
    *, client_mode: str = "tft",
) -> tuple[int, int, int, int]:
    """Return screen rect (x, y, w, h) for the bottom 5-card shop highlight strip."""
    c = _display_calibration(cfg, client_mode)
    left, top, right, bottom = content_bounds(cw, ch, cfg)
    cx, cy, cw, ch = cx + left, cy + top, right - left, bottom - top
    g = get_geometry(client_mode)
    s = ui_scale(cw, ch)
    ratio = c.get("ui_scale_ratio", 1.)
    size = s * ratio
    center_x = cw / 2.0 + g["shop_center_cx"] * s + c["shop_dx"] * cw
    strip_w = min(cw, max(100, round(g["shop_strip_w_h"] * s * c["shop_w_scale"])))
    strip_x = cx + max(0, min(cw - strip_w, round(center_x - strip_w / 2.0)))
    strip_y = cy + round(ch - size + (ratio * g["shop_strip_y"] + c["shop_dy"]) * s)
    strip_h = round(size * g["shop_strip_h"])
    return strip_x, strip_y, strip_w, strip_h


def compute_preview_boxes(
    w: int, h: int, cfg: dict[str, float] | None = None, *, client_mode: str = "tft"
) -> list[dict]:
    """Return labeled pixel rectangles [(x0, y0, x1, y1)] for visual overlay in the calibration wizard."""
    c = _display_calibration(cfg, client_mode)
    g = get_geometry(client_mode)
    left, top, right, bottom = content_bounds(w, h, cfg)
    w, h = right - left, bottom - top
    s = ui_scale(w, h)
    aug_dy, trait_dx = c["aug_dy"], c["trait_dx"]

    st_r = g["stage_rect"]
    lv_r = g["level_hrect"]
    gd_r = g["gold_hrect"]
    boxes = [
        {"group": "hud", "label": "阶段", "color": "#5CC8FF", "rect": reference_rect(w, h, st_r)},
        {"group": "hud", "label": "等级", "color": "#F5DC9B",
         "rect": bottom_hud_rect(w, h, lv_r, c)},
        {"group": "hud", "label": "金币", "color": "#F5DC9B",
         "rect": bottom_hud_rect(w, h, gd_r, c)},
        {"group": "traits", "label": "左侧羁绊栏", "color": "#C084FC",
         "rect": (max(0, round(g["trait_preview_x0_h"] * s + trait_dx * w)), round(g["trait_preview_y0"] * s),
                  min(w, round(g["trait_preview_x1_h"] * s + trait_dx * w)), round(g["trait_preview_y1"] * s))},
    ]

    sx, sy, sw, sh = shop_strip_rect(0, 0, w, h, c, client_mode=client_mode)
    boxes.append({"group": "shop", "label": "商店穿透高亮区 (5格)", "color": "#48C78E", "rect": (sx, sy, sx + sw, sy + sh)})
    for i, rect in enumerate(shop_label_rects(w, h, g, c)):
        boxes.append({
            "group": "shop_txt", "label": f"店{i + 1}", "color": "#48C78E",
            "rect": rect,
        })

    hw = g["aug_half_w"]
    for idx, cx in enumerate(g["aug_centers"], 1):
        boxes.append({
            "group": "augment", "label": f"海克斯 {idx}", "color": "#F4B860",
            "rect": centered_rect(w, h, (cx - hw, g["aug_y0"], cx + hw, g["aug_y1"]), dy=aug_dy),
        })
    if left or top:
        for box in boxes:
            x0, y0, x1, y1 = box["rect"]
            box["rect"] = (left + x0, top + y0, left + x1, top + y1)
    return boxes


def _content_bounds(image):
    """Probe sparse scanlines for matching, near-black opposing margins."""
    w, h = image.size

    def margin(length, lines):
        lit = np.flatnonzero(np.maximum.reduce(lines) > 12)
        if not lit.size:
            return 0
        a, b = int(lit[0]), length - 1 - int(lit[-1])
        return min(a, b) if abs(a - b) <= 2 and 4 <= a <= length * .28 else 0

    xs = [w * i // 8 for i in range(2, 7)]
    ys = [h * i // 8 for i in range(2, 7)]
    x = margin(w, [np.asarray(image.crop((0, y, w, y+1)).convert("L")).ravel() for y in ys])
    y = margin(h, [np.asarray(image.crop((x, 0, x+1, h)).convert("L")).ravel() for x in xs])
    return x, y, w - x, h - y


def _shop_columns(gray, center, step, card_ratio):
    """Score the left and right borders of five equally spaced cards."""
    # The middle band intersects the art even with vertical displacement.
    band = gray[round(len(gray) * .51):round(len(gray) * .79)]
    edges = cv2.absdiff(band[:, 1:], band[:, :-1]).mean(axis=0, dtype=np.float32)
    edges = np.r_[np.float32(0), edges]
    threshold = max(16., 2.7 * float(np.median(edges)))
    maxima = cv2.dilate(edges[None, :], np.ones((1, 3), np.uint8)).ravel()
    peaks = np.flatnonzero((edges >= threshold) & (edges == maxima))
    if len(peaks) < 8:
        return None

    def strongest(target):
        p = peaks[abs(peaks - target) < .65 * step]
        return p[np.argsort(edges[p])[-24:]]

    # Either side may have the stronger border. Generate from both.
    starts, steps = [], []
    for side in (-card_ratio / 2, card_ratio / 2):
        a = strongest(center + (-2 + side) * step)
        b = strongest(center + (2 + side) * step)
        pitch = (b[:, None] - a) / 4.
        valid = (pitch >= .85 * step) & (pitch <= 1.15 * step)
        starts.append((a - (side + card_ratio / 2) * pitch)[valid])
        steps.append(pitch[valid])
    pitch, start = np.concatenate(steps), np.concatenate(starts)
    positions = np.rint(start[:, None] + pitch[:, None] *
                        (np.arange(5)[:, None] + [0, card_ratio]).ravel()).astype(int)
    valid = (positions[:, 0] > 0) & (positions[:, -1] < len(edges))
    positions = positions[valid]
    if not len(positions):
        return None
    radius = max(1, round(step * .012))
    near = cv2.dilate(edges[None, :], np.ones((1, 2 * radius + 1), np.uint8)).ravel()[positions]
    hits = near >= threshold
    # Require repeated pairs across the full strip, not just a few busy cards.
    good = (hits.sum(axis=1) >= 8) & hits.reshape(-1, 5, 2).any(axis=2).all(axis=1)
    if not good.any():
        return None
    score = (np.minimum(near, 55) + .4 * np.minimum(edges[positions], 55)).sum(axis=1)
    best = positions[np.argmax(np.where(good, score, -1))]
    # Refine the pitch using both sides of all five cards.
    offsets = np.arange(-radius, radius + 1)
    values = edges[np.clip(best[:, None] + offsets, 0, len(edges) - 1)]
    measured = best + offsets[values.argmax(axis=1)]
    indices = (np.arange(5)[:, None] + [0, card_ratio]).ravel()
    strong = values.max(axis=1) >= threshold
    x, y = indices[strong], measured[strong]
    pitch = float(np.sum((x-x.mean()) * (y-y.mean())) / np.sum((x-x.mean())**2))
    start = float(np.median(y - pitch*x))
    return start, start + pitch*(4 + card_ratio), pitch


def detect_shop_strip_geometry(image, client_mode="tft", *, detect_margins=True):
    """Measure a PIL frame's five card borders in pixels, without OCR. Fail closed."""
    if image is None or image.width < 640 or image.height < 400:
        return None
    bounds = _content_bounds(image) if detect_margins else (0, 0, *image.size)
    left, top, right, bottom = bounds
    w, h = right - left, bottom - top
    s = ui_scale(w, h)
    if s < 360:
        return None
    g = get_geometry(client_mode)
    center = left + w/2 + s*g["shop_center_cx"]
    x0, x1 = round(center - .69*s), round(center + .69*s)
    y0 = bottom - round(.23*s)
    gray = np.asarray(image.crop((x0, y0, x1, bottom)).convert("L"))
    columns = _shop_columns(gray, center - x0, s*g["shop_step_h"], g["shop_card_w_h"]/g["shop_step_h"])
    if columns is None:
        return None
    a, b, pitch = columns
    observed = pitch / g["shop_step_h"]
    if not .85 <= observed / s <= 1.15 or abs((a+b)/2 + x0 - center) > .08*s:
        return None
    strip = gray[:, round(a):round(b)]
    projection = cv2.absdiff(strip[1:], strip[:-1]).mean(axis=1)
    # Pair horizontal borders using the measured pitch to constrain card height.
    rows = np.flatnonzero(projection > max(14., 1.8 * float(np.median(projection)))) + 1
    expected = observed * g["shop_strip_h"]
    heights = rows[:, None] - rows
    valid = (abs(heights - expected) <= .10*expected) & (rows[:, None] >= len(gray) - .07*s)
    if not valid.any():
        return None
    strengths = projection[rows-1]
    scores = np.minimum(strengths, 80)
    scores = scores[:, None] + scores - 100 * abs(heights/expected - 1)
    end, begin = np.unravel_index(np.argmax(np.where(valid, scores, -np.inf)), scores.shape)
    y, z = int(rows[begin]), int(rows[end])
    # At least three lit interiors; empty frames and drag-to-sell veils can retain borders.
    pad = round(.06 * expected)
    lit = 0
    for i in range(5):
        card = strip[y+pad:z-pad, round((i+.08)*pitch):round((i+.88)*pitch)]
        if cv2.countNonZero(cv2.inRange(card, 90, 255)) >= card.size * .06:
            lit += 1
    if lit < 3:
        return None
    return dict(content_rect=bounds, shop_x0=x0+round(a), shop_x1=x0+round(b),
                shop_y0=y0+y, shop_y1=y0+z, step_x=pitch)


def auto_calibrate_from_frame(image, client_mode="tft", base_cal=None):
    """Return transient adjustments only for a confident, in-bounds shop fit."""
    fit = detect_shop_strip_geometry(image, client_mode)
    if fit is None:
        return None
    left, top, right, bottom = fit["content_rect"]
    w, h = right - left, bottom - top
    g = get_geometry(client_mode)
    s = ui_scale(w, h)
    observed = fit["step_x"] / g["shop_step_h"]
    center = (fit["shop_x0"] + fit["shop_x1"] - left - right) / 2
    ratio = observed / s
    # Ignore small border measurement errors on already calibrated clients.
    if abs(ratio - 1.) < .005:
        observed, ratio = s, 1.
    dx = center - g["shop_center_cx"] * s
    dy = fit["shop_y0"] - (bottom - (1 - g["shop_strip_y"]) * observed)
    dx = 0. if abs(dx) <= 2 else dx
    dy = 0. if abs(dy) <= 2 else dy
    adjustments = dict(shop_dx=dx/w, shop_dy=dy/s, shop_w_scale=ratio,
                       hud_dx=(dx - g["shop_center_cx"]*(observed-s))/s, hud_dy=dy/s)
    if any(not _BOUNDS[k][0] <= v <= _BOUNDS[k][1] for k, v in adjustments.items()):
        return None
    cal = sanitize_calibration({**(base_cal or {}), **adjustments})
    if ratio != 1.:
        cal["ui_scale_ratio"] = cal["shop_w_scale"]
    if left or top:
        cal.update(frame_w=image.width, frame_h=image.height, margin_x=left, margin_y=top)
    return cal
