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

from .artifact_anvil import ArtifactAnvilRecognizer
from .augment_ocr import load_regions as load_augment_regions
from .augment_pillar import AugmentPillarRecognizer, crop_modal_augment_icons
from .board_directions import recommend_directions
from .calibration import (
    SHOP_CARD_W_H,
    SHOP_CENTER_CX,
    SHOP_STEP_H,
    bottom_hud_rect,
    centered_rect,
    content_bounds,
    get_geometry,
    reference_rect,
    shop_label_rects,
    shop_strip_rect,
    ui_scale,
    load_calibration,
)
from .data import BUNDLE_ROOT, normalized
from .recap import RecapRecognizer
from .s19_mechanics import load_s19_mechanics
from .vision import DEFAULT_REGIONS, parse_number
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


_EXTRA_UNIQUE_TRAIT_IDS = frozenset({
    "DA_Seraphine19_RisingStarTrait",
    "DA_Seraphine19_SuperstarTrait",
    "DA_Seraphine19_IndieTrait",
})


_TRAIT_OCR_ALIASES = {
    "合泰": "合奏",
    "合秦": "合奏",
    "爵十乐": "爵士乐",
    "唱片大享": "唱片大亨",
    "非王流": "非主流",
    "独立音乐": "独立音乐人",
    "自乐制作人": "音乐制作人",
    "主率": "主宰",
    "算者": "舞者",
    "主接": "主宰",
    "克典乐": "古典乐",
    "进击鼓手": "迅击鼓手",
}


def _parse_trait(text, confidence, catalog, *, count_hint=None):
    """Parse a left-rail trait row. Any listed trait on the rail has count >= 1."""
    if not text or confidence < .65:
        return None
    raw = str(text).strip()
    # Strip leading/trailing frame-edge artifacts (e.g. '」独立音乐人', '。离子火花', '法师1', '迅击鼓手1')
    raw = re.sub(r"^[」】\]|｜。·•.,，、:;_~`\-—]+", "", raw).strip()
    raw = re.sub(r"(?<=[\u4e00-\u9fff])[/／]\d+$", "", raw)
    explicit_count = 0
    # Detect border-line + digit glue like '12 经纪人' (vertical frame border read as '1' before '2').
    # No S19 trait activates past 10 units, so leading '1[2-9]' followed by non-digit is always the second digit.
    glued_m = re.match(r"^1([2-9])\s*(?=[^\d])", raw)
    if glued_m:
        explicit_count = int(glued_m[1])
        raw = raw[glued_m.end():].strip()
    # Strip trailing stray '1' leaked from adjacent border / inactive '1/2' noise (e.g. '法师1' -> '法师').
    raw_no_tail = re.sub(r"(?<=[\u4e00-\u9fffA-Za-z])1$", "", raw).strip()
    name = normalized(raw_no_tail or raw)
    if name in _TRAIT_OCR_ALIASES:
        name = _TRAIT_OCR_ALIASES[name]
    # A trait's own name may start with a digit (e.g. 8比特音乐).
    identifier = catalog.resolve(name, "traits")
    if not identifier:
        prefix = re.match(r"^(10|[1-9])[.、]?", name)
        if prefix:
            if explicit_count == 0:
                explicit_count = int(prefix[1])
            name = name[prefix.end():]
            if name in _TRAIT_OCR_ALIASES:
                name = _TRAIT_OCR_ALIASES[name]
        identifier = catalog.resolve(name, "traits")
    if not identifier and re.search(r"[\u4e00-\u9fff][a-z]$", name):
        prefix = _TRAIT_OCR_ALIASES.get(name[:-1], name[:-1])
        identifier = catalog.resolve(prefix, "traits")
        if identifier:
            name = prefix
    if not identifier and len(name) >= 3 and confidence >= .70:
        # Check exact-length/1-edit distance against official trait names BEFORE substring match_ocr
        # so 1-char OCR errors on '音乐制作人' (e.g. '自乐制作人') NEVER get hijacked by TW alias '制作人' (Sona)!
        from .i18n import tw_entity_aliases
        tw_traits = tw_entity_aliases("traits")
        matches = []
        for key, entry in catalog.entities["traits"].items():
            cand_names = [entry["name"]]
            cand_names.extend(tw_traits.get(key) or ())
            matched = False
            for raw_cand in cand_names:
                candidate = normalized(raw_cand)
                if len(candidate) < 3 or abs(len(candidate) - len(name)) > 1:
                    continue
                changes = SequenceMatcher(None, name, candidate).get_opcodes()
                errors = sum(max(b-a, d-c) for op, a, b, c, d in changes if op != "equal")
                if errors == 1:
                    matched = True
                    break
            if matched:
                matches.append(key)
        if len(matches) == 1:
            identifier = matches[0]
    if not identifier:
        identifier = catalog.match_ocr(name, "traits")
    # Exact/fuzzy resolve requires >= 0.70 unless exact catalog name matched at >= 0.65.
    if identifier and confidence < .70 and catalog.resolve(name, "traits") != identifier:
        return None
    if identifier:
        # Dedicated count-badge OCR (full vertical height) is strictly more accurate than a top-clipped
        # digit inside the upper-line name strip (which can turn '3' into '2'). Always prefer count_hint!
        if isinstance(count_hint, int) and 1 <= count_hint <= 10:
            explicit_count = count_hint
        count = explicit_count if explicit_count > 0 else 1
        mech = load_s19_mechanics()
        tmeta = (mech.get("traits") or {}).get(identifier) or {}
        if identifier in _EXTRA_UNIQUE_TRAIT_IDS or tmeta.get("is_unique"):
            min_units = 1
        else:
            min_units = int(tmeta.get("min_units") or 0)
        if explicit_count > 0:
            active = (count >= min_units) if min_units > 0 else True
        else:
            active = (min_units == 1)
        return {"id": identifier, "name": catalog.name(identifier), "count": count, "active": bool(active)}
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
    # Gold digits are crisp neutral white/cream (high blue channel, low R-B saturation),
    # whereas the adjacent shimmering coin icon is saturated yellow/gold (R - B >= 38).
    if gold:
        rb = r.astype(np.int16) - b.astype(np.int16)
        mask = (b > 150) & (g > 160) & (r > 165) & (rb < 38)
        bgr = bgr.copy()
        coin_px = (rb >= 38) & (r > 95)
        bgr[coin_px] = (24, 24, 28)
    else:
        mask = (b > 135) & (g > 135) & (r > 135)
    ys = np.flatnonzero(mask.sum(axis=1) >= 2)
    xs = np.flatnonzero(mask.sum(axis=0) >= 2)
    if ys.size >= 4 and xs.size >= 2:
        pad_y = max(5, round(bgr.shape[0] * .14))
        pad_x = max(7, round(bgr.shape[1] * .06))
        return bgr[max(0, int(ys[0]) - pad_y):min(bgr.shape[0], int(ys[-1]) + pad_y + 1),
                   max(0, int(xs[0]) - pad_x):min(bgr.shape[1], int(xs[-1]) + pad_x + 1)]
    return _trim_title_crop(bgr)


def _parse_hud_number(text, field, *, client_mode="tft"):
    value = parse_number(text, field)
    if value is not None:
        return value
    cleaned = re.sub(r"\s+", "", text or "")
    if field == "stage":
        # Golden Spatula PC renders stage separators as a small middle dot ('2·7', '3·2'),
        # which OCR may read as '·'/'.' or omit completely ('32').
        dot_norm = re.sub(r"[·•∙・.。,:：]", "-", cleaned)
        value = parse_number(dot_norm, "stage")
        if value is not None:
            return value
        if str(client_mode or "tft").strip().lower() == "jcc":
            m2 = re.fullmatch(r"([1-8])([1-7])", cleaned)
            if m2:
                return f"{m2[1]}-{m2[2]}"
        return None
    if field not in ("level", "gold"):
        return None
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
    """Trim an augment title patch, excluding outer card borders and lower description lines."""
    if bgr is None or bgr.size == 0 or bgr.ndim < 3:
        return bgr
    h, w = bgr.shape[:2]
    if h < 4 or w < 8:
        return bgr
    # Exclude outer 12% left/right card border chrome so glowing Gold/Prismatic frames
    # never prevent tight horizontal trimming (which previously squished trailing Roman numerals like 'III').
    margin_x = round(w * 0.12) if w >= 48 else 0
    inner = bgr[:, margin_x:w - margin_x] if margin_x > 0 and (w - 2 * margin_x) >= 16 else bgr
    # Augment titles are crisp white/cream text (high minimum channel), unlike saturated colored borders.
    bright = inner.min(axis=2) > 145
    if int(bright.sum()) < 20:
        bright = inner.max(axis=2) > 140
    row_has = bright.sum(axis=1) >= 4
    if not row_has.any():
        return _trim_title_crop(inner)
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
        return _trim_title_crop(inner)
    # Pick the primary title band: prefer a complete non-clipped run over a bottom-clipped description line
    if len(runs) >= 2:
        non_bottom = [r for r in runs if r[1] < inner.shape[0] - 2]
        cand_runs = non_bottom if non_bottom else runs
        y0, y1 = max(cand_runs, key=lambda r: (r[1] - r[0] + 1, -r[0]))
        idx_best = runs.index((y0, y1))
        if idx_best + 1 < len(runs):
            ny0, ny1 = runs[idx_best + 1]
            if ny0 - y1 <= max(5, round(h * 0.08)) and (ny1 - ny0) >= round((y1 - y0) * 0.72) and ny1 < inner.shape[0] - 2:
                y1 = ny1
    else:
        y0, y1 = runs[0]
    pad_y = max(5, round(h * 0.08))
    band = inner[max(0, y0 - pad_y):min(inner.shape[0], y1 + pad_y + 1), :]
    xs = np.flatnonzero((band.min(axis=2) > 145).any(axis=0))
    if xs.size < 6:
        xs = np.flatnonzero((band.max(axis=2) > 140).any(axis=0))
    if xs.size >= 6:
        pad_x = max(8, round(band.shape[1] * 0.04))
        return band[:, max(0, int(xs[0]) - pad_x):min(band.shape[1], int(xs[-1]) + pad_x + 1)]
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


