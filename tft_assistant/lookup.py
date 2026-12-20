"""Local, inspectable composition plans and augment comparisons. No model calls."""
from collections import Counter
import re

from .academy import augment_rating, reference, translate_academy_name
from .data import normalized


def _target_comps(catalog):
    # Explicit targets retain their source ID, even when the default rankings
    # use Academy. Never substitute a similar guide for a MetaTFT target.
    yield from reference(catalog).get("comps", [])
    yield from catalog.pack.get("comps", [])


def comp_choices(catalog):
    choices = []
    for comp in _target_comps(catalog):
        units = " / ".join(catalog.name(build["unit"]) for build in comp.get("builds", [])[:3])
        label = " · ".join(filter(None, (comp["name"], units, comp.get("provider", "MetaTFT"))))
        choices.append((str(comp["id"]), label))
    return choices


def find_comp(catalog, identifier):
    if identifier is None:
        return None
    identifier = str(identifier)
    return next((comp for comp in _target_comps(catalog) if str(comp["id"]) == identifier), None)


def component_plan(catalog, identifier, owned=None, carriers=None):
    """Count the source example exactly, including duplicate completed items."""
    comp = find_comp(catalog, identifier)
    if not comp:
        raise ValueError("该阵容不在当前赛季资料中")
    owned = owned or {}
    if any(key not in catalog.entities["items"] or type(value) is not int or not 0 <= value <= 99 for key, value in owned.items()):
        raise ValueError("已有散件数量应为0–99的整数")
    recipes = reference(catalog).get("recipes") or catalog.pack.get("recipes", {})
    needed, item_counts, unknown = Counter(), Counter(), []
    for build in comp.get("builds", []):
        if carriers is not None and build["unit"] not in carriers:
            continue
        for item in build.get("items", []):
            item_counts[item] += 1
            recipe = recipes.get(item)
            if not recipe or len(recipe) != 2:
                unknown.append({"unit": build["unit"], "item": item})
            else:
                needed.update(recipe)
    missing = needed - Counter(owned)
    return {"required": dict(needed), "missing": dict(missing), "items": dict(item_counts), "unknown": unknown,
            "source": "TFT Academy" if reference(catalog).get("recipes") else catalog.pack.get("recipe_source", "本地配方资料"),
            "notice": "按勾选携带者的来源示例计算；各装备方案可能共享散件，重复装备计入多份，不要求照搬整套配装。"}


