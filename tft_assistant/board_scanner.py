"""Local, single-frame TFT HUD, inventory and combat recap reader."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
import os
from pathlib import Path
import re
from threading import Lock
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort
import rapidocr
from rapidocr.ch_ppocr_rec import TextRecInput, TextRecognizer
from rapidocr.utils.parse_parameters import ParseParams

from .augment_ocr import load_regions as load_augment_regions
from .board_directions import recommend_directions
from .calibration import TOCKERS_SHOP_DX, load_calibration
from .data import BUNDLE_ROOT, normalized
from .recap import RecapRecognizer
from .vision import parse_number
from .visual_attributes import ItemIcons, has_enemy_healthbars, is_consumable, scan_inventory, scan_unit_slots

__all__ = ["FastBoardScanner", "recommend_directions"]


def _local_recognizer():
    """Instantiate only Rec. An explicit local path bypasses RapidOCR's downloader."""
    root = Path(rapidocr.__file__).parent
    model = root / "models" / "PP-OCRv6_rec_small.onnx"
    if not model.is_file():
        alt = BUNDLE_ROOT / "rapidocr" / "models" / "PP-OCRv6_rec_small.onnx"
        if alt.is_file():
            model = alt
    if not model.is_file():
        raise FileNotFoundError(f"请先安装 RapidOCR 的本地文字识别模型 {model}")
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(8, os.cpu_count() or 1)
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
    # Pass the local session directly to TextRecognizer. Its PP-OCRv6 model
    # carries its own character dictionary. No detector or classifier is created.
    return TextRecognizer(ParseParams.create({
        "engine_type": rapidocr.EngineType.ONNXRUNTIME, "session": session,
        "lang_type": rapidocr.LangRec.CH, "font_path": None,
        # Limit minimum padding for short HUD strings and fit all HUD + augment slots in one batch.
        "rec_img_shape": [3, 48, 192], "rec_batch_num": 40,
    }, flags={"allow_objects": True}))


def _parse_trait(text, confidence, catalog):
    """Only a number beside the name denotes an active tier, never the progress row."""
    if not text or confidence < .75:
        return None
    name = normalized(text)
    count = 0
    # A trait's own name may start with a digit (e.g. 8比特音乐).
    identifier = catalog.resolve(name, "traits")
    if not identifier:
        prefix = re.match(r"^(10|[1-9])[.、]?", name)
        if prefix:
            count = int(prefix[1])
            name = name[prefix.end():]
        identifier = catalog.resolve(name, "traits") or catalog.match_ocr(name, "traits")
    if not identifier and len(name) >= 4 and confidence >= .85:
        # Allow one wrong or missing glyph only if a single long name fits.
        matches = []
        for key, entry in catalog.entities["traits"].items():
            candidate = normalized(entry["name"])
            if len(candidate) < 4 or abs(len(candidate) - len(name)) > 1:
                continue
            changes = SequenceMatcher(None, name, candidate).get_opcodes()
            errors = sum(max(b-a, d-c) for op, a, b, c, d in changes if op != "equal")
            if errors == 1:
                matches.append(key)
        if len(matches) == 1:
            identifier = matches[0]
    if identifier:
        return {"id": identifier, "name": catalog.name(identifier), "count": count, "active": count > 0}
    return None


def _trim_title_crop(bgr):
    bright = bgr.max(axis=2) > 130
    ys = np.flatnonzero(bright.any(axis=1))
    xs = np.flatnonzero(bright.any(axis=0))
    if ys.size >= 4 and xs.size >= 8:
        pad_y = max(4, round(bgr.shape[0] * .08))
        pad_x = max(6, round(bgr.shape[1] * .03))
        return bgr[max(0, int(ys[0]) - pad_y):min(bgr.shape[0], int(ys[-1]) + pad_y + 1),
                   max(0, int(xs[0]) - pad_x):min(bgr.shape[1], int(xs[-1]) + pad_x + 1)]
    return bgr