_AUG_OCR_ALIASES: dict[str, str] = {
    "掷骰王人": "DA_Renegade19_HighRolling",
    "掷骰狂人": "DA_Renegade19_HighRolling",
    "掷骰犭王人": "DA_Renegade19_HighRolling",
    "轻量魔法投掷": "DA_SlightlyMagicRoll",
    "轻量级魔法投掷": "DA_SlightlyMagicRoll",
    # Golden Spatula (金铲铲) official CN augment renames -> shared S19 TFT entity IDs
    "拼盘天梯": "DA_TraitLadder",
    "核心位的觉悟": "DA_FindYourCenter",
    "交给运气": "DA_RadiantRascal",
    "爆点": "DA_TheDrop",
    "爆点I": "DA_TheDrop",
    "爆点II": "DA_TheDropGold",
    "嘀嘀街区": "DA_TradeSector",
    "嘀嘀街区+": "DA_TradeSectorPlus",
    "嘀嘀街区加强版": "DA_TradeSectorPlus",
    "嘀个痛快": "DA_RollingForDays",
    "嘀个痛快！": "DA_RollingForDays",
    "嘀个痛快I": "DA_RollingForDays",
    "嘀个痛快！I": "DA_RollingForDays",
    "8级嘀干的传说": "DA_EpicRolldown",
    "金鳞精粹": "DA_ShimmerscaleEssence",
    "秘法帮派": "DA_BandOfThieves",
    "秘法帮派II": "DA_BandOfThievesII",
    "秘法帮派II+": "DA_BandOfThievesIIPlus",
    "秘法帮派II++": "DA_BandOfThievesIIPlusPlus",
    "纹章树": "DA_TheTraitTree",
    "纹章树+": "DA_TheTraitTreePlus",
}

# Known RapidOCR character confusions for Traditional Chinese shop names containing rare CJK glyphs
# absent from RapidOCR's default zh_CN dictionary (e.g. '犽' -> '狂'/'冴'/'牙').
_SHOP_OCR_ALIASES: dict[str, str] = {
    "烟": "DA_Jhin19",
    "译丽": "DA_Zeri19",
    "荷尔": "DA_Rell19",
    "满尔": "DA_Rell19",
    "狂凝": "DA_Yone19",
    "冴凝": "DA_Yone19",
    "牙凝": "DA_Yone19",
    "永思": "DA_Yone19",
    "狂宿": "DA_Yasuo19",
    "冴宿": "DA_Yasuo19",
    "牙宿": "DA_Yasuo19",
    "亚素": "DA_Yasuo19",
    "阿里": "DA_19_Ahri",
    "阿理": "DA_19_Ahri",
    "阿狂": "DA_19_Ahri",
    "盖仑": "DA_Garen19",
    "盖论": "DA_Garen19",
    "孟伦": "DA_Garen19",
    "梅尓": "DA_Mel19",
    "巴徳": "DA_Bard19",
}


def _canonical_homonym_id(candidates: list[str], catalog) -> str:
    """Choose a stable canonical ID when official Riot zh_TW/zh_CN names collide (e.g. '複製', '盲盒')."""
    def _sort_key(aid: str) -> tuple[int, int, str]:
        cat_val = _infer_augment_category(catalog, aid)
        tier_rank = int(cat_val) if cat_val in (1, 2, 3) else 9
        return (len(aid), tier_rank, aid)
    return min(candidates, key=_sort_key)


def _compact_aug_exact(text: str) -> str:
    """Compact an augment title for exact comparison while preserving tier/suffix markers ('！'/'+'/'II'/'III')."""
    s = str(text or "").strip().translate(_AUG_ROMAN_MAP)
    s = re.sub(r"[\s·•．.。、「」()（）【】\[\]：:，,\-_丶灬]+", "", s)
    return s.casefold()


_OCR_ROMAN_SUFFIX_RE = re.compile(
    r"(?:(?<=[\u4e00-\u9fff\s！!+])|(?<=[A-Za-z])\s+)([I1l|]{1,3})(\+{0,2})$"
)


def _normalize_ocr_roman_suffix(text: str) -> str:
    """Normalize trailing OCR-confused Roman tier numerals (e.g. '爆点1' -> '爆点I', '爆点11' -> '爆点II')."""
    s = str(text or "")
    m = _OCR_ROMAN_SUFFIX_RE.search(s)
    if not m:
        return s
    numeral, plus = m.group(1), m.group(2)
    if not any(ch in numeral for ch in "1l|"):
        return s
    return s[:m.start(1)] + ("I" * len(numeral)) + plus


def _normalize_mars_text(text: str) -> str:
    """Normalize stylized/Mars-text augment titles (e.g. '丶掷骰犭王人灬' -> '掷骰狂人')."""
    s = re.sub(r"[丶灬丨丿亅]", "", text or "")
    s = s.replace("犭王", "狂")
    return s


def _resolve_augment_ocr_detailed(text, score, catalog):
    """Resolve an augment title OCR reading, returning (augment_id, match_quality).

    match_quality: 3 = exact punctuation/tier match, 2 = normalized catalog.resolve, 1 = fuzzy match.
    """
    raw = str(text or "").strip().translate(_AUG_ROMAN_MAP)
    if not raw:
        return None, 0
    aug_entities = catalog.entities.get("augments") or {}
    # RapidOCR frequently confuses horizontal-stroke Chinese numerals in "一二二三" (e.g. "二一一三" at ~0.58 conf).
    compact_raw = re.sub(r"\s+", "", raw)
    if (
        len(compact_raw) == 4
        and all(ch in "一二三" for ch in compact_raw)
        and compact_raw.endswith("三")
        and (score or 0) >= 0.45
        and "DA_OneTwosThree" in aug_entities
    ):
        return "DA_OneTwosThree", 2
    if (score or 0) < 0.65:
        return None, 0

    # Build candidate variants preserving tier suffixes (II/III/+/！) before stripping punctuation.
    # Also strip stray single leading digit artifacts from bright speaker icons (e.g. '1星界赐福III', '7坚守防线')
    # and normalize trailing OCR-confused Roman numerals ('爆点1' -> '爆点I', '秘法帮派11+' -> '秘法帮派II+').
    exact_candidates = []
    seed_bases = (raw, re.sub(r"^[0-9](?=[\u4e00-\u9fff])", "", raw), _normalize_mars_text(raw))
    for base in seed_bases:
        for variant in (base, _normalize_ocr_roman_suffix(base)):
            s = re.sub(r"^[\s·•●○.,:;|?？\[\]()（）「」【】\-—_丶灬]+|[\s·•●○.,:;|?？\[\]()（）「」【】\-—_丶灬]+$", "", variant)
            if s and s not in exact_candidates:
                exact_candidates.append(s)
    if not exact_candidates:
        return None, 0
    # 0a. Dynamic pure-gold cashout augment cards (e.g. "获得21金币", "獲得28金幣")
    for cand_txt in exact_candidates:
        m_gold = re.fullmatch(r"(?:立刻|立即)?[获獲]得\s*(\d{1,3})\s*金[币幣]", cand_txt)
        if m_gold:
            amt = int(m_gold.group(1))
            if 5 <= amt <= 200:
                return f"SYNTH_GOLD_{amt}", 3

    # 0b. Explicit OCR alias table for stylized/Mars-text & Golden Spatula CN titles.
    # Note: Riot zh_MY translates DA_Sett19_HeroAugment ('爆梗重拳') as bare '爆点', whereas JCC CN uses '爆点'/'爆点I'/'爆点II'
    # for DA_TheDrop/DA_TheDropGold. Preserve zh_MY semantics when running TFT in zh_MY mode.
    from .i18n import get_language, tw_entity_aliases
    is_jcc_catalog = str((getattr(catalog, "pack", None) or {}).get("client_mode") or "").lower() == "jcc"
    prefer_zh_my_bare = (not is_jcc_catalog) and get_language() == "zh_MY"
    for cand_txt in exact_candidates:
        compact_cand = re.sub(r"\s+", "", cand_txt)
        if prefer_zh_my_bare and compact_cand == "爆点":
            continue
        alias_id = _AUG_OCR_ALIASES.get(compact_cand)
        if alias_id and alias_id in aug_entities:
            return alias_id, 3

    # 1. Exact title match preserving '！'/'+'/'II'/'III' (distinguishes 成吨的属性！ vs 成吨的属性, 星界赐福 III vs 星界赐福)
    # Checks both official zh_CN primary names and bundled Riot zh_TW/zh_MY names.
    tw_aug_map = tw_entity_aliases("augments")
    for cand_txt in exact_candidates:
        compact_cand = _compact_aug_exact(cand_txt)
        if not compact_cand:
            continue
        exact_hits: list[str] = []
        for key, entry in aug_entities.items():
            names_to_check = [str(entry.get("name") or "")]
            names_to_check.extend(tw_aug_map.get(key) or ())
            matched = False
            for ename in names_to_check:
                if not ename:
                    continue
                if _compact_aug_exact(ename) == compact_cand or _compact_aug_exact(_normalize_mars_text(ename)) == compact_cand:
                    matched = True
                    break
            if matched:
                exact_hits.append(key)
        if len(exact_hits) == 1:
            return exact_hits[0], 3
        if len(exact_hits) > 1:
            return _canonical_homonym_id(exact_hits, catalog), 2

    # 2. Standard normalized catalog resolution (try preserving '！' first, then stripped)
    for cand_txt in exact_candidates:
        for probe in (cand_txt, re.sub(r"^[!！+]+|[!！]+$", "", cand_txt).strip()):
            if not probe:
                continue
            identifier = catalog.resolve(probe, "augments")
            if identifier:
                return identifier, 2
            cands = catalog.resolve_candidates(probe, "augments") if hasattr(catalog, "resolve_candidates") else []
            if len(cands) > 1:
                return _canonical_homonym_id(cands, catalog), 2

    # 3. Safe fuzzy fallback
    cleaned = re.sub(r"^[\s·•●○.,:;|!！?？\[\]()（）「」【】\-—_]+|[\s·•●○.,:;|!！?？\[\]()（）「」【】\-—_]+$", "", exact_candidates[-1])
    if not cleaned:
        return None, 0
    if len(cleaned) >= 3 and score >= 0.78:
        identifier = catalog.match_ocr(cleaned, "augments")
        if identifier:
            return identifier, 1
    norm = normalized(cleaned)
    if len(norm) >= 3 and score >= 0.78:
        best_id, best_ratio, second_ratio = None, 0.0, 0.0
        for key, entry in aug_entities.items():
            cand_names = [entry.get("name", "")]
            cand_names.extend(tw_aug_map.get(key) or ())
            ratio = 0.0
            for raw_cand in cand_names:
                cand = normalized(raw_cand)
                if len(cand) < 3 or abs(len(cand) - len(norm)) > 2:
                    continue
                r = SequenceMatcher(None, norm, cand).ratio()
                if r > ratio:
                    ratio = r
            if ratio > best_ratio:
                second_ratio = best_ratio
                best_ratio = ratio
                best_id = key
            elif ratio > second_ratio:
                second_ratio = ratio
        if best_id and best_ratio >= 0.80 and (best_ratio - second_ratio >= 0.07 or best_ratio >= 0.90):
            return best_id, 1
    return None, 0


