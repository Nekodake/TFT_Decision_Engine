"""Read only augment titles and round text; never calls a visual model."""
from dataclasses import asdict
import difflib
import json
from pathlib import Path
import time

from . import diagnostics as debug
from .data import DATA, normalized
from .decisions import Decision, local_decisions, grounded_context
from .lookup import compare_augments
from .models import GameState, now
from .vision import DEFAULT_REGIONS, parse_number


AUGMENT_OCR_MODE = "海克斯（本地OCR）"
FIELDS = ("choice_1", "choice_2", "choice_3", "stage")
REGIONS_PATH = DATA / "config/augment-ocr-regions.json"


def valid_region(value):
    return (isinstance(value, list) and len(value) == 4 and all(type(n) in (int, float) and 0 <= n <= 1 for n in value)
            and value[2] > .005 and value[3] > .005 and value[0]+value[2] <= 1.001 and value[1]+value[3] <= 1.001)


def load_regions(size, path=REGIONS_PATH):
    defaults = {field: DEFAULT_REGIONS[field] for field in FIELDS}
    try:
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        if abs(saved["aspect"] / (size[0]/size[1])-1) > .04:
            return defaults
        defaults.update({key: value for key, value in saved["regions"].items() if key in FIELDS and valid_region(value)})
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError):
        pass
    return defaults


def comparison_decision(comparison):
    best = comparison["best"]
    reasons = best["reasons"] if best else ["没有足够的已确认名称和适用评级。"]
    return Decision("海克斯", comparison["action"], reasons + [comparison["notice"]],
                    change_when=["刷新选项后重新OCR；若当前生存需求与目标阵容不同，重新比较即时收益。"],
                    confidence="中" if comparison["fully_rated"] else "低", status="conditional" if best else "blocked",
                    missing=[] if comparison["fully_rated"] else ["完整选项／适用评级"],
                    source="本地文字＋来源评级", target=best["id"] if best else None)


class AugmentOCRAdvisor:
    def __init__(self, ocr, fast_reader=None):
        self.ocr = ocr
        self.fast_reader = fast_reader

    def analyze(self, image, catalog, previous=None, observed_at=None, regions=None, stage_override=None):
        started = time.perf_counter()
        regions = regions or load_regions(image.size)
        valid_regions = {key: value for key, value in regions.items() if key in FIELDS and valid_region(value)}
        text = {}
        if self.fast_reader is not None:
            try:
                fast = self.fast_reader(image, valid_regions)
                resolved = sum(bool(fast.get(f"choice_{i}", {}).get("confidence", 0) >= .88
                                    and catalog.resolve(fast.get(f"choice_{i}", {}).get("text", ""), "augments"))
                               for i in range(1, 4))
                if resolved >= 2:
                    text = fast
            except Exception as error:
                debug.record("augment.fast_ocr_fallback", error=str(error))
        if not text:
            boxes = {key: [value[0]*1000, value[1]*1000, (value[0]+value[2])*1000, (value[1]+value[3])*1000]
                     for key, value in valid_regions.items()}
            text = self.ocr.read_text_boxes(image, boxes)
        state = GameState(season=catalog.season, patch=catalog.patch, catalog_snapshot=catalog.snapshot,
                          scene="augment", source="本地海克斯标题OCR", observed_at=observed_at or now())
        state.target_comp = previous.target_comp if previous else None
        state.comp_goal = previous.comp_goal if previous else "placement"
        stage_reading = text.get("stage", {})
        if stage_override in ("2-1", "3-2", "4-2"):
            state.stage = stage_override
        elif stage_reading.get("confidence", 0) >= .9:
            state.stage = parse_number(stage_reading.get("text", ""), "stage")
        if state.stage:
            state.known_fields.append("stage")
        readings, choices = [], []
        for index in range(1, 4):
            reading = text.get(f"choice_{index}", {})
            raw, confidence = reading.get("text", ""), reading.get("confidence", 0)
            identifier = catalog.resolve(raw, "augments") if confidence >= .9 else None
            # OCR must resolve the whole title; a description mentioning another
            # augment does not qualify as a visible choice.
            suggestions = []
            if not identifier and raw:
                names = {normalized(entry["name"]): entry["name"] for entry in catalog.entities["augments"].values()}
                suggestions = [names[name] for name in difflib.get_close_matches(normalized(raw), names, n=3, cutoff=.6)]
            readings.append({"slot": index, "raw": raw, "confidence": confidence,
                             "id": identifier, "name": catalog.name(identifier) if identifier else None, "suggestions": suggestions})
            choices.append(identifier or "")
        comparison = compare_augments(catalog, choices, state.stage, state.target_comp, bridge_academy=True)
        state.choices = list(dict.fromkeys(row["id"] for row in comparison["choices"] if row.get("id")))
        if comparison["complete"]:
            state.known_fields.append("choices")
        else:
            state.uncertain.append("未确认完整三项；当前只比较已读且有评级的选项，请在海克斯自查中核对名称")
        if not state.stage:
            state.uncertain.append("阶段未读到；只使用来源 All 通用评级，可在海克斯自查中选择实际阶段")
        context = grounded_context(state, catalog)
        decisions = local_decisions(state, catalog, context)
        decisions["海克斯"] = comparison_decision(comparison)
        result = {"state": state.to_dict(), "decisions": [asdict(value) for value in decisions.values()], "context": context,
                  "warnings": state.uncertain, "usage": [], "request_count": 0, "analysis_mode": "augment_ocr",
                  "elapsed_ms": round((time.perf_counter()-started)*1000, 1),
                  "augment_readings": readings, "augment_comparison": comparison, "ocr_regions": regions}
        debug.record("augment.ocr_completed", elapsed_ms=result["elapsed_ms"], readings=readings,
                     stage=state.stage, stage_source="user" if stage_override else "ocr", target=state.target_comp,
                     complete=comparison["complete"], catalog_snapshot=catalog.snapshot, request_count=0)
        return result
