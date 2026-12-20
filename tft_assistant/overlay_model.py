"""UI-agnostic view models for the in-game overlay, focus mode, early board, item slams and shop highlights."""
from collections import Counter
import json

from .board_directions import recommend_directions
from .comp_library import CompLibrary, core_gear, secondary_gear
from .data import DATA, atomic_json
from .hotkeys import CAPTURE_HOTKEY, QUICK_LOOKUP_HOTKEY
from .lookup import find_comp, positioning
from .s19_mechanics import build_comp_tactical_tips, evaluate_board_traits, load_s19_mechanics
from .team_planner import encode_team_code


OVERLAY_PREFS_PATH = DATA / "config/overlay.json"
DEFAULT_OVERLAY_PREFS = {
    "x": None,
    "y": 72,
    "opacity": 0.98,
    "collapsed": False,
    "shop_highlight": True,
    "shop_sound": False,
}


def load_overlay_prefs(path=OVERLAY_PREFS_PATH):
    prefs = dict(DEFAULT_OVERLAY_PREFS)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            if isinstance(saved.get("x"), (int, float)):
                prefs["x"] = max(0, int(saved["x"]))
            if isinstance(saved.get("y"), (int, float)):
                prefs["y"] = max(0, int(saved["y"]))
            if isinstance(saved.get("opacity"), (int, float)):
                prefs["opacity"] = round(min(1.0, max(0.65, float(saved["opacity"]))), 2)
            if isinstance(saved.get("collapsed"), bool):
                prefs["collapsed"] = saved["collapsed"]
            if isinstance(saved.get("shop_highlight"), bool):
                prefs["shop_highlight"] = saved["shop_highlight"]
            if isinstance(saved.get("shop_sound"), bool):
                prefs["shop_sound"] = saved["shop_sound"]
    except (OSError, ValueError, TypeError):
        pass
    return prefs


def save_overlay_prefs(prefs, path=OVERLAY_PREFS_PATH):
    raw_x = prefs.get("x", DEFAULT_OVERLAY_PREFS["x"])
    raw_y = prefs.get("y", DEFAULT_OVERLAY_PREFS["y"])
    clean = {
        "x": max(0, int(raw_x)) if isinstance(raw_x, (int, float)) else None,
        "y": max(0, int(raw_y)) if isinstance(raw_y, (int, float)) else DEFAULT_OVERLAY_PREFS["y"],
        "opacity": round(min(1.0, max(0.65, float(prefs.get("opacity", DEFAULT_OVERLAY_PREFS["opacity"])))), 2),
        "collapsed": bool(prefs.get("collapsed", False)),
        "shop_highlight": bool(prefs.get("shop_highlight", True)),
        "shop_sound": bool(prefs.get("shop_sound", False)),
    }
    try:
        atomic_json(path, clean)
    except OSError:
        pass
    return clean


SERAPHINE_ID = "DA_Seraphine19_Indie"


def _parse_stage(stage):
    parts = str(stage or "").split("-")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return None, None


def _has_seraphine(units) -> bool:
    for u in units or ():
        uid = u.get("id") if isinstance(u, dict) else str(u or "")
        if uid == SERAPHINE_ID:
            return True
    return False


def seraphine_unlock_alert(stage, units) -> str | None:
    """Return an urgent 2-1..2-3 live reminder if the comp includes Seraphine (refresh 4x before Stage 2 carousel)."""
    if not _has_seraphine(units):
        return None
    s_major, s_minor = _parse_stage(stage)
    if s_major != 2 or s_minor not in (1, 2, 3):
        return None
    if s_minor == 1:
        return "★ 萨勒芬妮解锁提醒（2-1）：选秀前（2-3 结束前）主动刷新商店 4 次解锁萨勒芬妮！"
    if s_minor == 2:
        return "★ 萨勒芬妮解锁提醒（2-2）：仅剩 2-2 / 2-3 两回合，选秀前记得凑满 4 次刷新解锁萨勒芬妮！"
    return "★ 萨勒芬妮最后机会（2-3）：本回合选秀前必须凑满 4 次刷新，否则错过解锁！"


def seraphine_card_highlight(stage, units, *, is_rank_one: bool = False) -> dict | None:
    """Compact overlay entry highlight: gold in 2-1~2-2; escalates to red in 2-3 when rank #1 (or locked)."""
    if not _has_seraphine(units):
        return None
    s_major, s_minor = _parse_stage(stage)
    if s_major != 2 or s_minor not in (1, 2, 3):
        return None
    if s_minor in (1, 2):
        return {"tone": "gold", "label": f"★ 萨勒芬妮解锁（{s_major}-{s_minor}）：2-3选秀前D 4次"}
    if is_rank_one:
        return {"tone": "red", "label": "⚠ 2-3最后机会！选秀前务必D 4次解锁萨勒芬妮"}
    return {"tone": "gold", "label": "★ 2-3最后机会：选秀前D 4次解锁萨勒芬妮"}


def build_comp_tempo_plan(pace_badge="", guide_title="", *, units=None, three_star_ids=None, catalog=None, stage=None):
    """Build concise, round-exact leveling & rolling milestones (+ Seraphine 2-1~2-3 unlock reminder)."""
    text = f"{pace_badge or ''} {guide_title or ''}"
    star_names = []
    if three_star_ids and catalog:
        star_names = [catalog.name(u) for u in list(three_star_ids)[:3] if u]
    star_suffix = f"（优先追三：{'、'.join(star_names)}）" if star_names else ""

    if any(k in text for k in ("5级", "1费")):
        level_line = "2阶段不升人口（自然4级）→ 3-2自然5级 → 核心三星后再拉6/7/8"
        roll_line = f"3-1 4级先大搜一波，未三星则5级卡50利息慢D{star_suffix}"
        compact = "3-1大搜 / 5级慢D追三，三星后再上6→8"
    elif any(k in text for k in ("6级", "2费")):
        level_line = "2-1升4 → 2-5升5 → 3-2拉6级 → 核心三星后再上7/8"
        roll_line = f"3-2 6级小D保二星，随后卡50利息6级慢D追三，4-2前视血量冲三{star_suffix}"
        compact = "2-1升4 · 3-2拉6慢D追三，4-2前冲三后上7→8"
    elif any(k in text for k in ("7级", "3费")):
        level_line = "2-1升4 → 2-5升5 → 3-2升6 → 3-5或4-1拉7级 → 三星后上8"
        roll_line = f"3-2少D攒经济，3-5/4-1 7级先D出全员二星锁血，再卡50利息慢D追三{star_suffix}"
        compact = "3-2升6 · 3-5/4-1拉7搜二星后慢D追三"
    elif any(k in text for k in ("速9", "升9", "9级")):
        level_line = "2-1升4 → 2-5升5 → 3-2升6 → 3-5升7 → 4-1/4-2升8 → 4-5或5-1拉9"
        roll_line = "前期保血吃利息，4-2 8级仅小D稳血，4-5/5-1上9级大D换五费核心成型"
        compact = "3-2升6 · 4-1/4-2升8稳血 · 4-5/5-1拉9大D"
    elif any(k in text for k in ("速8", "升8", "8级")):
        level_line = "2-1升4 → 2-5升5 → 3-2升6 → 3-5/3-6升7 → 4-1或4-2拉8 → 5-1/5-2上9"
        roll_line = "2~3阶段尽量不D攒50利息，4-1/4-2拉8级大D找四费主C/主坦二星锁血"
        compact = "3-2升6 · 3-5升7 · 4-1/4-2拉8大D找核心二星"
    else:
        level_line = "2-1升4 → 2-5升5 → 3-2升6 → 3-5升7 → 4-2拉8级"
        roll_line = f"3-2 6级小搜稳质量，4-2 8级大D成型{star_suffix}"
        compact = "2-1升4 · 3-2升6小稳 · 4-2拉8大D成型"

    has_sera = _has_seraphine(units)
    sera_note = "2-1 ~ 2-3（2阶段选秀前）主动刷新商店 4 次解锁萨勒芬妮" if has_sera else None
    sera_alert = seraphine_unlock_alert(stage, units)
    return {
        "level_line": level_line,
        "roll_line": roll_line,
        "compact": compact,
        "has_seraphine": has_sera,
        "seraphine_note": sera_note,
        "seraphine_alert": sera_alert,
    }


