"""Offline composition references, using one pinned season snapshot throughout."""
from collections import Counter
from datetime import datetime
import math
import re

from .composition import academy_has_metrics, data_scope, strength_table
from .custom_comps import CUSTOM_PROVIDER, load_custom_comps
from .data import normalized
from .academy import reference, translate_academy_name


LEVEL_GUIDES = {
    "Fast 8": ("以升8找核心为主", "前期兼顾保血与经济，升8后寻找核心和关键前排。核心质量稳定后再考虑升9；掉血过快时先补质量，避免为升级拖到无法止血。"),
    "Fast 9": ("以升9补高费为主", "需要前中期有足够经济与保血能力。先用已有高质量棋子过渡，稳住后升9补高费；无法安全升级时，先在当前等级补强。"),
    "lvl 5": ("以5级补质量为主", "围绕来源名单中的低费核心补质量，先确认持有数量和同行。血量允许时用利息慢搜，临近淘汰时优先搜到能止血的质量。"),
    "lvl 6": ("以6级补质量为主", "在6级补足关键棋子质量；追三星前检查持有数量和同行。经济与血量允许时慢搜，核心成型后再升级补充阵容。"),
    "lvl 7": ("以7级补质量为主", "在7级寻找关键棋子并补足阵容质量。是否追三星取决于已有数量、同行和血量；难以追到时，保留升人口补强的路线。"),
    "Standard": ("常规运营", "以当前最强棋盘过渡，结合自然来牌与装备决定方向；升级和搜牌先后取决于血量、经济、成对棋子与下一轮战力。"),
}

LIBRARY_LIMIT = 15
PACE_BADGES = {"Fast 8": "速8", "Fast 9": "速9", "lvl 5": "5级赌狗", "lvl 6": "6级赌狗", "lvl 7": "7级赌狗"}


def _positive_int(value):
    return type(value) is int and value > 0


def _average(value):
    return type(value) in (int, float) and math.isfinite(value) and 1 <= value <= 8


def _is_defensive_group(group):
    parts = [part["id"] for item in group["summary"] for part in item["components"]]
    if not parts:
        return False
    return sum(part.endswith(("ChainVest", "GiantsBelt", "NegatronCloak")) for part in parts) > len(parts) / 2


def core_gear(groups):
    """Keep the guide's designated carry. MetaTFT sometimes lists a tank first."""
    carry, tank = None, None
    for group in groups:
        if group.get("primary") or not _is_defensive_group(group):
            carry = carry or group
        else:
            tank = tank or group
    if carry:
        yield "主C", carry
    if tank:
        yield "主坦", tank
    if len(groups) > 1 and not (carry and tank):
        yield "核心", groups[1]


def secondary_gear(groups):
    """Return overflow-item recommendations (副C / 副坦) from remaining gear groups."""
    used = {group["unit"]["id"] for _, group in core_gear(groups) if group.get("unit")}
    rest = [g for g in groups if g.get("unit") and g["unit"]["id"] not in used and g.get("summary")]
    if not rest:
        return []
    sub_carry, sub_tank = None, None
    extras = []
    for group in rest:
        if _is_defensive_group(group):
            if sub_tank is None:
                sub_tank = group
            else:
                extras.append(("副坦", group))
        else:
            if sub_carry is None:
                sub_carry = group
            else:
                extras.append(("副C", group))
    result = []
    if sub_carry is not None:
        result.append(("副C", sub_carry))
    if sub_tank is not None:
        result.append(("副坦", sub_tank))
    for role, group in extras:
        if len(result) >= 2:
            break
        result.append((role, group))
    return result