def positioning(catalog, identifier):
    comp = find_comp(catalog, identifier)
    if not comp:
        return {"cells": [], "unplaced": [], "duplicates": []}
    cells, unplaced, seen, duplicates = [], [], set(), []
    units = comp.get("position_units", comp.get("final_units", []))
    for unit in units:
        index = unit.get("board_index")
        identifier = unit.get("id")
        row = {**unit, "name": catalog.name(identifier) if identifier else unit.get("source_id", "未映射单位")}
        if type(index) is not int or not 0 <= index < 28:
            unplaced.append(row)
        elif index in seen:
            duplicates.append(row)
        else:
            seen.add(index)
            cells.append({**row, "row": index // 7, "column": index % 7})
    return {"cells": cells, "unplaced": unplaced, "duplicates": duplicates,
            "source_url": comp.get("source_url"), "notice": "上方朝向敌方；按原站格号展示我方4行×7列示例，临场需根据对手调整。"}


def augment_search(catalog, query="", stage=None, target=None, limit=120):
    comp = find_comp(catalog, target)
    preferred = set((comp or {}).get("recommended_augments", [])) | set((comp or {}).get("required_augments", []))
    terms = [normalized(term) for term in query.split() if normalized(term)]
    rows = []
    for identifier, entry in catalog.entities["augments"].items():
        description = re.sub(r"<[^>]+>", "", entry.get("description", ""))
        haystack = normalized(entry["name"] + " " + description)
        if not all(term in haystack for term in terms):
            continue
        rating = augment_rating(catalog, identifier, stage)
        rows.append({"id": identifier, "name": entry["name"], "description": description,
                     "rating": rating, "related": identifier in preferred})
    return sorted(rows, key=lambda row: (not row["related"], -{"S": 4, "A": 3, "B": 2, "C": 1}.get(row["rating"].get("tier"), 0), row["name"]))[:limit]


def hero_augment_unlock(catalog, augment_id):
    """Return the X-tier conditional comp unlocked by this augment, if any."""
    if not augment_id:
        return None
    for guide in reference(catalog).get("comps", []):
        if guide.get("tier") == "X" and augment_id in guide.get("required_augments", []):
            primary = guide["builds"][0].get("unit") if guide.get("builds") else None
            return {"id": str(guide["id"]), "name": translate_academy_name(guide, catalog, primary),
                    "unit": catalog.name(primary) if primary else "", "tier": "X"}
    return None


def _target_augment_sets(catalog, comp, *, bridge_academy=False):
    preferred = set((comp or {}).get("recommended_augments", []))
    required = set((comp or {}).get("required_augments", []))
    bridged = None
    if bridge_academy and comp and not preferred and not required and comp.get("provider") != "TFT Academy":
        from .comp_library import CompLibrary
        try:
            library = CompLibrary(catalog, "metatft")
            related = library.details(str(comp["id"])).get("related_academy") if str(comp["id"]) in library.comps else None
            if related:
                guide = find_comp(catalog, related["id"])
                if guide:
                    preferred = set(guide.get("recommended_augments", []))
                    required = set(guide.get("required_augments", []))
                    guide_primary = guide["builds"][0].get("unit") if guide.get("builds") else None
                    bridged = translate_academy_name(guide, catalog, guide_primary)
        except (KeyError, ValueError):
            pass
    return preferred, required, bridged


def compare_augments(catalog, choices, stage=None, target=None, *, bridge_academy=False):
    """Only observed/user-entered choices compete; no fuzzy auto-correction."""
    comp = find_comp(catalog, target)
    preferred, required, bridged = _target_augment_sets(catalog, comp, bridge_academy=bridge_academy)
    rows, seen = [], set()
    for index, value in enumerate(choices[:3]):
        identifier = catalog.resolve(value, "augments") if isinstance(value, str) and value.strip() else None
        if not identifier or identifier in seen:
            rows.append({"slot": index + 1, "raw": value, "id": None, "status": "unknown" if not identifier else "duplicate",
                         "reason": "名称未确认，请手动选择" if not identifier else "与另一选项重名，请核对截图"})
            continue
        seen.add(identifier)
        rating = augment_rating(catalog, identifier, stage)
        tier_score = {"S": 4, "A": 3, "B": 2, "C": 1, "D": 0}.get(rating.get("tier"))
        related, essential = identifier in preferred, identifier in required
        unlocks = hero_augment_unlock(catalog, identifier)
        reasons = [f"{rating['provider']} {rating['tier']}级（{rating.get('stage') or '通用'}）" if rating else "本阶段暂无来源评级，保留为待比较选项"]
        if essential:
            reasons.append("目标阵容标注的特殊强化条件；拿到后才支持该条路线")
        elif related:
            reasons.append(f"相近 Academy 攻略（{bridged}）推荐强化" if bridged else "TFT Academy 将其列入目标阵容的相关强化")
        if unlocks:
            label = f"「{unlocks['unit']}」专属阵容" if unlocks["unit"] else unlocks["name"]
            reasons.append(f"★ 英雄专属强化：拿到可直接走{label}")
        if comp and not related and not essential:
            reasons.append("原站未将其列为该阵容相关项；这不表示它不适用")
        rows.append({"slot": index+1, "id": identifier, "name": catalog.name(identifier), "status": "matched", "rating": rating,
                     "related": related, "required": essential, "unlocks_comp": unlocks, "reasons": reasons,
                     "score": tier_score + (1 if essential else .5 if related else 0) if tier_score is not None else None})
    eligible = [row for row in rows if row.get("score") is not None]
    ranked = sorted(eligible, key=lambda row: (-row["score"], row["slot"]))
    complete = len(rows) == 3 and all(row.get("id") for row in rows)
    fully_rated = complete and len(eligible) == 3
    best = ranked[0] if ranked else None
    ties = [row for row in ranked if best and row["score"] == best["score"]]
    action = (("并列比较「" + " / ".join(row["name"] for row in ties) + "」") if len(ties) > 1 else
              "优先比较「" + best["name"] + "」") if best else "先核对选项与来源评级"
    if best and not fully_rated:
        action = "已评级选项中" + action
    return {"choices": rows, "ranked": ranked, "best": best, "complete": complete, "fully_rated": fully_rated,
            "ties": [row["id"] for row in ties],
            "stage": stage, "target": comp["name"] if comp else None,
            "action": action,
            "notice": "本地排序：来源等级分，加目标相关0.5分／特殊条件1分；属于可解释的比较规则，不是条件胜率，也未判断当前血量与战力需求。"}
