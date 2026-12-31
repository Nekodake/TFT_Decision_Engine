"""Public-stat strength screening, separate from a player's resource fit."""
from datetime import datetime, timezone
import math

from .academy import reference, TIER_SCORE


MIN_SAMPLES = 1000
PRIOR_SAMPLES = 1000


def comp_metrics(comp):
    n = comp.get("count")
    min_req = comp.get("min_samples")
    min_n = min_req if type(min_req) is int and min_req > 0 else MIN_SAMPLES
    if type(n) is not int or n < min_n:
        return None
    values = [comp.get(key) for key in ("avg", "top4", "win")]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        return None
    avg, top4, win = values
    if not (1 <= avg <= 8 and 0 <= win <= top4 <= 1):
        return None
    prior_req = comp.get("prior_samples")
    prior_n = prior_req if type(prior_req) is int and prior_req > 0 else PRIOR_SAMPLES
    weight = n / (n + prior_n)
    return {"count": n, "avg": avg, "top4": top4, "win": win,
            "adjusted_avg": weight * avg + (1-weight) * 4.5,
            "adjusted_top4": weight * top4 + (1-weight) * .5,
            "adjusted_win": weight * win + (1-weight) * .125}


def _use_academy(catalog, source):
    if source not in ("auto", "metatft", "academy"):
        raise ValueError(f"未知阵容来源：{source}")
    return source == "academy" or (source == "auto" and bool(reference(catalog)))


def _valid_metric_triplet(comp):
    values = [comp.get(key) for key in ("avg", "top4", "win")]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        return None
    avg, top4, win = values
    if not (1 <= avg <= 8 and 0 <= win <= top4 <= 1):
        return None
    return float(avg), float(top4), float(win)


def academy_has_metrics(comps):
    return sum(1 for comp in (comps or ()) if _valid_metric_triplet(comp) is not None) >= 2


def strength_table(catalog, goal="placement", source="auto"):
    """Relative data ranking, not a community tier or conditional win probability."""
    if _use_academy(catalog, source):
        comps = reference(catalog).get("comps", [])
        is_jcc = catalog.pack.get("client_mode") == "jcc"
        use_metrics = academy_has_metrics(comps)
        rows = []
        metric_rows = []
        for comp in comps:
            triplet = _valid_metric_triplet(comp) if use_metrics else None
            row = {
                "comp": comp,
                "count": comp.get("count"),
                "avg": triplet[0] if triplet else comp.get("avg"),
                "top4": triplet[1] if triplet else comp.get("top4"),
                "win": triplet[2] if triplet else comp.get("win"),
                "strength": TIER_SCORE.get(comp.get("tier"), 0.2),
                "qualified": True if (is_jcc and triplet is not None) else (comp.get("tier") in ("S", "A", "B", "X")),
                "in_pool": comp.get("tier") in ("S", "A", "B"),
                "_has_metrics": triplet is not None,
            }
            rows.append(row)
            if triplet is not None:
                metric_rows.append(row)
        if use_metrics and len(metric_rows) >= 2:
            denom = max(1, len(metric_rows) - 1)
            for row in metric_rows:
                r_avg = 1 - sum(other["avg"] < row["avg"] for other in metric_rows) / denom
                r_top4 = 1 - sum(other["top4"] > row["top4"] for other in metric_rows) / denom
                r_win = 1 - sum(other["win"] > row["win"] for other in metric_rows) / denom
                if goal == "win":
                    row["strength"] = r_win
                elif goal == "top4":
                    row["strength"] = r_top4
                else:
                    row["strength"] = 0.60 * r_avg + 0.25 * r_top4 + 0.15 * r_win
            for row in rows:
                if not row["_has_metrics"]:
                    row["strength"] = TIER_SCORE.get(row["comp"].get("tier"), 0.2) * 0.1
            ranked = sorted([r for r in rows if r["qualified"]], key=lambda r: (-r["strength"], str(r["comp"]["id"])))
            pool_cap = max(12, math.ceil(len(ranked) * 0.75)) if is_jcc else max(3, math.ceil(len(ranked) * 0.5))
            pool_ids = {r["comp"]["id"] for r in ranked[:pool_cap]}
            for row in rows:
                row["in_pool"] = row["comp"]["id"] in pool_ids or row["comp"].get("tier") in ("S", "A", "B")
        for row in rows:
            row.pop("_has_metrics", None)
        return rows
    rows = []
    for comp in catalog.pack.get("comps", []):
        metrics = comp_metrics(comp)
        if metrics:
            rows.append({"comp": comp, **metrics})
    for row in rows:
        ranks = {}
        for key, reverse in (("adjusted_avg", False), ("adjusted_top4", True), ("adjusted_win", True)):
            better = sum((other[key] < row[key]) if not reverse else (other[key] > row[key]) for other in rows)
            ranks[key] = 1 - better / max(1, len(rows)-1)
        if goal in ("win", "top4"):
            row["strength"] = ranks["adjusted_" + goal]
        else:
            row["strength"] = sum(ranks[key] * weight for key, weight in zip(
                ("adjusted_avg", "adjusted_top4", "adjusted_win"), (.60, .25, .15)))
        row["qualified"] = row["adjusted_avg"] < 4.5
    is_jcc = catalog.pack.get("client_mode") == "jcc"
    if is_jcc:
        # JCC dataj.cc already curates ~24-35 mainstream comps (unlike MetaTFT's 100+ long tail).
        # Keeping every sample-valid comp qualified ensures Top-15 views stay full even after
        # hero-augment gating and same-carry deduplication, and lets higher-variance comps
        # like Zeri 95 / Jhin / Ziggs compete in Win-Rate / Top-15 rankings.
        for row in rows:
            row["qualified"] = True
    qualified = sorted([row for row in rows if row["qualified"]], key=lambda row: (-row["strength"], row["comp"]["id"]))
    # Limit current-direction candidates to the stronger part of the qualified pool.
    pool_cap = max(12, math.ceil(len(qualified) * .75)) if is_jcc else max(3, math.ceil(len(qualified) * .5))
    pool_ids = {row["comp"]["id"] for row in qualified[:pool_cap]}
    for row in rows:
        row["in_pool"] = row["comp"]["id"] in pool_ids
    if goal == "top4":
        rows.sort(key=lambda row: -row["adjusted_top4"])
    return rows


