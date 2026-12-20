"""Optional synthetic HUD benchmark; does not measure actual game recognition accuracy."""
import json
import time
from PIL import Image, ImageDraw, ImageFont

from tft_assistant.data import DataStore
from tft_assistant.monitor import HudMonitor
from tft_assistant.vision import DEFAULT_REGIONS


def run():
    image = Image.new("RGB", (1920, 1080), "#141c26")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 30)
    for field, text in {"stage": "4-1", "gold": "25", "level": "4", "xp": "8/10"}.items():
        x, y, width, height = DEFAULT_REGIONS[field]
        draw.text((round(x * 1920) + 4, round(y * 1080) + 3), text, font=font, fill="white")
    monitor = HudMonitor()
    data = DataStore().load()
    elapsed = []
    for _ in range(3):
        started = time.perf_counter()
        result = monitor.read(image, data)
        elapsed.append(round((time.perf_counter() - started) * 1000, 1))
    assert result["values"].get("stage") == "4-1", result
    assert result["values"].get("gold") == 25, result
    print(json.dumps({"synthetic_only": True, "api_calls": 0, "elapsed_ms": elapsed, "values": result["values"]}, ensure_ascii=False))


if __name__ == "__main__":
    run()
