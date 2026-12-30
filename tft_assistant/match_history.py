"""Lightweight local match history archive, raw OCR counters, and diagnostics.

Three small parts (stdlib-only, local-only, schema v1, capped at 200 matches):
1. MatchSessionRecorder: tracks one live match (4 milestones, locks, augments, raw OCR).
2. MatchHistoryStore: thread-safe JSONL storage with Windows atomic-replace & allowlist export.
3. summarize_history: plain counts, rates, OCR health, and close-margin improvement clues.

Stores canonical entity IDs (with zh_CN fallback labels) so live zh_CN/zh_MY/zh_TW
rendering stays accurate after switching languages. Exports never include OCR text,
window titles, paths, or account identifiers.
"""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
import uuid

from .data import DATA
from .s19_mechanics import COLLAB_TRAIT_ID

SCHEMA_VERSION = 1
DEFAULT_HISTORY_PATH = DATA / "history" / "matches.jsonl"
DEFAULT_MAX_MATCHES = 200
MILESTONE_STAGES = ("2-1", "3-2", "4-1", "4-2")
AUGMENT_STAGES = ("2-1", "3-2", "4-2")
ECON_LOSE_TRAIT_IDS = frozenset({"DA_TrueDamage19", COLLAB_TRAIT_ID})
CLOSE_AUG_MARGIN = 1.2
MAX_DIRECTION_EVENTS = 12

_OCR_FIELDS = (
    "frames", "prep_frames", "stage_ok", "level_ok",
    "gold_ok", "hp_ok", "recap_ok", "shop_ok",
)
_EXPORT_TOP_FIELDS = (
    "schema", "match_id", "client_mode", "season", "patch", "source", "goal",
    "ended_at", "end_reason", "status", "placement", "excluded_from_tuning",
    "summary", "ocr", "direction_events", "augment_rounds",
)
_CSV_TOP_KEYS = (
    "match_id", "client_mode", "season", "patch", "source", "goal",
    "ended_at", "status", "placement", "excluded_from_tuning",
)
_CSV_SUMMARY_KEYS = (
    "peak_stage", "peak_level", "final_hp", "hp_3_2", "gold_3_2",
    "hp_4_2", "gold_4_2", "final_comp", "lock_rank", "top1_flips", "pivot_count",
)
_CSV_COLS = [*_CSV_TOP_KEYS, *_CSV_SUMMARY_KEYS, "ocr_overall_rate", "ocr_frames", "aug_rounds"]


def _norm_client(mode) -> str:
    return "jcc" if str(mode or "").lower() == "jcc" else "tft"


def _opt_int(val, *, lo: int | None = None, hi: int | None = None) -> int | None:
    if not isinstance(val, int) or isinstance(val, bool):
        return None
    if lo is not None and val < lo:
        return None
    if hi is not None and val > hi:
        return None
    return val


def _opt_str(val) -> str | None:
    return str(val) if val else None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_stage_tuple(value) -> tuple[int, int] | None:
    parts = str(value or "").strip().split("-")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return None


def _stage_str(value) -> str | None:
    st = parse_stage_tuple(value)
    return f"{st[0]}-{st[1]}" if st is not None else None


def _fmt_stage(st: tuple[int, int] | None) -> str | None:
    return f"{st[0]}-{st[1]}" if st is not None else None


def _count_gear(scan: dict | None) -> tuple[int, int]:
    """Return (completed_items_count, bench_components_count) from a scan dict."""
    if not isinstance(scan, dict):
        return 0, 0
    eq = 0
    for key in ("equipped_items", "bench_equipped_items"):
        for item in scan.get(key) or ():
            if item and "Component_" not in str(item):
                eq += 1
    inv_comp = 0
    for k, v in (scan.get("inventory_components") or {}).items():
        if k and isinstance(v, int) and not isinstance(v, bool) and v > 0:
            inv_comp += v
    if inv_comp == 0:
        for item in scan.get("inventory_items") or ():
            if item and "Component_" in str(item):
                inv_comp += 1
    return eq, inv_comp


def _scan_vitals(scan: dict | None) -> tuple[int | None, int | None, int | None, int, int]:
    sc = scan if isinstance(scan, dict) else {}
    eq, parts = _count_gear(sc)
    hp = _opt_int(sc.get("hp"), lo=1, hi=100)
    lv = _opt_int(sc.get("level"))
    gold = _opt_int(sc.get("gold"))
    return hp, lv, gold, eq, parts


def _extract_econ_traits(scan: dict | None) -> list[str]:
    out: list[str] = []
    for trait in (scan or {}).get("traits") or ():
        if not isinstance(trait, dict):
            continue
        tid = str(trait.get("id") or "")
        cnt = _opt_int(trait.get("count"))
        is_active_econ = (
            tid in ECON_LOSE_TRAIT_IDS
            and trait.get("active")
            and cnt is not None
            and cnt >= 3
        )
        if is_active_econ and tid not in out:
            out.append(tid)
    return out


