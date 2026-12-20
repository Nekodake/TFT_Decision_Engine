"""Rank local composition references against a 2D board scan with role-tiered weighting and stability filters."""
from collections import Counter, deque
import time

from .comp_library import CompLibrary, core_gear


def _eligible(comp, special, augments, held):
    # A qualifying X guide can also be inferred for a MetaTFT cluster.
    requirements = special or comp
    if requirements.get("requirements_unknown"):
        return False
    required_augments = set(requirements.get("required_augments", ()))
    required_items = Counter(requirements.get("required_items", ()))
    if special:
        return bool((required_augments and required_augments <= augments)
                    or (required_items and required_items <= held))
    # Ordinary guides may explicitly require an emblem or an augment too.
    return required_augments <= augments and required_items <= held


def _role_anchors(entry, comp, library):
    """Extract main carry, main tank, core BiS items, and Stage 1~3 early transition / item-holder units."""
    role_list = list(core_gear(entry.get("gear") or ()))
    carry = next((g["unit"]["id"] for role, g in role_list if role == "主C" and g.get("unit")), entry.get("primary"))
    tank = next((g["unit"]["id"] for role, g in role_list if role == "主坦" and g.get("unit")), None)
    if tank == carry:
        tank = None
    core_items = {
        item["id"]
        for _, g in role_list
        for item in (g.get("summary") or ())[:3]
        if item.get("id") and "Component_" not in item["id"]
    }

    roster_set = {u["id"] for u in (entry.get("units") or ()) if u.get("id")}
    early_raw = list(comp.get("early_units") or ())
    if not early_raw:
        rel = entry.get("related_academy")
        if rel and rel.get("id") and library.academy:
            for g in library.academy.get("comps", ()):
                if str(g.get("id")) == str(rel["id"]):
                    early_raw = list(g.get("early_units") or ())
                    break
    early_holders = set()
    early_units = set()
    for row in early_raw:
        uid = row.get("id") if isinstance(row, dict) else (row if isinstance(row, str) else None)
        if not uid or uid in roster_set:
            continue
        early_units.add(uid)
        if isinstance(row, dict) and row.get("items"):
            early_holders.add(uid)
    return carry, tank, core_items, early_holders, early_units


def _gear_fit(entry, comp, finished, parts, recipes, core_items=None):
    # Count duplicates in the source build. Also allow the library's displayed
    # alternatives, but don't count a displayed item twice for the same build.
    wanted = Counter(item for build in comp.get("builds", []) for item in build.get("items", [])
                     if "Component_" not in item)
    for group in entry["gear"]:
        for item in group["summary"]:
            wanted.setdefault(item["id"], 1)
    matched = list((wanted & finished).elements())
    needed, craftable = Counter(), []
    for item, copies in wanted.items():
        recipe = recipes.get(item, [])
        if len(recipe) != 2:
            continue
        needed.update(recipe * copies)
        if Counter(recipe) <= parts:
            craftable.append(item)
    # Core carry/tank items carry higher anchor weight (1.35x) than filler items (1.0x).
    core_set = set(core_items or ())
    matched_pts = sum(1.35 if item in core_set else 1.0 for item in matched)
    # Reward the ability to finish a recipe once, then count each useful component at most once.
    hits = (needed & parts).total()
    points = matched_pts + .3 * hits + .3 * bool(craftable)
    fit = min(1.0, points / max(3, finished.total() + .5 * parts.total()))
    return fit, matched, craftable, hits


