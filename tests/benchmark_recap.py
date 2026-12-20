"""Local two-frame replay benchmark, including cold and warm OCR. Zero API calls."""
from pathlib import Path
import hashlib
import json

from PIL import Image
from tft_assistant.data import DataStore, atomic_json
from tft_assistant.recap import RecapAdvisor, RecapRecognizer


def run():
    root = Path(__file__).resolve().parent.parent
    cases = root / "data/history/recognition-cases"
    catalog = DataStore().load(root / "data/packs/s19_2026-12-02T23-56-39+00-00_89b373/catalog.json")
    matcher = RecapRecognizer(catalog)
    results = {"scope": "two local screenshots, not a general accuracy benchmark", "paid_api_calls": 0, "portraits": []}
    for name in ("live-output-statistics-20261203.png", "live-output-statistics-holdout-20261203.png"):
        path = cases / name
        with Image.open(path) as image:
            result = matcher.read(image, side="self")
        results["portraits"].append({"file": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                     "elapsed_ms": result["elapsed_ms"], "rows": result["rows"]})
    advisor = RecapAdvisor(catalog, matcher)
    results["complete_reads"] = []
    for phase in ("cold_ocr", "warm_ocr"):
        with Image.open(cases / "live-output-statistics-holdout-20261203.png") as image:
            result = advisor.analyze(image)
        results["complete_reads"].append({"phase": phase, "elapsed_ms": result["elapsed_ms"], "timings": result["timings"],
                                           "hud": {key: result["state"][key] for key in ("stage", "gold", "level", "hp")}})
    atomic_json(cases / "recap-benchmark-20261204.json", results)
    print(json.dumps({"paid_api_calls": 0, "portraits_ms": [row["elapsed_ms"] for row in results["portraits"]],
                      "complete_reads": results["complete_reads"]}, ensure_ascii=False))


if __name__ == "__main__":
    run()