_UTILITY_EFFECTS = {
    "DA_VoidStaff": "shred",
    "DA_IonicSpark": "shred",
    "DA_LastWhisper": "sunder",
    "DA_Evenshroud": "sunder",
    "DA_Morellonomicon": "wound",
    "DA_RedBuff": "wound",
    "DA_SunfireCape": "wound",
}
_INNATE_UTILITY_UNITS = {
    "DA_Malzahar19": ("shred",),
    "DA_TwistedFate19": ("wound",),
}
_AD_CARRY_ITEM_KEYWORDS = (
    "无尽之刃", "死亡之刃", "最后的轻语", "鬼索的狂暴之刃",
    "海妖之怒", "卢安娜的飓风", "红霸符", "夜之锋刃",
)
_AP_CARRY_ITEM_KEYWORDS = (
    "珠光护手", "蓝霸符", "灭世者的死亡之帽", "大天使之杖",
    "纳什之牙", "莫雷洛秘典", "海克斯科技枪刃", "拉露恩的虚空之杖",
    "虚空之杖", "适应性头盔",
)


def _group_damage_type(group):
    """Classify an offensive gear group as 'ad', 'ap', or 'hybrid' from its top items."""
    items = list(group.get("summary") or group.get("choices") or [])[:4]
    ad_hits, ap_hits = 0, 0
    for it in items:
        nm = str(it.get("name") or "")
        iid = str(it.get("id") or "")
        if iid in ("DA_InfinityEdge", "DA_Deathblade", "DA_LastWhisper", "DA_GuinsoosRageblade",
                   "DA_KrakensFury", "DA_RunaansHurricane", "DA_RedBuff", "DA_EdgeOfNight") or any(
            k in nm for k in _AD_CARRY_ITEM_KEYWORDS
        ):
            ad_hits += 1
        elif iid in ("DA_JeweledGauntlet", "DA_BlueBuff", "DA_RabadonsDeathcap", "DA_ArchangelsStaff",
                     "DA_NashorsTooth", "DA_Morellonomicon", "DA_HextechGunblade", "DA_VoidStaff",
                     "DA_AdaptiveHelm") or any(k in nm for k in _AP_CARRY_ITEM_KEYWORDS):
            ap_hits += 1
    if ad_hits >= 1 and ad_hits > ap_hits:
        return "ad"
    if ap_hits >= 1 and ap_hits > ad_hits:
        return "ap"
    return "hybrid"


def _deduplicate_utility_gear(groups, comp_units):
    """Avoid redundant non-stacking Shred/Sunder/Wound items AND mismatched AD/AP penetration items.

    - Never recommend Sunder (薄暮法袍 / 最后的轻语) in pure Magic-damage comps (e.g. Malzahar's Ekko).
    - Never recommend Shred (离子火花 / 虚空之杖) in pure Physical-damage comps.
    - Deduplicate Shred / Sunder / Wound across units (and respect innate Shred/Wound units).
    """
    if not groups:
        return groups
    covered = set()
    for uid in (comp_units or ()):
        for eff in _INNATE_UTILITY_UNITS.get(uid, ()):
            covered.add(eff)

    # Determine comp carry damage profile from prioritized offensive groups (主C / 副C)
    prioritized_roles = list(core_gear(groups)) + list(secondary_gear(groups))
    carry_types = []
    for role, grp in prioritized_roles:
        if role in ("主C", "副C", "核心") and not _is_defensive_group(grp):
            carry_types.append(_group_damage_type(grp))
    has_ad_carry = any(t == "ad" for t in carry_types)
    has_ap_carry = any(t == "ap" for t in carry_types)
    forbidden_effects = set()
    if has_ap_carry and not has_ad_carry:
        forbidden_effects.add("sunder")
    elif has_ad_carry and not has_ap_carry:
        forbidden_effects.add("shred")

    # Process in display priority: 主C -> 主坦 -> 副C -> 副坦 -> remaining units
    ordered = []
    seen_ids = set()
    for _, grp in prioritized_roles:
        uid = (grp.get("unit") or {}).get("id")
        if uid and uid not in seen_ids:
            seen_ids.add(uid)
            ordered.append(grp)
    for grp in groups:
        uid = (grp.get("unit") or {}).get("id")
        if uid and uid not in seen_ids:
            seen_ids.add(uid)
            ordered.append(grp)

    for grp in ordered:
        ordinary = list(grp.get("choices") or [])
        if not ordinary:
            continue
        is_tank = _is_defensive_group(grp)
        # Also guard mixed-carry tanks: if 主C is pure AP, tank shouldn't prioritize Sunder unless AD carry exists
        # (already handled by forbidden_effects), and if 主C is pure AD, tank shouldn't prioritize Shred.
        unit_forbidden = set(forbidden_effects)
        if is_tank and carry_types:
            if carry_types[0] == "ap" and not has_ad_carry:
                unit_forbidden.add("sunder")
            elif carry_types[0] == "ad" and not has_ap_carry:
                unit_forbidden.add("shred")

        picked = []
        skipped_dup = []
        skipped_forbidden = []
        local_effects = set()
        for item in ordinary:
            eff = _UTILITY_EFFECTS.get(item.get("id"))
            if eff and eff in unit_forbidden:
                skipped_forbidden.append(item)
                continue
            if eff and (eff in covered or eff in local_effects):
                skipped_dup.append(item)
                continue
            picked.append(item)
            if eff and len(picked) <= 3:
                local_effects.add(eff)
        # Drop forbidden penetration items completely whenever enough valid choices exist (so they don't leak into 平替)
        valid_pool = picked + skipped_dup
        reordered = valid_pool if len(valid_pool) >= 3 else (valid_pool + skipped_forbidden)
        grp["choices"] = reordered[:6]
        grp["summary"] = (reordered or grp.get("conditional") or [])[:3]
        for item in grp["summary"]:
            eff = _UTILITY_EFFECTS.get(item.get("id"))
            if eff:
                covered.add(eff)
    return groups