def _infer_augment_category(catalog, aid, aug_entities=None):
    """Return official augment tier category (1=Silver, 2=Gold, 3=Prismatic), with Roman-numeral sibling fallback."""
    from .lookup import augment_rating
    if not aid:
        return None
    r = augment_rating(catalog, aid)
    cat_val = r.get("category") if isinstance(r, dict) else None
    if cat_val in (1, 2, 3):
        return int(cat_val)
    name = str(catalog.name(aid) or "").strip()
    aid_s = str(aid)
    if re.search(r"(?:III|Ⅲ)\s*$", name) or aid_s.endswith("III"):
        return 3
    if re.search(r"(?:II|Ⅱ)\s*$", name) or aid_s.endswith("II"):
        return 2
    if re.search(r"(?:I|Ⅰ)\s*$", name) or (aid_s.endswith("I") and not aid_s.endswith(("II", "III"))):
        return 1
    entities = aug_entities if aug_entities is not None else (catalog.entities.get("augments") or {})
    base = re.sub(r"\s*(?:III|II|I|Ⅲ|Ⅱ|Ⅰ)\s*$", "", name).strip()
    if base:
        for cand_id, entry in entities.items():
            if cand_id == aid:
                continue
            cname = str(entry.get("name") or "").strip()
            cbase = re.sub(r"\s*(?:III|II|I|Ⅲ|Ⅱ|Ⅰ)\s*$", "", cname).strip()
            if cbase == base and (re.search(r"(?:II|III|Ⅱ|Ⅲ)\s*$", cname) or str(cand_id).endswith(("II", "III"))):
                return 1
    return None


def _reconcile_augment_round_tiers(raw_choices, catalog):
    """Ensure multi-tier augment siblings (I/II/III) and TW homonyms match the unanimous Silver/Gold/Prismatic tier."""
    from .i18n import tw_entity_aliases
    ids = [raw_choices.get(i, {}).get("id") for i in (1, 2, 3)]
    aug_entities = catalog.entities.get("augments") or {}
    tw_aug_map = tw_entity_aliases("augments")
    cats = {}
    for slot, aid in enumerate(ids, 1):
        cat_val = _infer_augment_category(catalog, aid, aug_entities)
        if cat_val in (1, 2, 3):
            cats[slot] = int(cat_val)
    if len(cats) < 2:
        return
    counts = Counter(cats.values())
    majority_cat, majority_cnt = counts.most_common(1)[0]
    if majority_cnt < 2:
        return
    for slot, aid in enumerate(ids, 1):
        if not aid or cats.get(slot) == majority_cat:
            continue
        base_name = re.sub(r"\s*(?:III|II|I|Ⅲ|Ⅱ|Ⅰ)\s*$", "", str(catalog.name(aid) or "")).strip()
        aid_tw_keys = {normalized(v) for v in (tw_aug_map.get(aid) or ()) if v}
        # Look for a sibling sharing either the same CN base name or an exact zh_TW homonym name
        # whose official/inferred tier category matches the unanimous round tier.
        for cand_id, entry in aug_entities.items():
            if cand_id == aid:
                continue
            cand_base = re.sub(r"\s*(?:III|II|I|Ⅲ|Ⅱ|Ⅰ)\s*$", "", str(entry.get("name") or "")).strip()
            same_cn_base = bool(base_name and cand_base == base_name)
            same_tw_homonym = bool(
                aid_tw_keys and any(normalized(v) in aid_tw_keys for v in (tw_aug_map.get(cand_id) or ()) if v)
            )
            if not (same_cn_base or same_tw_homonym):
                continue
            if _infer_augment_category(catalog, cand_id, aug_entities) == majority_cat:
                raw_choices[slot]["id"] = cand_id
                raw_choices[slot]["name"] = catalog.name(cand_id)
                break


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
    raw_stripped = re.sub(r"^[\s.．·。•…,:;：；，！、\-_~'|‘’“”\"`0-9]+|[\s.．·。•…,:;：；，！、\-_~'|‘’“”\"`0-9]+$", "", str(text).strip())
    champs = catalog.entities.get("champions") or {}
    if raw_stripped in _SHOP_OCR_ALIASES and _SHOP_OCR_ALIASES[raw_stripped] in champs:
        return _SHOP_OCR_ALIASES[raw_stripped]
    cleaned = str(text).translate(_TRAD_TO_SIMP).strip()
    hit = catalog.resolve(cleaned, "champions")
    if hit:
        return hit
    stripped = re.sub(r"[\s.．·。•…,:;：；，！、\-_~'|‘’“”\"`0-9]+$", "", cleaned)
    stripped = re.sub(r"^[\s.．·。•…,:;：；，！、\-_~'|‘’“”\"`0-9]+", "", stripped)
    if not stripped:
        return None
    if stripped in _SHOP_OCR_ALIASES and _SHOP_OCR_ALIASES[stripped] in champs:
        return _SHOP_OCR_ALIASES[stripped]
    hit = catalog.resolve(stripped, "champions")
    if hit:
        return hit
    # S19 dual-form Akali shares one shop card name ("阿卡丽" in zh_CN, "阿卡莉" in zh_TW).
    if stripped in ("阿卡丽", "阿卡莉"):
        if "DA_AkaliKDA19" in champs:
            return "DA_AkaliKDA19"
        if "DA_Akali_TrueDamage19" in champs:
            return "DA_Akali_TrueDamage19"
    # Safe unique 1-char OCR substitution fallback for 3+ CJK champion names (zh_CN & zh_TW).
    compact_cjk = re.sub(r"[·•．.\s]+", "", stripped)
    if len(compact_cjk) >= 3 and all("\u4e00" <= ch <= "\u9fff" for ch in compact_cjk):
        from .i18n import tw_entity_aliases
        tw_champs = tw_entity_aliases("champions")
        matches = set()
        for cid, info in champs.items():
            cand_names = [str((info or {}).get("name") or "").strip()]
            cand_names.extend(tw_champs.get(cid) or ())
            for cname in cand_names:
                c_compact = re.sub(r"[·•．.\s]+", "", str(cname).translate(_TRAD_TO_SIMP).strip())
                if len(c_compact) == len(compact_cjk) and sum(a != b for a, b in zip(compact_cjk, c_compact)) == 1:
                    matches.add(cid)
                    break
        if len(matches) == 1:
            return next(iter(matches))
    # Trailing single-char OCR bleed on 3+ CJK champion names (e.g. '金克丝二' -> '金克丝').
    if len(compact_cjk) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in compact_cjk):
        prefix_hit = catalog.resolve(compact_cjk[:-1], "champions")
        if prefix_hit:
            return prefix_hit
    # Nunu & Willump (5-char name '努努和威朗普') often gets stylized font OCR noise around '和...朗'.
    if (
        len(stripped) >= 5
        and "和" in stripped
        and any(ch in stripped for ch in ("朗", "威", "努", "普"))
        and "DA_Nunu19" in champs
    ):
        return "DA_Nunu19"
    return None