def _trim_hud_text(bgr, gold=False):
    """Tightly crop bright HUD digits/level text while ignoring the yellow coin icon."""
    if bgr.size == 0:
        return bgr
    b, g, r = bgr[:, :, 0], bgr[:, :, 1], bgr[:, :, 2]
    # Gold digits are crisp white/cream (high blue channel), whereas the adjacent coin icon is saturated yellow.
    mask = ((b > 145) & (g > 155) & (r > 165)) if gold else ((b > 135) & (g > 135) & (r > 135))
    ys = np.flatnonzero(mask.sum(axis=1) >= 2)
    xs = np.flatnonzero(mask.sum(axis=0) >= 2)
    if ys.size >= 4 and xs.size >= 2:
        pad_y = max(5, round(bgr.shape[0] * .14))
        pad_x = max(7, round(bgr.shape[1] * .06))
        return bgr[max(0, int(ys[0]) - pad_y):min(bgr.shape[0], int(ys[-1]) + pad_y + 1),
                   max(0, int(xs[0]) - pad_x):min(bgr.shape[1], int(xs[-1]) + pad_x + 1)]
    return _trim_title_crop(bgr)


def _parse_hud_number(text, field):
    value = parse_number(text, field)
    if value is not None or field not in ("level", "gold"):
        return value
    cleaned = re.sub(r"\s+", "", text or "")
    if field == "level":
        # Handle partially clipped level + XP strings like "4级4/6" or "人6级"
        lvl_m = re.search(r"(?<!\d)(\d{1,2})[级級]", cleaned)
        if lvl_m:
            v = int(lvl_m[1])
            return v if 1 <= v <= 11 else None
        if "/" in cleaned or "／" in cleaned:
            return None
        cleaned = re.sub(r"等级|等級|级|級|Lv\.?", "", cleaned, flags=re.I)
        cleaned = cleaned.strip("●•○·.,:;|[]()「」-—_")
        return parse_number(cleaned, "level")
    cleaned = re.sub(r"金币|金幣|金", "", cleaned)
    cleaned = cleaned.strip("●•○oO·.,:;|[]()-—_")
    return parse_number(cleaned, "gold")


def _extract_title_line(bgr):
    """Trim an augment title patch and isolate the primary title band (dropping lower description lines)."""
    if bgr.size == 0:
        return bgr
    bright = bgr.max(axis=2) > 140
    row_has = bright.sum(axis=1) >= 4
    if not row_has.any():
        return _trim_title_crop(bgr)
    # Find contiguous vertical runs of bright text rows
    runs = []
    start = None
    for y, flag in enumerate(row_has):
        if flag and start is None:
            start = y
        elif not flag and start is not None:
            if y - start >= 4:
                runs.append((start, y - 1))
            start = None
    if start is not None and len(row_has) - start >= 4:
        runs.append((start, len(row_has) - 1))
    if not runs:
        return _trim_title_crop(bgr)
    # Pick the tallest (or first substantial) text band as the title, ignoring smaller description rows below
    if len(runs) >= 2:
        # Merge two closely spaced title lines (gap <= 6px); otherwise keep the top bold title run
        y0, y1 = runs[0]
        ny0, ny1 = runs[1]
        if ny0 - y1 <= max(5, round(bgr.shape[0] * 0.09)) and (ny1 - ny0) >= round((y1 - y0) * 0.7):
            y1 = ny1
    else:
        y0, y1 = runs[0]
    band = bgr[max(0, y0 - 4):min(bgr.shape[0], y1 + 5), :]
    return _trim_title_crop(band)


def _has_bright_text(bgr):
    if bgr.size == 0:
        return False
    bright = bgr.max(axis=2) > 135
    ys = np.flatnonzero(bright.any(axis=1))
    xs = np.flatnonzero(bright.any(axis=0))
    return ys.size >= 4 and xs.size >= 8


_AUG_ROMAN_MAP = str.maketrans({
    "Ⅰ": "I",
    "Ⅱ": "II",
    "Ⅲ": "III",
    "Ⅳ": "IV",
    "＋": "+",
    "!": "！",
})