def pacing_advice(stage, level, gold, pace_badge="", guide_title="", *, units=None):
    """Concise, deterministic economy & rolling pacing tip from stage/level/gold + comp archetype."""
    alert = seraphine_unlock_alert(stage, units)
    if alert:
        return alert
    stage_num, _ = _parse_stage(stage)
    text = f"{pace_badge} {guide_title}"
    reroll_low = any(k in text for k in ("1费", "2费", "5级", "6级", "低费"))
    reroll_three = any(k in text for k in ("3费", "7级"))
    fast_high = any(k in text for k in ("速8", "速9", "8级", "9级", "运营", "高费"))

    if stage_num is not None and stage_num <= 2:
        if gold is not None and gold >= 30:
            return "前期节奏 · 经济良好，继续吃利息并留体系卡与散件"
        return "前期过渡 · 稳血连胜或精致连败存钱，先留核心散件"

    if reroll_low:
        target_lv = 5 if ("1费" in text or "5级" in text) else 6
        if level is not None and level < target_lv:
            return f"低费赌狗 · 存钱到 {target_lv} 级再卡 50 利息慢 D 追三"
        if gold is not None and gold >= 50:
            return f"{target_lv}级慢D · 保持 50 金以上吃满利息追三星核心"
        if gold is not None and gold < 20:
            return f"{target_lv}级节奏 · 经济偏低，若血量健康先停手回血存 50 利息"
        return f"{target_lv}级慢D · 听牌多可直接小搜补质量，否则存满 50 金"

    if reroll_three:
        if level is not None and level < 7:
            return "三费赌狗 · 稳经济尽早上 7 级，再卡 50 利息慢 D 三费主C"
        if gold is not None and gold >= 50:
            return "7级慢D · 吃满 50 利息追三费核心，二星全员后看情况上 8"
        return "7级节奏 · 优先保住主C/主坦二星锁血，再慢慢攒回 50 利息"

    if fast_high or (stage_num is not None and stage_num >= 3):
        if stage_num == 3:
            if gold is not None and gold >= 45:
                return "运营节奏 · 保持 50 金利息稳血，准备 4-1/4-2 拉 8 启动"
            return "3阶段运营 · 尽量少 D 存经济，靠现有羁绊与成装划水上 8"
        if stage_num is not None and stage_num >= 4:
            if level is not None and level < 8:
                if gold is not None and gold >= 40:
                    return "4阶段关键点 · 尽快拉 8 级大搜找核心四费主C与主坦"
                return "4阶段过渡 · 优先稳住战力，凑够升 8 经济后一波启动"
            if gold is not None and gold < 20:
                return "启动期 · 优先把核心主C与前排搜到二星锁血，再考虑上 9"
            return "8级成型期 · 搜齐核心二星后可存钱上 9 补五费上限"

    return "保持经济健康，优先合成核心主C/主坦关键装备"