def _compact_candidate(row: dict) -> dict:
    avg = row.get("avg_placement")
    avg_rounded = None
    if isinstance(avg, (int, float)) and float(avg) < 9.0:
        avg_rounded = round(float(avg), 2)
    return {
        "id": str(row.get("id") or ""),
        "score": round(float(row.get("score") or 0.0), 2),
        "fit_pct": int(row.get("fit_pct") or 0),
        "strength": round(float(row.get("strength") or 0.0), 3),
        "avg": avg_rounded,
    }


def _safe_rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def _is_untagged(row: dict) -> bool:
    return row.get("placement") is None and not row.get("excluded_from_tuning")


def _augment_round_slot(stage_lbl: str | None, owned_count: int) -> int:
    """Map an augment round to a canonical slot (0/1/2, or 3 for rare 4-augment games)."""
    if owned_count >= 3:
        return owned_count
    parsed = parse_stage_tuple(stage_lbl)
    if parsed is not None:
        major = parsed[0]
        if major <= 2:
            return 0
        if major == 3:
            return 1
        return 2
    return max(0, min(2, owned_count))


def _dedupe_match_augment_rounds(rounds) -> list[dict]:
    """Collapse duplicate records for the same picked augment within a single match."""
    picked_index: dict[str, int] = {}
    out: list[dict] = []
    for rnd in rounds or ():
        if not isinstance(rnd, dict):
            continue
        picked = rnd.get("picked")
        if not picked:
            out.append(rnd)
            continue
        pid = str(picked)
        if pid not in picked_index:
            picked_index[pid] = len(out)
            out.append(rnd)
            continue
        prev_idx = picked_index[pid]
        prev = out[prev_idx]
        if prev.get("stage") == "unknown" or rnd.get("stage") != "unknown":
            out[prev_idx] = rnd
    return out


def compute_ocr_rates(ocr: dict | None) -> dict:
    """Compute per-field and core overall OCR hit rates (never penalizing closed recap)."""
    o = ocr or {}
    frames = int(o.get("frames") or 0)
    prep = int(o.get("prep_frames") or 0)
    rates = {}
    for field in ("stage", "level", "gold", "hp", "recap"):
        rates[f"{field}_rate"] = _safe_rate(int(o.get(f"{field}_ok") or 0), frames)
    core = []
    for field in ("stage", "level", "gold", "hp"):
        val = rates[f"{field}_rate"]
        if val is not None:
            core.append(val)
    rates["overall_rate"] = round(sum(core) / len(core), 4) if core else None
    rates["shop_rate"] = _safe_rate(int(o.get("shop_ok") or 0), prep) if prep > 0 else None
    return rates


