"""Local combat-recap portrait matching. Never treats recap rows as current board."""
import hashlib
import json
from pathlib import Path
import re
import time

import cv2
import numpy as np
from PIL import Image

from . import diagnostics as debug
from .data import DATA, atomic_json
from .models import now
from .unit_identity import jcc_reference_directory, reference_directory


def special_directory(catalog, root=DATA / "assets" / "recap-special"):
    signature = hashlib.sha256(f"{catalog.season}:{catalog.version}".encode()).hexdigest()[:20]
    return Path(root) / signature


def save_special_portrait(catalog, image, name, provenance, root=DATA / "assets" / "recap-special"):
    """An explicit human-labelled icon, scoped to this season and asset version."""
    if not isinstance(name, str) or not name.strip() or len(name) > 60 or catalog.resolve(name, "champions"):
        raise ValueError("特殊单位名称无效，不能覆盖普通英雄头像")
    folder = special_directory(catalog, root)
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(name.strip().encode()).hexdigest()[:20]
    path = folder / (key + ".png")
    image.convert("RGB").save(path, "PNG")
    index = folder / "index.json"
    entries = json.loads(index.read_text(encoding="utf-8")) if index.exists() else {}
    entries[key] = {"name": name.strip(), "kind": "special", "provenance": provenance,
                    "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    atomic_json(index, entries)
    return "special:" + key


def _resize_portrait(patch):
    return cv2.resize(patch, (30, 30), interpolation=cv2.INTER_AREA)


def _portrait_features(patches):
    """Unit vectors for full RGB correlation and nine independent 10x10 tiles."""
    pixels = np.stack(patches).astype(np.float32)
    tiles = pixels.reshape(-1, 3, 10, 3, 10, 3).transpose(0, 1, 3, 2, 4, 5).reshape(-1, 9, 300)
    tiles -= tiles.mean(axis=-1, keepdims=True)
    # Match TM_CCOEFF_NORMED's per-channel centering on the full portrait.
    pixels = np.ascontiguousarray(pixels.transpose(0, 3, 1, 2))
    pixels -= pixels.mean(axis=(2, 3), keepdims=True)
    full = pixels.reshape(-1, 2700)
    for values in (full, tiles):
        values /= np.maximum(np.linalg.norm(values, axis=-1, keepdims=True), 1e-5)
    return full, tiles


def _portrait_crops(image, box, *, client_mode="tft"):
    """Contours can trace either the portrait itself or its slightly off-center frame."""
    x, y, width, height = box
    if min(width, height) < 8:
        return []
    patch = np.asarray(image.crop((x, y, x + width, y + height)).convert("RGB"))
    if str(client_mode or "tft").strip().lower() == "jcc":
        side = min(width, height)
        step = max(1, round(side / 30))
        variants = [
            (0, 0, side),
            (0, 0, round(side * 0.92)),
            (0, 0, round(side * 0.85)),
            (0, 0, round(side * 0.78)),
            (0, -step, round(side * 0.88)),
            (0, -2 * step, round(side * 0.84)),
            (-step, 0, round(side * 0.88)),
            (step, 0, round(side * 0.88)),
            (0, step, round(side * 0.88)),
        ]
        crops = []
        for dx, dy, size in dict.fromkeys(variants):
            left, top = (width - size) // 2 + dx, (height - size) // 2 + dy
            if size >= 8 and 0 <= left <= width - size and 0 <= top <= height - size:
                crops.append(_resize_portrait(patch[top:top + size, left:left + size]))
        return crops
    inner = min(width, height, round(image.height * .026))
    step = max(1, round(inner / 36))
    variants = [
        (0, 0, min(width, height)),
        (0, 0, round(min(width, height) * .88)),
        (0, 0, round(min(width, height) * .82)),
    ]
    # The star strip can extend or clip the bottom contour. Try shifts towards the top.
    for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, -2), (0, -3), (-2, -1), (2, -1)):
        variants.append((dx * step, dy * step, inner))
    variants.append((0, -step, inner - 2 * step))
    crops = []
    for dx, dy, size in dict.fromkeys(variants):
        left, top = (width - size) // 2 + dx, (height - size) // 2 + dy
        if size >= 8 and 0 <= left <= width - size and 0 <= top <= height - size:
            crops.append(_resize_portrait(patch[top:top + size, left:left + size]))
    # Also try a top-aligned square crop when the contour was clipped slightly shorter than wide.
    if width > height and height >= 8:
        left0 = (width - height) // 2
        crops.append(_resize_portrait(patch[0:height, left0:left0 + height]))
    return crops