def craftable_and_carousel(scan, details, catalog):
    """Compute immediately craftable core items and stage-aware carousel priorities (components <=4-x, completed >=5-1)."""
    if not details or not catalog:
        return {
            "craftable_now": [], "carousel_components": [], "carousel_mode": "components",
            "carousel_label": "选秀抢", "missing_items": [], "owned_finished": [],
        }
    recipes = (catalog.pack.get("academy") or {}).get("recipes") or catalog.pack.get("recipes", {})
    parts = Counter((scan or {}).get("inventory_components") or {})
    held_finished = Counter(
        item for item in (
            list((scan or {}).get("equipped_items") or [])
            + list((scan or {}).get("bench_equipped_items") or [])
            + list((scan or {}).get("inventory_items") or [])
        )
        if "Component_" not in item and item not in parts
    )

    academy = details.get("provider") == "TFT Academy"
    builds = {b["unit"]["id"]: b["items"] for b in (details.get("source_builds") or [])} if academy else {}
    role_gear = list(core_gear(details.get("gear") or []))
    desired = []
    role_alt_pool = {}
    for role, group in role_gear:
        unit_obj = group.get("unit") or {}
        item_list = builds.get(unit_obj.get("id"), group.get("summary") or [])
        alt_ids = {
            it["id"] for it in (group.get("choices") or [])[:10]
            if it.get("id") and "Component_" not in it["id"]
            and "纹章" not in (it.get("name") or "") and "转职" not in (it.get("name") or "")
        }
        role_alt_pool.setdefault(role, set()).update(alt_ids)
        for it in item_list[:3]:
            if it.get("id") and "Component_" not in it["id"]:
                desired.append((it["id"], it.get("name") or catalog.name(it["id"]), unit_obj.get("name", ""), role))

    # Pass 1: Deduct exact core BiS items already equipped or sitting on item bench.
    remaining_held = Counter(held_finished)
    missing = []
    for item_id, item_name, unit_name, role in desired:
        if remaining_held[item_id] > 0:
            remaining_held[item_id] -= 1
            continue
        missing.append((item_id, item_name, unit_name, role))

    # Pass 2: Deduct high-winrate alternative items already owned for a role that still has open core slots,
    # preferring to replace a missing BiS item that shares a component (e.g. owned Shojin replaces Blue Buff).
    for item_id in list(remaining_held.elements()):
        if not missing:
            break
        candidates = [
            idx for idx, row in enumerate(missing)
            if item_id in role_alt_pool.get(row[3], ())
        ]
        if not candidates:
            continue
        owned_rec = set(recipes.get(item_id) or ())
        best_idx = max(
            candidates,
            key=lambda idx: (len(owned_rec & set(recipes.get(missing[idx][0]) or ())), idx),
        )
        missing.pop(best_idx)
        remaining_held[item_id] -= 1

    owned_finished_names = []
    for iid, cnt in held_finished.items():
        nm = catalog.name(iid)
        owned_finished_names.append(f"{nm}×{cnt}" if cnt > 1 else nm)

    craftable_now = []
    seen_craft = set()
    needed_parts = Counter()
    for item_id, item_name, unit_name, role in missing:
        recipe = recipes.get(item_id) or []
        if len(recipe) != 2:
            continue
        req = Counter(recipe)
        needed_parts.update(req)
        if item_id not in seen_craft and req <= parts:
            seen_craft.add(item_id)
            craftable_now.append({
                "id": item_id,
                "name": item_name,
                "for_unit": unit_name,
                "role": role,
                "components": [catalog.name(c) for c in recipe],
                "recipe": "+".join(catalog.name(c) for c in recipe),
            })

    stage_num, _ = _parse_stage((scan or {}).get("stage"))
    late_carousel = bool(stage_num is not None and stage_num >= 5)

    if late_carousel:
        # Stage 5-1+ carousels only offer completed items / emblems, never raw components.
        carousel_mode = "completed"
        carousel_label = "选秀抢成装"
        completed_picks = []
        seen_pick = set()

        def _push_pick(iid, nm):
            if not nm or (iid and iid in seen_pick) or (not iid and nm in seen_pick):
                return
            seen_pick.add(iid or nm)
            completed_picks.append({"id": iid or "", "name": nm, "need": 1})

        # 1. Missing core completed items (主C / 主坦)
        for item_id, item_name, _, _ in missing:
            _push_pick(item_id, item_name)
        # 2. Key conditional emblems for this comp (not already owned)
        for g in (details.get("gear") or []):
            for it in (g.get("conditional") or []):
                iid = it.get("id")
                nm = it.get("name") or (catalog.name(iid) if iid else "")
                if iid and ("纹章" in nm or "转职" in nm) and held_finished[iid] <= 0:
                    _push_pick(iid, nm)
        # 3. Missing overflow / secondary carry & tank completed items when core is nearly/fully done
        extra_remaining = Counter(remaining_held)
        for _, group in secondary_gear(details.get("gear") or []):
            unit_obj = group.get("unit") or {}
            item_list = builds.get(unit_obj.get("id"), group.get("summary") or [])
            for it in item_list[:3]:
                iid = it.get("id")
                if not iid or "Component_" in iid:
                    continue
                if extra_remaining[iid] > 0:
                    extra_remaining[iid] -= 1
                    continue
                _push_pick(iid, it.get("name") or catalog.name(iid))
        if not completed_picks:
            _push_pick("", "补副C/副坦成装或对应纹章")
        carousel_components = completed_picks[:3]
    else:
        carousel_mode = "components"
        carousel_label = "选秀抢"
        deficit = needed_parts - parts
        ref_carousel = list((details.get("reference") or {}).get("carousel_priority") or [])
        prio_rank = {cid: idx for idx, cid in enumerate(ref_carousel)}
        ranked_parts = sorted(
            [(cid, cnt) for cid, cnt in deficit.items() if cnt > 0 and "Component_" in cid],
            key=lambda pair: (-pair[1], prio_rank.get(pair[0], 99), catalog.name(pair[0])),
        )
        if not ranked_parts and ref_carousel:
            ranked_parts = [(cid, 1) for cid in ref_carousel if "Component_" in cid][:3]
        carousel_components = [
            {"id": cid, "name": catalog.name(cid), "need": cnt}
            for cid, cnt in ranked_parts[:3]
        ]

    missing_items = [{"id": iid, "name": name, "for_unit": uname, "role": role} for iid, name, uname, role in missing]
    return {
        "craftable_now": craftable_now,
        "carousel_components": carousel_components,
        "carousel_mode": carousel_mode,
        "carousel_label": carousel_label,
        "missing_items": missing_items,
        "owned_finished": owned_finished_names,
    }


def flexible_item_slams(scan, catalog, *, source="metatft", goal="win", excluded_comps=None, library=None):
    """Recommend flexible early-game item slams craftable now that keep the most meta lines open."""
    parts = Counter((scan or {}).get("inventory_components") or {})
    if not catalog or parts.total() < 2:
        return []
    recipes = (catalog.pack.get("academy") or {}).get("recipes") or catalog.pack.get("recipes", {})
    craftable_recipes = {}
    for item_id, recipe in recipes.items():
        if "Component_" in item_id or len(recipe) != 2:
            continue
        if Counter(recipe) <= parts:
            craftable_recipes[item_id] = recipe
    if not craftable_recipes:
        return []

    excluded = {str(cid) for cid in (excluded_comps or ()) if cid}
    lib = library if (library and library.source == source) else CompLibrary(catalog, source)
    top_entries = [e for e in lib.entries(goal, limit=16) if str(e["id"]) not in excluded][:12]
    usage = {}
    for entry in top_entries:
        seen_in_comp = set()
        for group in entry.get("gear") or ():
            for item in (group.get("summary") or ())[:3]:
                iid = item.get("id")
                if iid in craftable_recipes and iid not in seen_in_comp:
                    seen_in_comp.add(iid)
                    usage.setdefault(iid, []).append(entry["name"])
    ranked = sorted(usage.items(), key=lambda pair: (-len(pair[1]), catalog.name(pair[0])))
    results = []
    for iid, comp_names in ranked[:2]:
        recipe = craftable_recipes[iid]
        results.append({
            "id": iid,
            "name": catalog.name(iid),
            "recipe": "+".join(catalog.name(c) for c in recipe),
            "comp_count": len(comp_names),
            "sample_comps": comp_names[:3],
        })
    return results