class MatchSessionRecorder:
    """Records compact decision checkpoints and raw OCR counters for one active match."""

    def __init__(self, **kwargs):
        self.reset(**kwargs)

    def reset(
        self,
        *,
        match_id: str | None = None,
        client_mode: str = "tft",
        season: int | None = None,
        patch: str | None = None,
        source: str = "metatft",
        goal: str = "placement",
    ) -> None:
        self.match_id = str(match_id or uuid.uuid4().hex[:12])
        self.client_mode = _norm_client(client_mode)
        self.season = season
        self.patch = _opt_str(patch)
        self.source = str(source or "metatft")
        self.goal = str(goal or "placement")
        self.ocr: dict[str, int] = {k: 0 for k in _OCR_FIELDS}
        self.peak_stage: tuple[int, int] | None = None
        self.peak_level: int | None = None
        self.final_hp: int | None = None
        self.max_gold: int | None = None
        self.milestones: dict[str, dict] = {}
        self.stage2_3_econ_traits: set[str] = set()
        self.final_comp: str | None = None
        self.final_comp_name: str | None = None
        self.locked_at_stage: str | None = None
        self.lock_rank: int | None = None
        self._last_top1_id: str | None = None
        self.top1_flips = 0
        self.pivot_count = 0
        self.direction_events: list[dict] = []
        self.augment_rounds: list[dict] = []

    def export_active_state(self) -> dict:
        """Export compact state so mid-match restarts resume the same match_id."""
        return {
            "match_id": self.match_id,
            "client_mode": self.client_mode,
            "season": self.season,
            "patch": self.patch,
            "source": self.source,
            "goal": self.goal,
            "ocr": dict(self.ocr),
            "peak_stage": _fmt_stage(self.peak_stage),
            "peak_level": self.peak_level,
            "final_hp": self.final_hp,
            "max_gold": self.max_gold,
            "milestones": dict(self.milestones),
            "stage2_3_econ_traits": sorted(self.stage2_3_econ_traits),
            "final_comp": self.final_comp,
            "final_comp_name": self.final_comp_name,
            "locked_at_stage": self.locked_at_stage,
            "lock_rank": self.lock_rank,
            "top1_flips": self.top1_flips,
            "pivot_count": self.pivot_count,
            "last_top1_id": self._last_top1_id,
            "direction_events": list(self.direction_events),
            "augment_rounds": list(self.augment_rounds),
        }

    def restore_active_state(self, payload: dict | None) -> bool:
        if not isinstance(payload, dict) or not payload.get("match_id"):
            return False
        self.match_id = str(payload["match_id"])
        self.client_mode = _norm_client(payload.get("client_mode"))
        self.season = payload.get("season")
        self.patch = _opt_str(payload.get("patch"))
        self.source = str(payload.get("source") or self.source)
        self.goal = str(payload.get("goal") or self.goal)

        saved_ocr = payload.get("ocr")
        if isinstance(saved_ocr, dict):
            for key in self.ocr:
                val = _opt_int(saved_ocr.get(key), lo=0)
                if val is not None:
                    self.ocr[key] = val

        self.peak_stage = parse_stage_tuple(payload.get("peak_stage"))
        self.peak_level = _opt_int(payload.get("peak_level"))
        self.final_hp = _opt_int(payload.get("final_hp"))
        self.max_gold = _opt_int(payload.get("max_gold"))
        if isinstance(payload.get("milestones"), dict):
            self.milestones = {
                str(k): dict(v)
                for k, v in payload["milestones"].items()
                if isinstance(v, dict)
            }
        self.stage2_3_econ_traits = {
            str(t) for t in (payload.get("stage2_3_econ_traits") or ()) if t
        }
        self.final_comp = _opt_str(payload.get("final_comp"))
        self.final_comp_name = _opt_str(payload.get("final_comp_name"))
        self.locked_at_stage = _stage_str(payload.get("locked_at_stage"))
        self.lock_rank = _opt_int(payload.get("lock_rank"))
        self.top1_flips = int(payload.get("top1_flips") or 0)
        self.pivot_count = int(payload.get("pivot_count") or 0)
        self._last_top1_id = _opt_str(payload.get("last_top1_id"))

        if isinstance(payload.get("direction_events"), list):
            recent_events = payload["direction_events"][-MAX_DIRECTION_EVENTS:]
            self.direction_events = [dict(e) for e in recent_events if isinstance(e, dict)]
        if isinstance(payload.get("augment_rounds"), list):
            recent_augs = payload["augment_rounds"][-4:]
            self.augment_rounds = [dict(r) for r in recent_augs if isinstance(r, dict)]
        return True

    def _build_top_candidates(
        self, direction_result: dict | None, locked_id: str | None
    ) -> tuple[list[dict], int | None]:
        if not isinstance(direction_result, dict):
            return [], None
        top: list[dict] = []
        for row in (direction_result.get("candidates") or ())[:5]:
            if isinstance(row, dict) and row.get("id"):
                top.append(_compact_candidate(row))

        seen = {c["id"] for c in top}
        lock_rank = None
        if locked_id:
            lid = str(locked_id)
            deduped = [str(x) for x in (direction_result.get("deduped_ids") or ())]
            by_id = direction_result.get("by_id") or {}
            if lid in deduped:
                lock_rank = deduped.index(lid) + 1
            elif lid in seen:
                for idx, cand in enumerate(top):
                    if cand["id"] == lid:
                        lock_rank = idx + 1
                        break
            # If the player locked a comp ranked #6+, keep it using by_id.
            if lid not in seen and lid in by_id:
                extra = _compact_candidate(by_id[lid])
                if lock_rank is None:
                    lock_rank = list(by_id).index(lid) + 1
                extra["rank"] = lock_rank
                top.append(extra)
        return top, lock_rank

    def _append_or_replace_direction_event(self, event: dict) -> None:
        if event.get("kind") == "milestone":
            for idx, cur in enumerate(self.direction_events):
                if cur.get("kind") == "milestone" and cur.get("stage") == event.get("stage"):
                    self.direction_events[idx] = event
                    return
        self.direction_events.append(event)
        if len(self.direction_events) > MAX_DIRECTION_EVENTS:
            milestones = [e for e in self.direction_events if e.get("kind") == "milestone"]
            others = [e for e in self.direction_events if e.get("kind") != "milestone"]
            keep = max(0, MAX_DIRECTION_EVENTS - len(milestones))
            if keep:
                self.direction_events = milestones + others[-keep:]
            else:
                self.direction_events = milestones[:MAX_DIRECTION_EVENTS]

    def _update_raw_ocr_counters(self, raw_scan: dict, in_combat: bool) -> None:
        """Count raw OCR hits BEFORE stabilizer backfill so diagnostics stay honest."""
        self.ocr["frames"] += 1
        checks = (
            ("stage_ok", parse_stage_tuple(raw_scan.get("stage")) is not None),
            ("level_ok", _opt_int(raw_scan.get("level")) is not None),
            ("gold_ok", _opt_int(raw_scan.get("gold")) is not None),
            ("hp_ok", _opt_int(raw_scan.get("hp"), lo=1, hi=100) is not None),
            ("recap_ok", bool(raw_scan.get("recap_units"))),
        )
        for key, matched in checks:
            if matched:
                self.ocr[key] += 1
        if not in_combat:
            self.ocr["prep_frames"] += 1
            if any(raw_scan.get("shop_units") or ()):
                self.ocr["shop_ok"] += 1

    def observe_scan(
        self,
        raw_scan: dict | None,
        stabilized_scan: dict | None,
        direction_result: dict | None = None,
        *,
        target_comp: str | None = None,
        target_name: str | None = None,
        excluded_comps=None,
        pool_active: bool = False,
        source: str | None = None,
        goal: str | None = None,
        client_mode: str | None = None,
        season: int | None = None,
        patch: str | None = None,
    ) -> None:
        if not isinstance(raw_scan, dict) or not isinstance(stabilized_scan, dict):
            return
        if client_mode:
            self.client_mode = _norm_client(client_mode)
        if season is not None:
            self.season = season
        if patch:
            self.patch = str(patch)
        if source:
            self.source = str(source)
        if goal:
            self.goal = str(goal)

        in_combat = bool(stabilized_scan.get("in_combat"))
        self._update_raw_ocr_counters(raw_scan, in_combat)

        st_tuple = parse_stage_tuple(stabilized_scan.get("stage"))
        st_lbl = _fmt_stage(st_tuple)
        if st_tuple is not None and (self.peak_stage is None or st_tuple > self.peak_stage):
            self.peak_stage = st_tuple

        hp, lv, gold, eq_cnt, part_cnt = _scan_vitals(stabilized_scan)
        if lv is not None and (self.peak_level is None or lv > self.peak_level):
            self.peak_level = lv
        if hp is not None:
            self.final_hp = hp
        if gold is not None and (self.max_gold is None or gold > self.max_gold):
            self.max_gold = gold
        if st_tuple is not None and st_tuple[0] in (2, 3):
            self.stage2_3_econ_traits.update(_extract_econ_traits(stabilized_scan))

        if st_lbl in MILESTONE_STAGES:
            cur = self.milestones.get(st_lbl)
            if cur is None or not in_combat:
                self.milestones[st_lbl] = {
                    "hp": hp if hp is not None else (cur.get("hp") if cur else None),
                    "gold": gold if gold is not None else (cur.get("gold") if cur else None),
                    "lv": lv if lv is not None else (cur.get("lv") if cur else None),
                    "eq": eq_cnt,
                    "parts": part_cnt,
                    "econ_traits": sorted(self.stage2_3_econ_traits),
                }

        if target_comp:
            self.final_comp = str(target_comp)
            if target_name:
                self.final_comp_name = str(target_name)

        cands = (direction_result or {}).get("candidates") or ()
        top1_id = None
        if cands and isinstance(cands[0], dict) and cands[0].get("id"):
            top1_id = str(cands[0]["id"])
        if top1_id:
            if self._last_top1_id and top1_id != self._last_top1_id:
                self.top1_flips += 1
            self._last_top1_id = top1_id

        has_milestone = any(
            e.get("kind") == "milestone" and e.get("stage") == st_lbl
            for e in self.direction_events
        )
        if st_lbl in MILESTONE_STAGES and (not in_combat or not has_milestone):
            top, _ = self._build_top_candidates(direction_result, target_comp)
            excl = sorted(str(x) for x in (excluded_comps or ()) if x)[:8]
            self._append_or_replace_direction_event({
                "stage": st_lbl,
                "kind": "milestone",
                "hp": hp,
                "lv": lv,
                "gold": gold,
                "eq": eq_cnt,
                "parts": part_cnt,
                "locked": _opt_str(target_comp),
                "excluded": excl,
                "pool_active": bool(pool_active),
                "source": self.source,
                "goal": self.goal,
                "top": top,
            })

    def observe_target_change(
        self,
        target_id: str | None,
        target_name: str | None,
        stage: str | None,
        scan: dict | None,
        direction_result: dict | None,
        *,
        excluded_comps=None,
        pool_active: bool = False,
        source: str | None = None,
        goal: str | None = None,
    ) -> None:
        if not target_id or str(target_id) == self.final_comp:
            return
        tid = str(target_id)
        st_lbl = _stage_str(stage) or _fmt_stage(self.peak_stage) or "?"
        kind = "lock" if self.final_comp is None else "pivot"
        if kind == "pivot":
            self.pivot_count += 1
        top, rank = self._build_top_candidates(direction_result, tid)
        self.final_comp = tid
        if target_name:
            self.final_comp_name = str(target_name)
        if self.locked_at_stage is None and st_lbl != "?":
            self.locked_at_stage = st_lbl
        if rank is not None:
            self.lock_rank = rank
        prev_top1 = self._last_top1_id
        excl = sorted(str(x) for x in (excluded_comps or ()) if x)[:8]
        hp, lv, gold, eq_cnt, part_cnt = _scan_vitals(scan)
        self._append_or_replace_direction_event({
            "stage": st_lbl,
            "kind": kind,
            "hp": hp,
            "lv": lv,
            "gold": gold,
            "eq": eq_cnt,
            "parts": part_cnt,
            "locked": tid,
            "lock_rank": rank,
            "prev_top1": prev_top1,
            "contested_pivot": bool(prev_top1 and prev_top1 in excl and tid != prev_top1),
            "excluded": excl,
            "pool_active": bool(pool_active),
            "source": str(source or self.source),
            "goal": str(goal or self.goal),
            "top": top,
        })

    def observe_augment_choices(
        self,
        comparison: dict | None,
        *,
        stage: str | None = None,
        hp: int | None = None,
        target_id: str | None = None,
        owned_augments=None,
    ) -> None:
        if not isinstance(comparison, dict):
            return
        raw = [c for c in (comparison.get("choices") or ()) if isinstance(c, dict) and c.get("id")]
        if len(raw) < 2:
            return
        st_lbl = _stage_str(stage or comparison.get("stage")) or "unknown"
        best = comparison.get("best") or {}
        rec_id = str(best["id"]) if isinstance(best, dict) and best.get("id") else None
        choices = []
        for cand in raw[:3]:
            raw_score = cand.get("score")
            score = round(float(raw_score), 2) if isinstance(raw_score, (int, float)) else None
            choices.append({
                "id": str(cand["id"]),
                "tier": (cand.get("rating") or {}).get("tier"),
                "score": score,
                "comp_delta": round(float(cand.get("comp_delta") or 0.0), 2),
                "fit_tag": cand.get("fit_tag"),
            })

        # Merge rerolls and dimmed "unknown"-stage frames within the same augment round slot.
        owned_list = [str(a) for a in (owned_augments or ()) if a][:3]
        slot = _augment_round_slot(st_lbl, len(owned_list))
        cur = next(
            (
                r for r in self.augment_rounds
                if _augment_round_slot(r.get("stage"), len(r.get("owned_before") or ())) == slot
            ),
            None,
        )
        if cur is not None:
            if cur.get("stage") == "unknown" and st_lbl != "unknown":
                cur["stage"] = st_lbl
            if not cur.get("owned_before") and owned_list:
                cur["owned_before"] = owned_list
            prev_rec = cur.get("initial_recommended") or cur.get("recommended")
            prev_ids = {c["id"] for c in (cur.get("choices") or ())}
            new_ids = {c["id"] for c in choices}
            if prev_rec and prev_rec not in new_ids and prev_ids != new_ids:
                cur["rerolled_recommended"] = True
            cur["choices"] = choices
            cur["recommended"] = rec_id
            if isinstance(hp, int):
                cur["hp"] = hp
            cur["target"] = str(target_id) if target_id else cur.get("target")
            return

        self.augment_rounds.append({
            "stage": st_lbl,
            "hp": _opt_int(hp),
            "target": _opt_str(target_id),
            "owned_before": owned_list,
            "initial_recommended": rec_id,
            "rerolled_recommended": False,
            "recommended": rec_id,
            "choices": choices,
            "picked": None,
        })
        self.augment_rounds = self.augment_rounds[-4:]

    def sync_owned_augments(self, owned_augments, *, stage: str | None = None) -> None:
        """Idempotently reconcile `picked` across augment rounds after clicks/rollbacks."""
        owned = [str(a) for a in (owned_augments or ()) if a]
        owned_set = set(owned)
        for rnd in reversed(self.augment_rounds):
            choice_ids = {str(c.get("id")) for c in (rnd.get("choices") or ()) if c.get("id")}
            hit = next((aid for aid in reversed(owned) if aid in choice_ids), None)
            if hit:
                rnd["picked"] = hit
            elif rnd.get("picked") and rnd["picked"] not in owned_set:
                rnd["picked"] = None

    def compute_worst_bleed(self) -> dict | None:
        """Compute largest verified stage-to-stage HP drop (guarded against OCR glitches)."""
        hp_rate = compute_ocr_rates(self.ocr)["hp_rate"] or 0.0
        if hp_rate < 0.55:
            return None
        points = []
        for st in AUGMENT_STAGES:
            meta = self.milestones.get(st)
            if meta and _opt_int(meta.get("hp")) is not None:
                points.append((st, meta["hp"], meta))
        if isinstance(self.final_hp, int) and self.peak_stage is not None:
            pk = _fmt_stage(self.peak_stage)
            if not points or points[-1][0] != pk:
                points.append((pk, self.final_hp, {}))

        worst = None
        for (st0, hp0, meta0), (st1, hp1, _m1) in zip(points, points[1:]):
            drop = hp0 - hp1
            if drop <= 0:
                continue
            if worst is None or drop > worst["drop"]:
                econ_active = bool(
                    meta0.get("econ_traits")
                    or (st0 in ("2-1", "3-2") and self.stage2_3_econ_traits)
                )
                worst = {
                    "from_stage": st0,
                    "to_stage": st1,
                    "drop": drop,
                    "hp_from": hp0,
                    "hp_to": hp1,
                    "econ_trait_active": econ_active,
                    "lv": meta0.get("lv"),
                    "gold": meta0.get("gold"),
                    "parts": meta0.get("parts"),
                }
        return worst

    def has_meaningful_data(self) -> bool:
        if self.ocr["frames"] < 5:
            return False
        if self.peak_stage and self.peak_stage >= (2, 3):
            return True
        return bool(self.augment_rounds or self.final_comp)

    def build_record(self, *, end_reason: str = "auto_new_match", status: str = "completed") -> dict:
        m32 = self.milestones.get("3-2") or {}
        m42 = self.milestones.get("4-2") or {}
        return {
            "schema": SCHEMA_VERSION,
            "match_id": self.match_id,
            "client_mode": self.client_mode,
            "season": self.season,
            "patch": self.patch,
            "source": self.source,
            "goal": self.goal,
            "ended_at": _utc_now(),
            "end_reason": str(end_reason),
            "status": str(status),
            "placement": None,
            "excluded_from_tuning": False,
            "summary": {
                "peak_stage": _fmt_stage(self.peak_stage),
                "peak_level": self.peak_level,
                "final_hp": self.final_hp,
                "max_gold": self.max_gold,
                "hp_3_2": m32.get("hp"),
                "gold_3_2": m32.get("gold"),
                "level_3_2": m32.get("lv"),
                "eq_3_2": m32.get("eq"),
                "part_3_2": m32.get("parts"),
                "hp_4_2": m42.get("hp"),
                "gold_4_2": m42.get("gold"),
                "level_4_2": m42.get("lv"),
                "stage2_3_econ_traits": sorted(self.stage2_3_econ_traits),
                "final_comp": self.final_comp,
                "final_comp_name": self.final_comp_name,
                "locked_at_stage": self.locked_at_stage,
                "lock_rank": self.lock_rank,
                "top1_flips": self.top1_flips,
                "pivot_count": self.pivot_count,
                "worst_bleed": self.compute_worst_bleed(),
            },
            "ocr": dict(self.ocr),
            "direction_events": list(self.direction_events),
            "augment_rounds": list(self.augment_rounds),
        }