class BoardScanStabilizer:
    """Anti-occlusion buffer so combat VFX / carousel never drop items/units/traits mid-match."""

    def __init__(self, window_frames: int = 3, max_age_seconds: float = 18.0, equipped_ttl: float = 180.0):
        self.window_frames = max(1, int(window_frames))
        self.max_age_seconds = float(max_age_seconds)
        self.equipped_ttl = float(equipped_ttl)
        self._frames: deque[tuple[float, dict]] = deque(maxlen=self.window_frames)
        # Match-level persistence for completed equipped items (item_id -> [count, last_seen_ts])
        self._match_equipped: dict[str, tuple[int, float]] = {}
        # Latch combat phase per round so tail-end deaths never flicker back into prep dimming mid-round
        self._combat_stage: str | None = None

    def reset(self):
        self._frames.clear()
        self._match_equipped.clear()
        self._combat_stage = None

    def stabilize(self, scan: dict, now_ts: float | None = None) -> dict:
        if not isinstance(scan, dict):
            return scan
        ts = time.monotonic() if now_ts is None else float(now_ts)
        # Drop stale frames beyond the short anti-occlusion window
        while self._frames and (ts - self._frames[0][0]) > self.max_age_seconds:
            self._frames.popleft()
        # Expire equipped items unseen for longer than equipped_ttl (e.g. Reforger / Pandora's)
        for item_id in [k for k, (_, seen_ts) in self._match_equipped.items() if (ts - seen_ts) > self.equipped_ttl]:
            del self._match_equipped[item_id]

        out = dict(scan)
        recent = [frame for _, frame in self._frames]

        # 1. Carry forward transient missing HUD stage/level/gold on single bad OCR frames
        for key in ("stage", "level", "gold"):
            if out.get(key) is None:
                for prev in reversed(recent):
                    if prev.get(key) is not None:
                        out[key] = prev[key]
                        break

        # 2. Match-persistent equipped completed items: combat/carousel/VFX hide icons often,
        #    while crafted completed items almost never disappear until a new match starts.
        cur_eq = Counter(out.get("equipped_items") or [])
        cur_bench_eq = Counter(out.get("bench_equipped_items") or [])
        cur_finished_eq = Counter({k: v for k, v in (cur_eq + cur_bench_eq).items() if "Component_" not in k})
        for item_id, cnt in cur_finished_eq.items():
            prev_cnt, _ = self._match_equipped.get(item_id, (0, 0.0))
            self._match_equipped[item_id] = (max(prev_cnt, cnt), ts)
        merged_eq = Counter(cur_eq)
        for item_id, (saved_cnt, _) in self._match_equipped.items():
            already = merged_eq[item_id] + cur_bench_eq[item_id]
            if saved_cnt > already:
                merged_eq[item_id] += (saved_cnt - already)
        # Also carry forward any short-window equipped components (e.g., single slam component on a unit)
        if recent:
            for prev in recent[-2:]:
                prev_eq = Counter(prev.get("equipped_items") or [])
                if prev_eq.total() > cur_eq.total():
                    for item, cnt in prev_eq.items():
                        if cnt > merged_eq[item]:
                            merged_eq[item] = cnt
        if merged_eq.total() > cur_eq.total():
            out["equipped_items"] = list(merged_eq.elements())

        # 2.5 Combat vs Prep phase tracking: once combat starts on a stage (e.g. 3-5), keep in_combat=True
        #     until the stage advances to the next round (e.g. 3-6) or prep is explicitly confirmed.
        cur_stage = out.get("stage")
        if out.get("prep_confirmed"):
            self._combat_stage = None
            out["in_combat"] = False
        elif out.get("in_combat"):
            self._combat_stage = cur_stage or "__combat__"
            out["in_combat"] = True
        elif self._combat_stage is not None:
            if cur_stage and self._combat_stage != "__combat__" and cur_stage != self._combat_stage:
                self._combat_stage = None
                out["in_combat"] = False
            else:
                out["in_combat"] = True
        else:
            out["in_combat"] = False

        # 3. Board recap units anti-occlusion: during combat never drop previously seen units as they die;
        #    during prep preserve last confirmed units when panel flickers completely empty.
        cur_recap = list(out.get("recap_units") or [])
        if out.get("in_combat"):
            merged_recap = {u["id"]: u for u in cur_recap if isinstance(u, dict) and u.get("id")}
            for prev in reversed(recent):
                for u in (prev.get("recap_units") or []):
                    if isinstance(u, dict) and u.get("id") and u["id"] not in merged_recap:
                        merged_recap[u["id"]] = u
            if merged_recap:
                out["recap_units"] = list(merged_recap.values())
        elif not cur_recap:
            for prev in reversed(recent):
                if prev.get("recap_units"):
                    out["recap_units"] = list(prev["recap_units"])
                    break

        # 4. Left traits anti-occlusion: if a frame drops >=2 traits abruptly (<12s), merge recent active traits
        cur_traits = list(out.get("traits") or [])
        if recent:
            prev_ts, prev_frame = self._frames[-1]
            prev_traits = list(prev_frame.get("traits") or [])
            if (ts - prev_ts) <= 12.0 and len(prev_traits) >= len(cur_traits) + 2:
                by_id = {t["id"]: t for t in cur_traits if t.get("id")}
                for t in prev_traits:
                    tid = t.get("id")
                    if tid and tid not in by_id and t.get("active"):
                        by_id[tid] = t
                out["traits"] = list(by_id.values())

        # Store raw (un-merged) snapshot so expired occlusions naturally age out after window_frames
        self._frames.append((ts, dict(scan)))
        return out


