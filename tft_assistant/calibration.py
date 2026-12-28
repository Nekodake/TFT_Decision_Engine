"""Multi-resolution HUD / Shop / Augment coordinate calibration store and preview box calculator."""
from __future__ import annotations

import json
from pathlib import Path

from .data import DATA, atomic_json

CALIBRATION_PATH = DATA / "config/calibration.json"
CALIBRATION_JCC_PATH = DATA / "config/calibration_jcc.json"
TOCKERS_SHOP_DX = -0.0341
TOCKERS_HUD_DX = -0.0380

# Centered height-scaled bottom shop & HUD geometry (exact across 16:9, maximized windowed, 16:10, and 21:9).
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


def shop_strip_rect(
    cx: int, cy: int, cw: int, ch: int,
    cfg: dict[str, float] | None = None,
    *, client_mode: str = "tft",
) -> tuple[int, int, int, int]:
    """Return screen rect (x, y, w, h) for the bottom 5-card shop highlight strip."""
    c = sanitize_calibration(cfg) if cfg is not None else load_calibration(client_mode=client_mode)
    g = get_geometry(client_mode)
    center_x = cw / 2.0 + g["shop_center_cx"] * ch + c["shop_dx"] * cw
    strip_w = min(cw, max(100, round(g["shop_strip_w_h"] * ch * c["shop_w_scale"])))
    strip_x = cx + max(0, min(cw - strip_w, round(center_x - strip_w / 2.0)))
    strip_y = cy + round(ch * max(0.0, min(0.95, g["shop_strip_y"] + c["shop_dy"])))
    strip_h = round(ch * g["shop_strip_h"])
    return strip_x, strip_y, strip_w, strip_h


def compute_preview_boxes(
    w: int, h: int, cfg: dict[str, float] | None = None, *, client_mode: str = "tft"
) -> list[dict]:
    """Return labeled pixel rectangles [(x0, y0, x1, y1)] for visual overlay in the calibration wizard."""
    c = sanitize_calibration(cfg) if cfg is not None else load_calibration(client_mode=client_mode)
    g = get_geometry(client_mode)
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

    st_r = g["stage_rect"]
    lv_r = g["level_hrect"]
    gd_r = g["gold_hrect"]
    boxes = [
        {"group": "hud", "label": "阶段", "color": "#5CC8FF", "rect": rect_rel(*st_r)},
        {"group": "hud", "label": "等级", "color": "#F5DC9B",
         "rect": rect_h(lv_r[0] + hud_dx, lv_r[1] + hud_dy, lv_r[2] + hud_dx, lv_r[3] + hud_dy)},
        {"group": "hud", "label": "金币", "color": "#F5DC9B",
         "rect": rect_h(gd_r[0] + hud_dx, gd_r[1] + hud_dy, gd_r[2] + hud_dx, gd_r[3] + hud_dy)},
        {"group": "traits", "label": "左侧羁绊栏", "color": "#C084FC",
         "rect": rect_rel(g["trait_preview_x0_h"] * h / w + trait_dx, g["trait_preview_y0"],
                          g["trait_preview_x1_h"] * h / w + trait_dx, g["trait_preview_y1"])},
    ]

    sx, sy, sw, sh = shop_strip_rect(0, 0, w, h, c, client_mode=client_mode)
    boxes.append({"group": "shop", "label": "商店穿透高亮区 (5格)", "color": "#48C78E", "rect": (sx, sy, sx + sw, sy + sh)})
    step_h = g["shop_step_h"] * shop_sc
    start_cx = g["shop_center_cx"] - (2.0 * step_h + (g["shop_card_w_h"] / 2.0) * shop_sc)
    dx_px = shop_dx * w
    for i in range(5):
        cx0 = start_cx + i * step_h
        x0 = max(0, round(w / 2.0 + cx0 * h + dx_px))
        x1 = min(w, round(w / 2.0 + (cx0 + g["shop_name_w_h"] * shop_sc) * h + dx_px))
        boxes.append({
            "group": "shop_txt", "label": f"店{i + 1}", "color": "#48C78E",
            "rect": (x0, max(0, round((g["shop_name_y0"] + shop_dy) * h)), x1, min(h, round((g["shop_name_y1"] + shop_dy) * h))),
        })

    hw = g["aug_half_w"]
    for idx, cx in enumerate(g["aug_centers"], 1):
        boxes.append({
            "group": "augment", "label": f"海克斯 {idx}", "color": "#F4B860",
            "rect": rect_h(cx - hw, g["aug_y0"] + aug_dy, cx + hw, g["aug_y1"] + aug_dy),
        })
    return boxes