class MatchHistoryStore:
    """Thread-safe bounded JSONL store with Windows atomic-replace retry and allowlist export."""

    def __init__(self, path: Path | str | None = None, *, max_matches: int = DEFAULT_MAX_MATCHES):
        self.path = Path(path) if path is not None else DEFAULT_HISTORY_PATH
        self.max_matches = max(10, int(max_matches))
        self._lock = threading.Lock()

    def _read_all_unlocked(self) -> list[dict]:
        if not self.path.is_file():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        rows: list[dict] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("match_id"):
                rows.append(obj)
        return rows

    def _write_all_unlocked(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows[-self.max_matches:])
            tmp.write_text((body + "\n") if body else "", encoding="utf-8")
            # Retry briefly in case antivirus/indexer locks the target on Windows.
            for attempt in range(4):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _set_field(self, match_id: str, key: str, value) -> bool:
        mid = str(match_id)
        with self._lock:
            rows = self._read_all_unlocked()
            for row in rows:
                if str(row.get("match_id")) == mid:
                    row[key] = value
                    self._write_all_unlocked(rows)
                    return True
        return False

    def upsert(self, record: dict) -> dict:
        if not isinstance(record, dict) or not record.get("match_id"):
            raise ValueError("Match record requires a non-empty match_id")
        mid = str(record["match_id"])
        with self._lock:
            rows = self._read_all_unlocked()
            idx = next((i for i, r in enumerate(rows) if str(r.get("match_id")) == mid), None)
            merged = dict(record)
            if idx is not None:
                prev = rows[idx]
                if merged.get("placement") is None and isinstance(prev.get("placement"), int):
                    merged["placement"] = prev["placement"]
                if prev.get("excluded_from_tuning"):
                    merged["excluded_from_tuning"] = True
                if prev.get("status") == "completed" and merged.get("status") == "incomplete":
                    merged["status"] = "completed"
                rows[idx] = merged
            else:
                rows.append(merged)
            self._write_all_unlocked(rows)
            return merged

    def list_matches(self, *, client_mode: str | None = None, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._read_all_unlocked()
        if client_mode:
            cm = _norm_client(client_mode)
            rows = [r for r in rows if _norm_client(r.get("client_mode")) == cm]
        rows.reverse()
        return rows[:limit] if limit else rows

    def get_match(self, match_id: str) -> dict | None:
        mid = str(match_id)
        with self._lock:
            return next((r for r in self._read_all_unlocked() if str(r.get("match_id")) == mid), None)

    def set_placement(self, match_id: str, placement: int | None) -> bool:
        if placement is not None and _opt_int(placement, lo=1, hi=8) is None:
            raise ValueError("placement must be an integer in 1..8 or None")
        return self._set_field(match_id, "placement", placement)

    def set_excluded(self, match_id: str, excluded: bool) -> bool:
        return self._set_field(match_id, "excluded_from_tuning", bool(excluded))

    def delete_match(self, match_id: str) -> bool:
        mid = str(match_id)
        with self._lock:
            rows = self._read_all_unlocked()
            kept = [r for r in rows if str(r.get("match_id")) != mid]
            if len(kept) == len(rows):
                return False
            self._write_all_unlocked(kept)
            return True

    def latest_untagged(self, *, client_mode: str | None = None) -> dict | None:
        for row in self.list_matches(client_mode=client_mode, limit=20):
            if _is_untagged(row):
                return row
        return None

    def untagged_count(self, *, client_mode: str | None = None) -> int:
        count = 0
        for row in self.list_matches(client_mode=client_mode, limit=200):
            if _is_untagged(row):
                count += 1
        return count

    def export_sanitized(
        self, destination: Path | str, *, client_mode: str | None = None, fmt: str = "json"
    ) -> Path:
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        matches = self.list_matches(client_mode=client_mode, limit=self.max_matches)
        safe_rows = []
        for record in matches:
            safe_rows.append({k: record.get(k) for k in _EXPORT_TOP_FIELDS if k in record})

        fmt_low = str(fmt or dest.suffix.lstrip(".") or "json").lower()
        if fmt_low == "csv":
            with dest.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=_CSV_COLS)
                writer.writeheader()
                for record in safe_rows:
                    sm = record.get("summary") or {}
                    ocr = record.get("ocr") or {}
                    row = {k: record.get(k) for k in _CSV_TOP_KEYS}
                    for k in _CSV_SUMMARY_KEYS:
                        row[k] = sm.get(k)
                    row["ocr_overall_rate"] = compute_ocr_rates(ocr)["overall_rate"]
                    row["ocr_frames"] = ocr.get("frames")
                    row["aug_rounds"] = len(record.get("augment_rounds") or ())
                    writer.writerow(row)
        else:
            payload = {
                "schema": SCHEMA_VERSION,
                "exported_at": _utc_now(),
                "client_mode": client_mode or "all",
                "summary": summarize_history(safe_rows, client_mode=None),
                "matches": safe_rows,
            }
            dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return dest


