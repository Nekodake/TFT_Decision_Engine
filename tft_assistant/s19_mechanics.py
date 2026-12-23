from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path
from typing import Any

from .data import ASSETS, DATA
from .tw_text import ui_text
from .team_planner import encode_team_code

DEFAULT_MECHANICS_PATH = DATA / "config" / "s19_mechanics.json"
BUNDLED_MECHANICS_PATH = ASSETS / "s19_mechanics.json"
SMEECH_ID = "DA_Smeech19"
SONA_ID = "DA_Sona19"
COLLAB_TRAIT_ID = "DA_Collab19"

_CACHE: dict[str, dict[str, Any]] = {}


def load_s19_mechanics(path: Path | str | None = None) -> dict[str, Any]:
    if path is not None:
        target = Path(path)
    elif DEFAULT_MECHANICS_PATH.is_file():
        target = DEFAULT_MECHANICS_PATH
    else:
        target = BUNDLED_MECHANICS_PATH
    key = str(target.resolve()) if target.exists() else str(target)
    if key in _CACHE:
        return _CACHE[key]
    if not target.exists():
        return {
            "season": 19,
            "traits": {},
            "champions": {},
            "collab_groups": [],
            "sona_bands": [],
        }
    data = json.loads(target.read_text(encoding="utf-8"))
    _CACHE[key] = data
    return data


def _resolve_unit_traits(
    unit_id: str,
    champions: dict[str, Any],
    collab_set: set[str],
) -> list[str]:
    info = champions.get(unit_id) or {}
    traits = list(info.get("traits") or [])
    if unit_id in collab_set and COLLAB_TRAIT_ID not in traits:
        traits.append(COLLAB_TRAIT_ID)
    return traits


def evaluate_board_traits(
    board_units: list[str],
    emblems: dict[str, int] | None = None,
    collab_units: list[str] | None = None,
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}

    unique_units = list(dict.fromkeys(u for u in board_units if u in champs_meta))
    collab_set = {u for u in (collab_units or []) if u in champs_meta}
    collab_set.add(SONA_ID)

    counts: dict[str, int] = {}
    for uid in unique_units:
        for tid in _resolve_unit_traits(uid, champs_meta, collab_set):
            if tid in traits_meta:
                counts[tid] = counts.get(tid, 0) + 1

    for tid, extra in (emblems or {}).items():
        if tid in traits_meta and int(extra) > 0:
            counts[tid] = counts.get(tid, 0) + int(extra)

    non_unique_active: list[dict[str, Any]] = []
    non_unique_pending: list[dict[str, Any]] = []
    unique_active: list[dict[str, Any]] = []

    for tid, cnt in counts.items():
        tmeta = traits_meta[tid]
        min_u = int(tmeta.get("min_units") or 0)
        bps = list(tmeta.get("breakpoints") or [])
        entry = {
            "id": tid,
            "name": tmeta.get("name", tid),
            "count": cnt,
            "min_units": min_u,
            "breakpoints": bps,
            "is_unique": bool(tmeta.get("is_unique")),
            "counts_for_smeech": bool(tmeta.get("counts_for_smeech")),
        }
        if tmeta.get("is_unique"):
            if cnt >= 1:
                unique_active.append(entry)
        elif tmeta.get("counts_for_smeech"):
            if cnt >= min_u:
                reached = [bp for bp in bps if cnt >= bp]
                entry["active_tier"] = reached[-1] if reached else min_u
                non_unique_active.append(entry)
            elif cnt == min_u - 1:
                non_unique_pending.append(entry)

    non_unique_active.sort(key=lambda x: (-x["count"], x["min_units"], x["name"]))
    non_unique_pending.sort(key=lambda x: (x["min_units"], x["name"]))
    unique_active.sort(key=lambda x: x["name"])

    smeech_count = len(non_unique_active)
    return {
        "units": unique_units,
        "non_unique_active": non_unique_active,
        "non_unique_pending": non_unique_pending,
        "unique_active": unique_active,
        "counts": counts,
        "smeech_count": smeech_count,
        "smeech_ready": smeech_count >= 9,
        "missing_count": max(0, 9 - smeech_count),
    }


