from __future__ import annotations

import json
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Any

from .data import ASSETS, DATA
from .team_planner import encode_team_code

DEFAULT_MECHANICS_PATH = DATA / "config" / "s19_mechanics.json"
BUNDLED_MECHANICS_PATH = ASSETS / "s19_mechanics.json"
SMEECH_ID = "DA_Smeech19"
SONA_ID = "DA_Sona19"
BARON_ID = "DA_BaronNashor19"
AKALI_KDA_ID = "DA_AkaliKDA19"
AKALI_TD_ID = "DA_Akali_TrueDamage19"
MEL_ID = "DA_Mel19"
ANNIE_ID = "DA_Annie19"
SWAIN_ID = "DA_Swain19"
SMEECH_95_CORE7_IDS = (
    "DA_DrMundo19",
    "DA_Nunu19",
    "DA_Leona19",
    "DA_Vi19",
    "DA_Galio19",
    "DA_Bard19",
    "DA_Jax19",
)
SMEECH_95_BASE5_IDS = (
    "DA_Leona19",
    "DA_Vi19",
    "DA_Galio19",
    "DA_Bard19",
    "DA_Jax19",
)
COLLAB_TRAIT_ID = "DA_Collab19"
KDA_TRAIT_ID = "DA_KDA19"
JAZZ_TRAIT_ID = "DA_Jazz19"
MOSHER_TRAIT_ID = "DA_Mosher19"
STAR_COUNTED_TRAIT_IDS = frozenset({KDA_TRAIT_ID})

# Optional local-test routing from official 40 collab pool IDs to user-authored custom:sona_* comps.
# UI only renders a secondary test button when the corresponding custom comp exists locally.
SONA_TEST_ROUTE_BY_GROUP: dict[int, str] = {
    # 7 Ionic Spark 95 (drop Elise, keep Nunu for Disco synergy)
    14: "custom:sona_ionic7",
    18: "custom:sona_ionic7",
    31: "custom:sona_ionic7",
    37: "custom:sona_ionic7",
    # 7 Pentakill Kayle + Mordekaiser (strictly pools with Gnar or Karthus in Collab)
    4: "custom:sona_pentakill7",
    6: "custom:sona_pentakill7",
    8: "custom:sona_pentakill7",
    12: "custom:sona_pentakill7",
    21: "custom:sona_pentakill7",
    25: "custom:sona_pentakill7",
    28: "custom:sona_pentakill7",
    33: "custom:sona_pentakill7",
    40: "custom:sona_pentakill7",
    # 5 True Damage permanent 95 (pools with Senna)
    1: "custom:sona_truedamage5",
    11: "custom:sona_truedamage5",
    22: "custom:sona_truedamage5",
    29: "custom:sona_truedamage5",
    # Heartsteel 95 (Sona takes Heartsteel Headliner)
    3: "custom:sona_heartsteel95",
    5: "custom:sona_heartsteel95",
    7: "custom:sona_heartsteel95",
    9: "custom:sona_heartsteel95",
    10: "custom:sona_heartsteel95",
    13: "custom:sona_heartsteel95",
    15: "custom:sona_heartsteel95",
    23: "custom:sona_heartsteel95",
    30: "custom:sona_heartsteel95",
    34: "custom:sona_heartsteel95",
    35: "custom:sona_heartsteel95",
    36: "custom:sona_heartsteel95",
    38: "custom:sona_heartsteel95",
    39: "custom:sona_heartsteel95",
    # K/DA Smeech 17 (flexible physical / K/DA fallback pools)
    2: "custom:sona_kda_smeech17",
    16: "custom:sona_kda_smeech17",
    17: "custom:sona_kda_smeech17",
    19: "custom:sona_kda_smeech17",
    20: "custom:sona_kda_smeech17",
    24: "custom:sona_kda_smeech17",
    26: "custom:sona_kda_smeech17",
    27: "custom:sona_kda_smeech17",
    32: "custom:sona_kda_smeech17",
}


def recommended_sona_test_comp_id(group_id: int | None) -> str | None:
    """Return the local custom:sona_* test comp ID mapped to an official collab pool group ID."""
    try:
        gid = int(group_id) if group_id is not None else 0
    except (TypeError, ValueError):
        return None
    return SONA_TEST_ROUTE_BY_GROUP.get(gid)


_MELEE_NON_TANK_IDS = frozenset({
    "DA_Camille19",
    "DA_Kayn19",
    "DA_Qiyana19",
    "DA_Katarina19",
    "DA_Ekko19",
    "DA_Briar19",
    "DA_Olaf19",
    "DA_Viego19",
    "DA_Gwen19",
    "DA_Yasuo19",
    "DA_Yone19",
    "DA_Mordekaiser19",
    "DA_Jax19",
    "DA_Vi19",
    "DA_Sett19",
    "DA_KSante19",
    "DA_DrMundo19",
    "DA_Nunu19",
    "DA_Shyvana19",
    "DA_Leona19",
    "DA_Yorick19",
    "DA_Galio19",
    "DA_Garen19",
    "DA_Braum19",
    "DA_Swain19",
    "DA_Annie19",
    "DA_Amumu19",
    "DA_Tibbers19",
    "DA_Evelynn19",
})

_SONA_ROUTE_PROFILES: dict[str, dict[str, Any]] = {
    "custom:sona_ionic7": {
        "trait": "DA_IonicSpark19",
        "lv6_preferred_front": ("DA_Annie19", "DA_Swain19", "DA_KSante19", "DA_Braum19", "DA_Elise19", "DA_Briar19", "DA_Gragas19", "DA_Taric19", "DA_Lillia19"),
        "lv6_preferred_back": ("DA_Lux19", "DA_Yunara19", "DA_Karthus19", "DA_Ezreal19"),
        "lv8_core": ("DA_Jinx19", "DA_Shyvana19", "DA_Aurora19", "DA_Gwen19", "DA_Leona19", "DA_Annie19", "DA_Elise19", "DA_Briar19"),
        "lv8_note": "8级常用过渡（4-2小D找金克丝+2★希瓦娜，确保2★安妮带1装解提伯斯）｜可主C：金克丝(物理) / 阿萝拉·格温(法装)",
        "carry_items": ["DA_GuinsoosRageblade", "DA_InfinityEdge"],
        "ap_items": ["DA_BlueBuff", "DA_AdaptiveHelm"],
    },
    "custom:sona_pentakill7": {
        "trait": "DA_Pentakill19",
        "lv6_preferred_front": ("DA_Olaf19", "DA_Swain19", "DA_KSante19", "DA_Braum19", "DA_Galio19", "DA_Gragas19", "DA_Lillia19"),
        "lv6_preferred_back": ("DA_Karthus19", "DA_Gnar19", "DA_Lux19"),
        "lv8_core": ("DA_Kayle19", "DA_Yorick19", "DA_Mordekaiser19", "DA_Viego19", "DA_Olaf19", "DA_Karthus19", "DA_Gnar19", "DA_Swain19"),
        "lv8_note": "8级常用过渡（4-1/4-2小D凑9星级解莫德凯撒并稳血，低费2★五杀别乱卖）｜可主C：凯尔·莫德凯撒(羊刀/战士) / 2★卡尔萨斯(法装)",
        "carry_items": ["DA_GuinsoosRageblade", "DA_TitansResolve"],
        "ap_items": ["DA_JeweledGauntlet", "DA_AdaptiveHelm"],
    },
    "custom:sona_truedamage5": {
        "trait": "DA_TrueDamage19",
        "lv6_preferred_front": ("DA_Ekko19", "DA_KSante19", "DA_Swain19", "DA_Braum19", "DA_Kennen19", "DA_Qiyana19", "DA_Taric19", "DA_Nasus19"),
        "lv6_preferred_back": ("DA_Senna19", "DA_Lux19", "DA_Karthus19", "DA_Ezreal19"),
        "lv8_core": ("DA_Senna19", "DA_Ekko19", "DA_Yasuo19", "DA_Kennen19", "DA_Qiyana19", "DA_Leona19", "DA_Mel19", "DA_KSante19"),
        "lv8_note": "8级常用过渡（解锁亚索开5真伤；血健康少D上9，血低小D2★艾克/蕾欧娜）｜可主C：2★赛娜·亚索(物理) / 梅尔(法装过渡)",
        "carry_items": ["DA_InfinityEdge", "DA_LastWhisper"],
        "ap_items": ["DA_BlueBuff", "DA_AdaptiveHelm"],
    },
    "custom:sona_heartsteel95": {
        "trait": "DA_Heartsteel19",
        "lv6_preferred_front": ("DA_KSante19", "DA_Swain19", "DA_Galio19", "DA_Braum19", "DA_Sett19", "DA_Annie19", "DA_Illaoi19", "DA_Renekton19"),
        "lv6_preferred_back": ("DA_Karthus19", "DA_Lux19", "DA_Ezreal19", "DA_Gnar19", "DA_Yunara19"),
        "lv8_core": ("DA_Yone19", "DA_Garen19", "DA_Sett19", "DA_KSante19", "DA_Leona19", "DA_DrMundo19", "DA_Nunu19", "DA_Mel19"),
        "lv8_core_ap": ("DA_Mel19", "DA_Garen19", "DA_Sett19", "DA_KSante19", "DA_Leona19", "DA_DrMundo19", "DA_Nunu19", "DA_TwistedFate19"),
        "lv8_note": "8级常用速9过渡（血健康少D直冲9，血低小D2★前排+任意2★4费C锁血）｜可主C：永恩(物理/战士) / 梅尔·阿狸·卡牌(法装)",
        "carry_items": ["DA_GuinsoosRageblade", "DA_JeweledGauntlet"],
        "ap_items": ["DA_AdaptiveHelm", "DA_BlueBuff"],
    },
    "custom:sona_kda_smeech17": {
        "trait": "DA_KDA19",
        "lv6_preferred_front": ("DA_Tibbers19", "DA_KSante19", "DA_Swain19", "DA_Galio19", "DA_Braum19", "DA_Olaf19", "DA_Annie19", "DA_Lillia19", "DA_Gragas19"),
        "lv6_preferred_back": ("DA_Karthus19", "DA_Lux19", "DA_Ezreal19", "DA_Yunara19", "DA_Gnar19"),
        "lv8_core": ("DA_Jinx19", "DA_Leona19", "DA_Galio19", "DA_Jax19", "DA_Annie19", "DA_Bard19", "DA_Mel19", "DA_Vi19"),
        "lv8_core_ap": ("DA_Mel19", "DA_Leona19", "DA_Galio19", "DA_Jax19", "DA_Annie19", "DA_Bard19", "DA_Vi19", "DA_Swain19"),
        "lv8_note": "8级留安妮+梅尔/巴德/贾克斯备战9级解史密奇；血低小D2★前排+4费C稳血｜可主C：2★合奏C·金克丝·永恩(物理) / 梅尔·阿狸(法装)",
        "carry_items": ["DA_GuinsoosRageblade", "DA_InfinityEdge"],
        "ap_items": ["DA_BlueBuff", "DA_AdaptiveHelm"],
    },
}

_LV6_TOP_COUPLERS = frozenset({
    "DA_Tibbers19", "DA_KSante19", "DA_Swain19", "DA_Galio19", "DA_Braum19",
    "DA_Ekko19", "DA_Annie19", "DA_Olaf19", "DA_Renekton19", "DA_Illaoi19",
    "DA_Gragas19", "DA_Nasus19", "DA_Sett19", "DA_Taric19", "DA_Lillia19",
})
_LV6_FLEX_AP_CARRIES = ("DA_Karthus19", "DA_Lux19", "DA_Zoe19", "DA_Syndra19")
_LV6_ALL_AP_CARRIES = frozenset((*_LV6_FLEX_AP_CARRIES, "DA_RenataGlasc19", "DA_Malzahar19", "DA_Seraphine19_Indie", "DA_Bard19", "DA_Mel19", "DA_19_Ahri"))
_LV6_FLEX_AD_CARRIES = ("DA_Gnar19", "DA_Yunara19", "DA_Ezreal19", "DA_Draven19", "DA_Senna19")
_LV6_POOL_CARRIES = frozenset({
    "DA_Ezreal19", "DA_Gnar19", "DA_Yunara19", "DA_Karthus19", "DA_Lux19",
    "DA_Senna19", "DA_Draven19", "DA_Zoe19", "DA_Bard19", "DA_Varus19",
})


def sona_route_lv8_note(route_id: str | None) -> str | None:
    profile = _SONA_ROUTE_PROFILES.get(str(route_id or ""))
    return str(profile["lv8_note"]) if (profile and profile.get("lv8_note")) else None


def _is_frontline_unit(uid: str, champs_meta: dict[str, Any]) -> bool:
    if uid in _MELEE_NON_TANK_IDS:
        return True
    tr = set((champs_meta.get(uid) or {}).get("traits") or ())
    return bool(tr & {"DA_Bodyguard19", "DA_Juggernaut19", "DA_Frontman19"})


def _short_trait_label(trait_name: str) -> str:
    s = str(trait_name or "").strip()
    short_map = {
        "五杀乐队": "五杀",
        "离子火花": "离子",
        "真实伤害": "真伤",
        "摇滚恶魔": "摇滚",
        "大触打击乐": "大触",
        "花式射手": "花射",
        "迅击鼓手": "迅击",
        "音乐制作人": "制作人",
        "心之钢": "心钢",
        "电子舞曲": "舞曲",
    }
    return short_map.get(s, s[:4])