def summarize_history(matches: list[dict], *, client_mode: str | None = None) -> dict:
    """Compute transparent counts, rates, OCR health, and simple algorithm-improvement clues."""
    rows = list(matches or ())
    if client_mode:
        cm = _norm_client(client_mode)
        rows = [r for r in rows if _norm_client(r.get("client_mode")) == cm]
    active = [r for r in rows if not r.get("excluded_from_tuning")]
    placements = [
        r["placement"] for r in active
        if _opt_int(r.get("placement"), lo=1, hi=8) is not None
    ]

    ocr_totals: Counter = Counter()
    bleed_counter: Counter = Counter()
    aug_override_top4: Counter = Counter()
    aug_trap_bot4: Counter = Counter()
    comp_stats: dict[str, dict] = {}
    lock_ranks: list[int] = []
    dir_override_top4: list[dict] = []
    valid_ocr = 0
    contested_pivots = 0
    aug_total = 0
    aug_top1 = 0

    for record in active:
        ocr = record.get("ocr") or {}
        for key in _OCR_FIELDS:
            ocr_totals[key] += int(ocr.get(key) or 0)
        stage_rate = compute_ocr_rates(ocr)["stage_rate"] or 0.0
        if int(ocr.get("frames") or 0) >= 5 and stage_rate >= 0.70:
            valid_ocr += 1

        sm = record.get("summary") or {}
        plc = _opt_int(record.get("placement"), lo=1, hi=8)
        is_top4 = plc is not None and plc <= 4
        is_bot4 = plc is not None and plc >= 5

        cid = sm.get("final_comp")
        if cid:
            cs = comp_stats.setdefault(str(cid), {
                "id": str(cid),
                "name": sm.get("final_comp_name") or str(cid),
                "count": 0,
                "placements": [],
            })
            cs["count"] += 1
            if plc is not None:
                cs["placements"].append(plc)

        wb = sm.get("worst_bleed") or {}
        is_big_bleed = (
            isinstance(wb, dict)
            and wb.get("from_stage")
            and wb.get("to_stage")
            and not wb.get("econ_trait_active")
            and int(wb.get("drop") or 0) >= 25
        )
        if is_big_bleed:
            bleed_counter[f"{wb['from_stage']}→{wb['to_stage']}"] += 1

        lr = _opt_int(sm.get("lock_rank"), lo=1)
        if lr is not None:
            lock_ranks.append(lr)

        events = record.get("direction_events") or ()
        last_ev = next((e for e in reversed(events) if e.get("kind") in ("lock", "pivot")), None)
        if last_ev:
            if last_ev.get("contested_pivot"):
                contested_pivots += 1
            elif is_top4 and isinstance(last_ev.get("lock_rank"), int) and last_ev["lock_rank"] >= 2:
                dir_override_top4.append({
                    "comp": sm.get("final_comp_name") or sm.get("final_comp"),
                    "rank": last_ev["lock_rank"],
                    "placement": plc,
                })

        for rnd in _dedupe_match_augment_rounds(record.get("augment_rounds") or ()):
            picked = rnd.get("picked")
            rec = rnd.get("recommended")
            if not picked or not rec:
                continue
            aug_total += 1
            choices = rnd.get("choices") or ()
            if picked == rec:
                aug_top1 += 1
                scores = sorted(
                    (float(c["score"]) for c in choices if isinstance(c.get("score"), (int, float))),
                    reverse=True,
                )
                # Close-margin trap filter: skip obvious forced picks (margin > CLOSE_AUG_MARGIN).
                if is_bot4 and len(scores) >= 2 and (scores[0] - scores[1]) <= CLOSE_AUG_MARGIN:
                    aug_trap_bot4[str(rec)] += 1
            elif is_top4:
                aug_override_top4[str(picked)] += 1

    comp_rows = []
    for stats in comp_stats.values():
        avg_p = None
        if stats["placements"]:
            avg_p = round(sum(stats["placements"]) / len(stats["placements"]), 2)
        comp_rows.append({
            "id": stats["id"],
            "name": stats["name"],
            "count": stats["count"],
            "avg_placement": avg_p,
        })
    comp_rows.sort(key=lambda x: (-x["count"], x["avg_placement"] if x["avg_placement"] is not None else 9.0))

    avg_placement = round(sum(placements) / len(placements), 2) if placements else None
    top4_count = sum(1 for p in placements if p <= 4)
    recent5 = placements[:5]
    recent5_top4 = sum(1 for p in recent5 if p <= 4)
    dir_top1_count = sum(1 for x in lock_ranks if x == 1)
    dir_top3_count = sum(1 for x in lock_ranks if x <= 3)

    return {
        "total_matches": len(rows),
        "included_matches": len(active),
        "valid_ocr_matches": valid_ocr,
        "tagged_matches": len(placements),
        "avg_placement": avg_placement,
        "top4_rate": _safe_rate(top4_count, len(placements)),
        "recent5_top4_rate": _safe_rate(recent5_top4, len(recent5)),
        "dir_locked_count": len(lock_ranks),
        "dir_top1_rate": _safe_rate(dir_top1_count, len(lock_ranks)),
        "dir_top3_rate": _safe_rate(dir_top3_count, len(lock_ranks)),
        "avg_lock_rank": round(sum(lock_ranks) / len(lock_ranks), 2) if lock_ranks else None,
        "contested_pivots": contested_pivots,
        "aug_rounds_total": aug_total,
        "aug_top1_rate": _safe_rate(aug_top1, aug_total),
        "ocr_health": compute_ocr_rates(dict(ocr_totals)),
        "top_comps": comp_rows[:3],
        "worst_bleed_stage": bleed_counter.most_common(1)[0][0] if bleed_counter else None,
        "clues": {
            "aug_override_top4": aug_override_top4.most_common(5),
            "aug_trap_bot4": aug_trap_bot4.most_common(5),
            "dir_override_top4": dir_override_top4[:5],
        },
    }