def _bridge_matches_comp(details, related, catalog):
    """Ensure a bridged Academy guide actually shares the same core frontline/roster (never graft a mismatched tank line)."""
    if not details or not related or not related.get("id") or not catalog:
        return False
    guide = find_comp(catalog, related["id"])
    if not guide:
        return False
    comp_units = {u["id"] for u in (details.get("units") or []) if u.get("id")}
    guide_units = set(guide.get("units") or [])
    if not comp_units or not guide_units:
        return False
    overlap = len(comp_units & guide_units)
    ratio = overlap / max(1, min(len(comp_units), len(guide_units)))
    if overlap < 5 and ratio < 0.70:
        return False
    # If the MetaTFT comp has a clear main tank, require that tank to exist in the bridged guide too.
    role_gear = list(core_gear(details.get("gear") or []))
    tank_id = next((g["unit"]["id"] for r, g in role_gear if r == "主坦" and g.get("unit")), None)
    if tank_id and tank_id not in guide_units:
        return False
    return True


def resolve_positioning(details, catalog):
    """Return 4x7 mini positioning board data directly or via closely matching Academy guide."""
    if not details or not catalog:
        return None
    target_stars = {u["id"] for u in (details.get("three_star_targets") or []) if u.get("id")}
    known_champs = catalog.entities.get("champions") or {}

    def enrich(cells):
        enriched = []
        for cell in cells:
            cid = cell.get("id")
            if not cid or cid not in known_champs:
                continue
            is_three = bool(cell.get("stars") == 3 or (cid and cid in target_stars))
            cost = known_champs.get(cid, {}).get("cost") if cid else None
            enriched.append({**cell, "is_three_star": is_three, "cost": cost})
        return enriched

    if details.get("provider") == "TFT Academy":
        board = positioning(catalog, details["id"])
        cells = enrich(board.get("cells") or [])
        if cells:
            return {
                "cells": cells,
                "source_label": "站位示例 · 上方朝向敌方（金框 ★★★ 优先追三）",
                "comp_name": details["name"],
            }
        return None
    related = details.get("related_academy")
    if _bridge_matches_comp(details, related, catalog):
        board = positioning(catalog, related["id"])
        cells = enrich(board.get("cells") or [])
        if cells:
            return {
                "cells": cells,
                "source_label": f"参考站位（相近攻略：{related['name']} · ★★★ 优先追三）",
                "comp_name": related["name"],
            }
    return None


def resolve_early_board(details, catalog):
    """Extract Stage 2-3 transition units and item-holder builds from Academy or closely matching guide."""
    if not details or not catalog:
        return None
    ref = details.get("reference") or {}
    source_name = details.get("name", "")
    if not ref.get("early_units") and details.get("related_academy"):
        rel = details["related_academy"]
        if _bridge_matches_comp(details, rel, catalog):
            guide = find_comp(catalog, rel.get("id"))
            if guide and guide.get("early_units"):
                ref = guide
                source_name = rel.get("name", source_name)
    early_raw = ref.get("early_units") or []
    flex_raw = ref.get("flex_units") or []
    if not early_raw and not flex_raw:
        return None

    def format_unit(u):
        uid = u.get("id")
        if not uid or uid not in catalog.entities["champions"]:
            return None
        info = catalog.entities["champions"][uid]
        carried = [{"id": iid, "name": catalog.name(iid)} for iid in (u.get("items") or []) if iid]
        return {
            "id": uid,
            "name": info["name"],
            "cost": info.get("cost", 1),
            "stars": u.get("stars", 1),
            "items": carried,
        }

    early_units = [row for row in (format_unit(u) for u in early_raw) if row]
    flex_units = [row for row in (format_unit(u) for u in flex_raw) if row]
    if not early_units and not flex_units:
        return None
    holders = [u for u in early_units if u["items"]]
    return {
        "source_label": f"前期过渡与打工（参考 {source_name}）",
        "early_units": early_units,
        "flex_units": flex_units,
        "item_holders": holders,
    }


def early_transition_policy(scan, details, *, units=None, carry_id=None, tank_id=None,
                            early_board=None, pace_badge="", guide_title=""):
    """Dynamically taper early transition/item-holder hints as the target comp comes online.

    Returns (early_shop_ids, default_to_early_tab):
      - Stage 4-1+ or level >= 8 -> always off.
      - 5/6-level low-cost reroll comps -> off by Stage 3-3+ (or earlier once online at Lv6).
      - 7-level 3-cost reroll comps -> off by Stage 3-5+ at Lv7.
      - Any comp with >=4 final units (>=50% roster), both carry & tank owned, or >=3 matched
        active traits in Stage 3 -> considered online -> off.
      - Half-formed Stage 3 boards (2 matched traits or 2 final units) -> keep only key item_holders
        (and off immediately if the real main carry is already on board).
    """
    if not early_board:
        return [], False
    all_early = [u["id"] for u in (early_board.get("early_units") or []) if u.get("id")]
    if not all_early:
        return [], False

    scan = scan or {}
    stage_num, round_num = _parse_stage(scan.get("stage"))
    level = scan.get("level")
    if stage_num is not None and stage_num >= 4:
        return [], False
    if isinstance(level, int) and level >= 8:
        return [], False

    roster_ids = {u["id"] for u in (units or []) if isinstance(u, dict) and u.get("id")}
    board_ids = {u["id"] for u in (scan.get("recap_units") or []) if isinstance(u, dict) and u.get("id")}
    owned_final = len(board_ids & roster_ids)
    carry_owned = bool(carry_id and carry_id in board_ids)
    tank_owned = bool(tank_id and tank_id in board_ids)
    completion_ratio = owned_final / max(1, min(8, len(roster_ids))) if roster_ids else 0.0

    # Match active traits on the left rail against this comp's target traits
    comp_traits = {str(t).strip().casefold() for t in ((details or {}).get("traits") or []) if t}
    matched_traits = 0
    max_matched_cnt = 0
    for tr in (scan.get("traits") or []):
        if not isinstance(tr, dict) or not tr.get("active", True):
            continue
        tname = str(tr.get("name") or "").strip().casefold()
        if tname and tname in comp_traits:
            matched_traits += 1
            max_matched_cnt = max(max_matched_cnt, int(tr.get("count") or 0))

    # 1. Archetype tempo milestones (e.g. 6-level reroll comes online around 3-2 / 3-3)
    tempo_text = f"{pace_badge} {guide_title}"
    is_low_reroll = any(k in tempo_text for k in ("1费", "2费", "5级", "6级", "低费"))
    is_mid_reroll = any(k in tempo_text for k in ("3费", "7级"))
    if is_low_reroll and stage_num is not None:
        if (stage_num, round_num or 0) >= (3, 3):
            return [], False
        if stage_num == 3 and isinstance(level, int) and level >= 6 and (
            owned_final >= 3 or carry_owned or matched_traits >= 3
        ):
            return [], False
    if is_mid_reroll and stage_num is not None:
        if (stage_num, round_num or 0) >= (3, 5) and isinstance(level, int) and level >= 7:
            return [], False

    # 2. Board completion checks (universal across all archetypes)
    if (owned_final >= 4
            or completion_ratio >= 0.50
            or (carry_owned and tank_owned)
            or (matched_traits >= 3 and (stage_num == 3 or max_matched_cnt >= 4))):
        return [], False

    # 3. Half-formed taper in Stage 3: drop generic early filler, keep only key item holders
    if stage_num == 3 and (owned_final >= 2 or matched_traits >= 2 or carry_owned):
        if carry_owned:
            return [], False
        holder_ids = [u["id"] for u in (early_board.get("item_holders") or []) if u.get("id")]
        return holder_ids, False

    return all_early, bool(stage_num is not None and stage_num <= 3)


