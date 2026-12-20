"""Real OCR timing on generated title text; not a live-game accuracy benchmark."""
from pathlib import Path
import json
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from tft_assistant.augment_ocr import AugmentOCRAdvisor, load_regions
from tft_assistant.data import DataStore, atomic_json
from tft_assistant.vision import Recognizer


def run():
    catalog = DataStore().load()
    candidates = catalog.pack["academy"]["augment_tiers"]["2-1"]
    names = [catalog.name(key) for key in candidates if 3 <= len(catalog.name(key)) <= 6 and
             all("\u4e00" <= char <= "\u9fff" for char in catalog.name(key))][:3]
    if len(names) != 3:
        raise ValueError("Need three current, Chinese augment names")
    ocr = Recognizer()
    runs = []
    folder = Path("data/research/augment-ocr-validation")
    folder.mkdir(parents=True, exist_ok=True)
    for index, size in enumerate(((1920,1080),(2560,1440))):
        image = Image.new("RGB", size, "#172331")
        draw = ImageDraw.Draw(image)
        regions = load_regions(size, folder/"unused-calibration.json")
        for field, text in [("stage","2-1"), *[(f"choice_{i}", name) for i, name in enumerate(names,1)]]:
            x, y, w, h = regions[field]
            font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", round(size[1]*(.022 if field != "stage" else .019)))
            draw.text(((x+w/2)*size[0], (y+h/2)*size[1]), text, font=font, fill="#f6e4b8", anchor="mm")
        image.save(folder/f"generated-titles-{size[0]}.png")
        with patch("tft_assistant.model_api.VisionClient.complete", side_effect=AssertionError("No API")):
            result = AugmentOCRAdvisor(ocr).analyze(image, catalog, regions=regions)
        runs.append({"phase":"cold" if not index else "warm", "size":size, "elapsed_ms":result["elapsed_ms"],
                     "stage":result["state"]["stage"], "expected_titles":names, "readings":result["augment_readings"],
                     "complete":result["augment_comparison"]["complete"], "request_count":result["request_count"]})
    report = {"scope":"generated text at configured ROIs; no actual game-layout or live accuracy claim", "runs":runs,"paid_api_calls":0}
    atomic_json(folder/"benchmark.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