def build_sona_route_lv68_boards(
    route_id: str,
    collab_units: list[str] | None,
    *,
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build match-specific Lv6 (3 Collab + 2 coupled optimal slots w/ trait notes + 2 flex recommendations)
    and Lv8 (common 95/vertical transition board with [Carry, Tank] first + viable-carry note)."""
    profile = _SONA_ROUTE_PROFILES.get(str(route_id or ""))
    if not profile:
        return None
    mech = mechanics or load_s19_mechanics()
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    pool_units = list(dict.fromkeys(u for u in (collab_units or []) if u in champs_meta and u != SONA_ID))
    if len(pool_units) < 3:
        return None

    target_trait = profile["trait"]
    tank_traits = {"DA_Bodyguard19", "DA_Juggernaut19", "DA_Frontman19"}

    # --- 1) Pick 3 accessible buyable (<=3 cost, non-unlock; fallback <=4 cost) Collab units: prefer 2 frontline + 1 backline carry ---
    buyable_pool = [u for u in pool_units if not (champs_meta[u] or {}).get("unlock")]
    low_pool = [u for u in buyable_pool if int((champs_meta[u] or {}).get("cost") or 1) <= 3]
    if len(low_pool) < 3:
        low_pool = [u for u in buyable_pool if int((champs_meta[u] or {}).get("cost") or 1) <= 4]
    if len(low_pool) < 3:
        low_pool = [u for u in pool_units if int((champs_meta[u] or {}).get("cost") or 1) <= 4]

    def _lv6_collab_score(uid: str) -> tuple[int, int, int]:
        c = champs_meta[uid]
        cost = int(c.get("cost") or 1)
        tr = set(c.get("traits") or ())
        sc = 0
        if target_trait in tr:
            sc += 42
        if _is_frontline_unit(uid, champs_meta):
            sc += 28 if (tr & tank_traits) else 16
        if uid in _LV6_POOL_CARRIES:
            sc += 24
        if uid == "DA_Malzahar19":
            sc -= 20  # Prefer Ezreal / frontline over fragile 3-cost Malzahar
        if cost <= 2:
            sc += 10
        return (sc, -cost, 1 if uid in profile["lv6_preferred_front"] or uid in profile["lv6_preferred_back"] else 0)

    front_low = sorted([u for u in low_pool if _is_frontline_unit(u, champs_meta)], key=_lv6_collab_score, reverse=True)
    back_low = sorted([u for u in low_pool if not _is_frontline_unit(u, champs_meta)], key=_lv6_collab_score, reverse=True)

    # 39/40 pools naturally yield 2 frontline + 1 backline; lone #13 yields 1 frontline + 2 backline.
    lv6_collab: list[str] = []
    if len(front_low) >= 2 and len(back_low) >= 1:
        lv6_collab = [front_low[0], front_low[1], back_low[0]]
    else:
        lv6_collab = (front_low + back_low)[:3]

    # --- 2) Pick 2 optimal coupling units (<=3 cost; gate unlockable Tibbers to Annie/Ionic boards) ---
    allow_tibbers = (
        route_id == "custom:sona_ionic7"
        or "DA_Annie19" in lv6_collab
        or any("DA_IonicSpark19" in (champs_meta[u].get("traits") or ()) for u in lv6_collab)
    )
    lv6_cands = [
        cid for cid, c in champs_meta.items()
        if cid not in (SONA_ID, SMEECH_ID)
        and cid not in lv6_collab
        and (not c.get("unlock") or (cid == "DA_Tibbers19" and allow_tibbers))
        and 1 <= int(c.get("cost") or 1) <= 3
    ]
    front_anchors = [u for u in lv6_collab if _is_frontline_unit(u, champs_meta)]

    def _pick_coupler(current_board: list[str], anchor_uid: str | None) -> tuple[str, str] | None:
        cur_ev = evaluate_board_traits(current_board, collab_units=pool_units, mechanics=mech)
        cur_counts = cur_ev["counts"]
        cur_active = {t["id"] for t in cur_ev["non_unique_active"]}
        anchor_tr = set((champs_meta.get(anchor_uid) or {}).get("traits") or ()) if anchor_uid else set()
        anchor_tank_tr = anchor_tr & tank_traits
        anchor_non_tank = {t for t in anchor_tr if t != COLLAB_TRAIT_ID and not (traits_meta.get(t) or {}).get("is_unique")} - tank_traits
        cur_3cost_front = sum(
            1 for u in current_board
            if _is_frontline_unit(u, champs_meta) and int((champs_meta.get(u) or {}).get("cost") or 1) >= 3
        )
        cur_non_collab_3cost = sum(
            1 for u in current_board
            if u not in lv6_collab and int((champs_meta.get(u) or {}).get("cost") or 1) >= 3
        )

        best_u = None
        best_sc = -99999
        best_note = "前排"
        for cid in lv6_cands:
            if cid in current_board:
                continue
            # Coupling slots MUST be genuine tank-trait frontliners (护卫/主宰/主唱), never fragile backliners or 1-cost assassins!
            if not (set((champs_meta.get(cid) or {}).get("traits") or ()) & tank_traits):
                continue
            c = champs_meta[cid]
            cost = int(c.get("cost") or 1)
            tr = set(_resolve_unit_traits(cid, champs_meta, set(pool_units)))
            sc = 0
            coupled_tids: list[str] = []

            # Primary reward: couple with the anchor frontline's tank trait (护卫/主宰/主唱)
            for tid in (tr & anchor_tank_tr):
                tm = traits_meta.get(tid) or {}
                min_u = int(tm.get("min_units") or 2)
                if tid not in cur_active and cur_counts.get(tid, 0) + 1 >= min_u:
                    sc += 90
                    coupled_tids.append(tid)
            # If anchor is a melee fighter without a tank trait (e.g. Camille/Kayn/Qiyana/Katarina),
            # reward frontline couplers sharing its origin/combat trait (e.g. Olaf/Swain for Rocker/Pentakill) OR activating a tank trait!
            if not anchor_tank_tr:
                for tid in (tr & anchor_non_tank):
                    tm = traits_meta.get(tid) or {}
                    min_u = int(tm.get("min_units") or 2)
                    cur_c = cur_counts.get(tid, 0)
                    if tid not in cur_active and cur_c + 1 >= min_u:
                        sc += 78
                        coupled_tids.append(tid)
                    elif cur_c + 1 == min_u - 1:
                        sc += 48  # e.g. Camille + Swain/Olaf sets up 2/3 Rocker or 2/3 Pentakill for flex slot!
                        coupled_tids.append(tid)

            # Secondary trait synergy with rest of board
            for tid in tr:
                if tid == COLLAB_TRAIT_ID or tid in coupled_tids:
                    continue
                tm = traits_meta.get(tid) or {}
                if not tm.get("counts_for_smeech"):
                    continue
                min_u = int(tm.get("min_units") or 2)
                cur_c = cur_counts.get(tid, 0)
                if tid in tank_traits and tid not in cur_active and cur_c + 1 >= min_u:
                    sc += 62
                    coupled_tids.append(tid)
                elif tid == target_trait:
                    if target_trait == "DA_TrueDamage19" and tid not in cur_active:
                        # True Damage route MUST activate 3 True Damage by Lv6 (e.g. Senna + Ekko + Kennen)!
                        sc += 165 if (cur_c + 1 >= min_u) else 155
                    else:
                        sc += 44 if (cur_c + 1 >= min_u and tid not in cur_active) else 26
                    if tid not in coupled_tids and cur_c >= 1:
                        coupled_tids.append(tid)
                elif tid not in cur_active and cur_c + 1 >= min_u:
                    sc += 34 if min_u >= 2 else 14
                    if min_u >= 2:
                        coupled_tids.append(tid)
                elif cur_c + 1 == min_u - 1 and tid in tank_traits:
                    sc += 18
                elif cur_c >= 1 and cur_c + 1 == min_u - 1:
                    sc += 32  # Reward 2/3 vertical synergy setup (e.g. Tibbers + Lux -> 2/3 Ionic Spark, Annie unlocks 3 Ionic)
            if cid == "DA_Tibbers19" and "DA_Bodyguard19" in coupled_tids:
                sc += 18  # Tibbers is the premier 3-cost Bodyguard frontline tank on Ionic/Annie boards

            if cid in _LV6_TOP_COUPLERS:
                sc += 12 if cost <= 2 else 10
            if cid in profile["lv6_preferred_front"]:
                sc += 18 - min(12, 2 * profile["lv6_preferred_front"].index(cid))
            # Stage 3-2~3-5 natural star curve: favor 2-star-friendly 1-2 cost tanks once the board already has a 3-cost tank
            if cost <= 2:
                sc += 8
            elif cost == 3:
                sc += 2
                if cur_non_collab_3cost >= 1 or cur_3cost_front >= 2:
                    sc -= 20  # Avoid stacking dual 1-star 3-cost tanks at Lv6 (except mandatory 3 TrueDamage)

            if sc > best_sc:
                best_sc = sc
                best_u = cid
                # Pick concise trait label for the badge under this coupling slot
                picked_tid = next((t for t in coupled_tids if t in tank_traits), None) or (
                    coupled_tids[0] if coupled_tids else next((t for t in tr if t in tank_traits), None)
                )
                if picked_tid and picked_tid in traits_meta:
                    best_note = _short_trait_label(traits_meta[picked_tid]["name"])
                else:
                    best_note = "前排"
        return (best_u, best_note) if best_u else None

    lv6_board = list(lv6_collab)
    coupling_notes: dict[str, str] = {}
    anchor_pair = [
        front_anchors[0] if len(front_anchors) >= 1 else None,
        front_anchors[1] if len(front_anchors) >= 2 else None,
    ]
    for anchor_u in anchor_pair:
        picked = _pick_coupler(lv6_board, anchor_u)
        if picked:
            cu, cnote = picked
            lv6_board.append(cu)
            coupling_notes[cu] = cnote

    # --- 3) Pick 2 recommended flex-slot candidates (6th unit: prioritize 2nd frontline trait if 5-core only has <=1!) ---
    base5_ev = evaluate_board_traits(lv6_board, collab_units=pool_units, mechanics=mech)
    base5_counts = base5_ev["counts"]
    base5_active = {t["id"] for t in base5_ev["non_unique_active"]}
    active_tank_count = len(base5_active & tank_traits)
    needs_second_tank_trait = active_tank_count < 2
    has_ap_in_5 = any(u in _LV6_FLEX_AP_CARRIES or u == "DA_Mel19" for u in lv6_board)
    has_ad_in_5 = any(u in _LV6_FLEX_AD_CARRIES for u in lv6_board)

    _high_3piece = frozenset({"DA_DemonVision19", "DA_TrueDamage19", "DA_Pentakill19", "DA_IonicSpark19"})

    def _flex_score(cid: str, *, prefer_kind: str | None = None) -> int:
        c = champs_meta[cid]
        tr = set(_resolve_unit_traits(cid, champs_meta, set(pool_units)))
        sc = 0
        activates_new_tank = False
        completes_high_3 = False
        for tid in tr:
            if tid == COLLAB_TRAIT_ID:
                continue
            tm = traits_meta.get(tid) or {}
            if not tm.get("counts_for_smeech"):
                continue
            min_u = int(tm.get("min_units") or 2)
            cur_c = base5_counts.get(tid, 0)
            if tid not in base5_active and cur_c + 1 >= min_u:
                if tid in _high_3piece:
                    completes_high_3 = True
                    sc += 155 if tid == target_trait else 140
                elif tid in tank_traits:
                    activates_new_tank = True
                    sc += 115 if needs_second_tank_trait else 48
                elif tid == target_trait:
                    sc += 72
                elif min_u >= 3:
                    sc += 64
                elif min_u == 2:
                    sc += 36  # e.g. 2 Mage, 2 Genius
                else:
                    sc += 12
        if cid in profile["lv6_preferred_back"] and not needs_second_tank_trait:
            sc += 26 - min(15, 4 * profile["lv6_preferred_back"].index(cid))
        if cid in _LV6_TOP_COUPLERS:
            sc += 14
        if prefer_kind == "tank_or_vertical":
            if completes_high_3 and (tr & tank_traits):
                sc += 65  # Premier: frontline unit completing 3 Rocker / 3 TrueDamage / 3 Ionic / 3 Pentakill!
            elif completes_high_3:
                sc += 45
            elif activates_new_tank:
                sc += 55
            elif tr & tank_traits:
                sc += 18
            else:
                sc -= 40
        elif prefer_kind == "tank_trait":
            if activates_new_tank:
                sc += 60
            elif completes_high_3 and (tr & tank_traits):
                sc += 45
            elif tr & tank_traits:
                sc += 18
            else:
                sc -= 40
        elif prefer_kind == "ap":
            sc += 35 if cid in _LV6_FLEX_AP_CARRIES else -20
        elif prefer_kind == "ad":
            sc += 35 if cid in _LV6_FLEX_AD_CARRIES else -20
        elif prefer_kind == "front":
            sc += 24 if _is_frontline_unit(cid, champs_meta) else -10
        return sc

    flex_cands = [u for u in lv6_cands if u not in lv6_board]
    flex_picks: list[str] = []
    if flex_cands:
        if needs_second_tank_trait:
            # Flex #1: prefer 3-piece vertical finisher (3 Rocker / 3 TrueDamage / 3 Ionic / 3 Pentakill) or 2nd tank trait;
            # Flex #2: strictly prefer 2nd frontline tank trait so player has both vertical & double-frontline options!
            f1 = max(flex_cands, key=lambda u: (_flex_score(u, prefer_kind="tank_or_vertical"), int(champs_meta[u].get("cost") or 1)))
            flex_picks.append(f1)
            rem_flex = [u for u in flex_cands if u != f1]
            if rem_flex:
                f2 = max(rem_flex, key=lambda u: (_flex_score(u, prefer_kind="tank_trait"), int(champs_meta[u].get("cost") or 1)))
                flex_picks.append(f2)
        else:
            # Dual-frontline-trait pools: Flex #1 best synergy/route carry; Flex #2 opposite-damage carry or extra tank
            f1 = max(flex_cands, key=lambda u: (_flex_score(u), int(champs_meta[u].get("cost") or 1)))
            flex_picks.append(f1)
            rem_flex = [u for u in flex_cands if u != f1]
            if rem_flex:
                if f1 in _LV6_FLEX_AP_CARRIES:
                    pkind = "ad" if not has_ad_in_5 else "front"
                elif f1 in _LV6_FLEX_AD_CARRIES:
                    pkind = "ap" if not has_ap_in_5 else "front"
                else:
                    pkind = "ap" if not has_ap_in_5 else ("ad" if not has_ad_in_5 else "front")
                f2 = max(rem_flex, key=lambda u: (_flex_score(u, prefer_kind=pkind), int(champs_meta[u].get("cost") or 1)))
                flex_picks.append(f2)

    flex_names = [champs_meta[u]["name"] for u in flex_picks if u in champs_meta]
    flex_rec_txt = " / ".join(flex_names) if flex_names else "任意2★高质卡"
    if needs_second_tank_trait:
        lv6_flex_line = f"自由位（推荐：{flex_rec_txt} · 优先补第2前排羁绊）：可自由选择任意合适的卡，主C装备不对可在此放打工主C"
    else:
        lv6_flex_line = f"自由位（推荐：{flex_rec_txt}）：可自由选择任意合适的卡，如果主C装备不对可以在这里放打工主C"

    # --- 4) Lv8 board: use the route's proven common Lv8 transition directly with [Carry, Tank] in slots 0-1 ---
    lv6_front = [u for u in lv6_board if _is_frontline_unit(u, champs_meta)]
    lv6_back = [u for u in lv6_board if u not in lv6_front]
    lv6_front.sort(key=lambda u: (
        1 if (set(champs_meta[u].get("traits") or ()) & tank_traits) else 0,
        int(champs_meta[u].get("cost") or 1),
    ), reverse=True)
    lv6_tank = lv6_front[0] if lv6_front else None
    lv6_carry = next((u for u in lv6_collab if u in lv6_back), lv6_back[0] if lv6_back else None)
    lv6_carry_type = "ap" if lv6_carry in _LV6_ALL_AP_CARRIES else "ad"

    lv8_src = (
        profile["lv8_core_ap"]
        if (lv6_carry_type == "ap" and profile.get("lv8_core_ap"))
        else profile["lv8_core"]
    )
    lv8_board = [u for u in lv8_src if u in champs_meta][:8]
    lv8_note = str(profile.get("lv8_note") or "")

    # --- 5) Build formatted Lv6 (5 fixed slots + coupling trait notes) & Lv8 ([主C, 主T] first) rows ---
    early_rows: list[dict[str, Any]] = []
    for uid in lv6_board:
        items: list[str] = []
        if uid == lv6_tank:
            items = ["DA_GargoyleStoneplate", "DA_WarmogsArmor"]
        elif uid == lv6_carry:
            items = list(profile["ap_items"] if uid in _LV6_ALL_AP_CARRIES else profile["carry_items"])
        row: dict[str, Any] = {
            "id": uid,
            "stars": 2,
            "items": items,
            "board_index": None,
        }
        if uid in coupling_notes:
            row["slot_note"] = coupling_notes[uid]
        early_rows.append(row)

    mid_rows: list[dict[str, Any]] = []
    for idx, uid in enumerate(lv8_board):
        items = []
        slot_note = None
        if idx == 0:
            items = list(profile["ap_items"] if (lv6_carry_type == "ap" and profile.get("lv8_core_ap")) else profile["carry_items"])
            slot_note = "主C"
        elif idx == 1:
            items = ["DA_GargoyleStoneplate", "DA_WarmogsArmor"]
            slot_note = "主T"
        row = {
            "id": uid,
            "stars": 2,
            "items": items,
            "board_index": None,
        }
        if slot_note:
            row["slot_note"] = slot_note
        mid_rows.append(row)

    flex_rows = [{"id": u, "stars": 2, "items": [], "board_index": None} for u in flex_picks]

    return {
        "early_units": early_rows,
        "mid_units": mid_rows,
        "flex_units": flex_rows,
        "lv6_collab": lv6_collab,
        "lv6_carry_id": lv6_carry,
        "lv6_carry_type": lv6_carry_type,
        "lv6_flex_line": lv6_flex_line,
        "lv8_note": lv8_note,
        "lv8_collab": [],
    }


def champion_slot_cost(unit_id: str) -> int:
    """Return S19 board population cost: Baron takes 2 slots, Sona takes 0, others take 1."""
    if unit_id == BARON_ID:
        return 2
    if unit_id == SONA_ID:
        return 0
    return 1


def has_akali_conflict(unit_id: str, existing_units: set[str] | list[str]) -> bool:
    """Return True if unit_id conflicts with the opposite S19 Akali form already on board."""
    if unit_id == AKALI_KDA_ID:
        return AKALI_TD_ID in existing_units
    if unit_id == AKALI_TD_ID:
        return AKALI_KDA_ID in existing_units
    return False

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
    unit_stars: dict[str, int] | None = None,
) -> dict[str, Any]:
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}

    unique_units = list(dict.fromkeys(u for u in board_units if u in champs_meta))
    collab_set = {u for u in (collab_units or []) if u in champs_meta}
    collab_set.add(SONA_ID)
    stars_map = unit_stars or {}

    counts: dict[str, int] = {}
    for uid in unique_units:
        raw_star = stars_map.get(uid, 1)
        star = max(1, min(3, int(raw_star))) if isinstance(raw_star, (int, float)) else 1
        for tid in _resolve_unit_traits(uid, champs_meta, collab_set):
            if tid in traits_meta:
                inc = star if tid in STAR_COUNTED_TRAIT_IDS else 1
                counts[tid] = counts.get(tid, 0) + inc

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
    used_slots = sum(champion_slot_cost(u) for u in unique_units)
    return {
        "units": unique_units,
        "used_slots": used_slots,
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


def compute_comp_smeech_helpers(roster_ids, *, mechanics=None, max_add=2):
    """Return minimal additions as groups of champion IDs, or needed=None if none qualify."""
    roster = tuple(sorted(set(roster_ids) - {SMEECH_ID}))
    if mechanics is None:
        needed, options = _cached_comp_smeech_helpers(roster, max_add)
    else:
        needed, options = _comp_smeech_helpers(roster, max_add, mechanics)
    return {"needed": needed, "options": list(options)}


@lru_cache(maxsize=256)
def _cached_comp_smeech_helpers(roster, max_add):
    return _comp_smeech_helpers(roster, max_add, load_s19_mechanics())


def _comp_smeech_helpers(roster, max_add, mechanics):
    base = evaluate_board_traits(list(roster), mechanics=mechanics)
    if base["smeech_ready"]:
        return 0, ()
    if max_add < 1:
        return None, ()
    traits = mechanics["traits"]
    pool = _candidate_pool_for_smeech(set(roster) | {SONA_ID}, mechanics["champions"], traits, set())
    # A pair can activate a trait missing two copies only if both cards supply it.
    missing = {tid: meta["min_units"] - base["counts"].get(tid, 0)
               for tid, meta in traits.items() if meta.get("counts_for_smeech") and not meta.get("is_unique")}
    candidates = {}
    for card in pool:
        uid = card["id"]
        if card["cost"] > 5 or has_akali_conflict(uid, roster):
            continue
        one = {t for t in card["nu_traits"] if missing.get(t) == 1}
        two = {t for t in card["nu_traits"] if missing.get(t) == 2}
        if one or two:
            candidates[uid] = (card["cost"], one, two)
    target = base["missing_count"]
    singles = sorted((-len(one), cost, uid) for uid, (cost, one, _) in candidates.items()
                     if len(one) >= target)
    if singles:
        return 1, tuple((uid,) for _, _, uid in singles)
    if max_add < 2:
        return None, ()
    pairs = []
    for a, b in combinations(sorted(candidates), 2):
        cost_a, one_a, two_a = candidates[a]
        cost_b, one_b, two_b = candidates[b]
        if not has_akali_conflict(a, [b]) and len(one_a | one_b) + len(two_a & two_b) >= target:
            pairs.append((cost_a + cost_b, a, b))
    if pairs:
        return 2, tuple((a, b) for _, a, b in sorted(pairs)[:3])
    return None, ()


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
    protect_units: list[str] | None = None,
    unit_stars: dict[str, int] | None = None,
    include_plus_one: bool = False,
    shop_units: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Compute minimal board adjustments at Level 9 to reach 9 active non-unique traits for Smeech.

    When ``include_plus_one=True``, retains multiple diverse solutions whose required new-unit count
    (``add_count``) is either the minimum possible ``min_add`` OR ``min_add + 1`` (pruning redundant
    supersets of smaller solutions), prioritizing solutions whose units are already in ``shop_units``.
    """
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    collab_set = {u for u in (collab_units or []) if u in champs_meta}
    collab_set.add(SONA_ID)
    protected_set = {u for u in (protect_units or []) if u in champs_meta}
    shop_set = {str(u) for u in (shop_units or ()) if u}

    # Unlocking Smeech happens BEFORE Smeech is on board; strip Smeech if passed in.
    had_smeech = SMEECH_ID in board_units
    clean_board = list(dict.fromkeys(u for u in board_units if u in champs_meta and u != SMEECH_ID))

    base_eval = evaluate_board_traits(
        clean_board, emblems=emblems, collab_units=collab_units, mechanics=mech, unit_stars=unit_stars
    )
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
    free_slots = max(0, target_slots - int(base_eval.get("used_slots", len(clean_board))))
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
        # Respect S19 Akali dual-form mutual exclusion and Baron(2)/Sona(0) slot costs.
        if AKALI_KDA_ID in trial_board and AKALI_TD_ID in trial_board:
            return False
        if sum(champion_slot_cost(u) for u in trial_board) > target_slots:
            return False
        ev = evaluate_board_traits(
            trial_board, emblems=emblems, collab_units=collab_units, mechanics=mech, unit_stars=unit_stars
        )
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
        sub_ev = evaluate_board_traits(
            sub_board, emblems=emblems, collab_units=collab_units, mechanics=mech, unit_stars=unit_stars
        )
        sub_counts = sub_ev["counts"]
        sub_set = set(sub_board)
        scored = []
        for card in pool:
            if card["id"] in sub_set or has_akali_conflict(card["id"], sub_set):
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
    p1_min_k: int | None = None
    if free_slots >= 1:
        top_cands = _rank_candidates_for(clean_board, top_k=30)
        for k in range(1, min(free_slots, 3) + 1):
            if p1_min_k is not None and k > (p1_min_k + 1 if include_plus_one else p1_min_k):
                break
            limit_cands = top_cands[: (30 if k == 1 else (18 if k == 2 else 12))]
            found_k = False
            for comb in combinations(limit_cands, k):
                if _try_record([], [c["id"] for c in comb]):
                    found_k = True
            if found_k and p1_min_k is None:
                p1_min_k = k
            if not include_plus_one and len(solutions) >= max_solutions * 3:
                break

    def _has_plus_one_coverage() -> bool:
        if not solutions:
            return False
        cur_min = min(s["add_count"] for s in solutions)
        plus_one_cnt = sum(1 for s in solutions if s["add_count"] == cur_min + 1)
        return len(solutions) >= max_solutions * 2 and plus_one_cnt >= 2

    # Phase 2: 1 drop + (1 to min(2, free_slots + 1)) additions
    need_p2 = (len(solutions) < max_solutions) or (include_plus_one and not _has_plus_one_coverage())
    if need_p2:
        # Sort board units: non-protected first, then fewest active non-unique traits lost, then lowest cost
        drop_order: list[tuple[int, int, int, str]] = []
        for uid in clean_board:
            rem = [u for u in clean_board if u != uid]
            rem_ev = evaluate_board_traits(
                rem, emblems=emblems, collab_units=collab_units, mechanics=mech, unit_stars=unit_stars
            )
            lost = base_eval["smeech_count"] - rem_ev["smeech_count"]
            is_prot = 1 if uid in protected_set else 0
            drop_order.append((is_prot, lost, int(champs_meta[uid]["cost"]), uid))
        drop_order.sort()

        cur_min_before_p2 = min((s["add_count"] for s in solutions), default=None)
        non_prot_drops = [x for x in drop_order if x[0] == 0]
        ordered_p2 = non_prot_drops[:6] if non_prot_drops else drop_order[:6]
        for _, _, _, drop_uid in ordered_p2:
            rem = [u for u in clean_board if u != drop_uid]
            avail_slots = target_slots - sum(champion_slot_cost(u) for u in rem)
            max_k = min(avail_slots, 2)
            if cur_min_before_p2 is not None and include_plus_one:
                max_k = min(max_k, cur_min_before_p2 + 1)
            top_cands = _rank_candidates_for(rem, top_k=24)
            # Try adding 1 card first, then 2 cards if slots allow
            for k in range(1, max_k + 1):
                limit_cands = top_cands[: (26 if k == 1 else 22)]
                for comb in combinations(limit_cands, k):
                    _try_record([drop_uid], [c["id"] for c in comb])
            if (not include_plus_one and len(solutions) >= max_solutions * 3) or (
                include_plus_one and _has_plus_one_coverage()
            ):
                break

    # Phase 3: 2 drops + up to 3 additions (filling all 9 slots for tight 8-unit boards)
    cur_min_before_p3 = min((s["add_count"] for s in solutions), default=None)
    need_p3 = (
        len(clean_board) >= 2
        and (
            len(solutions) < max_solutions
            or (include_plus_one and not _has_plus_one_coverage() and (cur_min_before_p3 is None or cur_min_before_p3 >= 2))
        )
    )
    if need_p3:
        drop_scores = []
        for uid in clean_board:
            rem = [u for u in clean_board if u != uid]
            rem_ev = evaluate_board_traits(
                rem, emblems=emblems, collab_units=collab_units, mechanics=mech, unit_stars=unit_stars
            )
            is_prot = 1 if uid in protected_set else 0
            drop_scores.append((is_prot, base_eval["smeech_count"] - rem_ev["smeech_count"], int(champs_meta[uid]["cost"]), uid))
        drop_scores.sort()
        non_prot_p3 = [x[3] for x in drop_scores if x[0] == 0]
        candidate_drops = non_prot_p3[:5] if len(non_prot_p3) >= 2 else [x[3] for x in drop_scores[:5]]
        for d1, d2 in combinations(candidate_drops, 2):
            rem = [u for u in clean_board if u not in (d1, d2)]
            avail_slots = min(3, target_slots - sum(champion_slot_cost(u) for u in rem))
            if cur_min_before_p3 is not None and include_plus_one:
                avail_slots = min(avail_slots, cur_min_before_p3 + 1)
            top_cands = _rank_candidates_for(rem, top_k=16)
            for k in range(2, avail_slots + 1):
                lim = top_cands[: (14 if k == 2 else 11)]
                for comb in combinations(lim, k):
                    _try_record([d1, d2], [c["id"] for c in comb])
            if len(solutions) >= max_solutions * 2:
                break

    min_add_count = min((s["add_count"] for s in solutions), default=None)
    if include_plus_one and min_add_count is not None:
        # Strictly keep ONLY solutions needing `min_add_count` or `min_add_count + 1` new units,
        # and prune redundant supersets (e.g. a 2-unit combo that just adds a filler onto a valid 1-unit combo).
        filtered = [s for s in solutions if s["add_count"] <= min_add_count + 1]
        min_sets = [
            (frozenset(s["drop_units"]), frozenset(s["add_units"]))
            for s in filtered
            if s["add_count"] == min_add_count
        ]
        pruned: list[dict[str, Any]] = []
        for s in filtered:
            if s["add_count"] > min_add_count:
                s_drops = frozenset(s["drop_units"])
                s_adds = frozenset(s["add_units"])
                if any(m_drops <= s_drops and m_adds < s_adds for m_drops, m_adds in min_sets):
                    continue
            pruned.append(s)
        solutions = pruned

    for s in solutions:
        s["shop_hits"] = sum(1 for u in s["add_units"] if u in shop_set)
        s["is_min_count"] = bool(min_add_count is not None and s["add_count"] == min_add_count)

    # Deduplicate by similar add sets & sort: avoid dropping protected -> fewest adds (when include_plus_one) / fewest swaps -> shop hits -> lowest gold -> most traits
    if include_plus_one:
        solutions.sort(key=lambda s: (
            sum(1 for u in s["drop_units"] if u in protected_set),
            s["add_count"],
            s["swap_count"],
            -s["shop_hits"],
            s["gold_cost"],
            -s["total_non_unique"],
        ))
    else:
        solutions.sort(key=lambda s: (
            sum(1 for u in s["drop_units"] if u in protected_set),
            s["swap_count"],
            s["add_count"],
            -s["shop_hits"],
            s["gold_cost"],
            -s["total_non_unique"],
        ))

    # Keep diverse solutions across both `min_add` and `min_add + 1` tiers when include_plus_one=True.
    diverse: list[dict[str, Any]] = []
    seen_add_sets: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    seen_trait_sigs: set[tuple[int, int, tuple[str, ...]]] = set()
    if include_plus_one and min_add_count is not None:
        min_tier = [s for s in solutions if s["add_count"] == min_add_count]
        plus1_tier = [s for s in solutions if s["add_count"] == min_add_count + 1]
        min_quota = max_solutions if not plus1_tier else max(2, max_solutions - min(2, len(plus1_tier)))

        def _pick_from(bucket: list[dict[str, Any]], cap: int) -> None:
            taken = 0
            for sol in bucket:
                if taken >= cap or len(diverse) >= max_solutions:
                    break
                ak = (tuple(sorted(sol["drop_units"])), tuple(sorted(sol["add_units"])))
                if ak in seen_add_sets:
                    continue
                sig = (sol["add_count"], sol["swap_count"], tuple(sorted(sol["new_traits"])))
                # Allow up to 2 different unit combinations achieving the same trait set so non-unique choices stay rich.
                if sig in seen_trait_sigs and taken >= 2:
                    continue
                seen_add_sets.add(ak)
                seen_trait_sigs.add(sig)
                diverse.append(sol)
                taken += 1

        _pick_from(min_tier, min_quota)
        _pick_from(plus1_tier, max_solutions - len(diverse))
        if len(diverse) < max_solutions:
            _pick_from(min_tier, max_solutions - len(diverse))
    else:
        for sol in solutions:
            sig = (sol["add_count"], sol["swap_count"], tuple(sorted(sol["new_traits"])))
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
        "min_add_count": min_add_count,
        "solutions": diverse,
        "note": note,
    }


