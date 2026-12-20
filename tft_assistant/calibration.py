"""Multi-resolution HUD / Shop / Augment coordinate calibration store and preview box calculator."""
from __future__ import annotations

import json
from pathlib import Path

from .data import DATA, atomic_json

CALIBRATION_PATH = DATA / "config/calibration.json"
TOCKERS_SHOP_DX = -0.0341
TOCKERS_HUD_DX = -0.0380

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
    # Measured pixel-exact 5-card shop span: x in [0.2961, 0.7918] (center 0.5440, step 0.1000),
    # y in [0.8595, 0.9935]. Add ~0.0023 horizontal & ~0.0020 vertical padding for outer glow.
    base_center_x = 0.5440 + c["shop_dx"]
    base_w = 0.5004 * c["shop_w_scale"]
    x0 = max(0.0, min(0.95, base_center_x - base_w / 2.0))
    y0 = max(0.0, min(0.95, 0.8575 + c["shop_dy"]))
    strip_x = cx + round(cw * x0)
    strip_y = cy + round(ch * y0)
    strip_w = round(cw * base_w)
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
         "rect": rect_h(-0.610 + hud_dx, 0.802 + hud_dy, -0.475 + hud_dx, 0.854 + hud_dy)},
        {"group": "hud", "label": "金币", "color": "#F5DC9B",
         "rect": rect_h(0.012 + hud_dx, 0.802 + hud_dy, 0.125 + hud_dx, 0.854 + hud_dy)},
        {"group": "traits", "label": "左侧羁绊栏", "color": "#C084FC",
         "rect": rect_rel(0.094 * h / w + trait_dx, 0.248, 0.192 * h / w + trait_dx, 0.720)},
    ]

    # Shop highlight strip & 5 card slots
    sx, sy, sw, sh = shop_strip_rect(0, 0, w, h, c)
    boxes.append({"group": "shop", "label": "商店穿透高亮区 (5格)", "color": "#48C78E", "rect": (sx, sy, sx + sw, sy + sh)})
    step = 0.1000 * shop_sc
    start_x = 0.5440 + shop_dx - (2.0 * step + 0.0476 * shop_sc)
    for i in range(5):
        x0 = start_x + i * step
        boxes.append({
            "group": "shop_txt", "label": f"店{i + 1}", "color": "#48C78E",
            "rect": rect_rel(x0, 0.965 + shop_dy, x0 + 0.072 * shop_sc, 0.993 + shop_dy),
        })

    # Augment 3-choice centered title bands
    for idx, cx in enumerate((-0.385, 0.0, 0.385), 1):
        boxes.append({
            "group": "augment", "label": f"海克斯 {idx}", "color": "#F4B860",
            "rect": rect_h(cx - 0.155, 0.422 + aug_dy, cx + 0.155, 0.532 + aug_dy),
        })
    return boxes
