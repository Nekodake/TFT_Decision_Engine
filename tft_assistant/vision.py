import re
import threading
import time
from dataclasses import asdict, dataclass

import numpy as np
from PIL import Image

from .data import Catalog
from .models import now
from . import diagnostics as debug


# Relative client-area rectangles. A saved calibration overrides these defaults.
# HP is intentionally unset because the right-hand list includes other players.
DEFAULT_REGIONS = {
    "stage": [0.395, 0.0, 0.06, 0.04],
    "level": [0.17, 0.805, 0.055, 0.045],
    "xp": [0.229, 0.805, 0.055, 0.045],
    "gold": [0.5, 0.805, 0.065, 0.045],
    "hp": None,
    **{f"shop_{i + 1}": [0.285 + i * 0.105, 0.955, 0.085, 0.042] for i in range(5)},
    **{f"choice_{i + 1}": [0.215 + i * 0.21, 0.46, 0.15, 0.08] for i in range(3)},
}
FIELD_LABELS = {"stage": "阶段", "gold": "金币", "hp": "自己的血量", "level": "等级", "xp": "当前经验",
                **{f"shop_{i + 1}": f"商店 {i + 1}" for i in range(5)},
                **{f"choice_{i + 1}": f"海克斯 {i + 1}" for i in range(3)}}


@dataclass
class Reading:
    field: str
    value: str | int | None
    confidence: float
    raw: str


def parse_number(text: str, field: str):
    text = re.sub(r"\s", "", text).replace("—", "-").replace("－", "-")
    if field == "stage":
        match = re.search(r"(?<!\d)([1-9])[-·]([1-7])(?!\d)", text)
        return f"{match[1]}-{match[2]}" if match else None
    if field == "xp":
        match = re.fullmatch(r"(\d{1,3})[/／](\d{1,3})", text)
        if match and 0 <= int(match[1]) <= int(match[2]):
            return int(match[1])
        return None
    text = re.sub(r"金币|金幣|等级|等級|血量|生命值|生命|级|級|Lv\.?", "", text, flags=re.I)
    if not re.fullmatch(r"\d{1,3}", text):
        return None
    value = int(text)
    minimum, maximum = (1, 11) if field == "level" else (0, 999)
    return value if minimum <= value <= maximum else None