def score_shop_units_for_smeech_traits(
    live_traits: list[dict[str, Any]] | None,
    shop_units: list[str | None] | None,
    *,
    owned_ids: set[str] | list[str] | None = None,
    board_units: list[str] | set[str] | None = None,
    unit_stars: dict[str, int] | None = None,
    emblems: dict[str, int] | None = None,
    collab_units: list[str] | None = None,
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score current shop cards by how many NEW non-unique traits they activate immediately on the live board.

    Merges BOTH the visible left-rail trait list AND exact trait counts computed from confirmed on-board
    champions (recap_units / snapshot_units) so inactive 1/2 & 2/3 traits scrolled onto Page 2 of the
    left rail are NEVER missed!
    """
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    owned_set = {u for u in (owned_ids or ()) if u}
    collab_set = {u for u in (collab_units or ()) if u in champs_meta}
    collab_set.add(SONA_ID)

    active_nu_ids: set[str] = set()
    near_nu_ids: set[str] = set()
    near_display_names: list[str] = []
    seen_near: set[str] = set()

    # 1) Merge exact trait state from confirmed board units (recovers Page-2 scrolled 1/2 & 2/3 traits + K/DA stars!)
    board_clean = [u for u in (board_units or ()) if u in champs_meta and u != SMEECH_ID]
    if board_clean:
        bev = evaluate_board_traits(
            board_clean,
            emblems=emblems,
            collab_units=list(collab_set),
            mechanics=mech,
            unit_stars=unit_stars,
        )
        for t in (bev.get("non_unique_active") or ()):
            active_nu_ids.add(t["id"])
        for t in (bev.get("non_unique_pending") or ()):
            tid = t["id"]
            near_nu_ids.add(tid)
            if tid not in seen_near:
                seen_near.add(tid)
                near_display_names.append(str(t.get("name") or tid))

    # 2) Overlay live visible left-rail traits (handles cases where Output Stats is closed or bench swaps happened)
    for tr in (live_traits or ()):
        if not isinstance(tr, dict):
            continue
        tid = tr.get("id")
        if not tid or tid not in traits_meta:
            continue
        tmeta = traits_meta[tid]
        if tmeta.get("is_unique") or not tmeta.get("counts_for_smeech"):
            continue
        min_u = int(tmeta.get("min_units") or 0)
        cnt = int(tr.get("count") or 0)
        is_act = bool(tr.get("active")) or (min_u > 0 and cnt >= min_u)
        if is_act:
            active_nu_ids.add(tid)
            near_nu_ids.discard(tid)
        elif min_u > 0 and cnt == min_u - 1 and tid not in active_nu_ids:
            near_nu_ids.add(tid)
            if tid not in seen_near:
                seen_near.add(tid)
                near_display_names.append(str(tmeta.get("name") or tr.get("name") or tid))

    # Any 1-unit non-unique trait (Heartsteel, R&B) activates +1 non-unique trait immediately if not active yet.
    for tid, tmeta in traits_meta.items():
        if tmeta.get("is_unique") or not tmeta.get("counts_for_smeech"):
            continue
        if int(tmeta.get("min_units") or 0) == 1 and tid not in active_nu_ids:
            near_nu_ids.add(tid)

    shop_gains: dict[str, dict[str, Any]] = {}
    for uid in (shop_units or ()):
        if not uid or uid == SMEECH_ID or uid in owned_set or uid in shop_gains:
            continue
        cinfo = champs_meta.get(uid)
        if not cinfo:
            continue
        if int(cinfo.get("cost") or 1) >= 7 or cinfo.get("unlock"):
            continue
        gained_names: list[str] = []
        for tid in _resolve_unit_traits(uid, champs_meta, collab_set):
            if tid in active_nu_ids or tid not in near_nu_ids:
                continue
            tname = str((traits_meta.get(tid) or {}).get("name") or tid)
            if tname not in gained_names:
                gained_names.append(tname)
        if gained_names:
            shop_gains[uid] = {
                "delta": len(gained_names),
                "traits": gained_names,
            }

    return {
        "active_count": len(active_nu_ids),
        "near_traits": near_display_names,
        "shop_gains": shop_gains,
    }


def build_smeech_95_template(
    owned_ids: set[str] | list[str] | None = None,
    *,
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the seamless 95 Smeech unlock template (Mode B with Mundo+Nunu, Mode A without 5-costs)."""
    mech = mechanics or load_s19_mechanics()
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    owned_set = {u for u in (owned_ids or ()) if u}

    has_mundo_nunu = ("DA_DrMundo19" in owned_set) and ("DA_Nunu19" in owned_set)
    if has_mundo_nunu:
        units = list(SMEECH_95_CORE7_IDS) + [MEL_ID, ANNIE_ID]
        return {
            "mode": "B",
            "label": "95无缝解锁模板（有蒙多+努努）",
            "units": units,
            "key_hold_ids": [MEL_ID, ANNIE_ID],
            "tip": "95七人骨架 + 梅尔 + 安妮正好凑齐 9/9 非单人；解完史密奇直接卖梅尔+安妮，上史密奇和主C无缝成型",
        }

    fixed_a = set(SMEECH_95_BASE5_IDS) | {SWAIN_ID, MEL_ID}
    # Prefer any Heartsteel / Juggernaut unit already owned; otherwise default to K'Sante (3-cost) + Annie (2-cost).
    hs_pick = next(
        (
            u for u in owned_set
            if u not in fixed_a
            and "DA_Heartsteel19" in ((champs_meta.get(u) or {}).get("traits") or ())
            and not (champs_meta.get(u) or {}).get("unlock")
        ),
        "DA_KSante19",
    )
    jugg_pick = next(
        (
            u for u in owned_set
            if u not in fixed_a
            and u != hs_pick
            and "DA_Juggernaut19" in ((champs_meta.get(u) or {}).get("traits") or ())
            and not (champs_meta.get(u) or {}).get("unlock")
        ),
        ANNIE_ID,
    )
    units = list(SMEECH_95_BASE5_IDS) + [SWAIN_ID, MEL_ID, hs_pick, jugg_pick]
    return {
        "mode": "A",
        "label": "95无五费解锁模板（缺蒙多/努努）",
        "units": units,
        "key_hold_ids": [MEL_ID, ANNIE_ID, SWAIN_ID],
        "tip": (
            "蕾欧娜/蔚/加里奥/巴德/贾克斯 + 梅尔打底，额外注意斯维因（更重要）、心之钢和主宰即可凑齐 9/9；"
            "若已来蒙多+努努，配梅尔+安妮可直接无缝解"
        ),
    }


def _beam_low_cost_penalty(cnt: int) -> int:
    if 1 <= cnt <= 2:
        return 0
    if cnt == 0:
        return 1
    return 3


def beam_solve_smeech_9(
    locked_units: list[str] | None = None,
    *,
    unit_stars: dict[str, int] | None = None,
    emblems: dict[str, int] | None = None,
    collab_units: list[str] | None = None,
    allow_unlockables: bool = False,
    sort_by: str = "easiest",
    max_results: int = 24,
    beam_width: int = 180,
    mechanics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Beam-search full 9-slot S19 boards activating >= 9 non-unique traits for Smeech.

    Algorithm design inspired by open-source project https://github.com/cjd0901/fast-smeech.
    Supports 6 practical sort perspectives (easiest / high_cap / most_traits / most_collab / most_jazz / most_mosher),
    K/DA star-level counting, Baron(2)/Sona(0) population rules, Akali dual-form mutex, low-cost saturation penalties,
    and >=8/9 overlap diversity filtering.
    """
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    stars_map = unit_stars or {}
    collab_set = {u for u in (collab_units or []) if u in champs_meta}

    nu_traits = [
        (tid, tmeta) for tid, tmeta in traits_meta.items()
        if tmeta.get("counts_for_smeech") and not tmeta.get("is_unique") and int(tmeta.get("min_units") or 0) > 0
    ]
    trait_idx = {tid: i for i, (tid, _) in enumerate(nu_traits)}
    min_req = [int(tmeta["min_units"]) for _, tmeta in nu_traits]
    num_traits = len(nu_traits)
    kda_idx = trait_idx.get(KDA_TRAIT_ID, -1)
    jazz_idx = trait_idx.get(JAZZ_TRAIT_ID, -1)
    mosher_idx = trait_idx.get(MOSHER_TRAIT_ID, -1)
    collab_idx = trait_idx.get(COLLAB_TRAIT_ID, -1)

    locked_clean = list(dict.fromkeys(
        u for u in (locked_units or ()) if u in champs_meta and u != SMEECH_ID
    ))
    locked_set = set(locked_clean)

    # Candidate pool: non-Smeech <=5 cost (plus explicitly locked units)
    pool: list[tuple[str, int, tuple[int, ...], bool]] = []
    for cid, cinfo in champs_meta.items():
        if cid == SMEECH_ID:
            continue
        cost = int(cinfo.get("cost") or 1)
        if cid not in locked_set:
            if cost > 5:
                continue
            if not allow_unlockables and cinfo.get("unlock"):
                continue
        idxs = tuple(
            trait_idx[tid]
            for tid in _resolve_unit_traits(cid, champs_meta, collab_set)
            if tid in trait_idx
        )
        if not idxs and cid not in locked_set:
            continue
        pool.append((cid, cost, idxs, cid in collab_set))

    pool.sort(
        key=lambda e: (
            -len(e[2]),
            -(1 if any(min_req[i] == 1 for i in e[2]) else 0),
            -e[1] if sort_by == "high_cap" else e[1],
            e[0],
        )
    )
    pool_by_id = {e[0]: e for e in pool}

    init_counts = [0] * num_traits
    for tid, extra in (emblems or {}).items():
        idx = trait_idx.get(tid)
        if idx is not None and int(extra) > 0:
            init_counts[idx] += int(extra)

    init_picks: list[tuple[str, int, tuple[int, ...], bool]] = []
    used_slots = 0
    for uid in locked_clean:
        entry = pool_by_id.get(uid)
        if not entry:
            continue
        if has_akali_conflict(uid, {p[0] for p in init_picks}):
            continue
        sc = champion_slot_cost(uid)
        if used_slots + sc > 9:
            continue
        used_slots += sc
        init_picks.append(entry)
        raw_st = stars_map.get(uid, 1)
        st = max(1, min(3, int(raw_st))) if isinstance(raw_st, (int, float)) else 1
        for idx in entry[2]:
            init_counts[idx] += st if idx == kda_idx else 1

    remaining_depth = max(0, 9 - used_slots)
    locked_1 = sum(1 for p in init_picks if p[1] == 1)
    locked_2 = sum(1 for p in init_picks if p[1] == 2)
    locked_3 = sum(1 for p in init_picks if p[1] == 3)
    max_1 = max(3, locked_1)
    max_2 = max(3, locked_2)
    max_3 = max(3, locked_3)
    has_collab_pool = len(collab_set) >= 3

    def _eval_state(
        counts: list[int],
        cost_sum: int,
        c5: int,
        c4: int,
        c1: int,
        c2: int,
        steps_left: int,
        collab_cnt: int,
    ) -> float:
        active = 0
        near1 = 0
        near2 = 0
        for i in range(num_traits):
            c = counts[i]
            if c == 0:
                continue
            req = min_req[i]
            if c >= req:
                active += 1
            elif req - c == 1:
                near1 += 1
            elif req - c == 2 and steps_left >= 2:
                near2 += 1
        near_bonus = 0.0 if steps_left == 0 else (near1 * (18.0 if steps_left >= 2 else 22.0) + near2 * 5.0)
        collab_bonus = collab_cnt * 3.2 if has_collab_pool else 0.0

        if sort_by == "easiest":
            capped = min(active, 9) if steps_left == 0 else active
            extra = max(0, active - 9) if steps_left == 0 else 0
            low_pen = (
                (_beam_low_cost_penalty(c1) + _beam_low_cost_penalty(c2)) * 3.5
                if steps_left == 0
                else ((9.0 if c1 > 2 else 0.0) + (9.0 if c2 > 2 else 0.0))
            )
            return capped * 68.0 + extra * 6.0 + near_bonus + collab_bonus - (cost_sum * 0.4 + c5 * 14.0 + c4 * 0.8 + low_pen)
        if sort_by == "high_cap":
            capped = min(active, 9) if steps_left == 0 else active
            extra = max(0, active - 9) if steps_left == 0 else 0
            return capped * 72.0 + extra * 8.0 + near_bonus + collab_bonus + (c5 * 16.0 + c4 * 5.5 + cost_sum * 0.9)
        if sort_by == "most_jazz":
            jc = counts[jazz_idx] if jazz_idx >= 0 else 0
            return active * 58.0 + near_bonus + jc * 24.0 + (14.0 if jc >= 2 else 0.0) + collab_bonus - (cost_sum * 0.55 + c5 * 5.0 + c4 * 1.2)
        if sort_by == "most_mosher":
            mc = counts[mosher_idx] if mosher_idx >= 0 else 0
            tier_b = 32.0 if mc >= 6 else (24.0 if mc >= 4 else (8.0 if mc >= 2 else 0.0))
            return active * 58.0 + near_bonus + mc * 24.0 + tier_b + collab_bonus - (cost_sum * 0.55 + c5 * 5.0 + c4 * 1.2)
        if sort_by == "most_collab":
            collab_bonus = collab_cnt * 14.0
        return active * 52.0 + near_bonus + collab_bonus - (cost_sum * 0.55 + c5 * 5.0 + c4 * 1.2)

    # State tuple: (score, picks_tuple, counts_list, cost_sum, c5, c4, c3, c1, c2, collab_cnt, key)
    init_key = ",".join(sorted(p[0] for p in init_picks))
    beam: list[tuple] = [(
        0.0,
        tuple(init_picks),
        init_counts,
        sum(p[1] for p in init_picks),
        sum(1 for p in init_picks if p[1] == 5),
        sum(1 for p in init_picks if p[1] == 4),
        locked_3,
        locked_1,
        locked_2,
        sum(1 for p in init_picks if p[3]),
        init_key,
    )]

    # Exclude 0/2-slot edge units from free expansion (pool already filtered <=5 cost)
    expand_pool = [e for e in pool if champion_slot_cost(e[0]) == 1]

    for step in range(remaining_depth):
        steps_left_after = remaining_depth - 1 - step
        next_map: dict[str, tuple] = {}
        for _, picks, counts, cost_sum, c5, c4, c3, c1, c2, col_cnt, _ in beam:
            picked_ids = {p[0] for p in picks}
            has_kda_ak = AKALI_KDA_ID in picked_ids
            has_td_ak = AKALI_TD_ID in picked_ids
            for cand in expand_pool:
                cid, cost, idxs, is_col = cand
                if cid in picked_ids:
                    continue
                if (has_kda_ak and cid == AKALI_TD_ID) or (has_td_ak and cid == AKALI_KDA_ID):
                    continue
                if sort_by == "easiest":
                    if (cost == 1 and c1 >= max_1) or (cost == 2 and c2 >= max_2) or (cost == 3 and c3 >= max_3):
                        continue

                useful = (
                    (sort_by == "most_jazz" and jazz_idx >= 0 and jazz_idx in idxs)
                    or (sort_by == "most_mosher" and mosher_idx >= 0 and mosher_idx in idxs)
                    or (sort_by == "most_collab" and is_col)
                )
                if not useful:
                    for idx in idxs:
                        cur = counts[idx]
                        req = min_req[idx]
                        if cur < req and (cur > 0 or req <= 1 + steps_left_after):
                            useful = True
                            break
                if not useful:
                    continue

                nxt_picks = picks + (cand,)
                key = ",".join(sorted(p[0] for p in nxt_picks))
                if key in next_map:
                    continue

                nxt_counts = counts.copy()
                for idx in idxs:
                    nxt_counts[idx] += 1
                nc = cost_sum + cost
                n5 = c5 + (1 if cost == 5 else 0)
                n4 = c4 + (1 if cost == 4 else 0)
                n3 = c3 + (1 if cost == 3 else 0)
                n1 = c1 + (1 if cost == 1 else 0)
                n2 = c2 + (1 if cost == 2 else 0)
                ncol = col_cnt + (1 if is_col else 0)
                sc = _eval_state(nxt_counts, nc, n5, n4, n1, n2, steps_left_after, ncol)
                next_map[key] = (sc, nxt_picks, nxt_counts, nc, n5, n4, n3, n1, n2, ncol, key)

        beam = sorted(next_map.values(), key=lambda x: x[0], reverse=True)[:beam_width]

    valid: list[dict[str, Any]] = []
    for _, picks, counts, cost_sum, c5, c4, _c3, c1, c2, col_cnt, key in beam:
        act_traits = []
        for i in range(num_traits):
            if counts[i] >= min_req[i]:
                tid, tmeta = nu_traits[i]
                act_traits.append({"id": tid, "name": tmeta.get("name", tid), "count": counts[i]})
        if len(act_traits) < 9:
            continue

        prio_tid = JAZZ_TRAIT_ID if sort_by == "most_jazz" else (MOSHER_TRAIT_ID if sort_by == "most_mosher" else COLLAB_TRAIT_ID)
        act_traits.sort(key=lambda t: (0 if t["id"] == prio_tid else (1 if t["id"] == COLLAB_TRAIT_ID else 2), -t["count"], t["name"]))

        ordered_units = [
            p[0] for p in sorted(
                picks,
                key=lambda p: (-p[1] if sort_by == "high_cap" else p[1], champs_meta[p[0]].get("name", p[0])),
            )
        ]
        valid.append({
            "id": key,
            "units": ordered_units,
            "active_traits": act_traits,
            "active_trait_count": len(act_traits),
            "total_cost": cost_sum,
            "five_cost_count": c5,
            "four_cost_count": c4,
            "one_cost_count": c1,
            "two_cost_count": c2,
            "collab_used_count": col_cnt,
            "jazz_count": counts[jazz_idx] if jazz_idx >= 0 else 0,
            "mosher_count": counts[mosher_idx] if mosher_idx >= 0 else 0,
        })

    if sort_by == "easiest":
        valid.sort(key=lambda s: (
            s["five_cost_count"],
            _beam_low_cost_penalty(s["one_cost_count"]) + _beam_low_cost_penalty(s["two_cost_count"]),
            s["total_cost"],
            -s["collab_used_count"],
            -s["active_trait_count"],
        ))
    elif sort_by == "high_cap":
        valid.sort(key=lambda s: (-s["five_cost_count"], -s["total_cost"], -s["active_trait_count"], -s["four_cost_count"]))
    elif sort_by == "most_collab":
        valid.sort(key=lambda s: (-s["collab_used_count"], -s["active_trait_count"], s["five_cost_count"], s["total_cost"]))
    elif sort_by == "most_jazz":
        valid.sort(key=lambda s: (-s["jazz_count"], -s["active_trait_count"], s["five_cost_count"], s["total_cost"]))
    elif sort_by == "most_mosher":
        valid.sort(key=lambda s: (-s["mosher_count"], -s["active_trait_count"], s["five_cost_count"], s["total_cost"]))
    else:
        valid.sort(key=lambda s: (-s["active_trait_count"], s["five_cost_count"], s["total_cost"]))

    # Diversity filter: skip solutions overlapping >= (N - 1) champions with an already-kept solution
    diverse: list[dict[str, Any]] = []
    for sol in valid:
        if remaining_depth >= 4:
            id_set = set(sol["units"])
            if any(len(id_set & set(prev["units"])) >= len(sol["units"]) - 1 for prev in diverse):
                continue
        diverse.append(sol)
        if len(diverse) >= max_results:
            break

    return diverse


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

    # 2. Match against live MetaTFT top comps (skip Hero Augment gated comps!)
    matched_comps: list[dict[str, Any]] = []
    unit_set = set(units)
    for comp in (pack or {}).get("comps") or []:
        if comp.get("required_augments"):
            continue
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

    # 3. Recommend best 3-Collab early opener (shared with build_collab_transition_plans for 100% consistency)
    best_opener = _pick_best_collab_opener(units, champs_meta, mech)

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


SONA_AP_CARRY_IDS = (
    # Tier 1: Lv8 AP carriers (3-4 cost, non-unlockable)
    "DA_Mel19", "DA_19_Ahri", "DA_Aurora19", "DA_Malzahar19",
    "DA_Syndra19", "DA_Bard19", "DA_Swain19", "DA_Yuumi19",
    # Tier 2: Lv4-6 AP carriers (1-2 cost, non-unlockable)
    "DA_Karthus19", "DA_Lux19", "DA_Annie19", "DA_RenataGlasc19",
    "DA_Ziggs19", "DA_Zoe19", "DA_Neeko19",
)
_SONA_AP_CARRY_SET = frozenset(SONA_AP_CARRY_IDS)
# Curated 1-2 cost non-unlockable Collab carries (37/40 pools covered; Varus excluded)
COLLAB_AP_CARRY_12 = ("DA_Karthus19", "DA_Zoe19", "DA_Lux19", "DA_RenataGlasc19")
COLLAB_AD_CARRY_12 = ("DA_Yunara19", "DA_Gnar19", "DA_Ezreal19")
COLLAB_LUCKY_3COST_CARRY = ("DA_Malzahar19", "DA_Senna19", "DA_Draven19")
_COLLAB_AP_12_SET = frozenset(COLLAB_AP_CARRY_12)
_COLLAB_AD_12_SET = frozenset(COLLAB_AD_CARRY_12)
_SONA_TANK_TRAITS = frozenset({"DA_Bodyguard19", "DA_Juggernaut19", "DA_Frontman19"})
_SONA_AD_ONLY_TRAITS = frozenset({"DA_Trickshot19", "DA_Swiftstriker19", "DA_Encore19"})

_AP_COMPLETED_ITEM_HINTS = (
    "bluebuff", "adaptivehelm", "jeweledgauntlet", "rabadon", "archangel",
    "morello", "voidstaff", "nashor", "statikk", "ionic", "hextechgunblade",
)
_AD_COMPLETED_ITEM_HINTS = (
    "infinityedge", "lastwhisper", "deathblade", "giantslayer", "runaan",
    "kraken", "guinsoo", "redbuff", "bloodthirster", "sterak", "titansresolve",
)

SONA_LV9_TF_UNITS = (
    "DA_TwistedFate19", "DA_Smeech19", "DA_DrMundo19", "DA_Nunu19",
    "DA_Leona19", "DA_Galio19", "DA_Bard19", "DA_Vi19", "DA_Jax19",
)
SONA_LV9_ZERI_UNITS = (
    "DA_Zeri19", "DA_Smeech19", "DA_DrMundo19", "DA_Nunu19",
    "DA_Leona19", "DA_Galio19", "DA_Bard19", "DA_Vi19", "DA_Jax19",
)
RAKAN_ID = "DA_Rakan19"
TF_ID = "DA_TwistedFate19"
ZERI_ID = "DA_Zeri19"
VIEGO_ID = "DA_Viego19"


def _is_tank_unit(uid: str, champs_meta: dict[str, Any]) -> bool:
    tr = set((champs_meta.get(uid) or {}).get("traits") or ())
    return bool(tr & _SONA_TANK_TRAITS)


def _is_ap_carry(uid: str) -> bool:
    return uid in _SONA_AP_CARRY_SET


def detect_sona_track(
    collab_units: list[str] | None,
    completed_items: list[str] | None = None,
    *,
    mechanics: dict[str, Any] | None = None,
) -> str:
    """Choose 'ap' (AP opener -> Zeri+Smeech -> Sona) or 'ad' (AD opener -> Zeri+Smeech -> Sona) from Collab pool + crafted items."""
    pool = set(collab_units or ())
    has_ap_12 = bool(pool & _COLLAB_AP_12_SET)
    has_ad_12 = bool(pool & _COLLAB_AD_12_SET)

    ap_items = 0
    ad_items = 0
    for iid in (completed_items or ()):
        low = str(iid or "").casefold()
        if not low or "component" in low:
            continue
        is_ap = any(k in low for k in _AP_COMPLETED_ITEM_HINTS)
        is_ad = any(k in low for k in _AD_COMPLETED_ITEM_HINTS)
        if is_ap and not is_ad:
            ap_items += 1
        elif is_ad and not is_ap:
            ad_items += 1

    # Pure AD 1-2 cost Collab pool -> AD Zeri track unless player clearly slammed 2+ AP items
    if has_ad_12 and not has_ap_12:
        return "ap" if ap_items >= 2 and ap_items > ad_items else "ad"
    # Pure AP 1-2 cost Collab pool -> AP TF track unless player clearly slammed 2+ AD items
    if has_ap_12 and not has_ad_12:
        return "ad" if ad_items >= 2 and ad_items > ap_items else "ap"
    # Dual-carry or no-1/2-cost-carry pool -> follow crafted items (default AP TF track)
    return "ad" if ad_items > ap_items else "ap"


def _pick_best_collab_opener(
    pool_units: list[str],
    champs_meta: dict[str, Any],
    mech: dict[str, Any],
    *,
    track: str = "ap",
) -> list[str]:
    if len(pool_units) < 3:
        return list(pool_units)
    # Exclude unlockable units since they are unavailable in Stage 2-3 shops
    buyable = [u for u in pool_units if not (champs_meta.get(u) or {}).get("unlock")]
    low_pool = [u for u in buyable if int((champs_meta.get(u) or {}).get("cost") or 1) <= 3]
    opener_pool = low_pool if len(low_pool) >= 3 else (buyable if len(buyable) >= 3 else pool_units)
    pref_carries = _COLLAB_AD_12_SET if track == "ad" else _COLLAB_AP_12_SET
    alt_carries = _COLLAB_AP_12_SET if track == "ad" else _COLLAB_AD_12_SET
    best_opener = list(opener_pool[:3])
    best_op_score = -9999
    for comb in combinations(opener_pool, 3):
        ev = evaluate_board_traits(list(comb), collab_units=pool_units, mechanics=mech)
        extra_act = len([t for t in ev["non_unique_active"] if t["id"] != COLLAB_TRAIT_ID])
        extra_pend = len([t for t in ev["non_unique_pending"] if t["id"] != COLLAB_TRAIT_ID])
        has_pref_c = 1 if any(u in pref_carries for u in comb) else 0
        has_alt_c = 1 if any(u in alt_carries for u in comb) else 0
        has_tank = 1 if any(_is_tank_unit(u, champs_meta) for u in comb) else 0
        total_cost = sum(int((champs_meta.get(u) or {}).get("cost") or 1) for u in comb)
        sc = extra_act * 28 + extra_pend * 10 + has_pref_c * 22 + has_alt_c * 8 + has_tank * 10 - total_cost * 4
        if sc > best_op_score:
            best_op_score = sc
            best_opener = list(comb)
    return best_opener


def build_collab_transition_plans(
    collab_units: list[str],
    *,
    track: str = "ap",
    mechanics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate match-specific Lv6, Lv8, and Lv9 (Zeri + Smeech) plans for a Collab pool."""
    mech = mechanics or load_s19_mechanics()
    champs_meta = mech.get("champions") or {}
    traits_meta = mech.get("traits") or {}
    eff_track = "ad" if track == "ad" else "ap"

    lv9_units = list(SONA_LV9_ZERI_UNITS)
    lv9_plan = {
        "track": eff_track,
        "units": lv9_units,
        "carry_id": ZERI_ID,
        "carry_name": champs_meta.get(ZERI_ID, {}).get("name", "泽丽"),
        "rakan_swap": "解锁洛：下蔚+贾克斯 → 上洛+佛耶戈（不掉羁绊，拉满11羁绊）",
        "tip": (
            "9级泽丽+史密奇（借合奏过渡的泽丽95）：血量健康、经济有余裕可酌情直冲10开琴女，否则9级搜二星保血量（9级过渡若琴女装备无人可带可考虑暂上卡牌） · 解锁洛下蔚+贾克斯上洛+佛耶戈"
            if eff_track == "ad"
            else (
                "9级泽丽+史密奇锁血（没来蔚可先用奎桑提）；9级过渡若琴女装备无人可带可考虑暂上卡牌（或留2星梅尔/暂给努努带），上10直接转给琴女"
                " · 血量健康可直冲10，否则9级搜二星保血 · 解锁洛下蔚+贾克斯上洛+佛耶戈"
            )
        ),
    }

    pool_units = list(dict.fromkeys(u for u in (collab_units or []) if u in champs_meta and u != SONA_ID))
    if len(pool_units) < 3:
        return {"track": eff_track, "lv6": None, "lv8": None, "lv9": lv9_plan}

    # Check if this pool has any curated 1-2 cost carry (37/40 groups; #29/#31/#35 have none!)
    ap12_in_pool = [u for u in COLLAB_AP_CARRY_12 if u in pool_units]
    ad12_in_pool = [u for u in COLLAB_AD_CARRY_12 if u in pool_units]
    lucky3_in_pool = [u for u in COLLAB_LUCKY_3COST_CARRY if u in pool_units]
    no_early_carry = not ap12_in_pool and not ad12_in_pool

    # 1) Pick best 3-Collab early opener matching the active track
    best_opener = _pick_best_collab_opener(pool_units, champs_meta, mech, track=eff_track)

    # 2) Build Lv6 transition (3 Collab + 3 accessible 1~3 cost bridge/frontline fillers)
    lv6_cands = [
        cid for cid, c in champs_meta.items()
        if cid not in best_opener
        and cid not in (SONA_ID, SMEECH_ID)
        and not c.get("unlock")
        and 1 <= int(c.get("cost") or 1) <= 3
    ]
    lv6_board = list(best_opener)
    while len(lv6_board) < 6:
        cur_ev = evaluate_board_traits(lv6_board, collab_units=pool_units, mechanics=mech)
        cur_counts = cur_ev["counts"]
        cur_active = {t["id"] for t in cur_ev["non_unique_active"]}
        has_track_carry = any(
            (u in _COLLAB_AD_12_SET) if eff_track == "ad" else (u in _COLLAB_AP_12_SET or _is_ap_carry(u))
            for u in lv6_board
        )
        tank_cnt_now = sum(1 for u in lv6_board if _is_tank_unit(u, champs_meta))
        slots_left = 6 - len(lv6_board)

        best_u = None
        best_sc = -9999
        for cid in lv6_cands:
            if cid in lv6_board:
                continue
            c = champs_meta[cid]
            cost = int(c.get("cost") or 1)
            tr = set(_resolve_unit_traits(cid, champs_meta, set(pool_units)))
            sc = 0
            for tid in tr:
                tm = traits_meta.get(tid) or {}
                if not tm.get("counts_for_smeech") or tid == COLLAB_TRAIT_ID:
                    continue
                min_u = int(tm.get("min_units") or 2)
                cur = cur_counts.get(tid, 0)
                if tid not in cur_active:
                    if cur + 1 >= min_u:
                        sc += 34 if min_u >= 2 else 10
                    elif cur + 1 == min_u - 1 and slots_left >= 2:
                        sc += 11
                else:
                    bps = tm.get("breakpoints") or []
                    if any(cur < bp <= cur + 1 for bp in bps):
                        sc += 26
            if eff_track == "ad":
                if not has_track_carry and cid in _COLLAB_AD_12_SET:
                    sc += 42 if slots_left == 1 else 28
            else:
                if not has_track_carry and _is_ap_carry(cid):
                    sc += 42 if slots_left == 1 else 28
                elif has_track_carry and _is_ap_carry(cid) and cost >= 2:
                    sc += 5
                if cid not in pool_units and not _is_tank_unit(cid, champs_meta) and not _is_ap_carry(cid):
                    if set(c.get("traits") or ()) & _SONA_AD_ONLY_TRAITS:
                        sc -= 20
            # Strongly prefer sturdy 3-unit frontline (bridges: Swain / Olaf / Annie / Viego)
            if tank_cnt_now < 3 and _is_tank_unit(cid, champs_meta):
                sc += 42 if (tank_cnt_now == 0 and slots_left <= 2) else (28 if tank_cnt_now < 2 else 16)
            if cid in pool_units:
                sc += 6
            sc += 5 if cost in (2, 3) else 0
            if sc > best_sc:
                best_sc = sc
                best_u = cid
        if not best_u:
            break
        lv6_board.append(best_u)

    lv6_ev = evaluate_board_traits(lv6_board, collab_units=pool_units, mechanics=mech)
    if no_early_carry:
        lv6_carry = None
        lv6_carry_name = "自由外挂2星打工C"
    elif eff_track == "ad":
        ad_hits = [u for u in COLLAB_AD_CARRY_12 if u in lv6_board]
        ap_fb = [u for u in COLLAB_AP_CARRY_12 if u in lv6_board]
        lv6_carry = ad_hits[0] if ad_hits else (ap_fb[0] if ap_fb else lv6_board[0])
        lv6_carry_name = champs_meta[lv6_carry]["name"]
    else:
        ap_hits = [u for u in COLLAB_AP_CARRY_12 if u in lv6_board]
        if not ap_hits:
            ap_hits = [u for u in lv6_board if _is_ap_carry(u)]
            ap_hits.sort(key=lambda u: (1 if _is_tank_unit(u, champs_meta) else 0, -int(champs_meta[u].get("cost") or 1)))
        lv6_carry = ap_hits[0] if ap_hits else max(lv6_board, key=lambda u: int(champs_meta[u].get("cost") or 1))
        lv6_carry_name = champs_meta[lv6_carry]["name"]

    lv6_tanks = [u for u in lv6_board if _is_tank_unit(u, champs_meta) and u != lv6_carry]
    lv6_tanks.sort(key=lambda u: -int(champs_meta[u].get("cost") or 1))
    lv6_tank = lv6_tanks[0] if lv6_tanks else next((u for u in lv6_board if u != lv6_carry), lv6_board[0])
    lv6_traits = [f"{t['count']}{t['name']}" for t in lv6_ev["non_unique_active"] if int(t.get("min_units") or 2) >= 2 or t["id"] == COLLAB_TRAIT_ID]

    if no_early_carry:
        lucky_s = (
            f"（若野怪爆出3费{'/'.join(champs_meta[u]['name'] for u in lucky3_in_pool)}算天胡可直接用）"
            if lucky3_in_pool else ""
        )
        lv6_tip = f"本局无1~2费合奏主C：3合奏当挂件，主C自由外挂胡牌2星打工C，{champs_meta[lv6_tank]['name']}扛前排{lucky_s}"
    elif eff_track == "ad":
        lv6_tip = (
            f"6级物理过渡（{' / '.join(lv6_traits[:4])}）：{lv6_carry_name} 带羊刀/物理装、"
            f"{champs_meta[lv6_tank]['name']} 扛前排（走合奏泽丽95，保留10级琴女上限）"
        )
    else:
        lv6_tip = (
            f"6级法系过渡（{' / '.join(lv6_traits[:4])}）：{lv6_carry_name} 带法装、"
            f"{champs_meta[lv6_tank]['name']} 扛前排，2-3选秀可优先拿眼泪"
        )

    lv6_plan = {
        "track": eff_track,
        "no_early_carry": no_early_carry,
        "units": lv6_board,
        "opener": best_opener,
        "carry_id": lv6_carry,
        "carry_name": lv6_carry_name,
        "tank_id": lv6_tank,
        "tank_name": champs_meta[lv6_tank]["name"],
        "traits": lv6_traits[:6],
        "non_unique_count": lv6_ev["smeech_count"],
        "tip": lv6_tip,
    }

    # 3) Build Lv8 stabilization + Smeech-ready bridge preserving the Lv6 free 2-star Collab core
    lv8_carry = lv6_carry or lv6_board[0]
    lv8_tank = lv6_tank
    lv8_board = list(dict.fromkeys([u for u in (lv6_carry, lv8_tank, *lv6_board[:4]) if u]))

    # Fill remaining slots up to 8 using non-unlockable 1~4 cost cards maximizing non-unique traits + tankiness
    lv8_cands = [
        cid for cid, c in champs_meta.items()
        if cid not in (SONA_ID, SMEECH_ID)
        and not c.get("unlock")
        and 1 <= int(c.get("cost") or 1) <= 4
    ]
    while len(lv8_board) < 8:
        cur_ev = evaluate_board_traits(lv8_board, collab_units=pool_units, mechanics=mech)
        cur_counts = cur_ev["counts"]
        cur_active = {t["id"] for t in cur_ev["non_unique_active"]}
        tank_cnt = sum(1 for u in lv8_board if _is_tank_unit(u, champs_meta))
        slots_left = 8 - len(lv8_board)
        best_u = None
        best_sc = -9999
        for cid in lv8_cands:
            if cid in lv8_board:
                continue
            c = champs_meta[cid]
            cost = int(c.get("cost") or 1)
            tr = set(_resolve_unit_traits(cid, champs_meta, set(pool_units)))
            sc = 0
            for tid in tr:
                tm = traits_meta.get(tid) or {}
                if not tm.get("counts_for_smeech"):
                    continue
                min_u = int(tm.get("min_units") or 2)
                cur = cur_counts.get(tid, 0)
                if tid not in cur_active:
                    if cur + 1 >= min_u:
                        sc += 42 if min_u >= 2 else 22
                    elif cur + 1 == min_u - 1 and slots_left >= 2:
                        sc += 14
            if tank_cnt < 3 and _is_tank_unit(cid, champs_meta):
                sc += 18
            if cid in lv6_board:
                sc += 12  # smooth pivot from Lv6 without wasting gold
            if cid in ("DA_Bard19", "DA_Jax19"):
                sc += 6  # flexible Smeech multi-trait fillers
            if cost in (2, 3):
                sc += 5
            elif cost == 4:
                sc += 1
            if sc > best_sc:
                best_sc = sc
                best_u = cid
        if not best_u:
            break
        lv8_board.append(best_u)

    lv8_ev = evaluate_board_traits(lv8_board, collab_units=pool_units, mechanics=mech)
    lv8_sol = solve_smeech_unlock(
        lv8_board, level=9, collab_units=pool_units, max_solutions=1,
        mechanics=mech, protect_units=[lv8_carry, lv8_tank],
    )
    lv9_add = list((lv8_sol.get("solutions") or [{}])[0].get("add_units") or [])
    lv9_add_names = [champs_meta[u]["name"] for u in lv9_add if u in champs_meta]
    lv8_traits = [f"{t['count']}{t['name']}" for t in lv8_ev["non_unique_active"]][:6]

    if eff_track == "ad":
        lv8_tip = (
            f"8级谁先二星用谁稳血（2星{lv6_carry_name if not no_early_carry else '物理C'}保底，不必硬D四费），存钱拉 9 找泽丽+史密奇"
            + (f"；参考上9补【{'+'.join(lv9_add_names)}】" if lv9_add_names else "；缺羁绊可挂巴德+贾克斯")
        )
    else:
        lv8_tip = (
            f"8级谁先二星用谁稳血（2星{lv6_carry_name if not no_early_carry else '法系C'}保底 → 双羁绊悠米/2星阿狸·梅尔可接班），存钱拉 9 找泽丽+史密奇"
            + (f"；参考上9补【{'+'.join(lv9_add_names)}】" if lv9_add_names else "；缺羁绊可挂巴德+贾克斯")
        )

    lv8_plan = {
        "track": eff_track,
        "units": lv8_board,
        "carry_id": lv8_carry,
        "carry_name": lv6_carry_name,
        "tank_id": lv8_tank,
        "tank_name": champs_meta[lv8_tank]["name"],
        "traits": lv8_traits,
        "non_unique_count": lv8_ev["smeech_count"],
        "lv9_add_units": lv9_add,
        "lv9_add_names": lv9_add_names,
        "tip": lv8_tip,
    }
    return {"track": eff_track, "lv6": lv6_plan, "lv8": lv8_plan, "lv9": lv9_plan}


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
        if q and q not in haystack:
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
        rakan_tail = "；解锁洛后，用洛+佛耶戈替换贾克斯+蔚。" if (SMEECH_ID in unit_set and "DA_Vi19" in unit_set and "DA_Jax19" in unit_set) else "。"
        tips.append(f"琴女细节：蓝霸符最优、严禁青龙刀（不普攻）；羊刀/物理装全转法强，登场优先客串【K/DA】或补主羁绊{rakan_tail}")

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


_SERAPHINE_EVOLVED_TRAITS: dict[str, str] = {
    "DA_Seraphine19_IndieTrait": "DA_Seraphine19_Indie",
    "DA_Seraphine19_RisingStarTrait": "DA_Seraphine19_Indie",
    "DA_Seraphine19_SuperstarTrait": "DA_Seraphine19_Indie",
}


def _deduct_emblem_traits(
    obs: dict[str, int],
    equipped_items: list[str] | set[str] | tuple[str, ...] | None,
    traits_meta: dict[str, Any],
) -> None:
    """Subtract known held/equipped trait emblems from left-rail trait counts."""
    if not equipped_items:
        return
    # Map normalized trait stems (e.g. 'glitterbomb', 'kda', 'truedamage', 'arcanist') -> tid
    stem_to_tid: list[tuple[str, str]] = []
    for tid in traits_meta:
        stem = tid
        if stem.startswith("DA_"):
            stem = stem[3:]
        if stem.endswith("19"):
            stem = stem[:-2]
        low = stem.replace("_", "").lower()
        if len(low) >= 3:
            stem_to_tid.append((low, tid))
    stem_to_tid.sort(key=lambda pair: -len(pair[0]))

    for iid in equipped_items:
        s = str(iid or "")
        if "emblem" not in s.lower():
            continue
        compact = s.replace("_", "").lower()
        for stem, tid in stem_to_tid:
            if stem in compact and obs.get(tid, 0) > 0:
                obs[tid] -= 1
                if obs[tid] <= 0:
                    del obs[tid]
                break


def infer_board_units_from_traits(
    scan_traits: list[dict[str, Any]] | dict[str, int] | None,
    *,
    level: int | None = None,
    seed_units: set[str] | list[str] | None = None,
    preferred_units: set[str] | list[str] | None = None,
    bought_units: set[str] | list[str] | None = None,
    unlocked_units: set[str] | list[str] | None = None,
    equipped_items: list[str] | set[str] | None = None,
    mechanics: dict[str, Any] | None = None,
    max_solutions: int = 32,
    max_nodes: int = 2500,
) -> dict[str, Any]:
    """Infer on-board S19 champions purely from left-rail trait counts via exact constraint backtracking.

    Across all 94 S19 champions, 90 (95.7%) have unique trait signatures. Given left-rail trait counts:
      - ``certain``: intersection of all exact trait-satisfying boards (near-100% precision, zero prior needed).
      - ``inferred``: ``certain`` plus units in the best exact solution that belong to ``preferred_units``,
        ``bought_units``, or ``seed_units`` (achieves ~98.5% recall and ~100% precision without Damage Recap).
    Automatically handles:
      - Seraphine evolved unique traits (独立音乐人 / 明日新星 / 超级巨星)
      - Grey inactive 3+ breakpoint traits whose real count can be 2/3 or 2/4 (e.g. 2/3 True Damage in Stage 2-1)
      - Level-appropriate cost & unlock gating (prevents Lv5 boards from hallucinating Lv7-unlocked 4/5-cost units)
      - Left-rail page-1 overflow (``1+``/``2+`` hiding inactive 1-count non-unique traits)
      - Dynamic ``DA_Collab19`` (合奏) and held/equipped trait emblems
    """
    mech = mechanics or load_s19_mechanics()
    traits_meta: dict[str, Any] = mech.get("traits") or {}
    champs_meta: dict[str, Any] = mech.get("champions") or {}
    if not scan_traits or not champs_meta:
        return {"certain": set(), "inferred": set(), "solutions": 0, "mode": "empty"}

    raw_obs: dict[str, int] = {}
    inactive_expandable: list[str] = []
    forced: set[str] = set()
    visible_trait_rows = 0
    if isinstance(scan_traits, dict):
        items_iter = ((tid, int(cnt or 0), None) for tid, cnt in scan_traits.items())
    else:
        items_iter = (
            (str(t.get("id") or ""), max(1, int(t.get("count") or 0)), t.get("active"))
            for t in scan_traits
            if isinstance(t, dict) and t.get("id")
        )

    for tid, cnt, active_flag in items_iter:
        if not tid or cnt <= 0:
            continue
        visible_trait_rows += 1
        if tid == COLLAB_TRAIT_ID:
            continue
        if tid in _SERAPHINE_EVOLVED_TRAITS:
            forced.add(_SERAPHINE_EVOLVED_TRAITS[tid])
            continue
        if tid in traits_meta:
            raw_obs[tid] = max(raw_obs.get(tid, 0), cnt)
            tmeta_i = traits_meta.get(tid) or {}
            min_u = int(tmeta_i.get("min_units") or 2)
            # Grey inactive 3+ breakpoint traits (e.g. 2/3 True Damage / Pentakill / Ionic) have no left
            # count box and default to count=1; remember them so we can relax 1 -> 2 when exact count=1 has 0 solutions.
            if active_flag is False and cnt == 1 and min_u >= 3 and not tmeta_i.get("is_unique"):
                if tid not in inactive_expandable:
                    inactive_expandable.append(tid)

    if not raw_obs and not forced:
        return {"certain": set(), "inferred": set(), "solutions": 0, "mode": "empty"}

    obs = dict(raw_obs)
    _deduct_emblem_traits(obs, equipped_items, traits_meta)

    # Deduct forced unique-trait units (e.g. Seraphine)
    for uid in list(forced):
        for t in (champs_meta.get(uid, {}).get("traits") or ()):
            if t in obs:
                obs[t] -= 1
                if obs[t] <= 0:
                    del obs[t]

    # Always deduce any 1-unit unique trait directly so even fallback paths never lose unique champs
    for tid in list(obs.keys()):
        tmeta = traits_meta.get(tid) or {}
        if tmeta.get("is_unique"):
            holders = [
                cid for cid, info in champs_meta.items()
                if tid in (info.get("traits") or ())
            ]
            if len(holders) == 1 and obs.get(tid, 0) == 1:
                uid = holders[0]
                if uid not in forced:
                    forced.add(uid)
                    for tt in (champs_meta[uid].get("traits") or ()):
                        if tt in obs:
                            obs[tt] -= 1
                            if obs[tt] <= 0:
                                del obs[tt]

    pref_set = {u for u in (preferred_units or ()) if u in champs_meta}
    seed_set = {u for u in (seed_units or ()) if u in champs_meta}
    bought_set = {u for u in (bought_units or ()) if u in champs_meta}
    unlocked_set = {u for u in (unlocked_units or ()) if u in champs_meta}
    prior_set = pref_set | seed_set | bought_set
    # Allow +1 slack above level for Tactician's Crown / New Recruit
    pop_limit = (int(level) + 1) if isinstance(level, int) and level > 0 else None

    def _allowed_at_level(cid: str, info: dict[str, Any]) -> bool:
        if cid in seed_set or cid in bought_set or cid in unlocked_set:
            return True
        if not isinstance(level, int) or level <= 0:
            return True
        cost = int(info.get("cost") or 1)
        ulk = info.get("unlock")
        if isinstance(ulk, dict) and ulk:
            req_lv = ulk.get("level_required")
            if isinstance(req_lv, int) and req_lv > level:
                return False
            # Conditional unlock units (e.g. Kobuko, Kayle) cannot appear out of thin air in early game
            # unless observed in shop/recap/unlocked_set; fallback relaxes this if no standard board fits.
            if level <= 6:
                return False
        # Lv1-4 have 0% 4-cost shop odds; Lv5 has only 2% 4-cost odds (if bought/rolled, bought_set allows it).
        if level <= 5 and cost >= 4:
            return False
        if level <= 6 and cost >= 5:
            return False
        return True

    def _run_dfs(
        target_obs: dict[str, int],
        *,
        allow_hidden_inactive: bool,
        enforce_level_gate: bool = True,
        sol_limit: int | None = None,
        node_limit: int | None = None,
    ) -> tuple[list[frozenset[str]], bool]:
        cands: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
        for cid, info in champs_meta.items():
            if cid in forced:
                continue
            if enforce_level_gate and not _allowed_at_level(cid, info):
                continue
            ct = [t for t in (info.get("traits") or ()) if t in traits_meta and t != COLLAB_TRAIT_ID]
            if not ct:
                continue
            vis = [t for t in ct if t in target_obs]
            hid = [t for t in ct if t not in raw_obs]
            if not vis:
                continue
            if hid:
                if not allow_hidden_inactive:
                    continue
                # Unique (1/1) traits always sort near the top of the rail and never overflow off page 1.
                if any(
                    (traits_meta[t].get("is_unique") or int(traits_meta[t].get("min_units") or 2) <= 1)
                    for t in hid
                ):
                    continue
            cands.append((cid, tuple(vis), tuple(hid)))

        solutions: list[frozenset[str]] = []
        nodes = 0
        aborted = False
        effective_sol_limit = int(sol_limit or max_solutions)
        effective_node_limit = int(node_limit or max_nodes)
        early_lv = isinstance(level, int) and 0 < level <= 6

        def dfs(
            rem: dict[str, int],
            chosen: set[str],
            hid_counts: dict[str, int],
            cand_list: list[tuple[str, tuple[str, ...], tuple[str, ...]]],
        ) -> None:
            nonlocal nodes, aborted
            if len(solutions) >= effective_sol_limit or nodes >= effective_node_limit:
                if nodes >= effective_node_limit:
                    aborted = True
                return
            nodes += 1
            if not rem:
                if pop_limit is None or len(chosen) <= pop_limit:
                    solutions.append(frozenset(chosen))
                return
            if pop_limit is not None and len(chosen) >= pop_limit:
                return

            valid = [
                (cid, vis, hid) for cid, vis, hid in cand_list
                if all(rem.get(t, 0) > 0 for t in vis)
                and (
                    not hid
                    or all(hid_counts.get(t, 0) + 1 < int(traits_meta[t].get("min_units") or 2) for t in hid)
                )
            ]
            best_t = None
            best_h = None
            for t, need in rem.items():
                h = [c for c in valid if t in c[1]]
                if len(h) < need:
                    return
                if best_h is None or (len(h), -need) < (len(best_h), -rem[best_t]):
                    best_t = t
                    best_h = h
            if best_t is None or best_h is None:
                return
            need = rem[best_t]
            if early_lv:
                ordered = sorted(
                    best_h,
                    key=lambda x: (
                        0 if x[0] in bought_set else (1 if x[0] in seed_set else 2),
                        1 if (int((champs_meta.get(x[0]) or {}).get("cost") or 1) >= 4 and x[0] not in (bought_set | seed_set)) else 0,
                        int((champs_meta.get(x[0]) or {}).get("cost") or 1),
                        0 if x[0] in pref_set else 1,
                        len(x[2]),
                        x[0],
                    ),
                )
            else:
                ordered = sorted(
                    best_h,
                    key=lambda x: (
                        0 if x[0] in bought_set else (1 if x[0] in prior_set else 2),
                        len(x[2]),
                        int((champs_meta.get(x[0]) or {}).get("cost") or 1),
                        x[0],
                    ),
                )
            for comb in combinations(ordered, need):
                new_rem = dict(rem)
                new_chosen = set(chosen)
                new_hid = dict(hid_counts) if allow_hidden_inactive else hid_counts
                ok = True
                for cid, vis, hid in comb:
                    new_chosen.add(cid)
                    for tt in vis:
                        if new_rem.get(tt, 0) <= 0:
                            ok = False
                            break
                        new_rem[tt] -= 1
                        if new_rem[tt] == 0:
                            del new_rem[tt]
                    if not ok:
                        break
                    if allow_hidden_inactive and hid:
                        for ht in hid:
                            new_hid[ht] = new_hid.get(ht, 0) + 1
                            if new_hid[ht] >= int(traits_meta[ht].get("min_units") or 2):
                                ok = False
                                break
                        if not ok:
                            break
                if not ok:
                    continue
                next_cands = [c for c in valid if c[0] not in new_chosen]
                dfs(new_rem, new_chosen, new_hid, next_cands)

        dfs(dict(target_obs), set(forced), {}, cands)
        return solutions, aborted

    mode = "exact"
    solutions, _ = _run_dfs(obs, allow_hidden_inactive=False, enforce_level_gate=True)

    # S19 K/DA counts total star levels across K/DA units (e.g. a single 3★ Kai'Sa shows '3 K/DA' for 3★/5★).
    # When strict unit-count == K/DA count yields 0 boards, try valid distinct-unit counts ceil(stars/3)..stars-1.
    def _try_kda_star_relax(*, allow_hidden: bool, enforce_gate: bool, n_lim: int | None = None) -> list[frozenset[str]]:
        kda_cnt = obs.get(KDA_TRAIT_ID, 0)
        if kda_cnt < 2:
            return []
        min_units = max(1, (kda_cnt + 2) // 3)
        for u_cnt in range(min_units, kda_cnt):
            obs_kda = dict(obs)
            obs_kda[KDA_TRAIT_ID] = u_cnt
            sols_k, _ = _run_dfs(
                obs_kda,
                allow_hidden_inactive=allow_hidden,
                enforce_level_gate=enforce_gate,
                sol_limit=max(max_solutions, 64) if allow_hidden else max_solutions,
                node_limit=n_lim,
            )
            if sols_k:
                return sols_k
        return []

    if not solutions and obs.get(KDA_TRAIT_ID, 0) >= 2:
        kda_sols = _try_kda_star_relax(allow_hidden=False, enforce_gate=True)
        if kda_sols:
            solutions = kda_sols
            mode = "kda_star"

    # Relax grey inactive 3+ breakpoint traits (e.g. 2/3 True Damage / Pentakill / Ionic) from 1 -> 2
    # when strict count=1 yields 0 valid boards!
    if not solutions and inactive_expandable:
        exp_tids = [t for t in inactive_expandable if t in obs]
        for tid in exp_tids:
            obs_try = dict(obs)
            obs_try[tid] = obs_try[tid] + 1
            sols_try, _ = _run_dfs(obs_try, allow_hidden_inactive=False, enforce_level_gate=True)
            if sols_try:
                solutions.extend(sols_try)
                mode = "inactive_2of3"
                if len(solutions) >= max_solutions:
                    break
        if not solutions and len(exp_tids) >= 2:
            for t1, t2 in combinations(exp_tids[:5], 2):
                obs_try = dict(obs)
                obs_try[t1] = obs_try[t1] + 1
                obs_try[t2] = obs_try[t2] + 1
                sols_try, _ = _run_dfs(obs_try, allow_hidden_inactive=False, enforce_level_gate=True)
                if sols_try:
                    solutions.extend(sols_try)
                    mode = "inactive_2of3"
                    if len(solutions) >= max_solutions:
                        break

    # When left rail is full (9 visible rows -> '1+'/'2+' page-1 overflow likely!) or >=5 traits with 0 exact boards
    # (e.g. combat VFX hid 1-2 bottom grey traits), solve allowing inactive 1-count non-unique traits to sit off-page.
    overflow_node_cap = max(max_nodes, 15000)
    rail_is_full = visible_trait_rows >= 9
    early_all_high_cost = bool(
        solutions
        and rail_is_full
        and isinstance(level, int)
        and 0 < level <= 6
        and all(
            any(
                int((champs_meta.get(u) or {}).get("cost") or 1) >= 4 and u not in (bought_set | seed_set)
                for u in s
            )
            for s in solutions
        )
    )
    if (not solutions and (visible_trait_rows >= 5 or (len(raw_obs) + len(forced)) >= 5)) or early_all_high_cost:
        ov_sols, _ = _run_dfs(
            obs,
            allow_hidden_inactive=True,
            enforce_level_gate=True,
            sol_limit=max(max_solutions, 64),
            node_limit=overflow_node_cap,
        )
        if not ov_sols and obs.get(KDA_TRAIT_ID, 0) >= 2:
            ov_sols = _try_kda_star_relax(allow_hidden=True, enforce_gate=True, n_lim=overflow_node_cap)
        if ov_sols:
            # Prefer pure low-cost overflow boards at Lv<=6 over unbought 4-cost exact hallucinations
            low_ov = [
                s for s in ov_sols
                if not any(
                    int((champs_meta.get(u) or {}).get("cost") or 1) >= 4 and u not in (bought_set | seed_set)
                    for u in s
                )
            ]
            if early_all_high_cost and low_ov:
                solutions = low_ov
                mode = "overflow"
            elif not solutions:
                solutions = ov_sols
                mode = "overflow"

    # Safety fallback: if level gating blocked a genuine carousel/orb 4-5 cost unit, re-run without level gate.
    if not solutions and isinstance(level, int) and level > 0:
        solutions, _ = _run_dfs(obs, allow_hidden_inactive=False, enforce_level_gate=False)
        if not solutions and obs.get(KDA_TRAIT_ID, 0) >= 2:
            kda_sols = _try_kda_star_relax(allow_hidden=False, enforce_gate=False)
            if kda_sols:
                solutions = kda_sols
                mode = "kda_star"
        if not solutions and (visible_trait_rows >= 5 or (len(raw_obs) + len(forced)) >= 5):
            mode = "overflow"
            solutions, _ = _run_dfs(
                obs,
                allow_hidden_inactive=True,
                enforce_level_gate=False,
                sol_limit=max(max_solutions, 64),
                node_limit=overflow_node_cap,
            )
            if not solutions and obs.get(KDA_TRAIT_ID, 0) >= 2:
                solutions = _try_kda_star_relax(allow_hidden=True, enforce_gate=False, n_lim=overflow_node_cap)

    if not solutions:
        # Graceful fallback: never hallucinate; keep forced unique-trait champs + trait-consistent seed units.
        consistent_seeds = {
            u for u in seed_set
            if any(t in raw_obs for t in (champs_meta[u].get("traits") or ()))
        }
        return {
            "certain": set(forced),
            "inferred": set(forced) | consistent_seeds,
            "solutions": 0,
            "mode": "fallback",
        }

    certain = set.intersection(*(set(s) for s in solutions))
    if prior_set:
        is_early_lv = isinstance(level, int) and 0 < level <= 6

        def _sol_score(s: frozenset[str]) -> tuple[int, ...]:
            unbought_high = sum(
                1 for u in s
                if int((champs_meta.get(u) or {}).get("cost") or 1) >= 4 and u not in (bought_set | seed_set)
            )
            total_cost = sum(int((champs_meta.get(u) or {}).get("cost") or 1) for u in s)
            if is_early_lv:
                return (
                    len(s & bought_set),
                    len(s & seed_set),
                    -unbought_high,
                    len(s & pref_set),
                    -total_cost,
                    -len(s),
                )
            return (
                len(s & bought_set),
                len(s & seed_set),
                len(s & pref_set),
                -total_cost,
                -len(s),
            )

        best_sol = max(solutions, key=_sol_score)
        # Only promote non-certain units that are both in an exact valid board AND in prior_set (locked comp / bought / recap).
        inferred = certain | (set(best_sol) & prior_set)
    else:
        inferred = set(certain)
    return {
        "certain": certain,
        "inferred": inferred,
        "solutions": len(solutions),
        "mode": mode,
    }