def _candidate_pool_for_smeech(
    exclude_units: set[str],
    champs_meta: dict[str, Any],
    traits_meta: dict[str, Any],
    collab_set: set[str],
    allow_unlockables: bool = False,
) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    for cid, c in champs_meta.items():
        if cid in exclude_units or cid == SMEECH_ID:
            continue
        cost = int(c.get("cost") or 1)
        if cost >= 7:
            continue
        is_unlock = bool(c.get("unlock"))
        if is_unlock and not allow_unlockables:
            continue
        nu_traits = [
            tid for tid in _resolve_unit_traits(cid, champs_meta, collab_set)
            if traits_meta.get(tid, {}).get("counts_for_smeech")
        ]
        if not nu_traits:
            continue
        pool.append({
            "id": cid,
            "name": c.get("name", cid),
            "cost": cost,
            "is_unlock": is_unlock,
            "nu_traits": nu_traits,
        })
    pool.sort(key=lambda x: (x["is_unlock"], x["cost"], -len(x["nu_traits"]), x["id"]))
    return pool


def _score_added_card(
    card: dict[str, Any],
    base_counts: dict[str, int],
    traits_meta: dict[str, Any],
) -> tuple[int, int, int]:
    """Return (immediately_activated_new_traits, pending_helped, -cost)."""
    immediate = 0
    helped = 0
    for tid in card["nu_traits"]:
        min_u = int(traits_meta[tid]["min_units"])
        cur = base_counts.get(tid, 0)
        if cur < min_u:
            if cur + 1 >= min_u:
                immediate += 1
            elif cur + 1 == min_u - 1:
                helped += 1
    return immediate, helped, -card["cost"]


def _format_solution_summary(
    add_ids: list[str],
    drop_ids: list[str],
    new_trait_names: list[str],
    champs_meta: dict[str, Any],
    gold_cost: int,
) -> str:
    add_txt = " + ".join(f"{champs_meta[u]['name']}({champs_meta[u]['cost']}费)" for u in add_ids)
    trait_txt = "、".join(new_trait_names) if new_trait_names else "维持达标"
    if drop_ids:
        drop_txt = "、".join(champs_meta[u]["name"] for u in drop_ids)
        return f"临时下【{drop_txt}】→ 上【{add_txt}】（约 {gold_cost} 金），补亮：{trait_txt}"
    return f"空位直接上【{add_txt}】（约 {gold_cost} 金），补亮：{trait_txt}"