class Recognizer:
    def __init__(self):
        self._engine = None
        self._lock = threading.Lock()

    def warmup(self):
        with self._lock:
            self._get_engine()(np.zeros((100, 400, 3), dtype=np.uint8))

    def _get_engine(self):
        if self._engine is None:
            started = time.perf_counter()
            debug.record("ocr.engine_loading")
            from rapidocr import RapidOCR
            self._engine = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                                           "EngineConfig.onnxruntime.inter_op_num_threads": 2})
            debug.record("ocr.engine_ready", elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        return self._engine

    def read_text_boxes(self, image, boxes):
        """Verify small text evidence supplied by the visual observer in one OCR pass."""
        from .visual_attributes import pixel_box
        valid = [(key, pixel_box(box, image)) for key, box in boxes.items()]
        valid = [(key, rect) for key, rect in valid if rect and min(rect[2]-rect[0], rect[3]-rect[1]) >= 3]
        if not valid:
            return {}
        canvas = Image.new("RGB", (600, len(valid)*100), "black")
        for index, (key, rect) in enumerate(valid):
            crop = image.crop(rect).convert("RGB")
            scale = min(5, 70/crop.height, 560/crop.width)
            crop = crop.resize((max(1, round(crop.width*scale)), max(1, round(crop.height*scale))))
            canvas.paste(crop, (16, index*100+10))
        with self._lock:
            result = self._get_engine()(np.asarray(canvas)[:, :, ::-1].copy(), use_det=True, use_cls=False, use_rec=True)
        grouped = {key: [] for key, _ in valid}
        if result.txts is not None:
            for box, text, score in zip(result.boxes, result.txts, result.scores):
                center = np.asarray(box).mean(axis=0)
                index = int(center[1]//100)
                if 0 <= index < len(valid):
                    grouped[valid[index][0]].append((float(center[0]), text, float(score)))
        output = {key: {"text": "".join(row[1] for row in sorted(parts)), "confidence": min((row[2] for row in parts), default=0)}
                  for key, parts in grouped.items()}
        for key, rect in valid:
            if key == "hp" and (parse_number(output[key]["text"], "hp") is None or output[key]["confidence"] < .94):
                crop = image.crop(rect).convert("RGB")
                crop = crop.resize((crop.width*3, crop.height*3))
                with self._lock:
                    direct = self._get_engine()(np.asarray(crop)[:, :, ::-1].copy(), use_det=False, use_cls=False)
                if direct.txts is not None:
                    text = "".join(direct.txts)
                    score = min(direct.scores, default=0)
                    if parse_number(text, "hp") is not None and score > output[key]["confidence"]:
                        output[key] = {"text": text, "confidence": float(score)}
        return output

    def find_arena_name(self, image, name):
        """Confirm a stats-header player name independently in the arena area."""
        from .data import normalized
        width, height = image.size
        left, top, right, bottom = round(width*.13), round(height*.20), round(width*.45), round(height*.79)
        crop = image.crop((left, top, right, bottom)).convert("RGB")
        with self._lock:
            result = self._get_engine()(np.asarray(crop)[:, :, ::-1].copy(), use_det=True, use_cls=False, use_rec=True)
        if result.txts is not None:
            for box, text, score in zip(result.boxes, result.txts, result.scores):
                if float(score) >= .88 and normalized(text) == normalized(name):
                    points = np.asarray(box)
                    return {"matched": True, "confidence": float(score), "bbox": [float(points[:, 0].min()+left), float(points[:, 1].min()+top),
                                                                                              float(points[:, 0].max()+left), float(points[:, 1].max()+top)]}
        return {"matched": False}

    def read(self, image: Image.Image, catalog: Catalog, regions: dict, mode: str = "shop") -> dict:
        started = time.perf_counter()
        readings = []
        names = ["stage", "gold", "hp", "level", "xp"]
        names += [f"choice_{i}" for i in range(1, 4)] if mode == "augment" else [f"shop_{i}" for i in range(1, 6)]
        configured = [field for field in names if regions.get(field) is not None]
        if not configured:
            debug.record("ocr.skipped", reason="no_configured_regions", mode=mode, size=list(image.size))
            return {"observed_at": now(), "mode": mode, "size": list(image.size), "readings": [asdict(Reading(field, None, 0, "未设置识别区域")) for field in names]}
        cell_width, cell_height = 500, 100
        canvas = Image.new("RGB", (cell_width * 2, cell_height * ((len(configured) + 1) // 2)), "black")
        crops = {}
        for index, field in enumerate(configured):
            x, y, w, h = regions[field]
            width, height = image.size
            crop = image.crop((round(x * width), round(y * height), round((x + w) * width), round((y + h) * height))).convert("RGB")
            scale = min(4, 72 / max(1, crop.height), 460 / max(1, crop.width))
            crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))), Image.Resampling.LANCZOS)
            crops[field] = crop
            canvas.paste(crop, ((index % 2) * cell_width + 20, (index // 2) * cell_height + 14))
        by_field = {field: [] for field in configured}
        with self._lock:
            engine = self._get_engine()
            result = engine(np.asarray(canvas)[:, :, ::-1].copy(), use_det=True, use_cls=False, use_rec=True)
        if result.txts is not None:
            for box, text, score in zip(result.boxes, result.txts, result.scores):
                center = np.asarray(box).mean(axis=0)
                index = int(center[1] // cell_height) * 2 + int(center[0] // cell_width)
                if 0 <= index < len(configured):
                    by_field[configured[index]].append((float(center[0]), text, float(score)))
        for field in names:
            if field not in by_field:
                readings.append(Reading(field, None, 0, "未设置识别区域"))
                continue
            parts = sorted(by_field[field])
            raw = " ".join(part[1] for part in parts)
            confidence = min((part[2] for part in parts), default=0)
            value = None
            if confidence >= 0.88:
                if field.startswith(("shop_", "choice_")):
                    kind = "champions" if field.startswith("shop_") else "augments"
                    value = catalog.match_ocr(raw, kind)
                else:
                    value = parse_number(raw, field)
            # The detector can omit a single isolated digit. A known numeric ROI can
            # safely use recognition directly, while retaining the confidence gate.
            if value is None and field in ("stage", "gold", "hp", "level", "xp"):
                with self._lock:
                    direct = engine(np.asarray(crops[field])[:, :, ::-1].copy(), use_det=False, use_cls=False)
                if direct.txts is not None:
                    direct_raw = " ".join(direct.txts)
                    direct_score = min(direct.scores, default=0)
                    candidate = parse_number(direct_raw, field)
                    debug.record("ocr.numeric_fallback", field=field, raw=direct_raw,
                                 confidence=float(direct_score), candidate=candidate,
                                 accepted=bool(direct_score >= 0.88 and candidate is not None))
                    if direct_score >= 0.88 and candidate is not None:
                        raw, confidence, value = direct_raw, direct_score, candidate
            readings.append(Reading(field, value, round(float(confidence), 3), raw))
        result = {"observed_at": now(), "mode": mode, "size": list(image.size), "readings": [asdict(value) for value in readings]}
        debug.record("ocr.completed", result=result, regions=regions, catalog_snapshot=catalog.snapshot,
                     elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        return result