def _shop_highlight_slots(scan, roster_ids, three_star_ids, catalog, *, early_ids=None):
    shop = list((scan or {}).get("shop_units") or [])
    roster_set = set(roster_ids or ())
    star_set = set(three_star_ids or ())
    early_set = set(early_ids or ()) - roster_set
    slots = []
    for idx, uid in enumerate(shop[:5]):
        if not uid:
            continue
        if uid in roster_set:
            is_prio = uid in star_set
            slots.append({
                "slot": idx,
                "id": uid,
                "name": catalog.name(uid),
                "priority": is_prio,
                "style": "priority" if is_prio else "core",
            })
        elif uid in early_set:
            slots.append({
                "slot": idx,
                "id": uid,
                "name": catalog.name(uid),
                "priority": False,
                "style": "early",
            })
    return slots


def gear_alternatives(group, primary_items, limit=3):
    """Extract top high-winrate alternative items from group['choices'] excluding primary 3 items."""
    primary_ids = {it.get("id") for it in (primary_items or ()) if it.get("id")}
    alts = []
    seen = set(primary_ids)
    for it in (group.get("choices") or ()):
        iid = it.get("id")
        if not iid or iid in seen or "Component_" in iid:
            continue
        seen.add(iid)
        recipe = " + ".join(part["name"] for part in (it.get("components") or []))
        alts.append({"id": iid, "name": it.get("name", ""), "recipe": recipe})
        if len(alts) >= limit:
            break
    return alts


def build_late_cap_and_emblem_hint(details, units, early_board, carry_id, tank_id, catalog):
    """Build concise Level-9/10 cap-out unit picks and emblem holder advice."""
    unit_ids = [u["id"] for u in (units or ()) if isinstance(u, dict) and u.get("id")]
    unit_set = set(unit_ids)

    # 1. Level 9 / 10 flex cap units (Academy flex_units first, else S19 5-cost trait synergy fallback)
    flex_names = []
    for fu in ((early_board or {}).get("flex_units") or ()):
        uid = fu.get("id")
        if uid and uid not in unit_set:
            flex_names.append(fu["name"])
    if not flex_names and unit_ids:
        try:
            mech = load_s19_mechanics()
            champs = mech.get("champions") or {}
            ev = evaluate_board_traits(unit_ids, mechanics=mech)
            counts = ev.get("counts") or {}
            traits_meta = mech.get("traits") or {}
            near_bp = set()
            for tid, cnt in counts.items():
                meta = traits_meta.get(tid) or {}
                if meta.get("is_unique"):
                    continue
                bps = meta.get("breakpoints") or []
                for bp in bps:
                    if bp == cnt + 1:
                        near_bp.add(tid)
                        break
            scored = []
            for cid, info in champs.items():
                if cid in unit_set or info.get("cost", 0) < 5 or info.get("unlock"):
                    continue
                ctraits = [t for t in (info.get("traits") or []) if not (traits_meta.get(t) or {}).get("is_unique")]
                bp_hits = sum(1 for t in ctraits if t in near_bp)
                active_hits = sum(1 for t in ctraits if counts.get(t, 0) > 0)
                if bp_hits or active_hits:
                    scored.append((bp_hits * 3 + active_hits, info.get("cost", 5), info.get("name") or catalog.name(cid)))
            scored.sort(key=lambda row: (-row[0], -row[1], row[2]))
            flex_names = [row[2] for row in scored[:2]]
        except Exception:
            pass
    cap_line = (
        "9人口补强：优先挂 " + " / ".join(flex_names[:3])
        if flex_names else "9人口补强：优先外挂高费控制或单挂强势 5 费补上限"
    )

    # 2. Emblem advice (explicit conditional emblem first, else top synergy trait + non-carry holder)
    emblem_names = []
    for g in ((details or {}).get("gear") or ()):
        for it in (g.get("conditional") or ()):
            nm = it.get("name", "")
            if ("纹章" in nm or "转职" in nm) and nm not in emblem_names:
                emblem_names.append(nm)
    holder_cand = next(
        (u["name"] for u in (units or ()) if u.get("id") not in (carry_id, tank_id) and (u.get("cost") or 0) >= 2),
        None,
    ) or next((u["name"] for u in (units or ()) if u.get("id") != carry_id), None)

    if emblem_names:
        emb_str = " / ".join(emblem_names[:2])
        if holder_cand:
            emblem_line = f"转职去向：拿到 {emb_str} 优先给【{holder_cand}】或外挂五费开高阶羁绊"
        else:
            emblem_line = f"转职去向：拿到 {emb_str} 优先给非主C挂件开高阶羁绊"
    else:
        top_traits = [t for t in ((details or {}).get("traits") or [])[:2] if t]
        trait_hint = f"（{' / '.join(top_traits)}转最优）" if top_traits else ""
        if holder_cand:
            emblem_line = f"转职去向：有对应纹章{trait_hint}优先给【{holder_cand}】或9级五费，腾出低费挂件位"
        else:
            emblem_line = f"转职去向：有对应纹章{trait_hint}优先给副坦/工具人开高羁绊"
    return {"cap_line": cap_line, "emblem_line": emblem_line}


