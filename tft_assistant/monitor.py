"""Local HUD monitoring only: never calls a model or changes the analyzed board."""
from .vision import DEFAULT_REGIONS, Recognizer


KEY_STAGES = {"2-1": "强化／开局方向", "2-5": "过渡质量与升级", "3-2": "强化／D牌节奏",
              "4-1": "主力阵容与止血", "4-2": "强化选择", "5-1": "最终阵容与经济取舍"}


class HudMonitor:
    def __init__(self, recognizer=None):
        self.recognizer = recognizer or Recognizer()
        self.pending = {}
        self.values = {}
        self.choices = ()

    def read(self, image, catalog):
        # HP is deliberately absent: the player list cannot establish local ownership.
        regions = {name: DEFAULT_REGIONS[name] for name in ("stage", "gold", "level", "xp")}
        regions.update({f"choice_{index}": DEFAULT_REGIONS[f"choice_{index}"] for index in range(1, 4)})
        result = self.recognizer.read(image, catalog, regions, mode="augment")
        return self.update(result)

    def update(self, reading):
        current = {row["field"]: row["value"] for row in reading.get("readings", [])
                   if isinstance(row, dict) and row.get("value") is not None
                   and type(row.get("confidence")) in (int, float) and row["confidence"] >= 0.94}
        # Agreement across two samples is required; disappearance clears the live value.
        self.values = {key: value for key, value in current.items() if self.pending.get(key) == value}
        self.pending = current
        self.choices = tuple(self.values[name] for name in ("choice_1", "choice_2", "choice_3") if name in self.values)
        stage = self.values.get("stage")
        hint = "检测到强化选项，可按快捷键分析" if len(self.choices) >= 2 else (
            f"到达{stage}：可分析{KEY_STAGES[stage]}" if stage in KEY_STAGES else "按需触发关键分析")
        return {"observed_at": reading.get("observed_at"), "values": dict(self.values), "hint": hint,
                "notice": "本地OCR，仅作场合提示；不是新的棋盘分析", "api_calls": 0}