def data_scope(catalog, source="auto"):
    if _use_academy(catalog, source):
        academy = reference(catalog)
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(academy["updated_at"])).total_seconds() / 3600
        except (ValueError, TypeError, KeyError):
            age = None
        provider = academy.get("provider") or "TFT Academy"
        is_jcc = catalog.pack.get("client_mode") == "jcc"
        return {"provider": provider, "source_type": "专家指南与评级", "cluster_id": None,
                "updated_at": academy.get("updated_at"), "fetched_at": academy.get("fetched_at"),
                "patch": academy.get("source_patch"), "queue_id": None, "age_hours": age,
                "stale": age is None or age > 24, "freshness_hours": 24,
                "scope": (
                    f"国服金铲铲之战 {academy.get('source_patch') or catalog.patch} · {provider}（含运营攻略与阵容码）"
                    if is_jcc
                    else "TFT Academy 公开指南；未提供阵容胜率、样本量及国服分段统计"
                ),
                "notice": (
                    "攻略评级与运营思路参考，可与 dataj.cc 实时大数据互参"
                    if is_jcc
                    else "专家评级与配装参考，不是当前局面的条件胜率；特殊强化及装备要求需核对"
                )}
    metadata = catalog.pack.get("statistics_metadata", {})
    raw = catalog.pack.get("raw", {}).get("stats", {})
    updated = metadata.get("updated_at")
    if not updated and type(raw.get("updated")) in (int, float):
        updated = datetime.fromtimestamp(raw["updated"] / 1000, timezone.utc).isoformat(timespec="seconds")
    try:
        age_hours = (datetime.now(timezone.utc) - datetime.fromisoformat(updated or catalog.updated_at)).total_seconds() / 3600
    except (ValueError, TypeError):
        age_hours = None
    rank_key = str(metadata.get("rank_key") or catalog.pack.get("metatft_rank") or "all").strip().lower()
    rank_filter = str(metadata.get("rank_filter") or "").strip()
    is_jcc = catalog.pack.get("client_mode") == "jcc"
    if is_jcc:
        scope_str = str(catalog.pack.get("statistics_scope") or "国服金铲铲排位样本")
    elif rank_filter and rank_filter != "unverified":
        scope_str = f"MetaTFT 排位统计 · {rank_filter} 样本（全球排位队列，非单一大区）"
    else:
        scope_str = "公开接口默认样本；分段、地区、统计时间窗口未确认，不视为国服大师数据"
    min_s = metadata.get("min_samples") if type(metadata.get("min_samples")) is int else MIN_SAMPLES
    prior_s = metadata.get("prior_samples") if type(metadata.get("prior_samples")) is int else PRIOR_SAMPLES
    return {"provider": metadata.get("provider") or "MetaTFT", "cluster_id": metadata.get("cluster_id", raw.get("cluster_id")),
            "updated_at": updated, "fetched_at": catalog.updated_at, "patch": catalog.patch,
            "queue_id": metadata.get("queue_id", raw.get("queue_id")),
            "rank_key": rank_key,
            "rank_label": rank_filter if (rank_filter and rank_filter != "unverified") else "全分段",
            "scope": scope_str,
            "age_hours": age_hours, "stale": age_hours is None or age_hours > 6, "freshness_hours": 6,
            "minimum_samples": min_s, "prior_samples": prior_s,
            "notice": "公开终局关联统计，不是当前局面的条件胜率；未验证特殊强化／转职要求"}


def meta_rankings(catalog, goal="placement", limit=3):
    rows = sorted([row for row in strength_table(catalog, goal) if row["in_pool"]], key=lambda row: -row["strength"])
    output = []
    carries = set()
    for row in rows:
        comp = row["comp"]
        carry = comp.get("builds", [{}])[0].get("unit") if comp.get("builds") else None
        if carry and carry in carries:
            continue
        if carry:
            carries.add(carry)
        output.append({"id": comp["id"], "name": comp["name"],
                       "stats": {key: row[key] for key in ("count", "avg", "top4", "win")},
                       "provider": comp.get("provider", "MetaTFT"), "tier": comp.get("tier"),
                       "source_url": comp.get("source_url"), "source_patch": comp.get("source_patch"),
                       "strength": row["strength"], "purpose": "版本统计参考，不代表现在应转型"})
        if len(output) == limit:
            break
    return output


def diverse_candidates(advice, limit=3):
    result = []
    for entry in advice:
        comp = entry.evidence["comp"]
        carry = comp.get("builds", [{}])[0].get("unit") if comp.get("builds") else None
        if any(carry and carry == previous.evidence["comp"].get("builds", [{}])[0].get("unit") for previous in result
               if previous.evidence["comp"].get("builds")):
            continue
        result.append(entry)
        if len(result) == limit:
            break
    return result