def _build_comp_detail(comp_id, details, entry, cand, scan, catalog, source, is_target, slams=None):
    units = list((details or entry or {}).get("units") or [])
    three_star_ids = [u["id"] for u in ((details or entry or {}).get("three_star_targets") or [])]
    gear_raw = (details or entry or {}).get("gear") or []
    role_gear = list(core_gear(gear_raw))
    extra_gear = secondary_gear(gear_raw)

    provider = (details or entry or {}).get("provider", "MetaTFT")
    stats = (details or entry or {}).get("stats") or {}
    if provider == "TFT Academy":
        tier = (details or entry or {}).get("tier") or "?"
        diff = str((details or entry or {}).get("difficulty") or "")
        diff = {"EASY": "简单", "MEDIUM": "中等", "HARD": "困难"}.get(diff.upper(), diff)
        metrics_line = f"TFT Academy 专家评级 {tier}级" + (f" · 难度 {diff}" if diff else "")
        sub_bottom = f"专家 {tier}级"
    else:
        win = f"{stats['win']:.1%}" if type(stats.get("win")) in (int, float) else "—"
        top4 = f"{stats['top4']:.1%}" if type(stats.get("top4")) in (int, float) else "—"
        avg = f"{stats['avg']:.2f}" if type(stats.get("avg")) in (int, float) else "—"
        cnt = f"{stats['count']:,}" if type(stats.get("count")) in (int, float) else "—"
        metrics_line = f"吃鸡 {win} · 前四 {top4} · 均名 {avg} · 样本 {cnt}"
        sub_bottom = f"吃鸡 {win} · 前四 {top4}"

    academy = provider == "TFT Academy"
    builds = {b["unit"]["id"]: b["items"] for b in (details.get("source_builds") or [])} if details and academy else {}
    popup_gear = []
    carry_id = None
    tank_id = None
    for role, group in role_gear:
        unit_obj = group.get("unit") or {}
        if role == "主C" and not carry_id:
            carry_id = unit_obj.get("id")
        elif role == "主坦" and not tank_id:
            tank_id = unit_obj.get("id")
        item_list = builds.get(unit_obj.get("id"), group.get("summary") or [])
        formatted_items = []
        for it in item_list[:3]:
            recipe = " + ".join(part["name"] for part in (it.get("components") or []))
            formatted_items.append({"id": it.get("id"), "name": it.get("name", ""), "recipe": recipe})
        alts = gear_alternatives(group, formatted_items, limit=3)
        popup_gear.append({
            "role": role,
            "unit_id": unit_obj.get("id"),
            "unit_name": unit_obj.get("name", ""),
            "items": formatted_items,
            "alternatives": alts,
        })
    overflow_gear = []
    for role, group in extra_gear[:2]:
        unit_obj = group.get("unit") or {}
        item_list = builds.get(unit_obj.get("id"), group.get("summary") or [])
        formatted_items = []
        for it in item_list[:3]:
            recipe = " + ".join(part["name"] for part in (it.get("components") or []))
            formatted_items.append({"id": it.get("id"), "name": it.get("name", ""), "recipe": recipe})
        if formatted_items:
            overflow_gear.append({"role": role, "unit_id": unit_obj.get("id"), "unit_name": unit_obj.get("name", ""), "items": formatted_items})
    tactical_tips = build_comp_tactical_tips(
        [u["id"] for u in units if u.get("id")],
        primary_id=carry_id or (details or entry or {}).get("primary"),
        tank_id=tank_id,
        max_tips=3,
    )

    guide_summary = None
    if details:
        first_tip = details["tips"][0]["tip"] if details.get("tips") else details.get("guide", "")
        if first_tip:
            clean = first_tip.strip().replace("\n", " ")
            guide_summary = f"{details.get('guide_title', '玩法')}：{clean[:72]}" + ("…" if len(clean) > 72 else "")

    gear_hints = craftable_and_carousel(scan, details, catalog)
    mini_board = resolve_positioning(details, catalog)
    early_board = resolve_early_board(details, catalog)
    pace_badge = (details or entry or {}).get("pace_badge", "")
    guide_title = (details or {}).get("guide_title", "")
    eff_carry_id = carry_id or (details or entry or {}).get("primary")
    late_cap = build_late_cap_and_emblem_hint(
        details, units, early_board,
        eff_carry_id,
        tank_id, catalog,
    )
    early_shop_ids, default_early = early_transition_policy(
        scan, details or entry,
        units=units, carry_id=eff_carry_id, tank_id=tank_id,
        early_board=early_board, pace_badge=pace_badge, guide_title=guide_title,
    )
    default_board_tab = "early" if default_early else "final"
    team_code = encode_team_code(units, catalog.season, catalog=catalog) if units else None

    special = (details or entry or {}).get("special_condition")
    missing_names = [catalog.name(u) for u in ((cand or {}).get("missing_units") or [])]
    reasons = list((cand or {}).get("reasons") or [])
    tempo_plan = build_comp_tempo_plan(
        pace_badge,
        guide_title,
        units=units,
        three_star_ids=three_star_ids,
        catalog=catalog,
        stage=(scan or {}).get("stage"),
    )
    pacing = pacing_advice(
        (scan or {}).get("stage"), (scan or {}).get("level"), (scan or {}).get("gold"),
        pace_badge, guide_title, units=units,
    )

    detail = {
        "kind": "comp",
        "comp_id": comp_id,
        "is_target": is_target,
        "key": ("comp", comp_id, (cand or {}).get("fit_pct"), source, is_target, default_board_tab,
                (scan or {}).get("stage"),
                tuple(reasons), tuple(c["id"] for c in gear_hints["craftable_now"]),
                tuple(c["id"] for c in gear_hints["carousel_components"]),
                tuple(s["id"] for s in (slams or []))),
        "name": (details or entry or cand or {}).get("name", ""),
        "pace_badge": pace_badge,
        "metrics_line": metrics_line,
        "special_condition": special,
        "units": units,
        "three_star_ids": three_star_ids,
        "gear": popup_gear,
        "overflow_gear": overflow_gear,
        "tactical_tips": tactical_tips,
        "tempo_plan": tempo_plan,
        "late_cap": late_cap,
        "reasons": reasons,
        "missing_names": missing_names,
        "guide_summary": guide_summary,
        "pacing_hint": pacing,
        "craftable_now": gear_hints["craftable_now"],
        "carousel_components": gear_hints["carousel_components"],
        "carousel_mode": gear_hints.get("carousel_mode", "components"),
        "carousel_label": gear_hints.get("carousel_label", "选秀抢"),
        "flexible_slams": list(slams or []),
        "mini_board": mini_board,
        "early_board": early_board,
        "early_shop_ids": early_shop_ids,
        "default_board_tab": default_board_tab,
        "team_code": team_code,
    }
    return detail, role_gear, units, three_star_ids, sub_bottom, gear_hints, pacing


def _library_for_target(catalog, target_id, preferred_source):
    comp = find_comp(catalog, target_id)
    if not comp:
        return None, None
    source = "academy" if comp.get("provider") == "TFT Academy" else "metatft"
    try:
        lib = CompLibrary(catalog, source)
        if str(target_id) in lib.comps:
            return lib, source
    except Exception:
        pass
    try:
        lib = CompLibrary(catalog, preferred_source)
        if str(target_id) in lib.comps:
            return lib, preferred_source
    except Exception:
        pass
    return None, None


