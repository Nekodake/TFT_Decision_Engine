"""Lightweight local match timeline recorder for zero-API post-game review."""
from datetime import datetime


class MatchTimeline:
    """Tracks deduplicated stage/economy/pivot snapshots during a single TFT match."""

    def __init__(self, max_entries=120):
        self.max_entries = max_entries
        self.entries = []

    def clear(self):
        self.entries.clear()

    def record(self, scan, *, catalog=None, target_comp=None, top_comp=None, owned_augments=None):
        if not scan:
            return False
        stage = scan.get("stage")
        level = scan.get("level")
        gold = scan.get("gold")
        if not stage and level is None and gold is None:
            return False
        active_traits = [f"{t['count']}{t['name']}" for t in (scan.get("traits") or []) if t.get("active")]
        equipped = [catalog.name(i) if catalog else i for i in (scan.get("equipped_items") or [])]
        parts = [f"{catalog.name(k) if catalog else k}×{v}" for k, v in (scan.get("inventory_components") or {}).items()]
        augs = [catalog.name(a) if catalog else a for a in (owned_augments or ())]
        snap = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "stage": stage or "?",
            "level": level,
            "gold": gold,
            "traits": active_traits[:5],
            "equipped": equipped[:6],
            "parts": parts[:6],
            "top_comp": top_comp or "",
            "target_comp": target_comp or "",
            "augments": augs,
        }
        if self.entries:
            last = self.entries[-1]
            same_state = (
                last["stage"] == snap["stage"]
                and last["level"] == snap["level"]
                and last["gold"] == snap["gold"]
                and last["target_comp"] == snap["target_comp"]
                and last["top_comp"] == snap["top_comp"]
                and last["augments"] == snap["augments"]
            )
            if same_state:
                return False
            # Update the latest snapshot in-place if still in the same stage with same level/target
            # and only minor trait/item noise, while preserving meaningful gold/level/pivot jumps.
            if (last["stage"] == snap["stage"] and last["level"] == snap["level"]
                    and last["target_comp"] == snap["target_comp"]
                    and last["gold"] == snap["gold"]):
                self.entries[-1] = snap
                return True
        self.entries.append(snap)
        if len(self.entries) > self.max_entries:
            self.entries = self.entries[-self.max_entries:]
        return True

    def summary(self):
        if not self.entries:
            return {"count": 0, "max_gold": None, "max_level": None, "pivots": [], "entries": []}
        golds = [e["gold"] for e in self.entries if isinstance(e["gold"], int)]
        levels = [e["level"] for e in self.entries if isinstance(e["level"], int)]
        pivots = []
        prev_focus = None
        for entry in self.entries:
            focus = entry["target_comp"] or entry["top_comp"]
            if focus and focus != prev_focus:
                pivots.append({"stage": entry["stage"], "time": entry["time"], "comp": focus,
                               "locked": bool(entry["target_comp"])})
                prev_focus = focus
        return {
            "count": len(self.entries),
            "max_gold": max(golds) if golds else None,
            "max_level": max(levels) if levels else None,
            "pivots": pivots,
            "entries": list(self.entries),
        }
