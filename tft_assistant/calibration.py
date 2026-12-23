"""Multi-resolution HUD / Shop / Augment coordinate calibration store and preview box calculator."""
from __future__ import annotations

import json
from pathlib import Path

from .data import DATA, atomic_json

CALIBRATION_PATH = DATA / "config/calibration.json"
TOCKERS_SHOP_DX = -0.0341
TOCKERS_HUD_DX = -0.0380

# Centered height-scaled bottom shop & HUD geometry (exact across 16:9, maximized windowed, 16:10, and 21:9).
SHOP_CENTER_CX = 0.0194
SHOP_STEP_H = 0.1863
SHOP_CARD_W_H = 0.1804
SHOP_NAME_W_H = 0.1320
SHOP_STRIP_W_H = 0.9313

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


def load_calibration(path: Path | str | None = None) -> dict[str, float]:
    target = Path(path) if path is not None else CALIBRATION_PATH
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


def save_calibration(cfg: dict, path: Path | str | None = None) -> dict[str, float]:
    target = Path(path) if path is not None else CALIBRATION_PATH
    clean = sanitize_calibration(cfg)
    atomic_json(target, clean)
    _CACHE[str(target)] = dict(clean)
    return clean


def reset_calibration(path: Path | str | None = None) -> dict[str, float]:
    return save_calibration(DEFAULT_CALIBRATION, path=path)


def clear_calibration_cache():
    _CACHE.clear()


def shop_strip_rect(cx: int, cy: int, cw: int, ch: int, cfg: dict[str, float] | None = None) -> tuple[int, int, int, int]:
    """Return screen rect (x, y, w, h) for the bottom 5-card shop highlight strip."""
    c = sanitize_calibration(cfg) if cfg is not None else load_calibration()
    # Bottom shop scales with client height around screen center (cx = +0.0125*h, total 5-card span = 0.956*h).
    center_x = cw / 2.0 + SHOP_CENTER_CX * ch + c["shop_dx"] * cw
    strip_w = min(cw, max(100, round(SHOP_STRIP_W_H * ch * c["shop_w_scale"])))
    strip_x = cx + max(0, min(cw - strip_w, round(center_x - strip_w / 2.0)))
    strip_y = cy + round(ch * max(0.0, min(0.95, 0.8593 + c["shop_dy"])))
    strip_h = round(ch * 0.1380)
    return strip_x, strip_y, strip_w, strip_h


def compute_preview_boxes(w: int, h: int, cfg: dict[str, float] | None = None) -> list[dict]:
    """Return labeled pixel rectangles [(x0, y0, x1, y1)] for visual overlay in the calibration wizard."""
    c = sanitize_calibration(cfg) if cfg is not None else load_calibration()
    hud_dx, hud_dy = c["hud_dx"], c["hud_dy"]
    shop_dx, shop_dy, shop_sc = c["shop_dx"], c["shop_dy"], c["shop_w_scale"]
    aug_dy, trait_dx = c["aug_dy"], c["trait_dx"]

    def rect_rel(x0, y0, x1, y1):
        return (max(0, round(x0 * w)), max(0, round(y0 * h)), min(w, round(x1 * w)), min(h, round(y1 * h)))

    def rect_h(cx0, y0, cx1, y1):
        return (
            max(0, round(w / 2 + cx0 * h)),
            max(0, round(y0 * h)),
            min(w, round(w / 2 + cx1 * h)),
            min(h, round(y1 * h)),
        )

    boxes = [
        {"group": "hud", "label": "阶段", "color": "#5CC8FF", "rect": rect_rel(0.400, 0.008, 0.440, 0.038)},
        {"group": "hud", "label": "等级", "color": "#F5DC9B",
         "rect": rect_h(-0.665 + hud_dx, 0.802 + hud_dy, -0.555 + hud_dx, 0.854 + hud_dy)},
        {"group": "hud", "label": "金币", "color": "#F5DC9B",
         "rect": rect_h(-0.055 + hud_dx, 0.802 + hud_dy, 0.048 + hud_dx, 0.854 + hud_dy)},
        {"group": "traits", "label": "左侧羁绊栏", "color": "#C084FC",
         "rect": rect_rel(0.094 * h / w + trait_dx, 0.248, 0.192 * h / w + trait_dx, 0.720)},
    ]

    # Shop highlight strip & 5 card slots (centered h-scaled coordinates)
    sx, sy, sw, sh = shop_strip_rect(0, 0, w, h, c)
    boxes.append({"group": "shop", "label": "商店穿透高亮区 (5格)", "color": "#48C78E", "rect": (sx, sy, sx + sw, sy + sh)})
    step_h = SHOP_STEP_H * shop_sc
    start_cx = SHOP_CENTER_CX - (2.0 * step_h + (SHOP_CARD_W_H / 2.0) * shop_sc)
    dx_px = shop_dx * w
    for i in range(5):
        cx0 = start_cx + i * step_h
        x0 = max(0, round(w / 2.0 + cx0 * h + dx_px))
        x1 = min(w, round(w / 2.0 + (cx0 + SHOP_NAME_W_H * shop_sc) * h + dx_px))
        boxes.append({
            "group": "shop_txt", "label": f"店{i + 1}", "color": "#48C78E",
            "rect": (x0, max(0, round((0.963 + shop_dy) * h)), x1, min(h, round((0.994 + shop_dy) * h))),
        })

    # Augment 3-choice centered title bands
    for idx, cx in enumerate((-0.385, 0.0, 0.385), 1):
        boxes.append({
            "group": "augment", "label": f"海克斯 {idx}", "color": "#F4B860",
            "rect": rect_h(cx - 0.155, 0.422 + aug_dy, cx + 0.155, 0.532 + aug_dy),
        })
    return boxes