class DirectionStabilizer:
    """Hysteresis filter preventing #1 recommendation from flip-flopping on narrow score noise."""

    def __init__(self, switch_margin: float = 4.0, confirm_frames: int = 2):
        self.switch_margin = float(switch_margin)
        self.confirm_frames = max(1, int(confirm_frames))
        self._scope: tuple[str, str] | None = None
        self.current_top_id: str | None = None
        self._challenger_id: str | None = None
        self._challenger_streak: int = 0

    def reset(self):
        self._scope = None
        self.current_top_id = None
        self._challenger_id = None
        self._challenger_streak = 0

    def apply(self, rec: dict, *, source: str = "metatft", goal: str = "win", excluded_comps=None) -> dict:
        candidates = list((rec or {}).get("candidates") or [])
        if not candidates:
            return rec
        scope = (str(source), str(goal))
        if self._scope != scope:
            self.reset()
            self._scope = scope

        excluded = {str(c) for c in (excluded_comps or ()) if c}
        if self.current_top_id and self.current_top_id in excluded:
            self.current_top_id = None
            self._challenger_id = None
            self._challenger_streak = 0

        leader = candidates[0]
        leader_id = str(leader["id"])

        if not self.current_top_id:
            self.current_top_id = leader_id
            return rec

        if leader_id == self.current_top_id:
            self._challenger_id = None
            self._challenger_streak = 0
            return rec

        # Locate incumbent in full ranked lookup (or current candidates)
        by_id = rec.get("by_id") or {}
        incumbent = next((c for c in candidates if str(c["id"]) == self.current_top_id), None)
        if incumbent is None:
            incumbent = by_id.get(self.current_top_id)
        if incumbent is None:
            self.current_top_id = leader_id
            self._challenger_id = None
            self._challenger_streak = 0
            return rec

        margin = float(leader["score"]) - float(incumbent["score"])
        if margin >= self.switch_margin:
            self.current_top_id = leader_id
            self._challenger_id = None
            self._challenger_streak = 0
            return rec

        # Challenger leads by less than switch_margin: require consecutive confirmation frames
        if self._challenger_id == leader_id and margin > 0.5:
            self._challenger_streak += 1
        else:
            self._challenger_id = leader_id
            self._challenger_streak = 1

        if self._challenger_streak >= self.confirm_frames and margin > 0.5:
            self.current_top_id = leader_id
            self._challenger_id = None
            self._challenger_streak = 0
            return rec

        # Keep incumbent pinned at #1 to eliminate flicker
        rest = [c for c in candidates if str(c["id"]) != self.current_top_id]
        reordered = [incumbent, *rest][:len(candidates)]
        updated = dict(rec)
        updated["candidates"] = reordered
        if updated.get("stage_phase") != "early":
            updated["headline"] = f"优先考虑「{reordered[0]['name']}」，再根据后续来牌调整。"
        return updated