def _resolve_augment_ocr_detailed(text, score, catalog):
    """Resolve an augment title OCR reading, returning (augment_id, match_quality).

    match_quality: 3 = exact punctuation/tier match, 2 = normalized catalog.resolve, 1 = fuzzy match.
    """
    if not text or (score or 0) < 0.65:
        return None, 0
    raw = str(text).strip().translate(_AUG_ROMAN_MAP)
    if not raw:
        return None, 0

    # Build candidate variants preserving tier suffixes (II/III/+/！) before stripping punctuation.
    # Also strip stray single leading digit artifacts from bright speaker icons (e.g. '1星界赐福III', '7坚守防线').
    exact_candidates = []
    for base in (raw, re.sub(r"^[0-9](?=[\u4e00-\u9fff])", "", raw)):
        s = re.sub(r"^[\s·•●○.,:;|?？\[\]()（）「」【】\-—_]+|[\s·•●○.,:;|?？\[\]()（）「」【】\-—_]+$", "", base)
        if s and s not in exact_candidates:
            exact_candidates.append(s)

    aug_entities = catalog.entities.get("augments") or {}
    # 1. Exact title match preserving '！'/'+'/'II'/'III' (distinguishes 成吨的属性！ vs 成吨的属性, 星界赐福 III vs 星界赐福)
    for cand_txt in exact_candidates:
        compact_cand = re.sub(r"\s+", "", cand_txt).casefold()
        for key, entry in aug_entities.items():
            ename = str(entry.get("name") or "").strip().translate(_AUG_ROMAN_MAP)
            if ename and re.sub(r"\s+", "", ename).casefold() == compact_cand:
                return key, 3

    # 2. Standard normalized catalog resolution
    for cand_txt in exact_candidates:
        cleaned = re.sub(r"^[!！+]+|[!！]+$", "", cand_txt).strip()
        if not cleaned:
            continue
        identifier = catalog.resolve(cleaned, "augments")
        if identifier:
            return identifier, 2

    # 3. Safe fuzzy fallback
    cleaned = re.sub(r"^[\s·•●○.,:;|!！?？\[\]()（）「」【】\-—_]+|[\s·•●○.,:;|!！?？\[\]()（）「」【】\-—_]+$", "", exact_candidates[-1])
    if not cleaned:
        return None, 0
    if score >= 0.72:
        identifier = catalog.match_ocr(cleaned, "augments")
        if identifier:
            return identifier, 1
    norm = normalized(cleaned)
    if len(norm) >= 3 and score >= 0.75:
        best_id, best_ratio, second_ratio = None, 0.0, 0.0
        for key, entry in aug_entities.items():
            cand = normalized(entry.get("name", ""))
            if not cand or abs(len(cand) - len(norm)) > 2:
                continue
            ratio = SequenceMatcher(None, norm, cand).ratio()
            if ratio > best_ratio:
                second_ratio = best_ratio
                best_ratio = ratio
                best_id = key
            elif ratio > second_ratio:
                second_ratio = ratio
        if best_id and best_ratio >= 0.80 and (best_ratio - second_ratio >= 0.07 or best_ratio >= 0.90):
            return best_id, 1
    return None, 0


def _resolve_augment_ocr(text, score, catalog):
    """Resolve an augment title OCR reading with safe fuzzy tolerance."""
    identifier, _ = _resolve_augment_ocr_detailed(text, score, catalog)
    return identifier


_TRAD_TO_SIMP = str.maketrans(
    "奧凱麗薩維盧錫賈納爾萊亞傑韋魯澤瑪貝歐羅藍龍風電鐵錘雙靈聖劍槍諾達圖蘭娜華銀",
    "奥凯丽萨维卢锡贾纳尔莱亚杰韦鲁泽玛贝欧罗蓝龙风电铁锤双灵圣剑枪诺达图兰娜华银",
)


def _resolve_shop_champion(text, catalog):
    if not text:
        return None
    cleaned = str(text).translate(_TRAD_TO_SIMP)
    return catalog.resolve(cleaned, "champions")


def _enhance_shop_label(bgr):
    """Trim right-side empty area and boost dimmed shop card names (e.g. when gold < card cost)."""
    if bgr.size == 0:
        return bgr
    mx = bgr.max(axis=2)
    peak = int(mx.max()) if mx.size else 0
    # Empty / already-bought shop slot has dark background with no card text.
    if peak < 68 or int((mx > 68).sum()) < 10:
        return np.zeros((0, 0, 3), dtype=np.uint8)
    # Affordable cards have bright white text (~220); unaffordable (low gold) cards dim to ~95..145.
    thr = max(68, min(145, int(peak * 0.62)))
    cols = np.flatnonzero((mx > thr).sum(axis=0) >= 2)
    if cols.size:
        x0 = max(0, int(cols[0]) - 2)
        x1 = min(bgr.shape[1], int(cols[-1]) + 6)
        if x1 - x0 >= 6:
            bgr = bgr[:, x0:x1]
    # Boost dimmed text contrast so PP-OCRv6 reads greyed-out unaffordable cards accurately.
    if 68 <= peak < 185:
        scale = min(2.4, 225.0 / max(1, peak))
        bgr = np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
    return bgr