def solve_smeech_unlock(
    board_units: list[str],
    level: int = 9,
    emblems: dict[str, int] | None = None,
    collab_units: list[str] | None = None,
    max_solutions: int = 4,
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute minimal board adjustments at Level 9 to reach 9 active non-unique traits for Smeech."""
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    collab_set = {u for u in (collab_units or []) if u in champs_meta}
    collab_set.add(SONA_ID)

    # Unlocking Smeech happens BEFORE Smeech is on board; strip Smeech if passed in.
    had_smeech = SMEECH_ID in board_units
    clean_board = list(dict.fromkeys(u for u in board_units if u in champs_meta and u != SMEECH_ID))

    base_eval = evaluate_board_traits(clean_board, emblems=emblems, collab_units=collab_units, mechanics=mech)
    base_active_ids = {t["id"] for t in base_eval["non_unique_active"]}

    if base_eval["smeech_ready"]:
        return {
            "status": "ready",
            "level": level,
            "had_smeech": had_smeech,
            "base": base_eval,
            "solutions": [],
            "note": (
                "当前盘面已激活 9+ 个非单人羁绊，达到 9 级后下一波商店必刷史密奇！"
                if level >= 9
                else f"当前盘面已凑齐 {base_eval['smeech_count']} 个非单人羁绊！拉到 9 级即可直接解锁史密奇。"
            ),
        }

    target_slots = max(9, level)
    free_slots = max(0, target_slots - len(clean_board))
    pool = _candidate_pool_for_smeech(
        set(clean_board), champs_meta, traits_meta, collab_set, allow_unlockables=False
    )

    solutions: list[dict[str, Any]] = []
    seen_keys: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()

    def _try_record(drop_ids: list[str], add_ids: list[str]) -> bool:
        key = (tuple(sorted(drop_ids)), tuple(sorted(add_ids)))
        if key in seen_keys:
            return False
        trial_board = [u for u in clean_board if u not in drop_ids] + list(add_ids)
        if len(trial_board) > target_slots:
            return False
        ev = evaluate_board_traits(trial_board, emblems=emblems, collab_units=collab_units, mechanics=mech)
        if not ev["smeech_ready"]:
            return False
        seen_keys.add(key)
        new_traits = [t["name"] for t in ev["non_unique_active"] if t["id"] not in base_active_ids]
        gold_cost = sum(int(champs_meta[u]["cost"]) for u in add_ids)
        solutions.append({
            "drop_units": list(drop_ids),
            "add_units": list(add_ids),
            "new_traits": new_traits,
            "total_non_unique": ev["smeech_count"],
            "active_trait_names": [t["name"] for t in ev["non_unique_active"]],
            "gold_cost": gold_cost,
            "swap_count": len(drop_ids),
            "add_count": len(add_ids),
            "summary": _format_solution_summary(add_ids, drop_ids, new_traits, champs_meta, gold_cost),
        })
        return True

    def _rank_candidates_for(sub_board: list[str], top_k: int = 30) -> list[dict[str, Any]]:
        sub_ev = evaluate_board_traits(sub_board, emblems=emblems, collab_units=collab_units, mechanics=mech)
        sub_counts = sub_ev["counts"]
        sub_set = set(sub_board)
        scored = []
        for card in pool:
            if card["id"] in sub_set:
                continue
            imm, hlp, neg_cost = _score_added_card(card, sub_counts, traits_meta)
            # Also value 2-trait cards even if neither trait is on board yet (pairs can activate a new 2-unit trait!)
            pair_pot = sum(
                1 for tid in card["nu_traits"]
                if int(traits_meta[tid]["min_units"]) == 2 and sub_counts.get(tid, 0) == 0
            )
            if imm == 0 and hlp == 0 and pair_pot == 0:
                continue
            scored.append((imm, hlp, pair_pot, neg_cost, card))
        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
        # Keep diversity: at most 2 cards sharing the exact same non-unique trait tuple
        picked: list[dict[str, Any]] = []
        sig_cnt: dict[tuple[str, ...], int] = {}
        for _, _, _, _, card in scored:
            sig = tuple(sorted(card["nu_traits"]))
            if sig_cnt.get(sig, 0) >= 2:
                continue
            sig_cnt[sig] = sig_cnt.get(sig, 0) + 1
            picked.append(card)
            if len(picked) >= top_k:
                break
        return picked

    # Phase 1: Pure additions into free slots (0 drops), trying 1, 2, 3 cards
    if free_slots >= 1:
        top_cands = _rank_candidates_for(clean_board, top_k=30)
        for k in range(1, min(free_slots, 3) + 1):
            limit_cands = top_cands[: (30 if k == 1 else (18 if k == 2 else 12))]
            for comb in combinations(limit_cands, k):
                _try_record([], [c["id"] for c in comb])
            if len(solutions) >= max_solutions * 3:
                break

    # Phase 2: 1 drop + (1 to min(2, free_slots + 1)) additions
    if len(solutions) < max_solutions:
        # Sort board units by fewest active non-unique traits lost when removed
        drop_order: list[tuple[int, int, str]] = []
        for uid in clean_board:
            rem = [u for u in clean_board if u != uid]
            rem_ev = evaluate_board_traits(rem, emblems=emblems, collab_units=collab_units, mechanics=mech)
            lost = base_eval["smeech_count"] - rem_ev["smeech_count"]
            drop_order.append((lost, int(champs_meta[uid]["cost"]), uid))
        drop_order.sort()

        for _, _, drop_uid in drop_order[:6]:
            rem = [u for u in clean_board if u != drop_uid]
            avail_slots = target_slots - len(rem)
            top_cands = _rank_candidates_for(rem, top_k=24)
            # Try adding 1 card first, then 2 cards if slots allow
            for k in range(1, min(avail_slots, 2) + 1):
                limit_cands = top_cands[: (26 if k == 1 else 22)]
                for comb in combinations(limit_cands, k):
                    _try_record([drop_uid], [c["id"] for c in comb])
            if len(solutions) >= max_solutions * 3:
                break

    # Phase 3: 2 drops + up to 3 additions (filling all 9 slots for tight 8-unit boards)
    if len(solutions) < max_solutions and len(clean_board) >= 2:
        drop_scores = []
        for uid in clean_board:
            rem = [u for u in clean_board if u != uid]
            rem_ev = evaluate_board_traits(rem, emblems=emblems, collab_units=collab_units, mechanics=mech)
            drop_scores.append((base_eval["smeech_count"] - rem_ev["smeech_count"], int(champs_meta[uid]["cost"]), uid))
        drop_scores.sort()
        candidate_drops = [x[2] for x in drop_scores[:5]]
        for d1, d2 in combinations(candidate_drops, 2):
            rem = [u for u in clean_board if u not in (d1, d2)]
            avail_slots = min(3, target_slots - len(rem))
            top_cands = _rank_candidates_for(rem, top_k=16)
            for k in range(2, avail_slots + 1):
                lim = top_cands[: (14 if k == 2 else 11)]
                for comb in combinations(lim, k):
                    _try_record([d1, d2], [c["id"] for c in comb])
            if len(solutions) >= max_solutions * 2:
                break

    # Deduplicate by similar add sets & sort: fewest swaps -> fewest adds -> lowest gold -> most traits
    solutions.sort(key=lambda s: (s["swap_count"], s["add_count"], s["gold_cost"], -s["total_non_unique"]))

    # Keep diverse solutions (avoid repeating identical drop+add with trivial 1-cost swaps unless needed)
    diverse: list[dict[str, Any]] = []
    seen_trait_sigs: set[tuple[int, tuple[str, ...]]] = set()
    for sol in solutions:
        sig = (sol["swap_count"], tuple(sorted(sol["new_traits"])))
        if sig in seen_trait_sigs and len(diverse) >= 2:
            continue
        seen_trait_sigs.add(sig)
        diverse.append(sol)
        if len(diverse) >= max_solutions:
            break

    note = (
        f"当前激活 {base_eval['smeech_count']} / 9 个非单人羁绊，还差 {base_eval['missing_count']} 个。"
        + ("（注意：需先升到 9 级才能刷出史密奇）" if level < 9 else "（9 级凑满 9 个后，下一波商店必出史密奇，买完即可卖掉打工卡）")
    )
    return {
        "status": "solved" if diverse else "unsolved",
        "level": level,
        "had_smeech": had_smeech,
        "base": base_eval,
        "solutions": diverse,
        "note": note,
    }


def build_smeech_meta_presets(
    pack: dict[str, Any] | None,
    mechanics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build ready-to-use Smeech unlock presets from live MetaTFT comps containing Smeech."""
    mech = mechanics or load_s19_mechanics()
    champs_meta = mech.get("champions") or {}
    if not pack:
        return []
    presets: list[dict[str, Any]] = []
    comps = [c for c in (pack.get("comps") or []) if SMEECH_ID in (c.get("units") or [])]
    comps.sort(key=lambda c: (c.get("avg", 9.9), -c.get("count", 0)))
    for comp in comps[:7]:
        units = [u for u in comp.get("units", []) if u in champs_meta]
        without_smeech = [u for u in units if u != SMEECH_ID]
        solved = solve_smeech_unlock(without_smeech, level=9, max_solutions=1, mechanics=mech)
        best_tip = solved["note"]
        if solved["status"] == "solved" and solved["solutions"]:
            best_tip = solved["solutions"][0]["summary"]
        presets.append({
            "comp_id": comp.get("id", ""),
            "name": comp.get("name", ""),
            "avg": float(comp.get("avg") or 0.0),
            "top4": float(comp.get("top4") or 0.0) * 100.0,
            "win": float(comp.get("win") or 0.0) * 100.0,
            "count": int(comp.get("count") or 0),
            "units_without_smeech": without_smeech,
            "all_units": units,
            "best_unlock_tip": best_tip,
        })
    return presets


def match_collab_groups(
    selected_units: list[str],
    mechanics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Filter the 40 official S19 Collab preset groups containing all selected units."""
    mech = mechanics or load_s19_mechanics()
    groups = mech.get("collab_groups") or []
    sel = {u for u in selected_units if u != SONA_ID}
    if not sel:
        return list(groups)
    return [g for g in groups if sel.issubset(set(g.get("units") or []))]


def evaluate_collab_group(
    group_units: list[str],
    pack: dict[str, Any] | None = None,
    mechanics: dict[str, Any] | None = None,
    group_id: int | None = None,
) -> dict[str, Any]:
    """Evaluate a Collab unit pool for early winstreak, Sona viability, and meta comp overlap."""
    mech = mechanics or load_s19_mechanics()
    champs_meta = mech.get("champions") or {}
    traits_meta = mech.get("traits") or {}

    units = list(dict.fromkeys(u for u in group_units if u in champs_meta and u != SONA_ID))
    units.sort(key=lambda u: (int(champs_meta[u]["cost"]), champs_meta[u]["name"]))

    # 1. Internal traits activated or near-activated among the collab pool itself
    ev = evaluate_board_traits(units, collab_units=units, mechanics=mech)
    # Real multi-unit synergies (min_units >= 2) matter much more than 1-unit auto-traits like Heartsteel(1)
    internal_active = [
        t for t in ev["non_unique_active"]
        if t["id"] != COLLAB_TRAIT_ID and int(t.get("min_units") or 2) >= 2
    ]
    internal_solo = [
        t for t in ev["non_unique_active"]
        if t["id"] != COLLAB_TRAIT_ID and int(t.get("min_units") or 2) == 1
    ]
    internal_pending = [t for t in ev["non_unique_pending"] if t["id"] != COLLAB_TRAIT_ID]

    low_cost_units = [u for u in units if int(champs_meta[u]["cost"]) <= 2]
    mid_cost_units = [u for u in units if int(champs_meta[u]["cost"]) == 3]
    high_cost_units = [u for u in units if int(champs_meta[u]["cost"]) >= 4]

    # 2. Match against live MetaTFT top comps
    matched_comps: list[dict[str, Any]] = []
    unit_set = set(units)
    for comp in (pack or {}).get("comps") or []:
        c_units = set(comp.get("units") or [])
        overlap = sorted(unit_set & c_units, key=lambda u: int(champs_meta.get(u, {}).get("cost", 1)))
        if len(overlap) >= 2:
            avg = float(comp.get("avg") or 5.0)
            matched_comps.append({
                "id": comp.get("id", ""),
                "name": comp.get("name", ""),
                "overlap": overlap,
                "overlap_names": [champs_meta[u]["name"] for u in overlap if u in champs_meta],
                "overlap_count": len(overlap),
                "avg": avg,
                "top4": float(comp.get("top4") or 0.0) * 100.0,
                "win": float(comp.get("win") or 0.0) * 100.0,
                "count": int(comp.get("count") or 0),
            })
    matched_comps.sort(key=lambda c: (-c["overlap_count"], c["avg"]))
    top_comps = matched_comps[:4]

    # 3. Recommend best 3-Collab early opener (lowest cost + most shared traits)
    best_opener: list[str] = units[:3]
    best_opener_score = -999
    if len(units) >= 3:
        for comb in combinations(units, 3):
            total_cost = sum(int(champs_meta[u]["cost"]) for u in comb)
            c_ev = evaluate_board_traits(list(comb), collab_units=units, mechanics=mech)
            extra_active = len([t for t in c_ev["non_unique_active"] if t["id"] != COLLAB_TRAIT_ID])
            extra_pending = len([t for t in c_ev["non_unique_pending"] if t["id"] != COLLAB_TRAIT_ID])
            score = extra_active * 25 + extra_pending * 8 - total_cost * 5
            if score > best_opener_score:
                best_opener_score = score
                best_opener = list(comb)

    # 4. Suggest best 10-level Sona band (from the 5 official Producer bands)
    band_counts: dict[str, int] = {}
    band_ids = [b["id"] for b in (mech.get("sona_bands") or [])]
    for u in units:
        for tid in champs_meta[u].get("traits") or []:
            if tid in band_ids:
                band_counts[tid] = band_counts.get(tid, 0) + 1
    sona_bands_ranked = sorted(
        mech.get("sona_bands") or [],
        key=lambda b: (-band_counts.get(b["id"], 0), 0 if b["id"] == "DA_KDA19" else 1),
    )
    best_band = sona_bands_ranked[0] if sona_bands_ranked else {"id": "DA_KDA19", "name": "K/DA", "note": "百搭九五体系"}

    # 5. Compute Sona冲10适配度评分 (calibrated across all 40 official S19 Collab groups)
    score = 42
    reasons: list[str] = []
    if len(low_cost_units) >= 4:
        score += 18
        reasons.append(f"含 {len(low_cost_units)} 张 1~2 费合奏卡，开局极易 3 合奏早叠灵感")
    elif len(low_cost_units) == 3:
        score += 12
        reasons.append("含 3 张 1~2 费合奏卡，2 阶段顺畅开 3 合奏攒灵感")
    elif len(low_cost_units) == 2:
        score += 4
        reasons.append("含 2 张低费合奏卡，需补 1 张 3 费卡才能开 3 合奏")
    else:
        score -= 10
        reasons.append("低费合奏卡偏少，前期较难顺畅开出 3 合奏")

    if internal_active:
        score += min(24, len(internal_active) * 14)
        names = "、".join(t["name"] for t in internal_active[:3])
        reasons.append(f"合奏池内天然成对联动【{names}】，前期打工不用硬挂白板")
    elif internal_solo:
        score += 4
        names = "、".join(t["name"] for t in internal_solo[:2])
        reasons.append(f"自带单挂羁绊【{names}】，其余羁绊需靠外挂前排补齐")
    else:
        score -= 6
        reasons.append("合奏池内无天然成对羁绊，前期需靠外挂前排稳血")

    # High-value late-game carry/frontline anchors in S19 Sona/Fast-9
    premium_anchors = {
        "DA_19_Ahri", "DA_Mel19", "DA_Garen19", "DA_DrMundo19",
        "DA_KSante19", "DA_Galio19", "DA_Rell19", "DA_TwistedFate19",
        "DA_Jinx19", "DA_Xayah19", "DA_Vladimir19", "DA_Vi19",
    }
    hit_anchors = [champs_meta[u]["name"] for u in units if u in premium_anchors]
    if hit_anchors:
        score += min(18, len(hit_anchors) * 9)
        reasons.append(f"命中高价值后期骨架【{'/'.join(hit_anchors[:3])}】，8~9 级无缝转九五冲 10")

    strong_meta_hits = [c for c in top_comps if c["avg"] <= 4.30]
    if strong_meta_hits:
        score += 10
        reasons.append(f"契合版本强势阵容「{strong_meta_hits[0]['name']}」(均名 {strong_meta_hits[0]['avg']:.2f})")

    if score >= 82:
        grade = "S"
        verdict = "极佳合奏池 · 经济/连胜局强烈推荐冲 10 玩琴女"
    elif score >= 66:
        grade = "A"
        verdict = "优质合奏池 · 顺风可挂 3 合奏滚雪球转九五/琴女"
    else:
        grade = "B"
        verdict = "偏散合奏池 · 仅作前期打工印牌，不建议硬冲 10 级琴女"

    planner_units = list(units) + [SONA_ID]
    team_code = encode_team_code(planner_units, 19)

    return {
        "group_id": group_id,
        "units": units,
        "low_cost_units": low_cost_units,
        "mid_cost_units": mid_cost_units,
        "high_cost_units": high_cost_units,
        "internal_active": internal_active,
        "internal_pending": internal_pending,
        "best_opener": best_opener,
        "top_comps": top_comps,
        "best_band": best_band,
        "band_counts": band_counts,
        "score": score,
        "grade": grade,
        "verdict": verdict,
        "reasons": reasons,
        "team_code": team_code,
    }


def list_unlockable_champions(
    mechanics: dict[str, Any] | None = None,
    pack: dict[str, Any] | None = None,
    cost_filter: int | None = None,
    query: str = "",
) -> list[dict[str, Any]]:
    """Return all S19 unlockable champions enriched with Chinese conditions & live MetaTFT stats."""
    mech = mechanics or load_s19_mechanics()
    champs_meta = mech.get("champions") or {}
    traits_meta = mech.get("traits") or {}
    unit_stats = ((pack or {}).get("raw") or {}).get("unit_items", {}).get("units") or {}

    q = (query or "").strip().lower()
    rows: list[dict[str, Any]] = []
    for cid, c in champs_meta.items():
        un = c.get("unlock")
        if not un:
            continue
        cost = int(c.get("cost") or 1)
        if cost_filter is not None and cost != cost_filter:
            continue
        trait_names = [traits_meta[t]["name"] for t in (c.get("traits") or []) if t in traits_meta]
        cond = str(un.get("condition") or "")
        lvl = un.get("level_required")
        haystack = f"{c.get('name', '')} {c.get('en_name', '')} {' '.join(trait_names)} {cond}".lower()
        if q and q not in haystack and q not in ui_text(haystack).lower():
            continue
        st = unit_stats.get(cid) if isinstance(unit_stats, dict) else None
        rows.append({
            "id": cid,
            "name": c.get("name", cid),
            "en_name": c.get("en_name", cid),
            "cost": cost,
            "traits": trait_names,
            "level_required": lvl,
            "condition": cond,
            "avg": float(st["avg"]) if isinstance(st, dict) and st.get("avg") else None,
            "pick": float(st["pick"]) * 100.0 if isinstance(st, dict) and st.get("pick") else None,
        })

    rows.sort(key=lambda r: (-r["cost"], r["avg"] if r["avg"] is not None else 9.9, r["name"]))
    return rows


_AP_CARRY_HINTS = {
    "DA_19_Ahri", "DA_Mel19", "DA_Sona19", "DA_Malzahar19", "DA_Karthus19",
    "DA_Vladimir19", "DA_TwistedFate19", "DA_Syndra19", "DA_Aurora19",
    "DA_Alune19", "DA_Yuumi19", "DA_Lux19", "DA_Lulu19", "DA_Annie19",
    "DA_Teemo19", "DA_Zoe19", "DA_Seraphine19_Indie", "DA_Gwen19",
    "DA_Evelynn19", "DA_Kennen19", "DA_Kayle19", "DA_Taliyah19", "DA_Thresh19",
}

_HEARTSTEEL_BIAS_ORDER = [
    "DA_Aphelios19", "DA_Yone19", "DA_Alune19", "DA_KSante19",
    "DA_Ezreal19", "DA_Kayn19", "DA_Sett19",
]


def build_comp_tactical_tips(
    unit_ids: list[str],
    *,
    primary_id: str | None = None,
    tank_id: str | None = None,
    mechanics: dict[str, Any] | None = None,
    max_tips: int = 3,
) -> list[str]:
    """Generate concise, comp-specific S19 in-game tactical details (Illbeats, Mundo, Heartsteel, etc.)."""
    mech = mechanics or load_s19_mechanics()
    champs = mech.get("champions") or {}
    units = list(dict.fromkeys(u for u in (unit_ids or []) if u in champs))
    if not units:
        return []
    unit_set = set(units)

    def cname(uid: str | None) -> str:
        if not uid:
            return ""
        return (champs.get(uid) or {}).get("name") or ""

    carry_name = cname(primary_id) or cname(units[0])
    tank_name = cname(tank_id) if (tank_id and tank_id != primary_id) else ""

    ev = evaluate_board_traits(units, mechanics=mech)
    counts = ev["counts"]
    tips: list[str] = []

    # 1. 大触打击乐 (Illbeats >= 2)
    if counts.get("DA_Illbeats19", 0) >= 2:
        is_ap = primary_id in _AP_CARRY_HINTS or (counts.get("DA_Arcanist19", 0) >= 2)
        stat_pref = "法强" if is_ap else "物攻"
        tips.append(
            f"大触打击乐：前期先拉「击杀掉金币」滚经济，中后期决战切「生命值 + {stat_pref}」拉满【{carry_name}】与前排战力。"
        )

    # 2. 蒙多医生 · 唱片大亨 (DrMundo)
    if "DA_DrMundo19" in unit_set:
        signer = carry_name if primary_id != "DA_DrMundo19" else (tank_name or "主力输出")
        tips.append(
            f"蒙多签约：首份唱片合约优先签给主C【{signer}】吃增伤并帮蒙多叠永久血量；卖掉/下场会自动返还合约。"
        )

    # 3. 心之钢 · 本命/心选 (Heartsteel >= 3)
    if counts.get("DA_Heartsteel19", 0) >= 3:
        hs_in_comp = [u for u in _HEARTSTEEL_BIAS_ORDER if u in unit_set]
        if primary_id in hs_in_comp:
            hs_in_comp.remove(primary_id)
            hs_in_comp.insert(0, primary_id)
        if hs_in_comp:
            first_hs = cname(hs_in_comp[0])
            if counts["DA_Heartsteel19"] >= 5 and len(hs_in_comp) >= 2:
                second_hs = cname(hs_in_comp[1])
                tips.append(f"心之钢心选：3钢先给【{first_hs}】升级技能，开5钢时第2个心选补给【{second_hs}】。")
            else:
                tips.append(f"心之钢心选：3钢优先给【{first_hs}】升级技能，放大核心战力。")

    # 4. R&B 灵魂链接 (Mel + Rell)
    if counts.get("DA_RnB19", 0) >= 2:
        tips.append("R&B 灵魂链接：梅尔70%受伤转给芮尔、芮尔吃梅尔25%吸血 → 芮尔带双抗肉装，梅尔拉满输出装。")

    # 5. 崔斯特 · 探戈舞伴
    if "DA_TwistedFate19" in unit_set:
        partner = carry_name if primary_id != "DA_TwistedFate19" else "副C"
        tips.append(f"探戈舞伴：崔斯特紧挨【{partner}】站位，共享攻速并自带灼烧/重伤（可省日炎或鬼书）。")

    # 6. 玛尔扎哈自带魔抗击碎 + 纳什男爵解锁上限
    if "DA_Malzahar19" in unit_set and (primary_id == "DA_Malzahar19" or counts.get("DA_Prodigy19", 0) >= 2):
        if "DA_BaronNashor19" not in unit_set:
            tips.append("玛尔扎哈细节：技能自带群体30%魔抗击碎（免做虚空之杖/离子火花）；累计造成60,000伤害可解锁7费【纳什男爵】（占2人口位）。")
        else:
            tips.append("玛尔扎哈细节：技能自带群体30%魔抗击碎（免做虚空之杖/离子火花），打满60,000伤害解锁【纳什男爵】后注意预留2人口位。")

    # 7. 娑娜（琴女）
    if SONA_ID in unit_set:
        tips.append("琴女细节：蓝霸符最优、严禁青龙刀（不普攻）；羊刀/物理装全转法强，登场优先客串【K/DA】或补主羁绊。")

    # 7. 海之歌乐器 (OceanSong >= 3)
    if counts.get("DA_OceanSong19", 0) >= 3:
        cover = f"【{carry_name}】与【{tank_name}】" if tank_name else f"【{carry_name}】与前排"
        tips.append(f"海之歌乐器：乐器摆在前排与后排交界格，同时覆盖{cover}吃满攻速、回蓝与回血。")

    # 8. 真实伤害 A/B 面 (TrueDamage >= 3)
    if counts.get("DA_TrueDamage19", 0) >= 3:
        tips.append("真实伤害A/B面：能赢切A面吃击杀珠光，走连败切B面叠连败层数（B面赢一把会清空层数，注意收菜时机）。")

    # 9. 国风 4 绘卷 (Heavenscale >= 4)
    if counts.get("DA_Heavenscale19", 0) >= 4:
        tips.append(f"4国风绘卷：常规稳血选战力绘卷给【{carry_name}】；仅在经济血量双天胡时选「通往11级」高风险绘卷。")

    # 10. 盖伦 · 合成器浪潮
    if "DA_Garen19" in unit_set and len(tips) < max_tips:
        tips.append("盖伦合成器浪潮：残血护盾按本场累计治疗/护盾值结算，配狂徒/吸血或护盾辅助收益翻倍。")

    # 11. 高能流行 (GlitterBomb >= 2)
    if counts.get("DA_GlitterBomb19", 0) >= 2 and len(tips) < max_tips:
        tips.append("高能流行热度：高能弈子星级越高产热度越快，前期优先追2~3星早吃高档热度奖励。")

    # 12. 萨勒芬妮 · 独立音乐人
    if "DA_Seraphine19_Indie" in unit_set and len(tips) < max_tips:
        tips.append("萨勒芬妮：2阶段选秀前D 4次解锁；追出1个三星升明日新星，可顺手滚出额外经济与棋子。")

    # 13. 古典乐沉醉 (Virtuosos >= 4)
    if counts.get("DA_Virtuosos19", 0) >= 4 and len(tips) < max_tips:
        tips.append("古典乐沉醉：战斗越久增伤越高，前排肉装拉满拖时长，顺便加速叠满275秒沉醉早解锁锤石。")

    # 14. 7费史密奇解锁提醒
    if SMEECH_ID in unit_set and len(tips) < max_tips:
        tips.append("史密奇解锁：9级凑满9非单人羁绊（单人专属不计数）下回合必刷，点「机制」可一键算最低成本补牌。")

    return tips[:max_tips]