def recommend_directions(scan, catalog, source="metatft", goal="win", limit=5, owned_augments=None, excluded_comps=None):
    """Score the full qualified pool with role-tiered weighting (Carry > Tank > Early Holder > Filler).

    Match lists use catalog IDs except for traits, which use CompLibrary names.
    fit_pct weights gear, traits and heroes at 35%, 25% and 40% respectively when board
    units are visible (or 58% gear, 38% traits, 4% carry/tank shop when recap is hidden),
    blending fit (85%) with the source's strength metric (15%).
    """
    library = CompLibrary(catalog, source)
    goal = goal if goal in library.rankings else "win"
    entries = library.entries(goal, limit=None)
    # Academy snapshots may omit trait data for every guide. Keep one scale
    # across candidates from the same source, including partially mapped rows.
    trait_weight = .25 if any(entry["traits"] for entry in entries) else 0
    strengths = {str(row["comp"]["id"]): row["strength"] for row in library.rankings[goal]}
    recipes = library.academy.get("recipes") or catalog.pack.get("recipes", {})
    parts = Counter(scan.get("inventory_components") or {})
    held = Counter(scan.get("equipped_items") or []) + Counter(scan.get("inventory_items") or [])
    finished = Counter({key: n for key, n in held.items() if "Component_" not in key and key not in parts})
    if isinstance(owned_augments, str):
        owned_augments = [owned_augments]
    augments = {catalog.resolve(key, "augments") or key for key in owned_augments or () if key}
    board = {unit["id"] for unit in scan.get("recap_units", []) if unit.get("id")}
    shop = {key for key in scan.get("shop_units", []) if key}
    traits = {trait.get("name") or catalog.name(trait["id"]): 1.0 if trait.get("active") else .35
              for trait in scan.get("traits", [])}
    active = sum(weight == 1 for weight in traits.values())
    stage = str(scan.get("stage") or "").split("-")[0]
    stage_num = int(stage) if stage.isdigit() else None
    early_transition = (stage_num is None or stage_num <= 3)
    evidence = len(board) + active + finished.total() + bool(parts)
    early = stage_num is None or stage_num <= 2 or evidence < 2
    summary = (f"上场英雄 {len(board)} 名，激活羁绊 {active} 个，成装 {finished.total()} 件，"
               f"库存散件 {parts.total()} 件，商店英雄 {len(shop)} 种")

    def names(keys):
        return "、".join(catalog.name(key) for key in keys)

    excluded = {str(cid) for cid in (excluded_comps or ()) if cid}
    ranked = []
    for entry in entries:
        key = entry["id"]
        if str(key) in excluded:
            continue
        comp = library.comps[key]
        if not _eligible(comp, entry["special_condition"], augments, held):
            continue
        carry, tank, core_items, early_holders, early_units = _role_anchors(entry, comp, library)
        item_fit, items, crafts, hits = _gear_fit(entry, comp, finished, parts, recipes, core_items=core_items)
        shared = [name for name in entry["traits"] if name in traits]
        trait_fit = sum(traits[name] for name in shared) / max(3, len(traits))
        roster = list(dict.fromkeys(unit["id"] for unit in entry["units"]))
        matched = [unit for unit in roster if unit in board]
        matched_early = [u for u in early_units if u in board] if early_transition else []
        matched_holders = [u for u in early_holders if u in board] if early_transition else []
        shop_hits = [unit for unit in roster if unit in shop]

        # Role-tiered unit weighting: Carry (2.6~3.0x) > Tank (2.0~2.2x) > Early Holder (1.4x in Stg1-3) > Filler (1.0x)
        carry_extra = 1.6 if early_transition else 2.0
        tank_extra = 1.0 if early_transition else 1.2
        if board:
            points = (
                len(matched)
                + (carry_extra if carry and carry in board else 0.0)
                + (tank_extra if tank and tank in board else 0.0)
                + 1.4 * len(matched_holders)
                + 0.85 * (len(matched_early) - len(matched_holders))
            )
            denom = max(4.0, len(board) + (carry_extra if carry else 0.0) + (tank_extra if tank else 0.0) * 0.5)
            # Restrained shop bonus: focus on carry/tank shop hits so filler shop cards don't shake rankings
            shop_bonus = (
                (0.045 if carry and carry in shop else 0.0)
                + (0.030 if tank and tank in shop else 0.0)
                + 0.010 * sum(1 for u in shop_hits if u not in (carry, tank))
            )
            unit_fit = min(1.0, points / denom + shop_bonus)
            fit = (.35 * item_fit + trait_weight * trait_fit + .40 * unit_fit) / (.75 + trait_weight)
            badge = f"{len(items)}成装·{len(shared)}羁绊·{len(matched) + len(matched_early)}英雄"
        else:
            # Recap panel hidden: keep gear (58%) & traits (38%) dominant; restrain shop (4%) to Carry/Tank hits
            shop_pts = (
                (0.55 if carry and carry in shop else 0.0)
                + (0.40 if tank and tank in shop else 0.0)
                + (0.20 if early_transition and any(u in shop for u in early_holders) else 0.0)
                + 0.14 * sum(1 for u in shop_hits if u not in (carry, tank))
            )
            shop_fit = min(1.0, shop_pts)
            t_w = .38 if trait_weight else 0
            fit = (.58 * item_fit + t_w * trait_fit + .04 * shop_fit) / (.62 + t_w)
            badge = f"{len(items)}成装·{len(shared)}羁绊" + (f"·商店{len(shop_hits)}" if shop_hits else "")
        strength = strengths[key]
        req_augs = set((entry["special_condition"] or comp).get("required_augments", ()))
        rec_augs = set(comp.get("recommended_augments", ()))
        matched_req_augs = sorted(req_augs & augments)
        matched_rec_augs = sorted((rec_augs & augments) - req_augs)
        aug_bonus = (0.28 if matched_req_augs else 0.0) + min(0.12, 0.06 * len(matched_rec_augs))
        effective_fit = min(1.0, fit + aug_bonus)
        score = round(100 * (.85 * effective_fit + .15 * strength), 4)
        reasons = []
        if matched_req_augs:
            reasons.append("已选专属强化 " + names(matched_req_augs))
        if matched_rec_augs:
            reasons.append("已选推荐强化 " + names(matched_rec_augs))
        if items:
            reasons.append("成装契合 " + names(items))
        if hits:
            reasons.append(f"可用散件 {hits} 件" + ("，可合成选项有 " + names(crafts) if crafts else ""))
        if shared:
            reasons.append("羁绊契合 " + "、".join(name if traits[name] == 1 else name + "（未激活）"
                                             for name in shared))
        if matched:
            def _unit_label(uid):
                nm = catalog.name(uid)
                if uid == carry:
                    return nm + "（主C）"
                if uid == tank:
                    return nm + "（主坦）"
                return nm
            reasons.append("已上场 " + "、".join(_unit_label(unit) for unit in matched))
        if matched_early:
            early_labels = [
                catalog.name(u) + ("（持装打工）" if u in matched_holders else "（过渡）")
                for u in matched_early[:3]
            ]
            reasons.append("前期打工契合 " + "、".join(early_labels))
        if shop_hits:
            reasons.append("商店可见 " + names(shop_hits))
        if library.source == "academy":
            reasons.append(f"TFT Academy 专家评级 {entry['tier']}")
        else:
            metric = {"win": "吃鸡率", "top4": "前四率", "placement": "综合名次"}[goal]
            reasons.append(f"MetaTFT 平滑{metric}排名得分 {strength * 100:.1f}/100")
        win_val = entry["stats"].get("win") if isinstance(entry.get("stats"), dict) else None
        ranked.append({
            "id": key, "name": entry["name"], "score": score, "fit_pct": round(100 * effective_fit),
            "badge": badge,
            "primary": carry,
            "tank": tank,
            "roster": roster,
            "win_rate": float(win_val) if type(win_val) in (int, float) else -1.0,
            "strength": float(strength),
            "matched_items": items, "craftable_items": crafts, "component_hits": hits,
            "matched_traits": shared, "matched_units": matched, "matched_early": matched_early,
            "shop_hits": shop_hits,
            "matched_augments": matched_req_augs + matched_rec_augs,
            "missing_units": [unit for unit in roster if unit not in board], "reasons": reasons,
        })

    ranked.sort(key=lambda row: -row["score"])

    # Deduplicate closely related variants (same main carry or >=5 shared units / >=65% overlap),
    # keeping ONLY the highest win-rate (or strongest) representative per archetype cluster.
    clusters = []
    for row in ranked:
        r_set = set(row["roster"])
        placed = False
        for cluster in clusters:
            anchor = cluster[0]
            a_set = set(anchor["roster"])
            overlap = len(r_set & a_set)
            min_len = max(1, min(len(r_set), len(a_set)))
            same_carry = bool(row["primary"] and row["primary"] == anchor["primary"])
            high_overlap = overlap >= 5 or (overlap / min_len >= 0.65 and overlap >= 4)
            if same_carry or high_overlap:
                cluster.append(row)
                placed = True
                break
        if not placed:
            clusters.append([row])

    deduped = []
    for cluster in clusters:
        best_score = cluster[0]["score"]
        # Within the same archetype cluster (same main carry or high roster overlap),
        # keep the highest win-rate variant as the single canonical recommendation.
        viable = [c for c in cluster if best_score - c["score"] <= 25.0] or [cluster[0]]
        winner = max(viable, key=lambda c: (c["strength"], c["win_rate"], c["score"]))
        # Preserve the cluster's best board-fit score for ordering across distinct archetypes
        deduped.append({**winner, "_cluster_score": best_score})
    deduped.sort(key=lambda row: (-row["_cluster_score"], -row["strength"], -row["score"]))
    for row in deduped:
        row.pop("_cluster_score", None)

    if early:
        headline = "前期过渡，暂不锁阵，优先保留能承接现有装备的英雄。"
    elif deduped:
        headline = f"优先考虑「{deduped[0]['name']}」，再根据后续来牌调整。"
    else:
        headline = "当前没有满足条件的阵容，先保留过渡阵容。"
    return {"stage_phase": "early" if early else "mid_late", "headline": headline,
            "signals_summary": summary, "candidates": deduped[:limit],
            "deduped_ids": [row["id"] for row in deduped],
            "by_id": {row["id"]: row for row in ranked}}