def _text_crops(image, calibration=None, scan_augments=True):
    """Use relative HUD slots (optionally shifted by user calibration). All crops go through one BGR batch."""
    w, h = image.size
    cal = calibration if calibration is not None else load_calibration()
    hud_dx, hud_dy = cal["hud_dx"], cal["hud_dy"]
    shop_dx, shop_dy, shop_sc = cal["shop_dx"], cal["shop_dy"], cal["shop_w_scale"]
    aug_dy, trait_dx = cal["aug_dy"], cal["trait_dx"]

    def crop(x0, y0, x1, y1):
        rect = max(0, round(x0*w)), max(0, round(y0*h)), min(w, round(x1*w)), min(h, round(y1*h))
        return cv2.cvtColor(np.asarray(image.crop(rect)), cv2.COLOR_RGB2BGR)

    def hcrop(cx0, y0, cx1, y1):
        # Bottom HUD and centered modals scale with client height across 16:9 / 16:10 / 21:9 windows.
        rect = (max(0, round(w / 2 + cx0 * h)), max(0, round(y0 * h)),
                min(w, round(w / 2 + cx1 * h)), min(h, round(y1 * h)))
        return cv2.cvtColor(np.asarray(image.crop(rect)), cv2.COLOR_RGB2BGR)

    crops = {
        "stage": _trim_title_crop(crop(.400, .008, .440, .038)),
        "level": _trim_hud_text(hcrop(-.610 + hud_dx, .802 + hud_dy, -.475 + hud_dx, .854 + hud_dy), gold=False),
        "gold": _trim_hud_text(hcrop(.012 + hud_dx, .802 + hud_dy, .125 + hud_dx, .854 + hud_dy), gold=True),
    }
    stage_alt_raw = crop(.358, .008, .405, .038)
    if _has_bright_text(stage_alt_raw):
        crops["stage_alt"] = _trim_title_crop(stage_alt_raw)
    # Stage 1 (1-1~1-4) top bar only has 4 round pips and is center-aligned, shifting "1-2"/"1-3" rightward.
    stage_s1_raw = crop(.426, .008, .490, .038)
    if _has_bright_text(stage_s1_raw):
        crops["stage_s1"] = _trim_title_crop(stage_s1_raw)
    level_alt_raw = hcrop(-.650 + hud_dx, .802 + hud_dy, -.525 + hud_dx, .854 + hud_dy)
    if _has_bright_text(level_alt_raw):
        crops["level_alt"] = _trim_hud_text(level_alt_raw, gold=False)

    step = .1000 * shop_sc
    start_x = 0.5440 + shop_dx - (2.0 * step + 0.0476 * shop_sc)
    for i in range(5):
        x = start_x + i * step
        label = crop(x, .965 + shop_dy, x + .072 * shop_sc, .993 + shop_dy)
        enhanced = _enhance_shop_label(label)
        crops[f"shop_{i+1}"] = enhanced if enhanced.size else label

    # When user hasn't manually shifted shop_dx, also probe Tocker's Trials (-3.41% left-shifted) shop slots
    # and the right-side "战斗" button in the same OCR batch for zero-config PvP / PvE auto-alignment.
    if abs(shop_dx) < 1e-4:
        t_start_x = 0.5440 + TOCKERS_SHOP_DX - (2.0 * step + 0.0476 * shop_sc)
        for i in range(5):
            tx = t_start_x + i * step
            tlabel = crop(tx, .965 + shop_dy, tx + .072 * shop_sc, .993 + shop_dy)
            if int((tlabel.max(axis=2) > 75).sum()) >= 18:
                t_enh = _enhance_shop_label(tlabel)
                if t_enh.size:
                    crops[f"tshop_{i+1}"] = t_enh
        fight_raw = crop(.790, .898, .856, .940)
        if _has_bright_text(fight_raw):
            crops["fight_btn"] = _trim_title_crop(fight_raw)

    # The left rail scales with client height. Include the count badge, but
    # stop just above the smaller line of breakpoints / inactive progress.
    for i in range(10):
        y = .2607 + .0487*i
        label = crop(.094*h/w + trait_dx, y-.0123, .192*h/w + trait_dx, y+.0138)
        left = label[round(.004*h):round(.020*h), :round(.05*h)]
        if np.mean(left.min(axis=2) > 110) >= .04:
            crops[f"trait_{i}"] = label

    # Include augment title slots only when needed (skipping ~9 OCR crops on non-augment rounds saves ~40% OCR time).
    if scan_augments:
        aug_regions = load_augment_regions(image.size)
        aug_centers = (-0.385, 0.0, 0.385)
        for idx, field in enumerate(("choice_1", "choice_2", "choice_3")):
            rx, ry, rw, rh = aug_regions[field]
            patch = crop(rx, ry + aug_dy, rx + rw, ry + rh + aug_dy)
            if _has_bright_text(patch):
                crops[field] = _extract_title_line(patch)
            cx = aug_centers[idx]
            p_up = hcrop(cx - 0.155, 0.422 + aug_dy, cx + 0.155, 0.484 + aug_dy)
            if _has_bright_text(p_up):
                crops[f"{field}_u"] = _extract_title_line(p_up)
            p_lo = hcrop(cx - 0.155, 0.472 + aug_dy, cx + 0.155, 0.532 + aug_dy)
            if _has_bright_text(p_lo):
                crops[f"{field}_l"] = _extract_title_line(p_lo)
    return crops