def build_overlay_payload(scan, catalog, *, source="metatft", goal="win", target_comp=None,
                          owned_augments=None, excluded_comps=None, library=None, age_seconds=0,
                          force_list=False, direction_override=None):
    """Build complete UI-agnostic payload for AdviceOverlay + DetailPopup + ShopHighlight."""
    if not catalog:
        return None
    scan = scan or {}
    owned_augs = list(owned_augments or ())
    excluded = [str(c) for c in (excluded_comps or ()) if c]
    stale_tag = " · 待刷新" if age_seconds > 60 else ""

    # 1) Augment selection mode always takes priority when augment choices are on screen.
    aug_comp = scan.get("augment_comparison")
    if aug_comp:
        stage = aug_comp.get("stage") or "?"
        hud_badge = f"海克斯 · {stage}{stale_tag}"
        ordered = list(aug_comp.get("ranked", [])) + [row for row in aug_comp.get("choices", []) if row.get("score") is None]
        owned_set = {catalog.resolve(a, "augments") or a for a in owned_augs}
        items = []
        for idx, row in enumerate(ordered[:3], 1):
            aug_id = row.get("id")
            name = row.get("name") or row.get("raw") or "未确认"
            tier = (row.get("rating") or {}).get("tier")
            tags = [f"{tier}级" if tier else "无评级"]
            if row.get("required"):
                tags.append("核心")
            elif row.get("related"):
                tags.append("适配")
            is_owned = bool(aug_id and aug_id in owned_set)
            if is_owned:
                tags.append("已选")
            unlocks = row.get("unlocks_comp")
            unlocks_text = f"★ 解锁 {unlocks['name']}" + (f"（主C {unlocks['unit']}）" if unlocks.get("unit") else "") if unlocks else None
            items.append({
                "id": aug_id,
                "name": name,
                "tags": " · ".join(tags),
                "is_owned": is_owned,
                "unlocks": f"★ {unlocks['unit'] or unlocks['name']}专属阵容" if unlocks else None,
                "unlocks_comp_id": unlocks["id"] if unlocks else None,
                "detail": {
                    "kind": "augment",
                    "augment_id": aug_id,
                    "is_owned": is_owned,
                    "unlocks_comp_id": unlocks["id"] if unlocks else None,
                    "key": ("aug", idx, aug_id or name, stage, aug_comp.get("target"), is_owned),
                    "name": name,
                    "tier_label": " · ".join(tags),
                    "unlocks_text": unlocks_text,
                    "reasons": list(row.get("reasons") or ["本地评级参考"]),
                },
            })
        target_line = f"当前目标：{aug_comp['target']}" if aug_comp.get("target") else None
        top_name = items[0]["name"] if items else "识别中"
        sig = ("augments", hud_badge, target_line, tuple((it["id"], it["name"], it["tags"], it["is_owned"]) for it in items))
        return {
            "mode": "augments",
            "hud_badge": hud_badge,
            "target_line": target_line,
            "items": items,
            "default_detail": items[0]["detail"] if items else None,
            "shop_highlight_slots": [],
            "excluded_count": len(excluded),
            "collapsed_text": f"◆ 海克斯 · {stage}  |  ★ {top_name}",
            "footer": f"点击记录已选海克斯 · 悬停看理由 · {CAPTURE_HOTKEY} 刷新",
            "signature": sig,
        }

    stage_str = scan.get("stage") or ""
    owned_aug_names = [catalog.name(a) for a in owned_augs if a]
    owned_aug_line = ("已选海克斯：" + " / ".join(owned_aug_names[-3:])) if owned_aug_names else None
    slams = flexible_item_slams(scan, catalog, source=source, goal=goal, excluded_comps=excluded, library=library)
    slam_line = (
        "万能合装：" + f"{slams[0]['name']}({slams[0]['recipe']}) · 适配{slams[0]['comp_count']}套阵"
        if slams else None
    )

    # 2) Locked Target Focus Mode
    if target_comp and not force_list:
        t_lib, t_source = _library_for_target(catalog, target_comp, source)
        if t_lib and str(target_comp) in t_lib.comps:
            tid = str(target_comp)
            entry = t_lib._entries.get(tid)
            details = t_lib.details(tid)
            rec_all = recommend_directions(scan, catalog, source=t_source, goal=goal, limit=3,
                                           owned_augments=owned_augs, excluded_comps=None)
            cand = rec_all["by_id"].get(tid)
            detail, role_gear, units, three_star_ids, sub_bottom, gear_hints, pacing = _build_comp_detail(
                tid, details, entry, cand, scan, catalog, t_source, is_target=True, slams=None
            )
            board_ids = {u["id"] for u in scan.get("recap_units", []) if u.get("id")}
            shop_ids = {u for u in scan.get("shop_units", []) if u}
            three_set = set(three_star_ids)
            roster_status = []
            for unit in units[:10]:
                uid = unit["id"]
                roster_status.append({
                    **unit,
                    "owned": uid in board_ids,
                    "in_shop": uid in shop_ids,
                    "is_three_star": uid in three_set,
                })
            early_shop_ids = list(detail.get("early_shop_ids") or [])
            shop_slots = _shop_highlight_slots(
                scan, [u["id"] for u in units], three_star_ids, catalog, early_ids=early_shop_ids
            )
            shop_hit_labels = []
            seen_hit = set()
            for sl in shop_slots:
                lbl_name = sl["name"] + ("(打工)" if sl.get("style") == "early" else "")
                if lbl_name not in seen_hit:
                    seen_hit.add(lbl_name)
                    shop_hit_labels.append(lbl_name)
            craft_line = ("可立刻合：" + " / ".join(f"{c['name']}({c['recipe']})" for c in gear_hints["craftable_now"][:2])) if gear_hints["craftable_now"] else None
            carousel_lbl = gear_hints.get("carousel_label", "选秀抢")
            carousel_line = (f"{carousel_lbl}：" + " · ".join(c["name"] for c in gear_hints["carousel_components"][:3])) if gear_hints["carousel_components"] else None
            missing_gear_line = ("待补核心装：" + " / ".join(m["name"] for m in gear_hints["missing_items"][:4])) if gear_hints["missing_items"] else "核心装备已齐"
            shop_line = ("商店命中：" + "、".join(shop_hit_labels[:4])) if shop_hit_labels else None

            hud_badge = f"{stage_str}{stale_tag}" if stage_str else ("待刷新" if stale_tag else "")
            collapsed_extra = (f" · 店有{shop_hit_labels[0]}" if shop_hit_labels
                               else f" · 可合{gear_hints['craftable_now'][0]['name']}" if gear_hints["craftable_now"]
                               else "")
            stage_prefix = f" · {stage_str}" if stage_str else ""
            collapsed_text = f"◆ ★ {details['name']}{stage_prefix}{collapsed_extra}"
            in_combat = bool(scan.get("in_combat"))
            sera_hl = seraphine_card_highlight(scan.get("stage"), units, is_rank_one=True)
            sig = ("locked", tid, hud_badge, in_combat, tuple((u["id"], u["owned"], u["in_shop"]) for u in roster_status),
                   tuple((s["slot"], s["id"], s.get("style")) for s in shop_slots),
                   craft_line, carousel_line, missing_gear_line, pacing, owned_aug_line,
                   (sera_hl or {}).get("tone"), (sera_hl or {}).get("label"), len(excluded))
            return {
                "mode": "locked",
                "comp_id": tid,
                "name": details["name"],
                "pace_badge": details.get("pace_badge", ""),
                "fit_pct": cand["fit_pct"] if cand else None,
                "sub_bottom": sub_bottom,
                "hud_badge": hud_badge,
                "roster": roster_status,
                "has_board_evidence": bool(board_ids),
                "in_combat": in_combat,
                "shop_line": shop_line,
                "craft_line": craft_line,
                "slam_line": None,
                "carousel_line": carousel_line,
                "missing_gear_line": missing_gear_line,
                "pacing_hint": pacing,
                "tempo_compact": (detail.get("tempo_plan") or {}).get("compact"),
                "seraphine_alert": (detail.get("tempo_plan") or {}).get("seraphine_alert"),
                "seraphine_highlight": sera_hl,
                "owned_aug_line": owned_aug_line,
                "shop_highlight_slots": shop_slots,
                "excluded_count": len(excluded),
                "detail": detail,
                "default_detail": detail,
                "collapsed_text": collapsed_text,
                "footer": f"点顶部「固定详情」常驻站位/过渡 · {CAPTURE_HOTKEY} 刷新 · {QUICK_LOOKUP_HOTKEY} 快查",
                "signature": sig,
            }

    # 3) Top 3 Direction Recommendations Mode
    rec = direction_override if direction_override is not None else recommend_directions(
        scan, catalog, source=source, goal=goal, limit=3,
        owned_augments=owned_augs, excluded_comps=excluded,
    )
    hud_badge = f"{stage_str}{stale_tag}" if stage_str else ("待刷新" if stale_tag else "")
    lib = library if (library and library.source == source) else CompLibrary(catalog, source)

    items = []
    top_craft_line = None
    top_carousel_line = None
    top_seraphine_alert = None
    for idx, cand in enumerate(rec["candidates"][:3]):
        cid = cand["id"]
        entry = lib._entries.get(cid) if lib else None
        details = lib.details(cid) if lib and cid in lib.comps else None
        is_target = bool(target_comp and str(target_comp) == str(cid))
        detail, role_gear, units, three_star_ids, sub_bottom, gear_hints, pacing = _build_comp_detail(
            cid, details, entry, cand, scan, catalog, source, is_target=is_target,
            slams=None if is_target else slams,
        )
        if not top_seraphine_alert and (detail.get("tempo_plan") or {}).get("seraphine_alert"):
            top_seraphine_alert = detail["tempo_plan"]["seraphine_alert"]
        if idx == 0:
            if gear_hints["craftable_now"]:
                top_craft_line = "可立刻合：" + " / ".join(f"{c['name']}({c['recipe']})" for c in gear_hints["craftable_now"][:2])
            if gear_hints["carousel_components"]:
                c_lbl = gear_hints.get("carousel_label", "选秀抢")
                top_carousel_line = f"{c_lbl}：" + " · ".join(c["name"] for c in gear_hints["carousel_components"][:3])

        priority_ids = [group["unit"]["id"] for _, group in role_gear if group.get("unit")]
        priority_ids.extend(three_star_ids)
        seen = set()
        key_units = []
        by_uid = {u["id"]: u for u in units}
        for uid in priority_ids:
            if uid in by_uid and uid not in seen:
                seen.add(uid)
                key_units.append(by_uid[uid])
        for u in sorted(units, key=lambda row: -(row.get("cost") or 0)):
            if u["id"] not in seen:
                seen.add(u["id"])
                key_units.append(u)
            if len(key_units) >= 5:
                break

        carry_name = role_gear[0][1]["unit"]["name"] if role_gear and role_gear[0][1].get("unit") else None
        shop_hits = cand.get("shop_hits") or []
        if shop_hits:
            sub_top = "可拿 " + "、".join(catalog.name(u) for u in shop_hits[:2])
            sub_top_highlight = True
        elif carry_name:
            sub_top = f"主C {carry_name}"
            sub_top_highlight = False
        else:
            sub_top = ""
            sub_top_highlight = False

        special = (details or entry or {}).get("special_condition")
        sera_hl = seraphine_card_highlight(scan.get("stage"), units, is_rank_one=(idx == 0))
        items.append({
            "id": cid,
            "name": cand["name"],
            "fit_pct": cand["fit_pct"],
            "pace_badge": (details or entry or {}).get("pace_badge", ""),
            "special_badge": special["badge"] if special else None,
            "seraphine_highlight": sera_hl,
            "is_target": is_target,
            "key_units": key_units[:5],
            "three_star_ids": three_star_ids,
            "sub_top": sub_top,
            "sub_top_highlight": sub_top_highlight,
            "sub_bottom": sub_bottom,
            "detail": detail,
        })

    top_shop = rec["candidates"][0].get("shop_hits") if rec["candidates"] else []
    shop_line = ("商店可拿：" + "、".join(catalog.name(u) for u in top_shop[:4])) if top_shop else None
    top_label = f"#1 {items[0]['name']} {items[0]['fit_pct']}%" if items else "待识别"
    collapsed_text = f"◆ {stage_str}  |  {top_label}" if stage_str else f"◆ {top_label}"
    sig = ("comps", hud_badge, source, goal, target_comp, shop_line, top_craft_line, slam_line,
           top_carousel_line, owned_aug_line, tuple(excluded),
           tuple((it["id"], it["fit_pct"], it["sub_top"], it["is_target"],
                  (it.get("seraphine_highlight") or {}).get("tone")) for it in items))
    return {
        "mode": "comps",
        "hud_badge": hud_badge,
        "has_target": bool(target_comp),
        "items": items,
        "shop_line": shop_line,
        "craft_line": top_craft_line,
        "slam_line": slam_line,
        "carousel_line": top_carousel_line,
        "owned_aug_line": owned_aug_line,
        "seraphine_alert": top_seraphine_alert,
        "shop_highlight_slots": [],
        "excluded_count": len(excluded),
        "default_detail": items[0]["detail"] if items else None,
        "collapsed_text": collapsed_text,
        "footer": f"悬停看详情 · 点顶部「固定详情」看站位 · {CAPTURE_HOTKEY} 刷新",
        "signature": sig,
    }