def _read_shop_label(text, score, label, catalog, client_mode):
    if not text or score < .50:
        return None
    if score >= .58:
        return _resolve_shop_champion(text, catalog)
    # Only relax confidence for a visible JCC card with contrasting text on a dark strip.
    if client_mode != "jcc" or not label.size:
        return None
    # Purple cards have a saturated blue channel even in the background.
    value = label.min(axis=2)
    if np.mean(value < 125) < .45 or np.count_nonzero(value > 145) < 10:
        return None
    name = str(text).strip().rstrip("：:。，,.")
    if not re.fullmatch(r"[\u4e00-\u9fff]+", name) or len(name) == 2:
        return None
    if len(name) == 1:
        return catalog.resolve(name, "champions")
    return _resolve_shop_champion(name, catalog)


def _detect_shop_upgrade_ready(rgb_strip, ox_px, oy_px, cw, ch, shop_dx, shop_dy, shop_sc, ratio=1.):
    """Detect TFT's native 2-star / 3-star upgrade-ready silver-white glow on each of the 5 shop slots (~0.05ms).

    Across all 5 cost tiers (1-cost..5-cost), normal shop cards have min(R,G,B) <= 30 on the bottom bar,
    while upgrade-ready glowing cards lift all 3 RGB channels so min(R,G,B) >= 60 (2x+ zero-overlap margin).
    """
    flags = [False] * 5
    if rgb_strip is None or rgb_strip.size == 0 or cw < 320 or ch < 240:
        return flags
    sh, sw = rgb_strip.shape[:2]
    s = ui_scale(cw, ch)
    size = s * ratio
    top = ch - size
    bar_y0 = max(0, round(top + (0.964 * ratio + shop_dy) * s) - oy_px)
    bar_y1 = min(sh, round(top + (0.990 * ratio + shop_dy) * s) - oy_px)
    bot_y0 = max(0, round(top + (0.991 * ratio + shop_dy) * s) - oy_px)
    bot_y1 = min(sh, round(top + (0.996 * ratio + shop_dy) * s) - oy_px)
    if bar_y1 <= bar_y0 + 2 or bot_y1 <= bot_y0 + 1:
        return flags
    step_h = SHOP_STEP_H * shop_sc
    card_w_h = SHOP_CARD_W_H * shop_sc
    start_cx = SHOP_CENTER_CX - (2.0 * step_h + card_w_h / 2.0)
    dx_px = shop_dx * cw
    for i in range(5):
        cx0 = start_cx + i * step_h
        card_x0 = round(cw / 2.0 + cx0 * s + dx_px) - ox_px
        card_x1 = round(cw / 2.0 + (cx0 + card_w_h) * s + dx_px) - ox_px
        card_w = card_x1 - card_x0
        if card_w < 24:
            continue
        bx0 = max(0, card_x0 + round(card_w * 0.55))
        bx1 = min(sw, card_x0 + round(card_w * 0.78))
        ex0 = max(0, card_x0 + round(card_w * 0.15))
        ex1 = min(sw, card_x0 + round(card_w * 0.85))
        if bx1 <= bx0 + 3 or ex1 <= ex0 + 6:
            continue
        bar = rgb_strip[bar_y0:bar_y1, bx0:bx1]
        bot = rgb_strip[bot_y0:bot_y1, ex0:ex1]
        if bar.size == 0 or bot.size == 0:
            continue
        bar_min = float(np.median(bar.reshape(-1, 3), axis=0).min())
        bot_min = float(np.median(bot.reshape(-1, 3), axis=0).min())
        if bar_min >= 46.0 and bot_min >= 44.0:
            flags[i] = True
    return flags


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


def _self_badge_crop(image):
    """Find the large gold chevron and portrait rim before trying generic HUD crops."""
    w, h = image.width, ui_scale(*image.size)
    # Reference geometry measured on a 2160p TW client, anchored to the right edge.
    scale = h / 2160
    strip = image.crop((max(0, w - round(320 * scale)), 0, w, round(h))).convert("RGB")
    roi = cv2.resize(np.asarray(strip), (320, 2160))
    gold = cv2.inRange(roi, (110, 65, 10), (210, 175, 115)) > 0
    # Two parallel gold edges above and below the number.
    rails = gold[:, 65:135].mean(axis=1)
    centers = np.flatnonzero((rails[:-68] > .74) & (rails[68:] > .74)) + 34
    hits = []
    for y in centers:
        if not 335 <= y <= 1814:
            continue
        if gold[y-4:y+5, 29:33].mean() <= .4:  # chevron tip
            continue
        if gold[y-87:y-76, 198:234].sum() < 42:  # large portrait rim
            continue
        arc = cv2.inRange(roi[y-5:y+78, 140:292], (205, 150, 0), (255, 230, 100))
        if cv2.countNonZero(arc) >= 20:
            hits.append(y)
    if not hits or max(hits) - min(hits) > 8:
        return None

    y = int(np.median(hits))
    patch = roi[y-25:y+25, 54:141]
    x, top, width, height = cv2.boundingRect(cv2.inRange(patch, (175, 160, 140), (255, 255, 255)))
    if not (6 <= width <= 82 and 23 <= height <= 40 and abs(x + width/2 - 43) <= 10):
        return None
    # Single digits need less padding than a full 100 HP label.
    if width <= 31:
        patch = patch[max(0, top-4):top+height+4, max(0, x-5):x+width+5]
    return cv2.cvtColor(patch, cv2.COLOR_RGB2BGR)