def _jcc_portrait_rows(image):
    """Detect fixed-grid champion portrait rows in Golden Spatula PC's right combat damage panel."""
    width, height = image.size
    img_rgb = np.asarray(image.convert("RGB"))
    # Damage recap panel sits at x=[w-0.195*h .. w-0.025*h], y=[0.175*h .. 0.62*h].
    px0 = max(0, round(width - 0.195 * height))
    px1 = min(width, round(width - 0.025 * height))
    py0 = round(0.195 * height)
    py1 = round(0.455 * height)
    if px1 <= px0 + 30 or py1 <= py0 + 40:
        return [], "统计区域尺寸不足"
    panel = img_rgb[py0:py1, px0:px1]
    r, g, b = panel[:, :, 0].astype(np.float32), panel[:, :, 1].astype(np.float32), panel[:, :, 2].astype(np.float32)
    # Check damage bars strictly inside the inner bar column [w-0.132*h .. w-0.088*h] so orange player-avatar
    # rings on the right HP leaderboard (at w-0.085*h..w-0.030*h) NEVER trigger false precheck runs.
    bx0 = max(px0, round(width - 0.132 * height))
    bx1 = max(bx0 + 8, min(px1, round(width - 0.088 * height)))
    bar_panel = img_rgb[py0:py1, bx0:bx1]
    br_p = bar_panel[:, :, 0].astype(np.float32)
    bg_p = bar_panel[:, :, 1].astype(np.float32)
    bb_p = bar_panel[:, :, 2].astype(np.float32)
    dark_frac = float(((r < 75) & (g < 80) & (b < 95)).mean())
    bar_frac = float((((bb_p > 165) & (bg_p > 135) & (br_p < 95)) | ((br_p > 180) & (bg_p > 60) & (bg_p < 145) & (bb_p < 65))).mean())
    if dark_frac < 0.32 or bar_frac < 0.015:
        return [], "尚未确认输出统计面板已展开"

    x0 = max(0, round(width - 0.1765 * height))
    size = max(18, round(0.0385 * height))
    bar_x0 = min(width - 4, x0 + size + 4)
    bar_x1 = min(width, round(width - 0.032 * height))
    boxes = []
    for i in range(10):
        y0 = round((0.207 + i * 0.0508) * height)
        if y0 + size > round(0.640 * height) or y0 + size >= height:
            break
        bar_patch = img_rgb[y0 + int(size * 0.45):y0 + int(size * 0.95), bar_x0:bar_x1]
        if not bar_patch.size:
            break
        br, bg, bb = bar_patch[:, :, 0].astype(np.float32), bar_patch[:, :, 1].astype(np.float32), bar_patch[:, :, 2].astype(np.float32)
        has_bar = float((((bb > 160) & (bg > 130) & (br < 95)) | ((br > 175) & (bg > 55) & (bg < 145) & (bb < 65)) | ((br > 200) & (bg > 200) & (bb > 200))).mean()) >= 0.020
        slot_patch = img_rgb[y0:y0 + size, x0:min(width, x0 + size)]
        has_icon = bool(slot_patch.size and float(slot_patch.std()) >= 24.0 and float(slot_patch.max()) >= 110)
        if has_bar and has_icon:
            boxes.append([x0, y0, size, size])
        elif boxes:
            # Rows are tightly packed from top to bottom with zero empty gaps.
            break
    if not boxes:
        return [], "没有发现输出统计头像；请展开我方输出统计"
    return boxes, None