def _timed(fn, *args):
    start = perf_counter()
    result = fn(*args)
    return result, round((perf_counter() - start) * 1000, 1)


class FastBoardScanner:
    """Reuse per catalog snapshot. An injected ocr must accept a TextRecInput.

    Recap heroes describe the visible combat report. Special portraits remain
    in recap_specials, outside the regular roster used for recommendations.
    """

    def __init__(self, catalog, ocr=None, icons=None, recap=None):
        self.catalog = catalog
        self.ocr = ocr
        self._lock = Lock()
        self.icons = icons if icons is not None else ItemIcons(catalog)
        self.recap = recap if recap is not None else RecapRecognizer(catalog)

    def _recognize(self, crops):
        with self._lock:
            if self.ocr is None:
                self.ocr = _local_recognizer()
            return self.ocr(TextRecInput(img=crops))

    def warmup(self):
        """Load and prime only the recognition session, returning milliseconds."""
        return _timed(self._recognize, [np.zeros((32, 72, 3), np.uint8)])[1]

    def _read_text(self, image, calibration=None, scan_augments=True):
        crops = _text_crops(image, calibration=calibration, scan_augments=scan_augments)
        batch = self._recognize(list(crops.values()))
        values = {"stage": None, "level": None, "gold": None}
        stage_alt_val = None
        stage_s1_val = None
        level_alt_val = None
        fight_btn_txt = ""
        hud_raw = {}
        shop, shop_raw, traits = [None] * 5, [""] * 5, {}
        tshop, tshop_raw = [None] * 5, [""] * 5
        raw_choices = {}
        for field, text, score in zip(crops, batch.txts, batch.scores):
            if field in values or field in ("level_alt", "stage_alt", "stage_s1"):
                hud_raw[field] = {"text": text or "", "score": round(float(score or 0), 3)}
            if field.startswith("shop_"):
                shop_raw[int(field[-1]) - 1] = text or ""
            elif field.startswith("tshop_"):
                tshop_raw[int(field[-1]) - 1] = text or ""
            elif field == "fight_btn":
                fight_btn_txt = text or ""
            if field.startswith("trait_"):
                trait = _parse_trait(text, score, self.catalog)
                if trait:
                    traits.setdefault(trait["id"], trait)
            elif field.startswith("choice_"):
                slot = int(field.split("_")[1])
                identifier, quality = _resolve_augment_ocr_detailed(text, float(score or 0), self.catalog)
                matched_name = self.catalog.name(identifier) if identifier else None
                cand = {
                    "slot": slot, "raw": text or "", "confidence": float(score or 0),
                    "id": identifier, "name": matched_name, "_quality": quality,
                }
                prev = raw_choices.get(slot)
                # Prefer resolved > higher exactness (exact tier/punctuation beats fuzzy truncated match) > longer name > OCR score
                cand_rank = (1 if cand["id"] else 0, quality, len(matched_name or ""), cand["confidence"])
                prev_rank = (
                    (1 if prev["id"] else 0, prev.get("_quality", 0), len(prev.get("name") or ""), prev["confidence"])
                    if prev is not None else (-1, -1, -1, -1.0)
                )
                if cand_rank > prev_rank:
                    raw_choices[slot] = cand
            elif field == "stage_alt" and text and score >= 0.85:
                stage_alt_val = _parse_hud_number(text, "stage")
            elif field == "stage_s1" and text and score >= 0.82:
                stage_s1_val = _parse_hud_number(text, "stage")
            elif field == "level_alt" and text and score >= 0.72:
                level_alt_val = _parse_hud_number(text, "level")
            elif field in ("level", "gold") and text and score >= .78:
                values[field] = _parse_hud_number(text, field)
            elif field.startswith("shop_") and text and score >= .72:
                shop[int(field[-1])-1] = _resolve_shop_champion(text, self.catalog)
            elif field.startswith("tshop_") and text and score >= .72:
                tshop[int(field[-1])-1] = _resolve_shop_champion(text, self.catalog)
            elif field == "stage" and text and score >= .88:
                values[field] = _parse_hud_number(text, field)
        if values["stage"] is None and stage_s1_val is not None:
            values["stage"] = stage_s1_val
        if values["stage"] is None and stage_alt_val is not None:
            values["stage"] = stage_alt_val
        if values["level"] is None and level_alt_val is not None:
            values["level"] = level_alt_val
        # Fallback for Stage 1 centered top-bar clipping: if stage box caught lone "1" at high confidence
        # while player is Level 1-3, infer 1-1 / 1-2 / 1-3 so Stage 1 opener & auto-new-match never miss.
        if values["stage"] is None and values["level"] in (1, 2, 3):
            st_raw = str((hud_raw.get("stage") or {}).get("text") or "").strip()
            st_sc = float((hud_raw.get("stage") or {}).get("score") or 0.0)
            s1_raw = str((hud_raw.get("stage_s1") or {}).get("text") or "").strip()
            s1_sc = float((hud_raw.get("stage_s1") or {}).get("score") or 0.0)
            if (st_raw == "1" and st_sc >= 0.88) or (s1_raw.startswith("1-") and s1_sc >= 0.75):
                values["stage"] = {1: "1-1", 2: "1-2", 3: "1-3"}.get(values["level"], "1-2")

        pvp_hits = sum(1 for u in shop if u)
        tocker_hits = sum(1 for u in tshop if u)
        is_fight_btn = any(k in fight_btn_txt for k in ("战斗", "开战", "准备"))
        if tocker_hits > pvp_hits or (is_fight_btn and pvp_hits == 0):
            layout = "tockers"
            auto_shop_dx = TOCKERS_SHOP_DX
            shop, shop_raw = tshop, tshop_raw
        elif pvp_hits > 0:
            layout = "pvp"
            auto_shop_dx = 0.0
        else:
            # No shop cards or fight button visible (e.g. empty shop or augment screen): preserve previous layout.
            layout = None
            auto_shop_dx = 0.0
        matched_choices = [raw_choices[i]["id"] for i in (1, 2, 3) if i in raw_choices and raw_choices[i]["id"]]
        augment_choices = [raw_choices.get(i, {}).get("id") or "" for i in (1, 2, 3)] if len(set(matched_choices)) >= 2 else []
        augment_readings = [raw_choices.get(i, {"slot": i, "raw": "", "confidence": 0.0, "id": None, "name": None})
                            for i in (1, 2, 3)] if augment_choices else []
        aug_raw = {str(k): {"raw": v["raw"], "score": round(v["confidence"], 3), "id": v["id"]}
                   for k, v in raw_choices.items() if v.get("raw")}
        return {**values, "hud_raw": hud_raw, "aug_raw": aug_raw, "shop_units": shop, "shop_raw": shop_raw,
                "layout": layout, "auto_shop_dx": auto_shop_dx, "prep_confirmed": bool(is_fight_btn),
                "traits": list(traits.values()), "augment_choices": augment_choices, "augment_readings": augment_readings}

    def read_augment_boxes(self, image, regions):
        """Fast rec-only batch OCR for AugmentOCRAdvisor (~35ms)."""
        if image.mode != "RGB":
            image = image.convert("RGB")
        w, h = image.size
        fields, crops = [], []
        for field in ("choice_1", "choice_2", "choice_3", "stage"):
            if field not in regions:
                continue
            rx, ry, rw, rh = regions[field]
            rect = round(rx * w), round(ry * h), round((rx + rw) * w), round((ry + rh) * h)
            bgr = cv2.cvtColor(np.asarray(image.crop(rect)), cv2.COLOR_RGB2BGR)
            crops.append(_trim_title_crop(bgr) if field.startswith("choice_") else bgr)
            fields.append(field)
        if not crops:
            return {}
        batch = self._recognize(crops)
        return {field: {"text": text or "", "confidence": float(score or 0)}
                for field, text, score in zip(fields, batch.txts, batch.scores)}

    def scan_shop_strip(self, strip_image, client_size, rel_box, calibration=None, prefer_tockers=False):
        """Ultra-fast shop-only OCR (~35-50ms) with automatic PvP / Tocker's Trials (-3.41%) layout detection."""
        started = perf_counter()
        if strip_image.mode != "RGB":
            strip_image = strip_image.convert("RGB")
        cw, ch = client_size
        rx0, ry0, _, _ = rel_box
        cal = calibration if calibration is not None else load_calibration()
        shop_dx, shop_dy, shop_sc = cal["shop_dx"], cal["shop_dy"], cal["shop_w_scale"]
        step = 0.1000 * shop_sc
        sw, sh = strip_image.size
        ox_px = max(0, round(rx0 * cw))
        oy_px = max(0, round(ry0 * ch))
        y0_px = max(0, round((0.965 + shop_dy) * ch) - oy_px)
        y1_px = min(sh, round((0.993 + shop_dy) * ch) - oy_px)

        def collect_slots(dx_val, tag):
            start_x = 0.5440 + dx_val - (2.0 * step + 0.0476 * shop_sc)
            out = []
            if y1_px > y0_px + 4:
                for i in range(5):
                    x = start_x + i * step
                    x0_px = max(0, round(x * cw) - ox_px)
                    x1_px = min(sw, round((x + 0.072 * shop_sc) * cw) - ox_px)
                    if x1_px <= x0_px + 6:
                        continue
                    bgr = cv2.cvtColor(np.asarray(strip_image.crop((x0_px, y0_px, x1_px, y1_px))), cv2.COLOR_RGB2BGR)
                    bgr = _enhance_shop_label(bgr)
                    if bgr.size > 0 and bgr.shape[1] >= 4:
                        out.append((tag, i, bgr))
            return out

        manual_override = abs(shop_dx) >= 1e-4
        if manual_override:
            items = collect_slots(shop_dx, "manual")
        else:
            # Probe both PvP (0.0) and Tocker's Trials (-0.0341) in a single tiny batch (~50ms)
            items = collect_slots(0.0, "pvp") + collect_slots(TOCKERS_SHOP_DX, "tockers")

        buckets = {"manual": ([None] * 5, [""] * 5), "pvp": ([None] * 5, [""] * 5), "tockers": ([None] * 5, [""] * 5)}
        if items:
            batch = self._recognize([it[2] for it in items])
            for (tag, idx, _), text, score in zip(items, batch.txts, batch.scores):
                units_arr, raw_arr = buckets[tag]
                raw_arr[idx] = text or ""
                if text and score >= 0.72:
                    units_arr[idx] = _resolve_shop_champion(text, self.catalog)

        if manual_override:
            shop, raw_texts = buckets["manual"]
            layout, auto_dx = "custom", shop_dx
        else:
            pvp_u, pvp_r = buckets["pvp"]
            tk_u, tk_r = buckets["tockers"]
            pvp_hits = sum(1 for u in pvp_u if u)
            tk_hits = sum(1 for u in tk_u if u)
            if tk_hits > pvp_hits or (tk_hits == pvp_hits and prefer_tockers and tk_hits > 0):
                shop, raw_texts = tk_u, tk_r
                layout, auto_dx = "tockers", TOCKERS_SHOP_DX
            elif pvp_hits > 0:
                shop, raw_texts = pvp_u, pvp_r
                layout, auto_dx = "pvp", 0.0
            else:
                shop, raw_texts = (tk_u, tk_r) if prefer_tockers else (pvp_u, pvp_r)
                layout, auto_dx = ("tockers", TOCKERS_SHOP_DX) if prefer_tockers else ("pvp", 0.0)

        return {
            "shop_units": shop,
            "shop_raw": raw_texts,
            "layout": layout,
            "auto_shop_dx": auto_dx,
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    def scan_shop_only(self, image, calibration=None):
        """Fast shop-only OCR from a full game frame."""
        cal = calibration if calibration is not None else load_calibration()
        shop_dy = cal["shop_dy"]
        rel_box = (0.25, max(0.0, 0.955 + shop_dy), 0.84, min(1.0, 0.998 + shop_dy))
        w, h = image.size
        crop_box = (round(rel_box[0] * w), round(rel_box[1] * h), round(rel_box[2] * w), round(rel_box[3] * h))
        return self.scan_shop_strip(image.crop(crop_box), (w, h), rel_box, calibration=cal)

    def scan(self, image, calibration=None, scan_augments=True):
        """Scan a PIL client-area screenshot without assigning recap units to current slots."""
        start = perf_counter()
        # Decode lazy images before sharing the read-only pixels between workers.
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.load()
        timings = {"load_ms": round((perf_counter() - start) * 1000, 1)}
        with ThreadPoolExecutor(max_workers=3) as workers:
            inventory_job = workers.submit(_timed, scan_inventory, image, self.icons)
            slots_job = workers.submit(_timed, scan_unit_slots, image, self.icons)
            recap_job = workers.submit(_timed, self.recap.read, image)
            result, timings["ocr_ms"] = _timed(self._read_text, image, calibration, scan_augments)
            inventory, timings["inventory_ms"] = inventory_job.result()
            slots, timings["slots_ms"] = slots_job.result()
            recap, timings["recap_ms"] = recap_job.result()

        raw_inv = list(inventory.get("items") or [])
        has_reforger = any("reforger" in str(item).casefold() for item in raw_inv)
        items = [item for item in raw_inv if not is_consumable(item)]
        equipped = [item for slot in slots if slot["location"] == "board"
                    for item in slot["items"] if not is_consumable(item)]
        bench_equipped = [item for slot in slots if slot["location"] == "bench"
                          for item in slot["items"] if not is_consumable(item)]
        units, specials = [], []
        for row in recap["rows"]:
            if row["status"] == "matched":
                group = units if row["kind"] == "champion" else specials
                group.append({key: row[key] for key in ("id", "name", "stars", "stars_known")})
        in_combat = (not result.get("prep_confirmed")) and (
            has_enemy_healthbars(image)
            or (result.get("layout") == "tockers" and not result.get("prep_confirmed")
                and not result.get("augment_choices")
                and bool(result.get("stage")) and any(result.get("shop_units") or ()))
        )
        result.update(inventory_items=items,
                      inventory_components=dict(Counter(item for item in items if "Component_" in item)),
                      has_reforger=has_reforger,
                      equipped_items=equipped, bench_equipped_items=bench_equipped,
                      in_combat=bool(in_combat),
                      recap_units=units, recap_specials=specials,
                      timings=timings, api_calls=0)
        result["summary"] = self._summary(result)
        result["elapsed_ms"] = round((perf_counter() - start) * 1000, 1)
        return result

    def _summary(self, scan):
        if scan.get("augment_choices"):
            names = " / ".join(self.catalog.name(cid) if cid else "未确认" for cid in scan["augment_choices"])
            return f"海克斯选择 · {scan.get('stage') or '?'} | {names}"

        def names(ids):
            return "、".join(self.catalog.name(key) for key in ids) or "—"

        traits = "、".join(f"{row['count']}{row['name']}" for row in scan["traits"] if row["active"])
        heroes = "、".join(row["name"] for row in scan["recap_units"])
        shop = " / ".join(self.catalog.name(key) if key else "—" for key in scan["shop_units"])
        gold = scan["gold"] if scan["gold"] is not None else "?"
        return (f"{scan['stage'] or '?'} · {scan['level'] or '?'}级 · {gold}金币"
                f" | 激活 {traits or '—'} | 库存 {names(scan['inventory_items'])}"
                f" | 已穿戴 {names(scan['equipped_items'])} | 商店 {shop} | 上场统计 {heroes or '—'}")