def _find_player_hp_crops(image, client_mode="tft"):
    """Locate the player's own highlighted HP badge on the right sidebar (supports TFT & JCC PC)."""
    w, h = image.width, ui_scale(*image.size)
    if w < 640 or h < 400:
        return []
    if str(client_mode or "tft").strip().lower() == "jcc":
        # Golden Spatula PC right HP rail: 8 rows at y=0.165..0.640, x=w-0.180*h..w-0.072*h.
        # The local player's row has a larger vertically-centered italic HP digit with NO username text below it
        # and no crossed-swords icon to its left.
        x0 = max(0, round(w - 0.178 * h))
        x1 = min(w, round(w - 0.072 * h))
        y0 = max(0, round(0.164 * h))
        y1 = min(h, round(0.645 * h))
        if x1 <= x0 + 16 or y1 <= y0 + 24:
            return []
        roi = np.asarray(image.crop((x0, y0, x1, y1)).convert("RGB"))
        if roi.size == 0:
            return []
        rh, rw = roi.shape[:2]
        # Skip combat damage recap panel (which has bright cyan/orange damage bars instead of HP leaderboard).
        r_all, g_all, b_all = roi[:, :, 0].astype(np.float32), roi[:, :, 1].astype(np.float32), roi[:, :, 2].astype(np.float32)
        if float(((b_all > 165) & (g_all > 135) & (r_all < 90)).mean()) > 0.015:
            return []
        if float(((r_all > 180) & (g_all > 65) & (g_all < 145) & (b_all < 65)).mean()) > 0.015:
            return []
        row_step = 0.0592 * h
        row_h = max(24, round(0.0560 * h))
        cands = []
        # On tall windows the leaderboard can shift by part of a row. Try a
        # half-row phase only if no badge passed the normal alignment checks.
        for idx in range(16 if h < image.height else 8):
            if idx == 8 and cands:
                break
            ry0 = round((idx % 8 + (0.5 if idx >= 8 else 0.0)) * row_step)
            ry1 = min(rh, ry0 + row_h)
            if ry1 - ry0 < 18:
                continue
            row = roi[ry0:ry1, :]
            gray = cv2.cvtColor(row, cv2.COLOR_RGB2GRAY).astype(np.float32)
            bg_med = float(np.median(gray[:, int(rw * 0.10):int(rw * 0.90)]))
            if bg_med > 95.0:
                continue
            bright = gray > max(95.0, bg_med + 42.0)
            h_row = ry1 - ry0
            # Own HP digits are centered vertically (0.20..0.72) on the right side (0.48..0.96),
            # with NO username text in the bottom strip (0.72..0.94) and NO sword icon in the mid-left (0.20..0.46).
            hp_region = gray[int(h_row * 0.22):int(h_row * 0.72), int(rw * 0.48):int(rw * 0.96)]
            # Under the augment veil, digit highlights fall below 120 and names disappear.
            # Require a visible white digit core before comparing sidebar rows.
            if (hp_region > 155).mean() < .04:
                continue
            mid_hp = float((hp_region > max(95.0, bg_med + 42.0)).mean())
            bot_name = float(bright[int(h_row * 0.70):int(h_row * 0.94), int(rw * 0.12):int(rw * 0.96)].mean())
            left_ico = float(bright[int(h_row * 0.16):int(h_row * 0.56), int(rw * 0.18):int(rw * 0.44)].mean())
            if mid_hp >= 0.06:
                score = (mid_hp * 20.0) - (bot_name * 45.0) - (left_ico * 18.0)
                cands.append((score, ry0, ry1))
        if not cands:
            return []
        cands.sort(key=lambda t: -t[0])
        out = []
        for _, ry0, ry1 in cands[:1]:
            h_row = ry1 - ry0
            cy0 = max(0, ry0 + int(h_row * 0.10))
            cy1 = min(rh, ry0 + int(h_row * 0.78))
            patch = roi[cy0:cy1, int(rw * 0.46):int(rw * 0.98)]
            if patch.size > 0 and patch.shape[0] >= 8 and patch.shape[1] >= 8:
                out.append(cv2.cvtColor(patch, cv2.COLOR_RGB2BGR))
        return out
    badge = _self_badge_crop(image)
    if badge is not None:
        return [badge]
    x0 = max(0, round(w - 0.152 * h))
    x1 = min(w, round(w - 0.082 * h))
    y0 = max(0, round(0.155 * h))
    y1 = min(h, round(0.840 * h))
    if x1 <= x0 + 16 or y1 <= y0 + 24:
        return []
    roi = np.asarray(image.crop((x0, y0, x1, y1)).convert("RGB"))
    if roi.size == 0:
        return []
    r, g, b = roi[:, :, 0].astype(np.float32), roi[:, :, 1].astype(np.float32), roi[:, :, 2].astype(np.float32)
    dark = (r < 55.0) & (g < 65.0) & (b < 75.0)
    gold = (r > 135.0) & (g > 105.0) & (b < 95.0) & ((r - b) > 50.0)
    white = (r > 185.0) & (g > 185.0) & (b > 185.0)
    bh = max(18, round(0.036 * h))
    rh, rw = roi.shape[:2]
    if rh < bh or rw < 16:
        return []
    step = max(2, bh // 8)
    cands = []
    for y in range(0, max(1, rh - bh), step):
        sub_dark = float(dark[y:y + bh, int(rw * 0.18):int(rw * 0.92)].mean())
        if sub_dark < 0.35:
            continue
        wf = float(white[y + int(bh * 0.18):y + int(bh * 0.82), int(rw * 0.20):int(rw * 0.92)].mean())
        if not (0.025 <= wf <= 0.40):
            continue
        edge_gold = float(gold[y:y + bh, :].sum()) / max(bh, 1)
        if edge_gold < 1.2:
            continue
        score = edge_gold * 0.5 + sub_dark * 4.0 + min(wf, 0.20) * 10.0
        cands.append((score, y))
    if not cands:
        return []
    cands.sort(key=lambda t: -t[0])
    picked_ys = []
    for _, y in cands:
        if all(abs(y - py) > bh for py in picked_ys):
            picked_ys.append(y)
        if len(picked_ys) >= 2:
            break
    out = []
    for y in picked_ys:
        pad = max(3, bh // 6)
        cy0 = max(0, y - pad)
        cy1 = min(rh, y + bh + pad)
        patch = roi[cy0:cy1, int(rw * 0.14):int(rw * 0.96)]
        if patch.size > 0 and patch.shape[0] >= 8 and patch.shape[1] >= 8:
            out.append(cv2.cvtColor(patch, cv2.COLOR_RGB2BGR))
    return out


def _jcc_trait_rail_contrast(image, g, x0_h, x1_h, trait_dx):
    w, h = image.width, ui_scale(*image.size)
    tx0 = max(0, min(w - 1, round(x0_h * h + trait_dx * w)))
    tx1 = max(tx0 + 4, min(w, round(x1_h * h + trait_dx * w)))
    strip = np.asarray(image.crop((tx0, 0, tx1, round(h))))
    if strip.ndim != 3 or not strip.size:
        return -1e9, 0.0, 0.0
    dark_row = (strip.mean(axis=2) < 82).mean(axis=1)
    step_px = g["trait_step_y"] * h
    half_band = max(2, round(0.015 * h))
    gap_band = max(2, round(0.005 * h))
    best_score, best_dy = -1e9, 0.0
    zero_score = 0.0
    for dy_step in range(-2, 16):  # -0.004 .. +0.030 in 0.002 steps
        cand_dy = dy_step * 0.002
        s_val = 0.0
        for ri in range(6):
            cy = round((g["trait_y0"] + g["trait_step_y"] * ri + cand_dy + 0.001) * h)
            gy = round(cy + step_px * 0.5)
            if 0 <= cy - half_band and cy + half_band < h:
                s_val += float(dark_row[cy - half_band:cy + half_band + 1].mean())
            if 0 <= gy - gap_band and gy + gap_band < h:
                s_val -= float(dark_row[gy - gap_band:gy + gap_band + 1].mean())
        if dy_step == 0:
            zero_score = s_val
        if s_val > best_score:
            best_score = s_val
            best_dy = cand_dy
    return best_score, best_dy, zero_score


def _trait_x_shift_h(image, g, trait_dx, client_mode):
    """Detect JCC's left-shift (~-0.070h) of the trait rail when the left item bench is empty."""
    if client_mode != "jcc":
        return 0.0
    s_std, _, _ = _jcc_trait_rail_contrast(image, g, 0.172, 0.225, trait_dx)
    s_col, _, _ = _jcc_trait_rail_contrast(image, g, 0.088, 0.145, trait_dx)
    if s_col > 1.20 and s_std < 0.80 and s_col > s_std + 0.70:
        return -0.070
    return 0.0


def _trait_offset(image, g, trait_dx, client_mode, *, x_shift_h=0.0):
    trait_dy = 0.0
    if client_mode == "jcc":
        # Golden Spatula's trait rail shifts vertically (~+0.010*h) when scrolled to page 2 (11+ traits, '^' arrow).
        # Snap trait_dy in <0.2ms by maximizing dark semi-transparent trait-plate coverage at row centers vs gaps.
        best_score, best_dy, zero_score = _jcc_trait_rail_contrast(
            image,
            g,
            g["trait_x0_h"] + x_shift_h + 0.004,
            g["trait_x0_h"] + x_shift_h + 0.068,
            trait_dx,
        )
        # Only shift off calibrated Page-1 y0 when Page-2 scroll produces a clear dark-plate jump
        if best_score > 0.60 and (best_score - zero_score) >= 0.80:
            trait_dy = best_dy
    return trait_dy


def _trait_crops(image, g, trait_dx, trait_dy, *, x_shift_h=0.0):
    w, h = image.width, ui_scale(*image.size)
    crops = {}

    def crop(x0, y0, x1, y1):
        dx = trait_dx * w
        rect = (max(0, round((x0 + x_shift_h) * h + dx)), max(0, round(y0 * h)),
                min(w, round((x1 + x_shift_h) * h + dx)), min(round(h), round(y1 * h)))
        return _bgr(image, rect)

    # Inactive labels start further left because they lack the active count badge.
    tdy0, tdy1 = g.get("trait_label_dy", (-0.0155, 0.0065))
    for i in range(10):
        y = g["trait_y0"] + g["trait_step_y"] * i + trait_dy
        label = crop(g["trait_x0_h"], y + tdy0, g["trait_x1_h"], y + tdy1)
        if np.mean(label.min(axis=2) > 90) >= .020:
            crops[f"trait_{i}"] = label
            cnt_box = crop(g["trait_cnt_x0_h"], y-.0155, g["trait_cnt_x1_h"], y+.0155)
            # Active trait count badges have crisp bright white digits (min_rgb > 160); grey inactive names do not.
            if np.mean(cnt_box.min(axis=2) > 160) >= .018:
                crops[f"tcnt_{i}"] = cnt_box

    return crops


def _parse_trait_rows(readings, catalog):
    traits = {}
    hints = {}
    for field, (text, score) in readings.items():
        if field.startswith("tcnt_") and text and score >= .72:
            digits = re.sub(r"[^0-9]", "", text)
            if len(digits) == 2 and digits.startswith("1") and digits != "10":
                digits = digits[-1]
            if digits and 1 <= int(digits) <= 10:
                hints[field[5:]] = int(digits)
    for field, (text, score) in readings.items():
        if field.startswith("trait_"):
            trait = _parse_trait(text, score, catalog, count_hint=hints.get(field[6:]))
            if trait:
                traits.setdefault(trait["id"], trait)
    return traits


def _reference_view(image, *, anchor="center"):
    """Feed height-based legacy readers a pixel-preserving reference viewport."""
    w, h = image.size
    size = ui_scale(w, h)
    width, height = round(size * 16 / 9), round(size)
    if (width, height) == image.size:
        return image
    x = (w - width) // 2
    y = 0 if anchor == "top" else (h - height) // 2
    return image.crop((x, y, x + width, y + height))


def _bgr(image, rect):
    return cv2.cvtColor(np.asarray(image.crop(rect)), cv2.COLOR_RGB2BGR)


def _augment_region(image, regions, field, dy=0.):
    w, h = image.size
    x, y, rw, rh = regions[field]
    if list(regions[field]) == DEFAULT_REGIONS[field]:
        anchor = "top" if field == "stage" else "center"
        rect = reference_rect(w, h, (x, y, x + rw, y + rh), anchor=anchor, dy=dy)
    else:
        # User-drawn boxes are already relative to this window's aspect.
        rect = (round(x*w), max(0, round((y+dy)*h)), round((x+rw)*w), min(h, round((y+rh+dy)*h)))
    return _bgr(image, rect)


def _text_crops(image, calibration=None, scan_augments=True, client_mode="tft", *, trait_dy=None, trait_x_shift_h=None):
    """Use relative HUD slots (optionally shifted by user calibration). All crops go through one BGR batch."""
    w, h = image.size
    g = get_geometry(client_mode)
    cal = calibration if calibration is not None else load_calibration(client_mode=client_mode)
    aug_dy, trait_dx = cal["aug_dy"], cal["trait_dx"]

    def hcrop(*rect):
        return _bgr(image, centered_rect(w, h, rect))

    def stage_crop(key):
        return _bgr(image, reference_rect(w, h, g[key]))

    def hud_crop(key):
        return _bgr(image, bottom_hud_rect(w, h, g[key], cal))

    gold_crop = hud_crop("gold_hrect")
    if client_mode == "jcc":
        # Exclude the animated coin, upper sparkle, and diagonal right bezel.
        gh, gw = gold_crop.shape[:2]
        gold_crop = gold_crop[round(gh*.25):round(gh*.79), round(gw*.13):round(gw*.555)]
    crops = {
        "stage": _trim_title_crop(stage_crop("stage_rect")),
        "level": _trim_hud_text(hud_crop("level_hrect"), gold=False),
        "gold": _trim_hud_text(gold_crop, gold=True),
    }
    stage_alt_raw = stage_crop("stage_alt_rect")
    if _has_bright_text(stage_alt_raw):
        crops["stage_alt"] = _trim_title_crop(stage_alt_raw)
    # Stage 1 (1-1~1-4) top bar only has 4 round pips and is center-aligned, shifting "1-2"/"1-3" rightward.
    stage_s1_raw = stage_crop("stage_s1_rect")
    if _has_bright_text(stage_s1_raw):
        crops["stage_s1"] = _trim_title_crop(stage_s1_raw)
    level_alt_raw = hud_crop("level_alt_hrect")
    if _has_bright_text(level_alt_raw):
        crops["level_alt"] = _trim_hud_text(level_alt_raw, gold=False)

    for i, rect in enumerate(shop_label_rects(w, h, g, cal)):
        if rect[3] <= rect[1]:
            continue  # Manual offset moved the name entirely below the frame.
        label = _bgr(image, rect)
        enhanced = _enhance_shop_label(label)
        crops[f"shop_{i+1}"] = enhanced if enhanced.size else label

    if trait_x_shift_h is None:
        trait_x_shift_h = _trait_x_shift_h(image, g, trait_dx, client_mode)
    if trait_dy is None:
        trait_dy = (
            _trait_offset(image, g, trait_dx, client_mode, x_shift_h=trait_x_shift_h)
            if trait_x_shift_h
            else _trait_offset(image, g, trait_dx, client_mode)
        )
    crops.update(
        _trait_crops(image, g, trait_dx, trait_dy, x_shift_h=trait_x_shift_h)
        if trait_x_shift_h
        else _trait_crops(image, g, trait_dx, trait_dy)
    )

    # Include augment title slots only when needed (skipping ~9 OCR crops on non-augment rounds saves ~40% OCR time).
    if scan_augments:
        aug_regions = load_augment_regions(image.size)
        aug_centers = g["aug_centers"]
        aug_hw = g["aug_half_w"]
        for idx, field in enumerate(("choice_1", "choice_2", "choice_3")):
            if client_mode == "tft":
                patch = _augment_region(image, aug_regions, field, aug_dy)
                if _has_bright_text(patch):
                    crops[field] = _extract_title_line(patch)
            cx = aug_centers[idx]
            p_up = hcrop(cx - aug_hw, g["aug_up_y0"] + aug_dy, cx + aug_hw, g["aug_up_y1"] + aug_dy)
            if _has_bright_text(p_up):
                crops[f"{field}_u"] = _extract_title_line(p_up)
            p_lo = hcrop(cx - aug_hw, g["aug_lo_y0"] + aug_dy, cx + aug_hw, g["aug_lo_y1"] + aug_dy)
            if _has_bright_text(p_lo):
                crops[f"{field}_l"] = _extract_title_line(p_lo)
    # Right-sidebar player HP chevron badge (0-2 tiny crops, ~0.5ms inside the single batch)
    for hp_i, hp_bgr in enumerate(_find_player_hp_crops(image, client_mode=client_mode)):
        crops[f"hp_{hp_i}"] = hp_bgr
    return crops


def _timed(fn, *args, **kwargs):
    start = perf_counter()
    result = fn(*args, **kwargs)
    return result, round((perf_counter() - start) * 1000, 1)


class FastBoardScanner:
    """Reuse per catalog snapshot. An injected ocr must accept a TextRecInput.

    Recap heroes describe the visible combat report. Special portraits remain
    in recap_specials, outside the regular roster used for recommendations.
    """

    def __init__(self, catalog, ocr=None, icons=None, recap=None, pillar=None, anvil=None):
        self.catalog = catalog
        self.client_mode = str((catalog.pack or {}).get("client_mode") or "tft").strip().lower()
        self.ocr = ocr
        self._lock = Lock()
        self.icons = icons if icons is not None else ItemIcons(catalog)
        self.recap = recap if recap is not None else RecapRecognizer(catalog)
        self.pillar = pillar if pillar is not None else AugmentPillarRecognizer(catalog)
        self.anvil = anvil if anvil is not None else ArtifactAnvilRecognizer(catalog)

    def _recognize(self, crops):
        if not crops:
            class _EmptyBatch:
                txts = ()
                scores = ()
            return _EmptyBatch()
        safe_crops = []
        for crop in crops:
            if isinstance(crop, np.ndarray) and crop.ndim == 3 and crop.shape[0] >= 4 and crop.shape[1] >= 4:
                safe_crops.append(crop)
            else:
                safe_crops.append(np.zeros((32, 64, 3), np.uint8))
        with self._lock:
            if self.ocr is None:
                self.ocr = _local_recognizer()
            batch = self.ocr(TextRecInput(img=safe_crops))
            txts = list(getattr(batch, "txts", None) or ())
            scores = list(getattr(batch, "scores", None) or ())
            if len(txts) < len(safe_crops):
                txts.extend([""] * (len(safe_crops) - len(txts)))
            if len(scores) < len(safe_crops):
                scores.extend([0.0] * (len(safe_crops) - len(scores)))
            class _SafeBatch:
                pass
            out = _SafeBatch()
            out.txts = txts[:len(safe_crops)]
            out.scores = scores[:len(safe_crops)]
            return out

    def warmup(self):
        """Load and prime only the recognition session, returning milliseconds."""
        return _timed(self._recognize, [np.zeros((32, 72, 3), np.uint8)])[1]

    def _read_text(self, image, calibration=None, scan_augments=True):
        cal = calibration if calibration is not None else load_calibration(client_mode=self.client_mode)
        geometry = get_geometry(self.client_mode)
        trait_x_shift_h = _trait_x_shift_h(image, geometry, cal["trait_dx"], self.client_mode)
        trait_dy = (
            _trait_offset(image, geometry, cal["trait_dx"], self.client_mode, x_shift_h=trait_x_shift_h)
            if trait_x_shift_h
            else _trait_offset(image, geometry, cal["trait_dx"], self.client_mode)
        )
        crops = _text_crops(
            image,
            cal,
            scan_augments,
            self.client_mode,
            trait_dy=trait_dy,
            trait_x_shift_h=trait_x_shift_h,
        )
        batch = self._recognize(list(crops.values()))
        values = {"stage": None, "level": None, "gold": None, "hp": None}
        stage_alt_val = None
        stage_s1_val = None
        level_alt_val = None
        hud_raw = {}
        shop, shop_raw = [None] * 5, [""] * 5
        rail = {}
        raw_choices = {}
        for field, text, score in zip(crops, batch.txts, batch.scores):
            if field in values or field in ("level_alt", "stage_alt", "stage_s1"):
                hud_raw[field] = {"text": text or "", "score": round(float(score or 0), 3)}
            if field.startswith("hp_") and values["hp"] is None and text:
                min_hp_score = 0.80 if self.client_mode == "jcc" else 0.88
                if float(score or 0) >= min_hp_score:
                    clean_hp = str(text).strip()
                    if not clean_hp.isdigit() and self.client_mode == "jcc":
                        # Combat status dots/sword glyphs ('...70', 'X70') can precede HP digits in JCC.
                        hp_m = re.search(r"(?<!\d)(\d{1,3})$", clean_hp)
                        clean_hp = hp_m[1] if hp_m else ""
                    if clean_hp.isdigit():
                        hp_val = int(clean_hp)
                        if 1 <= hp_val <= 100:
                            values["hp"] = hp_val
                            hud_raw["hp"] = {"text": clean_hp, "score": round(float(score or 0), 3)}
            if field.startswith("shop_"):
                shop_raw[int(field[-1]) - 1] = text or ""
            if field.startswith(("tcnt_", "trait_")):
                rail[field] = (text, float(score or 0))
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
                stage_alt_val = _parse_hud_number(text, "stage", client_mode=self.client_mode)
            elif field == "stage_s1" and text and score >= 0.78:
                stage_s1_val = _parse_hud_number(text, "stage", client_mode=self.client_mode)
            elif field == "level_alt" and text:
                has_lv_ctx = any(k in text.lower() for k in ("级", "級", "/", "lv"))
                if (has_lv_ctx and score >= 0.75) or (not has_lv_ctx and score >= 0.90):
                    level_alt_val = _parse_hud_number(text, "level", client_mode=self.client_mode)
            elif field in ("level", "gold") and text and score >= .78:
                values[field] = _parse_hud_number(text, field, client_mode=self.client_mode)
            elif field.startswith("shop_"):
                shop[int(field[-1])-1] = _read_shop_label(text, score, crops[field], self.catalog, self.client_mode)
            elif field == "stage" and text and score >= .80:
                values[field] = _parse_hud_number(text, field, client_mode=self.client_mode)
        traits = _parse_trait_rows(rail, self.catalog)
        if trait_dy and len(traits) < 2:
            breakpoints = sum(
                bool(re.fullmatch(r"\D*\d+(?:\s*[/／]\s*\d+)+\s*", text or ""))
                for field, (text, _) in rail.items() if field.startswith("trait_")
            )
            if breakpoints >= 3:
                default = (
                    _trait_crops(image, geometry, cal["trait_dx"], 0.0, x_shift_h=trait_x_shift_h)
                    if trait_x_shift_h
                    else _trait_crops(image, geometry, cal["trait_dx"], 0.0)
                )
                retry = self._recognize(list(default.values()))
                alternate = _parse_trait_rows(dict(zip(default, zip(retry.txts, retry.scores))), self.catalog)
                if len(alternate) > len(traits):
                    traits = alternate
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

        layout = "pvp"
        auto_shop_dx = 0.0
        _reconcile_augment_round_tiers(raw_choices, self.catalog)
        matched_choices = [raw_choices[i]["id"] for i in (1, 2, 3) if i in raw_choices and raw_choices[i]["id"]]
        augment_choices = [raw_choices.get(i, {}).get("id") or "" for i in (1, 2, 3)] if len(set(matched_choices)) >= 2 else []
        augment_readings = [raw_choices.get(i, {"slot": i, "raw": "", "confidence": 0.0, "id": None, "name": None})
                            for i in (1, 2, 3)] if augment_choices else []
        # When an augment modal hides the bottom shop bar, bare digits from background graphics should not overwrite level.
        if augment_choices and values["gold"] is None and not any(shop):
            lv_raw = str((hud_raw.get("level") or {}).get("text") or "").strip().lower()
            if lv_raw and not any(k in lv_raw for k in ("级", "級", "lv")):
                values["level"] = None
        aug_raw = {str(k): {"raw": v["raw"], "score": round(v["confidence"], 3), "id": v["id"]}
                   for k, v in raw_choices.items() if v.get("raw")}
        shop_upgrade_ready = _detect_shop_upgrade_ready(
            np.asarray(image.convert("RGB")), 0, 0, image.size[0], image.size[1],
            cal["shop_dx"], cal["shop_dy"], cal["shop_w_scale"], cal.get("ui_scale_ratio", 1.),
        )
        return {**values, "hud_raw": hud_raw, "aug_raw": aug_raw, "shop_units": shop, "shop_raw": shop_raw,
                "shop_upgrade_ready": shop_upgrade_ready,
                "layout": layout, "auto_shop_dx": auto_shop_dx, "prep_confirmed": False,
                "traits": list(traits.values()), "augment_choices": augment_choices, "augment_readings": augment_readings}

    def read_augment_boxes(self, image, regions):
        """Fast rec-only batch OCR for AugmentOCRAdvisor (~35ms)."""
        if image.mode != "RGB":
            image = image.convert("RGB")
        fields, crops = [], []
        for field in ("choice_1", "choice_2", "choice_3", "stage"):
            if field not in regions:
                continue
            bgr = _augment_region(image, regions, field)
            crops.append(_extract_title_line(bgr) if field.startswith("choice_") else bgr)
            fields.append(field)
        if not crops:
            return {}
        batch = self._recognize(crops)
        return {field: {"text": text or "", "confidence": float(score or 0)}
                for field, text, score in zip(fields, batch.txts, batch.scores)}

    def scan_augment_choices_only(self, image, calibration=None, client_mode=None):
        """Ultra-fast (~50ms) augment-modal-only OCR for live reroll & modal-close tracking."""
        started = perf_counter()
        if image.mode != "RGB":
            image = image.convert("RGB")
        mode = client_mode or self.client_mode
        cal = calibration if calibration is not None else load_calibration(client_mode=mode)
        bounds = content_bounds(*image.size, cal)
        if bounds != (0, 0, *image.size):
            image = image.crop(bounds)
        w, h = image.size
        aug_dy = cal["aug_dy"]
        aug_regions = load_augment_regions(image.size)
        aug_centers = (-0.370, 0.0, 0.370) if mode == "jcc" else (-0.385, 0.0, 0.385)

        def hcrop(*rect):
            return _bgr(image, centered_rect(w, h, rect))

        crops = {}
        for idx, field in enumerate(("choice_1", "choice_2", "choice_3")):
            if mode == "jcc":
                cx = aug_centers[idx]
                p_jcc = hcrop(cx - 0.140, 0.422 + aug_dy, cx + 0.140, 0.478 + aug_dy)
                if _has_bright_text(p_jcc):
                    crops[field] = _extract_title_line(p_jcc)
                p_jcc2 = hcrop(cx - 0.150, 0.402 + aug_dy, cx + 0.150, 0.495 + aug_dy)
                if _has_bright_text(p_jcc2):
                    crops[f"{field}_u"] = _extract_title_line(p_jcc2)
                continue
            patch = _augment_region(image, aug_regions, field, aug_dy)
            if _has_bright_text(patch):
                crops[field] = _extract_title_line(patch)
            cx = aug_centers[idx]
            p_up = hcrop(cx - 0.155, 0.402 + aug_dy, cx + 0.155, 0.484 + aug_dy)
            if _has_bright_text(p_up):
                crops[f"{field}_u"] = _extract_title_line(p_up)
            p_lo = hcrop(cx - 0.155, 0.472 + aug_dy, cx + 0.155, 0.532 + aug_dy)
            if _has_bright_text(p_lo):
                crops[f"{field}_l"] = _extract_title_line(p_lo)

        raw_choices = {}
        if crops:
            batch = self._recognize(list(crops.values()))
            for field, text, score in zip(crops, batch.txts, batch.scores):
                slot = int(field.split("_")[1])
                identifier, quality = _resolve_augment_ocr_detailed(text, float(score or 0), self.catalog)
                matched_name = self.catalog.name(identifier) if identifier else None
                cand = {
                    "slot": slot, "raw": text or "", "confidence": float(score or 0),
                    "id": identifier, "name": matched_name, "_quality": quality,
                }
                prev = raw_choices.get(slot)
                cand_rank = (1 if cand["id"] else 0, quality, len(matched_name or ""), cand["confidence"])
                prev_rank = (
                    (1 if prev["id"] else 0, prev.get("_quality", 0), len(prev.get("name") or ""), prev["confidence"])
                    if prev is not None else (-1, -1, -1, -1.0)
                )
                if cand_rank > prev_rank:
                    raw_choices[slot] = cand

        _reconcile_augment_round_tiers(raw_choices, self.catalog)
        matched_choices = [raw_choices[i]["id"] for i in (1, 2, 3) if i in raw_choices and raw_choices[i]["id"]]
        augment_choices = [raw_choices.get(i, {}).get("id") or "" for i in (1, 2, 3)] if len(set(matched_choices)) >= 2 else []
        augment_readings = [raw_choices.get(i, {"slot": i, "raw": "", "confidence": 0.0, "id": None, "name": None})
                            for i in (1, 2, 3)] if augment_choices else []
        aug_raw = {str(k): {"raw": v["raw"], "score": round(v["confidence"], 3), "id": v["id"]}
                   for k, v in raw_choices.items() if v.get("raw")}
        modal_icons = (
            crop_modal_augment_icons(_reference_view(image), client_mode=mode)
            if augment_choices else []
        )
        return {
            "augment_choices": augment_choices,
            "augment_readings": augment_readings,
            "aug_raw": aug_raw,
            "modal_augment_icons": modal_icons,
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    def scan_armory_only(self, image):
        """Ultra-fast (<20ms) bottom-bar Armory/Anvil detector (Component / Completed / Artifact / Radiant / Emblem)."""
        started = perf_counter()
        if self.anvil is None or image is None:
            return {"armory_kind": None, "armory_choices": [], "artifact_choices": [], "elapsed_ms": 0.0}
        if image.mode != "RGB":
            image = image.convert("RGB")
        anvil_res = self.anvil.read(_reference_view(image))
        return {
            "armory_kind": anvil_res.get("armory_kind"),
            "armory_choices": list(anvil_res.get("armory_choices") or []),
            "artifact_choices": list(anvil_res.get("artifact_choices") or []),
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    def scan_shop_strip(self, strip_image, client_size, rel_box, calibration=None, prefer_tockers=False, fast_pvp_only=True):
        """Ultra-fast single-path 5-slot PvP shop OCR (~25-35ms)."""
        started = perf_counter()
        if strip_image.mode != "RGB":
            strip_image = strip_image.convert("RGB")
        cw, ch = client_size
        rx0, ry0, _, _ = rel_box
        g = get_geometry(self.client_mode)
        cal = calibration if calibration is not None else load_calibration(client_mode=self.client_mode)
        shop_dx, shop_dy, shop_sc = cal["shop_dx"], cal["shop_dy"], cal["shop_w_scale"]
        sw, sh = strip_image.size
        ox_px = max(0, round(rx0 * cw))
        oy_px = max(0, round(ry0 * ch))
        left, top, right, bottom = content_bounds(cw, ch, cal)
        cw, ch = right - left, bottom - top
        ox_px, oy_px = ox_px - left, oy_px - top
        items = []
        for i, (x0, y0, x1, y1) in enumerate(shop_label_rects(cw, ch, g, cal)):
            left, top = max(0, x0 - ox_px), max(0, y0 - oy_px)
            right, bottom = min(sw, x1 - ox_px), min(sh, y1 - oy_px)
            if right <= left + 6 or bottom <= top + 4:
                continue
            bgr = _enhance_shop_label(_bgr(strip_image, (left, top, right, bottom)))
            if bgr.size > 0 and bgr.shape[1] >= 4:
                items.append((i, bgr))

        shop, raw_texts = [None] * 5, [""] * 5
        if items:
            batch = self._recognize([it[1] for it in items])
            for (idx, label), text, score in zip(items, batch.txts, batch.scores):
                raw_texts[idx] = text or ""
                shop[idx] = _read_shop_label(text, score, label, self.catalog, self.client_mode)

        shop_upgrade_ready = _detect_shop_upgrade_ready(
            np.asarray(strip_image), ox_px, oy_px, cw, ch, shop_dx, shop_dy, shop_sc, cal.get("ui_scale_ratio", 1.),
        )
        manual_override = abs(shop_dx) >= 1e-4
        layout = "custom" if manual_override else "pvp"
        auto_dx = shop_dx if manual_override else 0.0

        return {
            "shop_units": shop,
            "shop_raw": raw_texts,
            "shop_upgrade_ready": shop_upgrade_ready,
            "layout": layout,
            "auto_shop_dx": auto_dx,
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    def scan_shop_only(self, image, calibration=None):
        """Fast shop-only OCR from a full game frame."""
        cal = calibration if calibration is not None else load_calibration(client_mode=self.client_mode)
        w, h = image.size
        x, y, sw, sh = shop_strip_rect(0, 0, w, h, cal, client_mode=self.client_mode)
        crop_box = (x, y, x + sw, min(h, y + sh))
        rel_box = (x / w, y / h, (x + sw) / w, crop_box[3] / h)
        return self.scan_shop_strip(image.crop(crop_box), (w, h), rel_box, calibration=cal)

    def scan(self, image, calibration=None, scan_augments=True):
        """Scan a PIL client-area screenshot without assigning recap units to current slots."""
        start = perf_counter()
        # Decode lazy images before sharing the read-only pixels between workers.
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.load()
        bounds = content_bounds(*image.size, calibration)
        if bounds != (0, 0, *image.size):
            image = image.crop(bounds)
        timings = {"load_ms": round((perf_counter() - start) * 1000, 1)}
        with ThreadPoolExecutor(max_workers=3) as workers:
            # Inventory is anchored top-left, even on an ultrawide viewport.
            rail = image if ui_scale(*image.size) == image.height else _reference_view(image, anchor="top")
            inventory_job = workers.submit(_timed, scan_inventory, rail, self.icons, self.client_mode)
            slots_job = workers.submit(_timed, scan_unit_slots, image, self.icons)
            recap_job = workers.submit(_timed, self.recap.read, image, client_mode=self.client_mode)
            result, timings["ocr_ms"] = _timed(self._read_text, image, calibration, scan_augments)
            inventory, timings["inventory_ms"] = inventory_job.result()
            slots, timings["slots_ms"] = slots_job.result()
            recap, timings["recap_ms"] = recap_job.result()

        if (self.client_mode == "jcc" and result.get("stage") is None and result.get("hp") is None
                and not result.get("traits") and not any(result.get("shop_units") or ())):
            slots = []
            result.update(level=None, gold=None)

        raw_inv = list(inventory.get("items") or [])
        has_reforger = any("reforger" in str(item).casefold() for item in raw_inv)
        has_salvager = any("salvager" in str(item).casefold() for item in raw_inv)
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
        in_combat = bool(has_enemy_healthbars(image))
        # Detect Stage 1-1 Gwen Scissors opening encounter banner (only runs on Stage 1-1, ~12ms).
        gwen_salvage_encounter = False
        st_str = str(result.get("stage") or "")
        # Stage 1-1 (opening carousel/portal) has no left item bench yet; also suppress lone emblem
        # false positives on Stage 1-2 transition frames where HUD/shop/traits are completely absent.
        if st_str == "1-1":
            items = []
            has_reforger = False
            has_salvager = False
        elif (
            st_str == "1-2"
            and result.get("gold") is None
            and not any(result.get("shop_units") or ())
            and not (result.get("traits") or ())
            and len(items) == 1
            and "Emblem" in items[0]
            and not any(row.get("id") == items[0] and row.get("score", 0) >= .84
                        and row.get("margin", 0) >= .25 for row in inventory.get("evidence", ()))
        ):
            items = []
        if st_str == "1-1":
            try:
                iw, ih = image.size
                b1 = _bgr(image, reference_rect(iw, ih, (.38, .092, .62, .122)))
                b2 = _bgr(image, reference_rect(iw, ih, (.38, .118, .62, .148)))
                eb = self._recognize([b1, b2])
                etxt = "".join(str(t or "") for t in (eb.txts or ()))
                if (any(g in etxt for g in ("格温", "格溫", "关", "關")) and any(k in etxt for k in ("剪", "打捞", "打撈", "拆"))) or "打捞术" in etxt or "打撈術" in etxt:
                    gwen_salvage_encounter = True
            except Exception:
                pass
        # Read left-side augment pedestal icons (~5-25ms) when augment modal is NOT open and Stage >= 2-1.
        pillar_res = {"count": 0, "augments": [], "slots": [], "patches": [], "elapsed_ms": 0.0}
        modal_augment_icons = []
        if result.get("augment_choices"):
            try:
                modal_augment_icons = crop_modal_augment_icons(_reference_view(image), client_mode=self.client_mode)
            except Exception:
                modal_augment_icons = []
        elif (
            self.pillar is not None
            and not st_str.startswith("1-")
        ):
            try:
                pillar_res = self.pillar.read(_reference_view(image, anchor="top"), stage=result.get("stage"), client_mode=self.client_mode)
                timings["pillar_ms"] = pillar_res.get("elapsed_ms", 0.0)
            except Exception:
                pass
        # Detect 3-5 choice Armory modals (Artifact / Radiant / Completed / Component, <4ms on normal frames).
        anvil_choices = []
        armory_kind = None
        armory_choices = []
        shop_active = sum(1 for u in (result.get("shop_units") or ()) if u) >= 2
        if self.anvil is not None and not result.get("augment_choices"):
            try:
                anvil_res = self.anvil.read(_reference_view(image))
                ak = anvil_res.get("armory_kind")
                ac = list(anvil_res.get("armory_choices") or [])
                # Anvil/Armory modals replace the bottom shop strip; guard non-artifact armories if normal shop is visible.
                if ac and (ak == "artifact" or not shop_active):
                    armory_kind = ak
                    armory_choices = ac
                    anvil_choices = list(anvil_res.get("artifact_choices") or [])
                timings["anvil_ms"] = anvil_res.get("elapsed_ms", 0.0)
            except Exception:
                pass
        result.update(inventory_items=items,
                      inventory_components=dict(Counter(item for item in items if "Component_" in item)),
                      has_reforger=has_reforger,
                      has_salvager=has_salvager,
                      gwen_salvage_encounter=gwen_salvage_encounter,
                      equipped_items=equipped, bench_equipped_items=bench_equipped,
                      in_combat=bool(in_combat),
                      recap_units=units, recap_specials=specials,
                      recap_unconfirmed=sum(1 for r in (recap.get("rows") or ()) if r.get("status") != "matched"),
                      pillar_augments=list(pillar_res.get("augments") or []),
                      pillar_count=int(pillar_res.get("count") or 0),
                      pillar_patches=list(pillar_res.get("patches") or []),
                      modal_augment_icons=modal_augment_icons,
                      artifact_choices=anvil_choices,
                      armory_kind=armory_kind,
                      armory_choices=armory_choices,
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
        hp_part = f" · {scan['hp']}血" if scan.get("hp") is not None else ""
        return (f"{scan['stage'] or '?'} · {scan['level'] or '?'}级 · {gold}金币{hp_part}"
                f" | 激活 {traits or '—'} | 库存 {names(scan['inventory_items'])}"
                f" | 已穿戴 {names(scan['equipped_items'])} | 商店 {shop} | 上场统计 {heroes or '—'}")