def portrait_rows(image, client_mode="tft"):
    """Find square portrait frames in the right recap column, excluding the shop."""
    width, height = image.size
    if width / height < 1.4:
        return [], "当前窗口比例不在已支持的PC横屏范围"
    if str(client_mode or "tft").strip().lower() == "jcc":
        return _jcc_portrait_rows(image)
    left, top = max(0, round(width - height * .20)), round(height * .28)
    right, bottom = round(width - height * .08), round(height * .84)
    min_w, max_w, min_h, max_h = .020 * height, .042 * height, .019 * height, .042 * height
    region = np.asarray(image.crop((left, top, right, bottom)).convert("RGB"))
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    contours, _ = cv2.findContours(cv2.Canny(gray, 40, 110), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if min_w <= w <= max_w and min_h <= h <= max_h and .82 <= w / h <= 1.22:
            candidates.append([x + left, y + top, w, h])
    candidates.sort(key=lambda b: -b[2] * b[3])
    boxes = []
    for box in candidates:
        if any(abs(box[0] + box[2]/2 - b[0] - b[2]/2) < height * .008
               and abs(box[1] + box[3]/2 - b[1] - b[3]/2) < height * .008 for b in boxes):
            continue
        boxes.append(box)
    if not boxes:
        return [], "没有发现输出统计头像；请展开我方输出统计"
    # Recap portraits form one column. Arena decorations cannot supply extra rows.
    anchor = max(boxes, key=lambda a: sum(abs(a[0] + a[2]/2 - b[0] - b[2]/2) < height * .012 for b in boxes))
    boxes = [b for b in boxes if abs(anchor[0] + anchor[2]/2 - b[0] - b[2]/2) < height * .012]
    if len(boxes) < 2:
        return [], "统计头像列不完整，等待展开或清晰截图"
    boxes.sort(key=lambda b: b[1])
    # Keep real detected boxes intact (only expand a clipped shorter side by a few px when strongly non-square),
    # and use the column's median square size strictly to synthesize skipped interior gaps or missed bottom rows.
    med_x = round(float(np.median([b[0] for b in boxes])))
    med_s = round(float(np.median([max(b[2], b[3]) for b in boxes])))
    norm_boxes = [
        [b[0], b[1], b[2], b[2]] if (b[2] - b[3] >= 3 and b[2] <= med_s + 2) else list(b)
        for b in boxes
    ]
    raw_gaps = [norm_boxes[i + 1][1] - norm_boxes[i][1] for i in range(len(norm_boxes) - 1)]
    unit_gaps = [g for g in raw_gaps if 1.15 * med_s <= g <= 1.75 * med_s]
    if unit_gaps:
        step_y = float(np.median(unit_gaps))
        filled = [norm_boxes[0]]
        for nxt in norm_boxes[1:]:
            prev = filled[-1]
            gap = nxt[1] - prev[1]
            if 1.65 * step_y <= gap <= 3.4 * step_y:
                n_steps = max(2, round(gap / step_y))
                for k in range(1, n_steps):
                    iy = round(prev[1] + gap * (k / n_steps))
                    filled.append([med_x, iy, med_s, med_s])
            filled.append(nxt)
        # Probe up to 3 rows below the last detected contour if the dark recap panel continues with an icon.
        img_rgb = np.asarray(image.convert("RGB"))
        sx0 = max(med_x + med_s + 2, round(width - height * .080))
        sx1 = min(width, round(width - height * .018))
        for _ in range(3):
            ny = round(filled[-1][1] + step_y)
            if ny + med_s > bottom or ny + med_s >= height:
                break
            if sx1 > sx0 + 4:
                bg_strip = img_rgb[ny:ny + med_s, sx0:sx1]
                if not bg_strip.size or float(np.mean(np.max(bg_strip, axis=2) < 95)) < 0.62:
                    break
            slot_patch = img_rgb[ny:ny + med_s, max(0, med_x):min(width, med_x + med_s)]
            if not slot_patch.size or float(slot_patch.std()) < 22.0 or float(slot_patch.max()) < 110:
                break
            filled.append([med_x, ny, med_s, med_s])
        boxes = filled
    else:
        boxes = norm_boxes
    # The recap has a dark continuous background to the right of the detected portrait rows.
    # Measure strictly along the vertical span of the detected rows so early 3-5 unit boards on
    # bright arenas are never rejected by bright terrain visible below the short recap panel.
    band_top = max(top, min(b[1] for b in boxes))
    band_bot = min(bottom, max(b[1] + b[3] for b in boxes))
    col_right = max(b[0] + b[2] for b in boxes)
    sample_x0 = max(col_right + 2, round(width - height * .080))
    sample_x1 = min(width, round(width - height * .018))
    if sample_x1 <= sample_x0 + 4:
        sample_x0 = round(width - height * .055)
        sample_x1 = round(width - height * .018)
    sample = np.asarray(image.crop((sample_x0, band_top, sample_x1, max(band_top + 4, band_bot))).convert("RGB"))
    if not sample.size or np.mean(np.max(sample, axis=2) < 95) < .60:
        return [], "尚未确认输出统计面板已展开"
    return sorted(boxes, key=lambda b: b[1])[:14], None


class RecapRecognizer:
    def __init__(self, catalog, portrait_root=DATA / "assets" / "champions", special_root=DATA / "assets" / "recap-special"):
        self.catalog = catalog
        self.client_mode = str((getattr(catalog, "pack", None) or {}).get("client_mode") or "tft").strip().lower()
        self.templates = []
        folder = (
            jcc_reference_directory(catalog)
            if self.client_mode == "jcc" and portrait_root == DATA / "assets" / "champions"
            else reference_directory(catalog, portrait_root)
        )
        fallback_folder = reference_directory(catalog, portrait_root) if folder != reference_directory(catalog, portrait_root) else None
        for identifier, entry in catalog.entities["champions"].items():
            fname = hashlib.sha256(identifier.encode()).hexdigest()[:20] + ".png"
            path = folder / fname
            if not path.exists() and fallback_folder is not None:
                path = fallback_folder / fname
            self._load(identifier, entry["name"], "champion", path)
        folder = special_directory(catalog, special_root)
        try:
            entries = json.loads((folder / "index.json").read_text(encoding="utf-8"))
            for key, entry in entries.items():
                if re.fullmatch(r"[0-9a-f]{20}", key) and isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    path = folder / (key + ".png")
                    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == entry.get("image_sha256"):
                        self._load("special:" + key, entry["name"], "special", path)
        except (OSError, ValueError, AttributeError):
            pass
        # Keep the public template cache, now at a single common resolution.
        self.pyramid = {(entry["id"], 30): _resize_portrait(entry["pixels"]) for entry in self.templates}
        if self.templates:
            self._full, tiles = _portrait_features(list(self.pyramid.values()))
            self._tiles = np.ascontiguousarray(tiles.transpose(1, 0, 2))

    def _load(self, identifier, name, kind, path):
        try:
            with Image.open(path) as image:
                self.templates.append({"id": identifier, "name": name, "kind": kind,
                                       "pixels": np.asarray(image.convert("RGB"))})
        except (OSError, ValueError):
            pass

    def match(self, image, box, *, client_mode=None):
        mode = self.client_mode if client_mode is None else str(client_mode).strip().lower()
        crops = _portrait_crops(image, box, client_mode=mode)
        if not self.templates or not crops:
            return {"bbox": box, "status": "unconfirmed", "reason": "当前赛季头像缓存未就绪"}
        full, tiles = _portrait_features(crops)
        # Small batches: einsum avoids starting a BLAS thread pool per row.
        scores = np.einsum("cf,tf->ct", full, self._full).clip(-1, 1)
        local = np.einsum("ckf,ktf->ctk", tiles, self._tiles).clip(-1, 1)
        # A cursor can obscure a corner. Require agreement in six of nine tiles.
        robust = np.sort(local, axis=-1)[:, :, 3:].mean(axis=-1)
        combined = .65 * scores + .35 * robust
        # Rank distinct identities, never two offsets of the same portrait.
        offsets = combined.argmax(axis=0)
        peaks = combined[offsets, np.arange(len(self.templates))]
        ranked = np.argsort(-peaks, kind="stable")[:3]
        index = ranked[0]
        best = {key: self.templates[index][key] for key in ("id", "name", "kind")}
        best.update(score=float(scores[offsets[index], index]), robust=float(robust[offsets[index], index]))
        margin = float(peaks[index]) - (float(peaks[ranked[1]]) if len(ranked) > 1 else 0)
        accepted = (
            (margin >= .12 and (best["score"] >= .78 or (best["score"] >= .40 and best["robust"] >= .88)))
            or (margin >= .20 and best["score"] >= .64 and best["robust"] >= .76)
            or (margin >= .24 and best["score"] >= .54 and best["robust"] >= .66)
            or (mode == "jcc" and margin >= .14 and best["score"] >= .62 and best["robust"] >= .70)
        )
        return {**best, "bbox": box, "margin": margin,
                "status": "matched" if accepted else "unconfirmed", "method": "local_portrait_template",
                "reason": "头像与模板匹配，分数不是正确概率" if accepted else "匹配分数或候选差距不足",
                "alternatives": [{"name": self.templates[i]["name"], "score": round(float(scores[offsets[i], i]), 4)}
                                 for i in ranked]}

    def read(self, image, *, side="unknown", observed_at=None, client_mode=None):
        started = time.perf_counter()
        mode = self.client_mode if client_mode is None else str(client_mode).strip().lower()
        boxes, error = portrait_rows(image, client_mode=mode)
        rows = [self.match(image, box, client_mode=mode) for box in boxes]
        from .visual_attributes import read_recap_stars
        for row in rows:
            stars = read_recap_stars(image, row["bbox"]) if row.get("status") == "matched" else None
            row.update(stars=stars, stars_known=stars is not None, stars_source="统计头像下方星标" if stars else "星标未确认")
        result = {"scope": "combat_recap", "side": side if side in ("self", "opponent") else "unknown",
                  "side_source": "用户指定统计面板归属" if side != "unknown" else "未确认",
                  "observed_at": observed_at or now(), "season": self.catalog.season, "snapshot": self.catalog.snapshot,
                  "rows": rows, "warnings": [error] if error else [], "api_calls": 0,
                  "notice": "这是可见战斗统计名单，不代表当前棋盘；星级、装备和站位未从头像推断",
                  "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}
        if any(row["status"] != "matched" for row in rows):
            result["warnings"].append("部分头像未确认，未强行分配名字")
        debug.record("recap.recognized", **result)
        return result


class RecapAdvisor:
    """Zero-API path: recap identities plus separately observed numeric HUD."""
    def __init__(self, catalog, recognizer=None, ocr=None, on_progress=None, *, icons=None):
        from .vision import Recognizer
        self.catalog = catalog
        self.recognizer = recognizer or RecapRecognizer(catalog)
        self.ocr = ocr or Recognizer()
        self.on_progress = on_progress
        self.icons = icons

    def analyze(self, image, previous=None, observed_at=None, *, recap=None, visual=None):
        from dataclasses import asdict
        from .decisions import TOPICS, grounded_context, local_decisions
        from .models import GameState
        from .vision import DEFAULT_REGIONS
        started = time.perf_counter()
        recap = recap if recap is not None else self.recognizer.read(image, side="self", observed_at=observed_at)
        state = GameState(season=self.catalog.season, patch=self.catalog.patch, catalog_snapshot=self.catalog.snapshot,
                          source="统计头像＋本地OCR", scene="recap", observed_at=observed_at or now(), combat_recap=recap)
        if previous:
            state.plan = previous.plan
            state.comp_goal = previous.comp_goal
            state.target_comp = previous.target_comp
            state.local_player = previous.local_player
        from .visual_attributes import ItemIcons, scan_inventory, scan_unit_slots
        if visual is None:
            icons = self.icons or ItemIcons(self.catalog)
            visual = {"inventory": scan_inventory(image, icons), "slots": scan_unit_slots(image, icons)}
        state.equipment_slots = visual["slots"]
        if visual["inventory"]["visible"]:
            state.items = visual["inventory"]["items"]
            if visual["inventory"]["complete"]:
                state.known_fields.append("items")
        debug.record("attributes.local", inventory=visual["inventory"], slots=visual["slots"])
        if self.on_progress:
            interim_context = grounded_context(state, self.catalog)
            interim_choices = local_decisions(state, self.catalog, interim_context)
            self.on_progress({"state": state.to_dict(), "decisions": [asdict(interim_choices[topic]) for topic in TOPICS],
                              "context": interim_context, "warnings": recap["warnings"], "usage": [], "request_count": 0,
                              "elapsed_ms": recap["elapsed_ms"], "partial": True,
                              "progress_note": "统计头像已匹配，正在读取本地状态栏；不调用API"})
        hud_started = time.perf_counter()
        regions = {key: DEFAULT_REGIONS[key] for key in ("stage", "gold", "level", "xp")}
        try:
            reading = self.ocr.read(image, self.catalog, regions, mode="shop")
            for row in reading.get("readings", []):
                if row.get("field") in regions and row.get("value") is not None and row.get("confidence", 0) >= .94:
                    key = row["field"]
                    setattr(state, key, row["value"])
                    state.known_fields.append(key)
                    state.confidence[key] = row["confidence"]
                    if key == "xp":
                        match = re.search(r"(\d{1,3})\s*[/／]\s*(\d{1,3})", row.get("raw", ""))
                        if match and 0 <= state.xp <= int(match[2]) <= 999:
                            state.xp_max = int(match[2])
                            state.known_fields.append("xp_max")
        except Exception as error:
            debug.record("recap.hud_failed", reason=str(error))
            state.uncertain.append("本地状态栏读取未完成；头像名单仍保留")
        if self.on_progress:
            context = grounded_context(state, self.catalog)
            self.on_progress({"state": state.to_dict(), "decisions": [asdict(entry) for entry in local_decisions(state, self.catalog, context).values()],
                              "context": context, "warnings": list(recap.get("warnings", [])), "usage": [], "request_count": 0,
                              "elapsed_ms": round((time.perf_counter()-started)*1000, 1), "partial": True,
                              "progress_note": "本地状态栏已读取，正在核对本人血量；装备归属仍待核对"})
        if recap.get("rows") and hasattr(self.ocr, "read_text_boxes"):
            from .hybrid import hp_regions
            from .data import normalized
            from .vision import parse_number
            boxes = hp_regions(image, recap, {})
            text = self.ocr.read_text_boxes(image, boxes)
            text = text if isinstance(text, dict) else {}
            owner, number = text.get("owner_name", {}), text.get("hp", {})
            hp = parse_number(number.get("text", ""), "hp")
            owner_name = owner.get("text", "")
            owner_confirmed = bool(state.local_player and normalized(owner_name) == normalized(state.local_player))
            if not owner_confirmed and isinstance(owner_name, str) and len(owner_name) >= 2 and owner.get("confidence", 0) >= .9 and hp is not None and number.get("confidence", 0) >= .94:
                match = self.ocr.find_arena_name(image, owner_name)
                owner_confirmed = match.get("matched") is True
            if owner_confirmed and owner.get("confidence", 0) >= .9 and hp is not None and number.get("confidence", 0) >= .94:
                state.hp = hp
                state.local_player = owner_name
                state.known_fields.append("hp")
                state.confidence["hp"] = min(owner["confidence"], number["confidence"])
                debug.record("attributes.hp_local", hp=hp, ownership="统计标题名字与本人名字／棋盘可见名字一致")
        state.uncertain.extend(recap["warnings"])
        state.uncertain.extend([("己方血量已核对；" if state.hp is not None else "己方血量未确认；") + "统计星级不代表换将后的当前状态，棋盘和装备归属仍需核对", recap["notice"]])
        state.validate()
        context = grounded_context(state, self.catalog)
        choices = local_decisions(state, self.catalog, context)
        result = {"state": state.to_dict(), "decisions": [asdict(choices[topic]) for topic in TOPICS],
                  "context": context, "warnings": state.uncertain, "usage": [], "request_count": 0,
                  "analysis_mode": "local_recap", "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                  "timings": {"portraits_ms": recap["elapsed_ms"], "hud_ms": round((time.perf_counter() - hud_started) * 1000, 1)}}
        debug.record("strategy.analysis_finished", analysis_mode="local_recap", timings=result["timings"],
                     elapsed_ms=result["elapsed_ms"], request_count=0)
        return result
