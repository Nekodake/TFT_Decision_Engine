"""Local 2D icon & tier-color recognition for the left-side augment pedestal strip.

Pure 2D screenshot template matching (zero game memory access). Downloads season-scoped
official DataDragon augment icons and matches the 1-4 square sprites floating above
the left augment pedestal, using glyph color (Silver / Gold / Prismatic) to disambiguate
multi-tier siblings such as Drop / Drop II or Verticality I / II / III.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import re
import time
import urllib.request

import cv2
import numpy as np
from PIL import Image

from .data import DATA, HTTP_HEADERS


def augment_icon_directory(catalog, root=DATA / "assets/augments") -> Path:
    key = json.dumps([catalog.season, catalog.version, catalog.entities.get("augments") or {}], sort_keys=True)
    return Path(root) / hashlib.sha256(key.encode()).hexdigest()[:20]


def fetch_augment_icons(catalog, root=DATA / "assets/augments") -> int:
    """Download and cache season-scoped 64x64 augment icon PNGs from Riot DataDragon."""
    augments = catalog.entities.get("augments") or {}
    if not augments or not re.fullmatch(r"[0-9.]+", str(catalog.version or "")):
        return 0
    folder = augment_icon_directory(catalog, root)
    folder.mkdir(parents=True, exist_ok=True)

    def _fetch_one(pair):
        identifier, entry = pair
        filename = (entry.get("image") or {}).get("full", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.png", filename):
            return False
        path = folder / (hashlib.sha256(identifier.encode()).hexdigest()[:20] + ".png")
        try:
            if path.exists():
                with Image.open(path) as icon:
                    icon.verify()
                return True
            url = f"https://ddragon.leagueoflegends.com/cdn/{catalog.version}/img/tft-augment/{filename}"
            request = urllib.request.Request(url, headers=HTTP_HEADERS)
            with urllib.request.urlopen(request, timeout=15) as response:
                content = response.read(1_000_001)
            with Image.open(io.BytesIO(content)) as icon:
                rgba = icon.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
                bg = Image.new("RGBA", (64, 64), (10, 11, 14, 255))
                bg.alpha_composite(rgba)
                bg.convert("RGB").save(path, "PNG")
            return True
        except (OSError, ValueError):
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        return sum(executor.map(_fetch_one, augments.items()))


def _crop_glyph_square(patch_rgb: np.ndarray, inset_frac: float = 0.0) -> np.ndarray:
    """Optionally inset-crop a square patch (removes DataDragon ~12% transparent border)."""
    h, w = patch_rgb.shape[:2]
    if inset_frac > 0.0 and h >= 16 and w >= 16:
        dy = round(h * inset_frac)
        dx = round(w * inset_frac)
        if h - 2 * dy >= 12 and w - 2 * dx >= 12:
            return patch_rgb[dy:h - dy, dx:w - dx]
    return patch_rgb


def _icon_features(patches_rgb: list[np.ndarray], *, template_inset: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Compute unit-normalized 32x32 luminance and Sobel-edge feature vectors."""
    grays = []
    edges = []
    for patch in patches_rgb:
        sub = _crop_glyph_square(patch, template_inset) if template_inset > 0.0 else patch
        resized = cv2.resize(sub, (32, 32), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(resized, cv2.COLOR_RGB2GRAY).astype(np.float32)
        g_vec = gray.ravel()
        g_vec = g_vec - g_vec.mean()
        g_vec /= max(float(np.linalg.norm(g_vec)), 1e-5)
        grays.append(g_vec)

        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.sqrt(gx * gx + gy * gy).ravel()
        mag = mag - mag.mean()
        mag /= max(float(np.linalg.norm(mag)), 1e-5)
        edges.append(mag)
    return np.stack(grays), np.stack(edges)


def classify_pillar_icon_tier(patch_rgb: np.ndarray) -> tuple[int | None, float]:
    """Classify an augment pedestal icon's tier color: 1=Silver, 2=Gold, 3=Prismatic."""
    if patch_rgb is None or patch_rgb.size == 0:
        return None, 0.0
    h, w = patch_rgb.shape[:2]
    inner = patch_rgb[max(0, h // 10):max(1, h - h // 10), max(0, w // 10):max(1, w - w // 10)]
    if inner.size == 0:
        return None, 0.0
    hsv = cv2.cvtColor(inner, cv2.COLOR_RGB2HSV)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    glyph = val >= 95
    n_glyph = int(glyph.sum())
    if n_glyph < 12:
        return None, 0.0

    # Gold glyphs have strong warm yellow-amber saturation (H in 13..38, S >= 75)
    gold_ratio = float(np.sum(glyph & (sat >= 75) & (hue >= 13) & (hue <= 38))) / n_glyph
    # Prismatic glyphs have cool magenta/violet/cyan tint or pink-purple sheen (H in 82..172)
    prism_ratio = float(np.sum(glyph & (sat >= 38) & (hue >= 82) & (hue <= 172))) / n_glyph
    # Silver glyphs are low-saturation neutral white/grey
    silver_ratio = float(np.sum(glyph & (sat < 48))) / n_glyph

    if gold_ratio >= 0.42:
        return 2, round(min(1.0, gold_ratio), 3)
    if prism_ratio >= 0.16 and gold_ratio < 0.25:
        return 3, round(min(1.0, prism_ratio * 2.0), 3)
    if silver_ratio >= 0.65 and gold_ratio < 0.18:
        return 1, round(min(1.0, silver_ratio), 3)
    # Borderline tie-breaker between Prismatic (white-core + purple-edge) and Silver
    if prism_ratio >= 0.08 and gold_ratio < 0.15:
        return 3, round(min(1.0, prism_ratio * 2.5), 3)
    return None, 0.0


def _validate_strip(roi: np.ndarray, x: int, y: int, bw: int, bh: int, min_side: int, max_side: int, dark_thr: int):
    if not (min_side <= bh <= max_side):
        return None
    aspect = bw / float(bh)
    count = int(round(aspect))
    if count < 1 or count > 4 or abs(aspect - count) > 0.30:
        return None
    patch = roi[y:y + bh, x:x + bw]
    if patch.size == 0:
        return None
    p_max = patch.max(axis=2)
    dark_frac = float(np.mean(p_max < dark_thr + 10))
    bright_frac = float(np.mean(p_max > 110))
    if not (0.25 <= dark_frac <= 0.88 and 0.05 <= bright_frac <= 0.65):
        return None
    slot_w = bw / float(count)
    for i in range(count):
        sx0 = round(i * slot_w)
        sx1 = round((i + 1) * slot_w)
        sp = patch[:, sx0:sx1]
        if sp.size == 0 or float(np.mean(sp.max(axis=2) > 105)) < 0.04:
            return None
    return count, dark_frac, bright_frac


def _locate_jcc_pillar_icons(image: Image.Image) -> list[tuple[tuple[int, int, int, int], np.ndarray]]:
    """Locate 1..4 horizontal dark-navy 2D augment icons floating above Golden Spatula PC's left pedestal."""
    w, h = image.size
    if w < 640 or h < 400 or (w / h) < 1.35:
        return []
    # JCC pedestal bar sits horizontally centered at x ≈ w/2 - 0.313*h, y ≈ 0.2167*h, bh ≈ 0.0326*h
    rx0 = max(0, round(w / 2.0 - 0.420 * h))
    rx1 = min(w, round(w / 2.0 - 0.205 * h))
    ry0 = max(0, round(0.195 * h))
    ry1 = min(h, round(0.270 * h))
    if rx1 <= rx0 + 20 or ry1 <= ry0 + 20:
        return []
    roi = np.asarray(image.crop((rx0, ry0, rx1, ry1)).convert("RGB"))
    if roi.size == 0:
        return []
    r, g, b = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    # JCC uses a uniform dark navy rounded pill backdrop (R<72, G<80, B<118)
    navy = ((r < 72) & (g < 80) & (b < 118)).astype(np.uint8) * 255
    k = max(5, round(h * 0.005) | 1)
    closed = cv2.morphologyEx(navy, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    n_cc, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    min_h = max(14, round(h * 0.025))
    max_h = max(24, round(h * 0.044))
    exp_cx = (w / 2.0 - 0.3132 * h) - rx0
    exp_y = 0.2167 * h - ry0

    best = None
    best_q = -1e9
    for i in range(1, n_cc):
        x, y, bw, bh, area = [int(v) for v in stats[i]]
        if not (min_h <= bh <= max_h):
            continue
        aspect = bw / float(bh)
        count = int(round(aspect))
        if count < 1 or count > 4 or abs(aspect - count) > 0.34:
            continue
        fill = area / float(max(1, bw * bh))
        if fill < 0.70:
            continue
        patch = roi[y:y + bh, x:x + bw]
        bright_frac = float(np.mean(patch.max(axis=2) > 120))
        if not (0.04 <= bright_frac <= 0.72):
            continue
        slot_w = bw / float(count)
        valid_slots = True
        for si in range(count):
            sp = patch[:, round(si * slot_w):round((si + 1) * slot_w)]
            if sp.size == 0 or float(np.mean(sp.max(axis=2) > 115)) < 0.03:
                valid_slots = False
                break
        if not valid_slots:
            continue
        cx = x + bw / 2.0
        dist_pen = abs(cx - exp_cx) / float(max(bh, 1)) + abs(y - exp_y) / float(max(bh, 1))
        if dist_pen > 2.2:
            continue
        q = fill + 0.20 * count - 0.35 * dist_pen
        if q > best_q:
            best_q = q
            best = (x, y, bw, bh, count)
    if best is None:
        return []
    x, y, bw, bh, count = best
    # Center-split count square slots of exact side bh when minor edge protrusion widens bw slightly
    slot_w = bw / float(count)
    results = []
    for i in range(count):
        sx0 = round(i * slot_w)
        sx1 = round((i + 1) * slot_w)
        patch = roi[y:y + bh, x + sx0:x + sx1]
        if patch.shape[0] >= 12 and patch.shape[1] >= 12:
            results.append(((rx0 + x + sx0, ry0 + y, sx1 - sx0, bh), patch))
    return results


def crop_modal_augment_icons(image: Image.Image, *, client_mode: str = "tft") -> list[np.ndarray]:
    """Crop the 3 augment card artwork icons directly from an open 3-choice augment modal."""
    from .calibration import get_geometry

    w, h = image.size
    if w < 640 or h < 400:
        return []
    mode = "jcc" if str(client_mode or "tft").strip().lower() == "jcc" else "tft"
    g = get_geometry(mode)
    centers = g.get("aug_centers") or (-0.388, 0.0, 0.387)
    arr = np.asarray(image.convert("RGB"))
    if mode == "jcc":
        hw = round(0.072 * h)
        y0, y1 = round(0.260 * h), round(0.415 * h)
    else:
        hw = round(0.068 * h)
        y0, y1 = round(0.285 * h), round(0.440 * h)
    y0, y1 = max(0, y0), min(h, y1)
    icons: list[np.ndarray] = []
    for cx_h in centers[:3]:
        cx = w / 2.0 + float(cx_h) * h
        x0 = max(0, round(cx - hw))
        x1 = min(w, round(cx + hw))
        patch = arr[y0:y1, x0:x1]
        icons.append(patch.copy() if patch.size else np.zeros((32, 32, 3), dtype=np.uint8))
    return icons


def _pillar_to_modal_similarity(pillar_rgb: np.ndarray, modal_rgb: np.ndarray) -> float:
    """Multi-scale normalized template correlation between a small pillar icon and a modal card icon."""
    if pillar_rgb is None or modal_rgb is None or pillar_rgb.size == 0 or modal_rgb.size == 0:
        return -1.0
    ph, pw = pillar_rgb.shape[:2]
    if ph < 12 or pw < 12 or modal_rgb.shape[0] < 16 or modal_rgb.shape[1] < 16:
        return -1.0
    trim = max(2, round(min(ph, pw) * 0.10))
    p_inner = pillar_rgb[trim:max(trim + 4, ph - trim), trim:max(trim + 4, pw - trim)]
    m_gray = cv2.cvtColor(cv2.resize(modal_rgb, (64, 64), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY).astype(np.float32)
    p_base = cv2.cvtColor(p_inner, cv2.COLOR_RGB2GRAY).astype(np.float32)
    best = -1.0
    for sz in (34, 38, 42, 46, 50):
        t = cv2.resize(p_base, (sz, sz), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(m_gray, t, cv2.TM_CCOEFF_NORMED)
        val = float(res.max())
        if val > best:
            best = val
    return best


def match_pillar_icon_to_modal_choices(
    pillar_patches: list[np.ndarray],
    modal_icons: list[np.ndarray],
    choices: list[str],
    *,
    expected_slot: int | None = None,
) -> tuple[int, str, float, float] | None:
    """Identify which of the 3 modal choices was picked by visually matching the new pillar icon."""
    if not pillar_patches or not modal_icons or not choices:
        return None
    n = min(len(modal_icons), len(choices))
    if n < 2:
        return None
    # Pick the newly added pillar icon: exact expected_slot when present, else the rightmost icon.
    if expected_slot is not None and 0 <= expected_slot < len(pillar_patches):
        target_patch = pillar_patches[expected_slot]
    else:
        target_patch = pillar_patches[-1]
    scored: list[tuple[float, int, str]] = []
    for idx in range(n):
        cid = choices[idx]
        if not cid:
            continue
        sim = _pillar_to_modal_similarity(target_patch, modal_icons[idx])
        scored.append((sim, idx, cid))
    if not scored:
        return None
    scored.sort(key=lambda r: -r[0])
    best_sim, best_idx, best_cid = scored[0]
    second_sim = scored[1][0] if len(scored) >= 2 else 0.0
    margin = best_sim - second_sim
    if best_sim >= 0.62 and (margin >= 0.09 or (best_sim >= 0.80 and margin >= 0.06)):
        return best_idx, best_cid, round(best_sim, 4), round(margin, 4)
    return None


def locate_pillar_icons(image: Image.Image, *, client_mode: str = "tft") -> list[tuple[tuple[int, int, int, int], np.ndarray]]:
    """Locate 1..4 horizontal 2D augment icons floating above the left pedestal (TFT PC & JCC PC)."""
    if str(client_mode or "tft").strip().lower() == "jcc":
        return _locate_jcc_pillar_icons(image)
    w, h = image.size
    if w < 640 or h < 400 or (w / h) < 1.35:
        return []
    rx0, ry0 = round(w * 0.215), round(h * 0.185)
    rx1, ry1 = round(w * 0.345), round(h * 0.325)
    roi = np.asarray(image.crop((rx0, ry0, rx1, ry1)).convert("RGB"))
    if roi.size == 0:
        return []

    max_ch = roi.max(axis=2)
    k = max(3, round(h * 0.008) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    min_side = max(14, round(h * 0.022))
    max_side = max(24, round(h * 0.048))

    best_strip = None
    best_quality = -1.0

    # Pass 1: Direct dark-box contour detection (sharpest on bright/medium arenas).
    for dark_thr in (34, 46, 58):
        dark = (max_ch < dark_thr).astype(np.uint8) * 255
        closed = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            val = _validate_strip(roi, x, y, bw, bh, min_side, max_side, dark_thr)
            if val is None:
                continue
            count, _, bright_frac = val
            fill_ratio = float(cv2.contourArea(cnt)) / float(max(1, bw * bh))
            if fill_ratio < 0.72:
                continue
            quality = fill_ratio + min(0.5, bright_frac * 2.0) + (0.15 * count) + (0.10 if dark_thr <= 46 else 0.0)
            if quality > best_quality:
                best_quality = quality
                best_strip = (x, y, bw, bh, count)

    # Pass 2: Glyph-guided fallback for dark arenas (e.g. Freljord) where arena shadows touch the black icon bar.
    if best_strip is None:
        glyph = (max_ch > 125).astype(np.uint8) * 255
        # Keep only bright glyph pixels whose local neighborhood has pure-black icon background (< 42).
        near_black = cv2.dilate((max_ch < 42).astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
        g_on_dark = cv2.bitwise_and(glyph, near_black)
        # Bridge adjacent glyphs horizontally across the 1..4 icon strip.
        kw = max(9, round(h * 0.018) | 1)
        kh = max(5, round(h * 0.008) | 1)
        merged = cv2.morphologyEx(g_on_dark, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kw, kh)))
        contours, _ = cv2.findContours(merged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            gx, gy, gbw, gbh = cv2.boundingRect(cnt)
            if gbh < max(8, round(h * 0.014)) or gbh > max_side:
                continue
            # Expand slightly around the glyphs to capture the full square black frame.
            pad = max(2, round(gbh * 0.16))
            x = max(0, gx - pad)
            y = max(0, gy - pad)
            x2 = min(roi.shape[1], gx + gbw + pad)
            y2 = min(roi.shape[0], gy + gbh + pad)
            bw, bh = x2 - x, y2 - y
            val = _validate_strip(roi, x, y, bw, bh, min_side, max_side, 50)
            if val is None:
                continue
            count, dark_frac, bright_frac = val
            quality = 0.75 + dark_frac * 0.4 + min(0.4, bright_frac * 1.5) + (0.15 * count)
            if quality > best_quality:
                best_quality = quality
                best_strip = (x, y, bw, bh, count)

    if best_strip is None:
        return []

    x, y, bw, bh, count = best_strip
    slot_w = bw / float(count)
    results = []
    for i in range(count):
        sx0 = round(i * slot_w)
        sx1 = round((i + 1) * slot_w)
        patch = roi[y:y + bh, x + sx0:x + sx1]
        if patch.shape[0] >= 12 and patch.shape[1] >= 12:
            results.append(((rx0 + x + sx0, ry0 + y, sx1 - sx0, bh), patch))
    return results


class AugmentPillarRecognizer:
    """Fast local 2D template + tier-color recognizer for owned augments on the left pedestal."""

    def __init__(self, catalog, icon_root=DATA / "assets/augments"):
        self.catalog = catalog
        self.icon_root = icon_root
        self.templates: list[dict] = []
        self._gray_mat: np.ndarray | None = None
        self._edge_mat: np.ndarray | None = None
        self._loaded_dir: Path | None = None
        self.reload()

    def reload(self) -> int:
        """Load cached augment icon PNGs into memory."""
        from .lookup import augment_rating

        folder = augment_icon_directory(self.catalog, self.icon_root)
        self._loaded_dir = folder
        self.templates = []
        self._gray_mat = None
        self._edge_mat = None
        if not folder.is_dir():
            return 0
        patches = []
        for aid, entry in (self.catalog.entities.get("augments") or {}).items():
            path = folder / (hashlib.sha256(aid.encode()).hexdigest()[:20] + ".png")
            if not path.is_file():
                continue
            try:
                with Image.open(path) as img:
                    arr = np.asarray(img.convert("RGB"))
            except (OSError, ValueError):
                continue
            rating = augment_rating(self.catalog, aid)
            cat_val = rating.get("category") if isinstance(rating, dict) else None
            self.templates.append({
                "id": aid,
                "name": entry.get("name") or self.catalog.name(aid),
                "category": int(cat_val) if cat_val in (1, 2, 3) else None,
            })
            patches.append(arr)
        if patches:
            # DataDragon augment icons have ~12% transparent outer padding, while in-game pedestal sprites are full-bleed.
            # Precompute two tight inset scales (10% and 14%) for fast, scale-invariant matching!
            g1, e1 = _icon_features(patches, template_inset=0.10)
            g2, e2 = _icon_features(patches, template_inset=0.14)
            self._gray_mats = (g1, g2)
            self._edge_mats = (e1, e2)
            self._gray_mat = g1
            self._edge_mat = e1
        return len(self.templates)

    @property
    def ready(self) -> bool:
        return bool(self.templates and self._gray_mat is not None)

    def match_patch(self, patch_rgb: np.ndarray, *, prefer_ids: set[str] | None = None, stage: str | None = None, slot_idx: int | None = None) -> dict:
        """Match a single cropped pedestal square against all cached augment icons."""
        tier_color, tier_conf = classify_pillar_icon_tier(patch_rgb)
        if not self.ready:
            return {"status": "unready", "id": None, "tier_color": tier_color, "tier_conf": tier_conf}

        # Evaluate small 1px center/inset crop shifts to absorb sub-pixel framing jitter.
        h, w = patch_rgb.shape[:2]
        crops = [patch_rgb]
        if h >= 20 and w >= 20:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    y0 = max(0, 1 + dy)
                    x0 = max(0, 1 + dx)
                    y1 = min(h, h - 1 + dy)
                    x1 = min(w, w - 1 + dx)
                    if y1 - y0 >= 14 and x1 - x0 >= 14:
                        crops.append(patch_rgb[y0:y1, x0:x1])

        g_vecs, e_vecs = _icon_features(crops)
        raw_sim = np.full(len(self.templates), -1.0, dtype=np.float32)
        for g_mat, e_mat in zip(self._gray_mats, self._edge_mats):
            g_sim = (g_vecs @ g_mat.T).max(axis=0)
            e_sim = (e_vecs @ e_mat.T).max(axis=0)
            raw_sim = np.maximum(raw_sim, 0.68 * g_sim + 0.32 * e_sim)

        # Apply tier-color consistency & preference for siblings sharing identical artwork (e.g. Base vs Plus).
        adjusted = raw_sim.copy()
        prefer_set = set(prefer_ids or ())
        stage_major = None
        if stage and "-" in str(stage):
            p0 = str(stage).split("-")[0]
            if p0.isdigit():
                stage_major = int(p0)

        for idx, tmpl in enumerate(self.templates):
            tcat = tmpl["category"]
            if tier_color is not None and tcat is not None:
                if tcat == tier_color:
                    adjusted[idx] += 0.05
                else:
                    adjusted[idx] -= 0.14 if tier_conf >= 0.45 else 0.07
            if tmpl["id"] in prefer_set:
                adjusted[idx] += 0.04
            # Mild disambiguation for identical-art Base vs + / ++ siblings based on pedestal slot (0=2-1, 1=3-2, 2=4-2).
            eff_round = slot_idx if slot_idx is not None else (
                0 if (stage_major is not None and stage_major <= 2) else (
                    1 if stage_major == 3 else (2 if (stage_major is not None and stage_major >= 4) else None)
                )
            )
            if eff_round is not None:
                aid = tmpl["id"]
                is_pp = aid.endswith("PlusPlus")
                is_p = aid.endswith("Plus") and not is_pp
                if eff_round == 0 and (is_p or is_pp):
                    adjusted[idx] -= 0.014
                elif eff_round == 1 and is_p:
                    adjusted[idx] += 0.010
                elif eff_round >= 2 and is_pp:
                    adjusted[idx] += 0.012
                elif eff_round >= 2 and is_p:
                    adjusted[idx] += 0.006

        order = np.argsort(-adjusted)
        best_i = int(order[0])
        best_tmpl = self.templates[best_i]
        best_raw = float(raw_sim[best_i])
        best_adj = float(adjusted[best_i])

        # Compute margin against the best distinct-artwork candidate (ignoring Plus/Base twin with identical icon).
        best_base = re.sub(r"(?:PlusPlus|Plus|Gold|Prism|Silver|III|II|I)$", "", best_tmpl["id"])
        second_distinct_raw = 0.0
        second_distinct_adj = 0.0
        # Visually near-identical silver 3D-die icons on the tiny pedestal (e.g. SlightlyMagicRoll vs ItemGrabBag)
        # require a wider margin so 3D perspective blur never mislabels one as the other.
        _twin_silver_dice = frozenset({"DA_SlightlyMagicRoll", "DA_ItemGrabBag"})
        second_id = None
        for idx in order[1:12]:
            cand_id = self.templates[int(idx)]["id"]
            cand_base = re.sub(r"(?:PlusPlus|Plus|Gold|Prism|Silver|III|II|I)$", "", cand_id)
            if cand_base != best_base:
                second_id = cand_id
                second_distinct_raw = float(raw_sim[int(idx)])
                second_distinct_adj = float(adjusted[int(idx)])
                break

        margin = best_adj - second_distinct_adj
        if best_tmpl["id"] in _twin_silver_dice and (second_id in _twin_silver_dice or best_raw < 0.88):
            accepted = best_raw >= 0.72 and margin >= 0.085
        else:
            accepted = best_raw >= 0.64 and (margin >= 0.055 or (best_raw >= 0.86 and margin >= 0.032))
        return {
            "status": "matched" if accepted else "unconfirmed",
            "id": best_tmpl["id"] if accepted else None,
            "name": best_tmpl["name"] if accepted else None,
            "score": round(best_raw, 4),
            "adj_score": round(best_adj, 4),
            "margin": round(margin, 4),
            "tier_color": tier_color,
            "tier_conf": tier_conf,
            "top_candidates": [
                {"id": self.templates[int(i)]["id"], "name": self.templates[int(i)]["name"],
                 "raw": round(float(raw_sim[int(i)]), 3), "adj": round(float(adjusted[int(i)]), 3),
                 "cat": self.templates[int(i)]["category"]}
                for i in order[:3]
            ],
        }

    def read(self, image: Image.Image, *, prefer_ids: set[str] | None = None, stage: str | None = None, client_mode: str = "tft") -> dict:
        """Scan the left augment pedestal and return matched owned augment IDs, raw patches, and diagnostics."""
        started = time.perf_counter()
        if not self.ready:
            # Lazily pick up icons if background download finished after scanner init.
            if self._loaded_dir and self._loaded_dir.is_dir() and any(self._loaded_dir.glob("*.png")):
                self.reload()
        slots = locate_pillar_icons(image, client_mode=client_mode)
        if not slots:
            return {"count": 0, "augments": [], "slots": [], "patches": [], "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}
        matched_ids = []
        slot_details = []
        patches = []
        for idx, (box, patch) in enumerate(slots):
            patches.append(patch)
            res = self.match_patch(patch, prefer_ids=prefer_ids, stage=stage, slot_idx=idx)
            res["slot"] = idx
            res["bbox"] = list(box)
            slot_details.append(res)
            if res["status"] == "matched" and res["id"]:
                matched_ids.append(res["id"])
        return {
            "count": len(slots),
            "augments": matched_ids,
            "slots": slot_details,
            "patches": patches,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