class CompLibrary:
    def __init__(self, catalog, source="auto"):
        self.catalog = catalog
        self.academy = reference(catalog)
        if source == "custom":
            self.source = "custom"
            self.scope = {"provider": CUSTOM_PROVIDER, "patch": catalog.patch, "stale": False}
            comps = load_custom_comps(season=catalog.season)
        else:
            self.scope = data_scope(catalog, source)
            self.source = "academy" if (source == "academy" or (source == "auto" and bool(self.academy))) else "metatft"
            comps = (self.academy if self.source == "academy" else catalog.pack).get("comps", [])
        self.comps = {str(comp["id"]): comp for comp in comps}
        # A guide must never inherit raw cluster stats or equipment, even for matching IDs.
        raw = catalog.pack.get("raw", {}) if self.source == "metatft" else {}
        self.raw_details = raw.get("comps", {}).get("results", {}).get("data", {}).get("cluster_details", {})
        self.unit_items = raw.get("unit_items", {}).get("units", {})
        self.raw_stats = {str(row.get("cluster")): row for row in raw.get("stats", {}).get("results", [])}
        self._entries = {identifier: self._entry(comp) for identifier, comp in self.comps.items()}
        self._search = {key: self._search_text(entry) for key, entry in self._entries.items()}
        self.rankings = {}
        self._all_entries = {}
        if self.source == "custom":
            for goal in ("win", "top4", "placement"):
                self.rankings[goal] = [
                    {"comp": comp, "strength": 0.72, "count": None, "qualified": True}
                    for comp in comps if self._entries[str(comp["id"])]["units"]
                ]
                self._all_entries[goal] = list(self._entries.values())
        else:
            for goal in ("win", "top4", "placement"):
                rows = sorted(strength_table(catalog, goal, self.source),
                              key=lambda row: (-row["strength"], row["comp"].get("display_order", 0),
                                               -(row["count"] or 0), str(row["comp"]["id"])))
                self.rankings[goal] = [row for row in rows if row["qualified"] and self._entries[str(row["comp"]["id"])]["units"]]
                # Insert ranked IDs first, then append the remaining references in source order.
                order = dict.fromkeys(str(row["comp"]["id"]) for row in rows)
                order.update(self._entries)
                self._all_entries[goal] = list(order.values())

        self.has_academy = bool(self.academy)
        self.has_metatft = bool(self.rankings["win"]) if self.source == "metatft" else any(
            row["qualified"] and any(unit in catalog.entities["champions"] for unit in row["comp"].get("units", []))
            for row in strength_table(catalog, "win", "metatft"))
        self.supports_goal_sort = (
            bool(self.has_metatft) if self.source == "metatft"
            else (academy_has_metrics(comps) if self.source == "academy" else False)
        )
        self.has_custom = bool(load_custom_comps(season=catalog.season))
        self.available_sources = tuple(key for key, available in (("metatft", self.has_metatft),
                                                                 ("academy", self.has_academy)) if available)

    def unit(self, identifier):
        entry = self.catalog.entities["champions"].get(identifier, {})
        return {"id": identifier, "name": self.catalog.name(identifier), "cost": entry.get("cost", entry.get("tier"))}

    def item(self, identifier):
        name = self.catalog.name(identifier)
        recipes = self.academy.get("recipes") or self.catalog.pack.get("recipes", {})
        recipe = recipes.get(identifier, [])
        # Missing recipes are unknown, never evidence that an item cannot be crafted.
        condition = "需要对应转职" if "emblem" in identifier.casefold() or "纹章" in name or "转职" in name else ""
        if not condition and not recipe:
            condition = "获取条件待核对"
        rating = self.academy.get("item_tiers", {}).get(identifier, {})
        return {"id": identifier, "name": name, "condition": condition, "rating": rating,
                "components": [{"id": part, "name": self.catalog.name(part)} for part in recipe]}

    def _known_items(self, identifiers):
        result, seen = [], set()
        for identifier in identifiers:
            if identifier in self.catalog.entities["items"] and identifier not in seen:
                result.append(self.item(identifier))
                seen.add(identifier)
        return result

    def _gear(self, comp):
        result, seen = [], set()
        for build in comp.get("builds", []):
            unit = build.get("unit")
            if unit not in comp.get("units", []) or unit not in self.catalog.entities["champions"] or unit in seen:
                continue
            seen.add(unit)
            global_ids = [row.get("itemName") for row in self.unit_items.get(unit, {}).get("items", [])]
            hand_authored = self.source in ("academy", "custom")
            prefer_comp = bool(comp.get("prefer_comp_builds"))
            if prefer_comp:
                merged_ids = list(dict.fromkeys([*(build.get("items") or []), *global_ids]))
                choices = self._known_items(merged_ids)
                source = "金铲铲阵容推荐配装"
            else:
                choices = self._known_items(build.get("items", []) if hand_authored else global_ids)
                source = ("玩家自建配装" if self.source == "custom"
                          else (f"{self.scope['provider']} 示例配装" if self.source == "academy" else "该英雄跨阵容装备清单"))
            if not choices:
                choices = self._known_items(build.get("items", []))
                source = "该阵容来源配装"
            ordinary = [item for item in choices if not item["condition"]]
            conditional = [item for item in choices if item["condition"]]
            result.append({"unit": self.unit(unit), "primary": (hand_authored or prefer_comp) and (bool(build.get("primary")) or not result),
                           "choices": ordinary[:10] if self.source == "metatft" else ordinary[:6],
                           "conditional": conditional[:4],
                           "summary": (ordinary or conditional)[:3], "source": source})
        if self.source == "metatft":
            _deduplicate_utility_gear(result, comp.get("units", []))
        return result

    def _subtitle(self, comp, primary, display_name=None):
        name = display_name if display_name is not None else comp["name"]
        if not primary:
            return ""
        carry_name = self.catalog.name(primary)
        if carry_name and carry_name in name:
            return ""
        return "主C " + carry_name

    def _traits(self, comp, raw):
        traits = [self.catalog.name(trait) for trait in comp.get("traits", [])]
        for text in (raw.get("traits_string") or "").split(","):
            base = re.sub(r"_\d+$", "", text.strip())
            resolved = base and self.catalog.resolve(base, "traits")
            if resolved:
                traits.append(self.catalog.name(resolved))
        if not traits and comp.get("units"):
            try:
                from .s19_mechanics import load_s19_mechanics
                mech = load_s19_mechanics()
                champs_meta = mech.get("champions") or {}
                traits_meta = mech.get("traits") or {}
                counts: Counter[str] = Counter()
                for uid in dict.fromkeys(comp.get("units") or ()):
                    for tid in (champs_meta.get(uid) or {}).get("traits") or ():
                        counts[tid] += 1
                active_tids = [
                    tid for tid, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
                    if cnt >= int((traits_meta.get(tid) or {}).get("min_units") or 2)
                ]
                for tid in active_tids:
                    name = self.catalog.name(tid)
                    if not name or name == tid:
                        name = (traits_meta.get(tid) or {}).get("name") or tid
                    if name:
                        traits.append(name)
            except Exception:
                pass
        return list(dict.fromkeys(traits))

    # Trait-granted items produced by playing the trait itself (not pre-existing drop prerequisites).
    _TRAIT_GRANTED_NON_PREREQ_ITEMS = frozenset({"DA_Heavenscale19_DangerousItem"})

    def _special_condition_from_guide(self, guide, *, inferred=False):
        if guide.get("tier") != "X":
            return None
        primary_id = guide["builds"][0].get("unit") if guide.get("builds") else None
        unit_name = self.catalog.name(primary_id) if primary_id else ""
        raw_req_augs = list(guide.get("required_augments", []))
        raw_req_items = list(guide.get("required_items", []))
        req_items = [k for k in raw_req_items if k not in self._TRAIT_GRANTED_NON_PREREQ_ITEMS]
        # If the only listed prerequisite was a trait-granted item (e.g. Gu Feng's 异兽绘卷),
        # treat the comp as a normal playable comp rather than hard-locking it out of recommendations.
        if raw_req_items and not req_items and not raw_req_augs and not guide.get("requirements_unknown"):
            return None
        augments = [self.catalog.name(key) for key in raw_req_augs]
        items = [self.catalog.name(key) for key in req_items]
        if augments:
            badge = f"{unit_name}特殊强化" if unit_name else "特殊强化"
            label = f"{badge}「{' / '.join(augments)}」"
            kind, names = "augment", augments
        elif items:
            badge = f"需 {items[0]}"
            label = f"{unit_name}特殊条件「{' / '.join(items)}」" if unit_name else f"特殊条件「{' / '.join(items)}」"
            kind, names = "item", items
        else:
            badge = f"{unit_name}特殊条件" if unit_name else "特殊条件"
            label = f"{badge}（需核对触发条件）"
            kind, names = "conditional", []
        # A MetaTFT entry may inherit this gate. Display names alone can be ambiguous.
        return {"badge": badge, "label": label, "kind": kind, "unit": unit_name, "names": names,
                "inferred": inferred, "source": "TFT Academy X 级指南",
                "required_augments": raw_req_augs,
                "required_items": req_items,
                "requirements_unknown": bool(guide.get("requirements_unknown"))}

    def _special_condition(self, comp):
        if self.source == "academy":
            return self._special_condition_from_guide(comp, inferred=False)
        if not self.academy:
            return None
        primary = comp["builds"][0].get("unit") if comp.get("builds") else None
        if not primary:
            return None
        units = set(comp.get("units", []))
        best, best_score = None, None
        for guide in self.academy.get("comps", []):
            if guide.get("tier") != "X":
                continue
            guide_primary = guide["builds"][0].get("unit") if guide.get("builds") else None
            if guide_primary != primary:
                continue
            overlap = len(units.intersection(guide.get("units", [])))
            if len(units) >= 2 and overlap < 2:
                continue
            score = (overlap, -guide.get("display_order", 9999))
            if best_score is None or score > best_score:
                best_score = score
                best = guide
        return self._special_condition_from_guide(best, inferred=True) if best else None

    def _entry(self, comp):
        gear = self._gear(comp)
        primary = next((group["unit"]["id"] for role, group in core_gear(gear) if role == "主C"), None)
        units = [self.unit(identifier) for identifier in comp.get("units", []) if identifier in self.catalog.entities["champions"]]
        # Gear-bearing units come first; this order is never presented as positioning.
        priority = {group["unit"]["id"]: index for index, group in enumerate(gear)}
        units.sort(key=lambda unit: (priority.get(unit["id"], 100), -(unit["cost"] or 0), unit["name"]))
        raw = self.raw_details.get(str(comp["id"]), {})
        academy = self.source == "academy"
        custom = self.source == "custom"
        if custom:
            levelling = comp.get("pace_badge") or "灵活运营"
            stars = [row["id"] for row in comp.get("position_units", []) if row.get("stars") == 3]
            title = comp.get("tempo_note") or comp.get("pace_badge") or "自定义运营"
            guide = comp.get("guide") or comp.get("notes") or "玩家自建阵容：可在编辑器中随时微调站位、装备与运营笔记。"
            pace_badge = comp.get("pace_badge") or "灵活运营"
        elif academy:
            style = comp.get("style") or ""
            levelling = next((value for value in ("Fast 8", "Fast 9") if value in style), "Standard")
            if "Reroll" in style and gear:
                levelling = {1: "lvl 5", 2: "lvl 6", 3: "lvl 7"}.get(gear[0]["unit"]["cost"], "Standard")
            stars = [row["id"] for row in comp.get("final_units", []) if row.get("stars") == 3]
            title, guide = LEVEL_GUIDES.get(levelling, ("运营路线未提供", "先核对核心来牌与装备，再结合血量、经济决定升级或补质量。"))
            pace_badge = PACE_BADGES.get(levelling, "常规运营")
        else:
            levelling = raw.get("levelling") or ""
            candidates = (self.catalog.resolve(unit, "champions") for unit in raw.get("stars") or []
                          if isinstance(unit, str))
            stars = [unit for unit in dict.fromkeys(candidates) if unit in priority][:3]
            title, guide = LEVEL_GUIDES.get(levelling, ("运营路线未提供", "先核对核心来牌与装备，再结合血量、经济决定升级或补质量。"))
            pace_badge = PACE_BADGES.get(levelling, "常规运营")
        conditions = [self.catalog.name(key) for key in comp.get("required_augments", []) + comp.get("required_items", [])]
        if comp.get("requirements_unknown"):
            conditions.append("特殊条件待核对")
        special = None if custom else self._special_condition(comp)
        raw_name = comp["name"]
        display_name = translate_academy_name(comp, self.catalog, primary) if academy else raw_name
        return {"id": str(comp["id"]), "name": display_name,
                "english_name": raw_name if raw_name != display_name else "",
                "units": units, "gear": gear,
                "provider": self.scope["provider"], "tier": comp.get("tier") if (academy or custom or comp.get("prefer_comp_builds")) else None,
                "stats": {key: None if custom else comp.get(key) for key in ("count", "avg", "top4", "win", "pick_rate")},
                "levelling": levelling, "pace_badge": pace_badge,
                "guide_title": title, "guide": guide, "difficulty": comp.get("difficulty", raw.get("difficulty", "")),
                "traits": self._traits(comp, raw), "three_star_targets": [self.unit(key) for key in stars],
                "required_conditions": conditions, "special_condition": special,
                "primary": primary, "chinese_subtitle": self._subtitle(comp, primary, display_name),
                "tips": comp.get("tips", []), "augments_tip": comp.get("augments_tip", ""),
                "game_code": comp.get("game_code", ""),
                "position_units": comp.get("position_units") or []}

    def _search_text(self, entry):
        comp = self.comps[entry["id"]]
        special = entry.get("special_condition")
        terms = [entry["name"], entry.get("english_name", ""), entry["chinese_subtitle"],
                 entry["pace_badge"], entry["levelling"],
                 *entry["traits"], *entry["required_conditions"],
                 *((special["badge"], special["label"]) if special else ())]
        terms.extend(unit["name"] for unit in entry["units"])
        terms.extend(self.catalog.name(item) for build in comp.get("builds", []) for item in build.get("items", []))
        for group in entry["gear"]:
            for item in group["choices"] + group["conditional"]:
                terms.append(item["name"])
                terms.extend(part["name"] for part in item["components"])
        return normalized(" ".join(terms))

    @staticmethod
    def _component_match(entry, owned):
        # These are alternative crafts. Each unique recipe must be affordable on its own,
        # including both copies for recipes made from two identical components.
        options = {item["id"]: item for group in entry["gear"] for item in group["summary"]
                   if not item["condition"] and len(item["components"]) == 2}
        needed, names = Counter(), []
        for item in options.values():
            recipe = Counter(part["id"] for part in item["components"])
            needed.update(recipe)
            if recipe <= owned:
                names.append(item["name"])
        return {"craftable_count": len(names), "component_hits": (needed & owned).total(), "craftable_names": names}

    def entries(self, goal="win", query="", all_comps=False, owned_components=None, limit=LIBRARY_LIMIT):
        goal = goal if goal in self.rankings else "win"
        from .i18n import to_simplified
        search_terms = []
        for token in query.split():
            term = normalized(token)
            if not term:
                continue
            cand_terms = {term}
            simp = normalized(to_simplified(token))
            if simp:
                cand_terms.add(simp)
            for kind in ("champions", "traits", "items", "augments"):
                rid = self.catalog.resolve(token, kind)
                if rid:
                    cn = normalized(self.catalog.name(rid))
                    if cn:
                        cand_terms.add(cn)
            search_terms.append((cand_terms, self.catalog.resolve(token, "champions")))
        owned = Counter(owned_components) if owned_components is not None else None
        if all_comps or (search_terms and self.source == "academy"):
            entries = self._all_entries[goal]
        else:
            entries = [self._entries[str(row["comp"]["id"])] for row in self.rankings[goal]]
        result = []
        for entry in entries:
            if not entry["units"]:
                continue
            if search_terms:
                unit_ids = {unit["id"] for unit in entry["units"]}
                haystack = self._search[entry["id"]]
                if not all(
                    any(t in haystack for t in cand_terms) or identifier in unit_ids
                    for cand_terms, identifier in search_terms
                ):
                    continue
            if owned is not None:
                entry = {**entry, "component_match": self._component_match(entry, owned)}
            result.append(entry)
        if owned:
            # Stable sorting preserves the selected goal or expert order for equal fits.
            result.sort(key=lambda row: (-row["component_match"]["craftable_count"], -row["component_match"]["component_hits"]))
        return result if all_comps or limit is None else result[:limit]

    def details(self, identifier):
        identifier = str(identifier)
        comp = self.comps[identifier]
        entry = self._entries[identifier]
        raw = self.raw_details.get(identifier, {})
        academy = self.source == "academy"
        custom = self.source == "custom"
        builds = []
        for build in raw.get("builds", []):
            unit = build.get("unit")
            items = self._known_items(build.get("buildName", []))
            if unit in comp.get("units", []) and items:
                builds.append({"unit": self.unit(unit), "items": items,
                               "count": build.get("count") if _positive_int(build.get("count")) else None,
                               "avg": build.get("avg") if _average(build.get("avg")) else None,
                               "conditional": any(item["condition"] for item in items)})
        if academy or custom:
            builds = [{"unit": self.unit(build["unit"]),
                       "items": [self.item(item) for item in build["items"]], "count": None, "avg": None,
                       "conditional": any(self.item(item)["condition"] for item in build["items"])}
                      for build in comp.get("builds", []) if build.get("items")]
        elif not builds:
            builds = [{"unit": self.unit(build["unit"]), "items": self._known_items(build.get("items", [])),
                       "count": build.get("count") if _positive_int(build.get("count")) else None,
                       "avg": None, "conditional": any(self.item(item)["condition"] for item in build.get("items", []))}
                      for build in comp.get("builds", []) if build.get("unit") in comp.get("units", [])]
        places = self.raw_stats.get(identifier, {}).get("places", [])[:8]
        # Some APIs append an aggregate as the ninth element. Do not plot that as ninth place.
        if len(places) != 8 or any(type(value) is not int or value < 0 for value in places) or sum(places) != comp.get("count"):
            places = []
        trends = []
        for trend in raw.get("trends", []):
            try:
                day = datetime.fromisoformat(trend.get("day", "").replace("Z", "+00:00")).date().isoformat()
            except (ValueError, TypeError):
                continue
            if _positive_int(trend.get("count")) and _average(trend.get("avg")):
                trends.append({"day": day, "count": trend["count"], "avg": trend["avg"]})
        overall = raw.get("overall", {})
        return {**entry, "source_builds": builds, "places": places,
                "trends": sorted(trends, key=lambda row: row["day"])[-7:], "scope": self.scope,
                "detail_count": overall.get("count") if _positive_int(overall.get("count")) else None,
                "related": self.related(identifier), "related_academy": self._related_academy(comp),
                "source_url": comp.get("source_url"), "source_patch": comp.get("source_patch"),
                "source_updated": comp.get("updated_at"), "reference": comp if (academy or custom) else {}}

    def _related_academy(self, comp):
        if self.source != "metatft" or not self.has_academy:
            return None
        # Compare source rosters and first builds before UI role inference.
        units = set(comp.get("units", []))
        primary = comp["builds"][0].get("unit") if comp.get("builds") else None
        best = None
        best_score = None
        for guide in self.academy["comps"]:
            overlap = len(units.intersection(guide.get("units", [])))
            guide_primary = guide["builds"][0].get("unit") if guide.get("builds") else None
            guide_top_carries = {b.get("unit") for b in (guide.get("builds") or [])[:2] if b.get("unit")}
            same_primary = bool(primary and guide_primary == primary)
            in_top_carries = bool(primary and primary in guide_top_carries)
            if not same_primary and overlap < 4:
                continue
            # Roster overlap dominates so an 8/9 shared comp (e.g. Ionic Spark Gwen/Jinx) always beats a 3/9 unrelated comp sharing only build[0].
            carry_bonus = 2 if same_primary else (1 if in_top_carries else 0)
            score = (overlap + carry_bonus, overlap, same_primary, -guide.get("display_order", 9999))
            if best_score is None or score > best_score:
                best_score = score
                zh_name = translate_academy_name(guide, self.catalog, guide_primary)
                best = {"id": str(guide["id"]), "name": zh_name, "english_name": guide["name"],
                        "tier": guide["tier"], "overlap": overlap,
                        "chinese_subtitle": self._subtitle(guide, guide_primary, zh_name)}
        return best

    def related(self, identifier, limit=3):
        source = self._entries[identifier]
        units = {unit["id"] for unit in source["units"]}
        primary = source["primary"]
        eligible = {str(row["comp"]["id"]) for rows in self.rankings.values() for row in rows}
        result = []
        for other_id in eligible - {identifier}:
            other = self._entries[other_id]
            other_units = {unit["id"] for unit in other["units"]}
            overlap = len(units & other_units)
            same_primary = bool(primary and other["primary"] == primary)
            if not same_primary and overlap < 3:
                continue
            result.append({"id": other_id, "name": other["name"], "overlap": overlap,
                           "same_primary": same_primary,
                           "add": [unit["name"] for unit in other["units"] if unit["id"] not in units],
                           "remove": [unit["name"] for unit in source["units"] if unit["id"] not in other_units],
                           "similarity": len(units & other_units) / max(1, len(units | other_units))})
        return sorted(result, key=lambda row: (-row["same_primary"], -row["similarity"], row["id"]))[:limit]
