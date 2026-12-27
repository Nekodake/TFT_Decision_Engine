"""Golden Spatula (金铲铲之战 / JCC) rankings fetcher, normalizer, CDN mirror, and Catalog overlay.

Primary public source: https://www.dataj.cc (Next.js App Router SSR payloads for CN JCC S19):
  - /comp          : Ranked comps, win/top4/avg/pick rates, sample counts, carry/star flags
  - /comp/{compId} : 4x7 hex positioning, native JCC team code (【阵容码】#...), placement distribution,
                     and per-comp recommended augments
  - /equip         : Item ID -> CN name table + item avg/top4/win stats
  - /hex           : Augment stats + stage-specific (2-1 / 3-2 / 4-2) avg/top4/win stats
  - /hero          : Hero stats + per-hero recommended equipment stats

All entity names are resolved against TDE's shared S19 Data Dragon Catalog so JCC mode reuses
all local champion portraits, item icons, recipes, S19 mechanics, and overlay rendering cleanly.
"""
from __future__ import annotations

import concurrent.futures
from copy import deepcopy
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re
import urllib.request

from . import GITHUB_REPO, diagnostics as debug
from .data import ASSETS, DATA, HTTP_HEADERS, Catalog, normalized
from .models import now

JCC_PROVIDER = "金铲铲大数据 (dataj.cc)"
DATAJ_BASE = "https://www.dataj.cc"
DATAJ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# Known CN name spelling differences between JCC (金铲铲) and TFT PC Data Dragon (国服云顶)
_JCC_CHAMPION_ALIASES: dict[str, str] = {
    "烈娜塔戈拉斯克": "烈娜塔",
    "努努和威朗普": "努努",
    "努努与威朗普": "努努",
    "德莱厄斯": "诺克萨斯之手",
    "布里茨": "布里茨",
    "雷克赛": "雷克塞",
    "塔姆肯奇": "塔姆",
    "厄运小姐": "厄运小姐",
    "崔丝塔娜": "崔丝塔娜",
    "卡莎": "卡莎",
    "蒙多医生": "蒙多医生",
    "科加斯": "科加斯",
    "可酷伯": "可酷伯",
}

_JCC_ITEM_ALIASES: dict[str, str] = {
    "巨人捕手": "巨人杀手",
    "光明版巨人捕手": "光明版巨人杀手",
    "汲取剑": "饮血剑",
    "光明版汲取剑": "光明版饮血剑",
    "班克斯的魔法帽": "灭世者的死亡之帽",
    "光明版班克斯的魔法帽": "光明版灭世者的死亡之帽",
    "秘法手套": "窃贼手套",
    "光明版秘法手套": "光明版窃贼手套",
    "锐利之刃": "死亡之刃",
    "光明版锐利之刃": "光明版死亡之刃",
    "青龙刀": "朔极之矛",
    "法爆": "珠光护手",
    "羊刀": "鬼索的狂暴之刃",
    "无尽": "无尽之刃",
    "板甲": "石像鬼石板甲",
    "狂徒": "狂徒铠甲",
    "鬼书": "莫雷洛秘典",
    "科技枪": "海克斯科技枪刃",
    "血手": "斯特拉克的挑战护手",
    "护手": "斯特拉克的挑战护手",
    "冰霜之心": "圣盾使的誓约",
}


def jcc_mirror_urls(season: int) -> tuple[str, ...]:
    """Return China-accessible multi-CDN mirror URLs for JCC gzipped rankings snapshots."""
    tag = f"rankings-jcc-s{int(season)}"
    fname = f"rankings_jcc_s{int(season)}.json.gz"
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}/{fname}"
    return (
        f"https://edgeone.gh-proxy.com/{raw_url}",
        f"https://gh-proxy.org/{raw_url}",
        f"https://gh-proxy.com/{raw_url}",
        f"https://fastly.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        f"https://gcore.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        raw_url,
    )


def local_jcc_snapshot_path(season: int = 19, *, data_dir: Path | None = None) -> Path:
    base = Path(data_dir) if data_dir is not None else DATA
    return base / "jcc" / f"rankings_jcc_s{int(season)}.json.gz"


def bundled_jcc_snapshot_path(season: int = 19) -> Path:
    return ASSETS / f"rankings_jcc_s{int(season)}.json.gz"


def _read_gzip_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_local_jcc_snapshot(snapshot: dict, season: int = 19, *, path: Path | None = None) -> Path:
    target = Path(path) if path is not None else local_jcc_snapshot_path(season)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(gzip.compress(payload, compresslevel=6))
    tmp.replace(target)
    return target


def load_local_jcc_snapshot(season: int = 19, *, data_dir: Path | None = None) -> dict | None:
    """Load newest valid JCC snapshot from user data/jcc/ or bundled assets/."""
    cand_local = _read_gzip_json(local_jcc_snapshot_path(season, data_dir=data_dir))
    cand_bundle = _read_gzip_json(bundled_jcc_snapshot_path(season))
    cands = [
        c for c in (cand_local, cand_bundle)
        if isinstance(c, dict) and int(c.get("season") or 0) == int(season) and isinstance(c.get("comps"), list) and c["comps"]
    ]
    if not cands:
        return None
    cands.sort(key=lambda c: str(c.get("fetched_at") or ""), reverse=True)
    return cands[0]


def fetch_jcc_rankings_mirror(season: int = 19, timeout: float = 6.0) -> dict | None:
    """Concurrently race China CDN mirrors for the JCC rankings snapshot."""
    urls = jcc_mirror_urls(season)

    def _get(url: str) -> dict | None:
        try:
            req = urllib.request.Request(url, headers={**HTTP_HEADERS, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) >= 400:
                    return None
                raw = resp.read(16 * 1024 * 1024)
            if not raw:
                return None
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            data = json.loads(raw.decode("utf-8"))
            if (
                isinstance(data, dict)
                and int(data.get("season") or 0) == int(season)
                and isinstance(data.get("comps"), list)
                and len(data["comps"]) >= 3
            ):
                data["_mirror_url"] = url
                return data
        except Exception:
            return None
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(7, len(urls))) as pool:
        futs = [pool.submit(_get, u) for u in urls]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res is not None:
                return res
    return None


# ---- dataj.cc Next.js RSC parser ----

def _fetch_rsc(url: str, timeout: float = 18.0) -> str:
    req = urllib.request.Request(url, headers=DATAJ_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read(16 * 1024 * 1024).decode("utf-8", errors="ignore")
    pushes = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    parts: list[str] = []
    for chunk in pushes:
        try:
            parts.append(json.loads('"' + chunk + '"'))
        except Exception:
            continue
    return "".join(parts)


def _extract_json_after(rsc: str, marker: str):
    idx = rsc.find(marker)
    if idx < 0:
        return None
    dec = json.JSONDecoder()
    obj, _ = dec.raw_decode(rsc[idx + len(marker) :])
    return obj


def _tier_from_avg(avg: float | None) -> str:
    if avg is None:
        return "B"
    if avg <= 4.10:
        return "S"
    if avg <= 4.38:
        return "A"
    if avg <= 4.65:
        return "B"
    return "C"


def _resolve_entity(catalog: Catalog, name: str, kind: str, *, extra_aliases: dict[str, str] | None = None) -> str | None:
    text = str(name or "").strip()
    if not text:
        return None
    rid = catalog.resolve(text, kind)
    if rid:
        return rid
    if extra_aliases:
        alias = extra_aliases.get(text)
        if alias:
            rid = catalog.resolve(alias, kind)
            if rid:
                return rid
    # Prefix/suffix cleanup for emblem/radiant/artifact variants
    cleaned = text.replace("·", "").replace(" ", "")
    rid = catalog.resolve(cleaned, kind)
    if rid:
        return rid
    # Fuzzy exact-substring match against catalog entity Chinese names (safe for long names >= 3 chars)
    norm = normalized(text)
    if len(norm) >= 3:
        best_id, best_delta = None, 999
        for eid, entry in (catalog.entities.get(kind) or {}).items():
            ename = normalized(str(entry.get("name") or ""))
            if not ename:
                continue
            if norm == ename:
                return eid
            if len(ename) >= 2 and (norm.startswith(ename) or ename.startswith(norm)):
                delta = abs(len(norm) - len(ename))
                if delta < best_delta and delta <= 4:
                    best_delta = delta
                    best_id = eid
        if best_id:
            return best_id
    return None


def _parse_position(pos_str: str | None) -> tuple[int, int] | None:
    """Convert dataj.cc 1-indexed 'row,col' (row 1..4 top->bottom, col 1..7 left->right) to 0-indexed (r, c)."""
    if not pos_str or "," not in str(pos_str):
        return None
    try:
        r_s, c_s = str(pos_str).split(",", 1)
        r = int(r_s.strip()) - 1
        c = int(c_s.strip()) - 1
        if 0 <= r < 4 and 0 <= c < 7:
            return r, c
    except ValueError:
        return None
    return None


def _infer_levelling(heroes: list[dict], comp_name: str) -> str:
    three_star_costs = [int(h.get("price") or 0) for h in heroes if h.get("heroStarNum") == 3]
    if three_star_costs:
        c = max(three_star_costs)
        if c == 1:
            return "lvl 5"
        if c == 2:
            return "lvl 6"
        if c == 3:
            return "lvl 7"
    if any(k in comp_name for k in ("95", "九五", "17", "10级")):
        return "Fast 9"
    carry_costs = [int(h.get("price") or 0) for h in heroes if h.get("isCarry")]
    if carry_costs:
        if max(carry_costs) >= 5:
            return "Fast 9"
        if max(carry_costs) == 4:
            return "Fast 8"
    return "Standard"


def fetch_dataj_snapshot(
    base_catalog: Catalog,
    *,
    max_comps: int = 40,
    max_detail_workers: int = 6,
    timeout: float = 18.0,
) -> dict:
    """Fetch live CN Golden Spatula S19 rankings from dataj.cc and normalize into TDE's snapshot schema."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f_comp = pool.submit(_fetch_rsc, f"{DATAJ_BASE}/comp", timeout)
        f_equip = pool.submit(_fetch_rsc, f"{DATAJ_BASE}/equip", timeout)
        f_hex = pool.submit(_fetch_rsc, f"{DATAJ_BASE}/hex", timeout)
        f_hero = pool.submit(_fetch_rsc, f"{DATAJ_BASE}/hero", timeout)
        rsc_comp = f_comp.result()
        rsc_equip = f_equip.result()
        rsc_hex = f_hex.result()
        rsc_hero = f_hero.result()

    comp_rows = _extract_json_after(rsc_comp, '"initialRows":') or []
    equip_rows = _extract_json_after(rsc_equip, '"initialRows":') or []
    hex_rows = _extract_json_after(rsc_hex, '"initialRows":') or []
    hero_rows = _extract_json_after(rsc_hero, '"initialRows":') or []

    # Extract latest JCC gameVersion (e.g. "19.2d") & setId
    game_versions = _extract_json_after(rsc_comp, '"gameVersions":') or []
    patch = base_catalog.patch
    season = int(base_catalog.season)
    battle_count = 0
    if isinstance(game_versions, list) and game_versions:
        latest_gv = game_versions[0]
        if isinstance(latest_gv, dict):
            if latest_gv.get("gameVersion"):
                patch = str(latest_gv["gameVersion"]).strip()
            if latest_gv.get("setId"):
                season = int(latest_gv["setId"])
            battle_count = int(latest_gv.get("battleCount") or 0)

    if not comp_rows:
        raise ValueError("dataj.cc 未返回有效金铲铲阵容列表")

    # 1. Build equipId -> (resolved_id, cn_name) dictionary & item stats
    equip_id_to_tde: dict[str, str] = {}
    equip_id_to_name: dict[str, str] = {}
    items_stats: dict[str, dict] = {}
    unresolved_items: list[str] = []
    for row in equip_rows:
        if not isinstance(row, dict):
            continue
        eid_raw = str(row.get("equipId") or "")
        ename = str(row.get("name") or "").strip()
        if not eid_raw or not ename:
            continue
        equip_id_to_name[eid_raw] = ename
        tid = _resolve_entity(base_catalog, ename, "items", extra_aliases=_JCC_ITEM_ALIASES)
        if tid:
            equip_id_to_tde[eid_raw] = tid
            avg = float(row["avgPlacement"]) if row.get("avgPlacement") is not None else None
            items_stats[tid] = {
                "name": ename,
                "count": int(row.get("sampleCount") or 0),
                "avg": avg,
                "top4": round(float(row.get("top4Rate") or 0.0) / 100.0, 4),
                "win": round(float(row.get("topRate") or 0.0) / 100.0, 4),
                "play_rate": float(row.get("playRate") or 0.0),
            }
        else:
            unresolved_items.append(ename)

    # 2. Build heroId -> resolved_id + per-hero unit_items (MetaTFT-compatible structure!)
    hero_id_to_tde: dict[str, str] = {}
    unit_items_units: dict[str, dict] = {}
    unresolved_heroes: list[str] = []
    for row in hero_rows:
        if not isinstance(row, dict):
            continue
        hid_raw = str(row.get("heroId") or "")
        hname = str(row.get("name") or "").strip()
        if not hname:
            continue
        tid = _resolve_entity(base_catalog, hname, "champions", extra_aliases=_JCC_CHAMPION_ALIASES)
        if tid:
            if hid_raw:
                hero_id_to_tde[hid_raw] = tid
            rec_items = []
            for eq in row.get("recommendedEquips") or []:
                if not isinstance(eq, dict):
                    continue
                eq_tde = equip_id_to_tde.get(str(eq.get("equipId") or "")) or _resolve_entity(
                    base_catalog, str(eq.get("name") or ""), "items", extra_aliases=_JCC_ITEM_ALIASES
                )
                if eq_tde:
                    rec_items.append({
                        "itemName": eq_tde,
                        "count": int(eq.get("sampleCount") or 0),
                        "playRate": float(eq.get("playRate") or 0.0),
                    })
            if rec_items:
                unit_items_units[tid] = {"items": rec_items}
        else:
            unresolved_heroes.append(hname)

    # 3. Build stage-specific augment ratings (2-1 / 3-2 / 4-2 / All)
    augment_tiers: dict[str, dict[str, dict]] = {"2-1": {}, "3-2": {}, "4-2": {}, "All": {}}
    flat_tiers: dict[str, str] = {}
    unresolved_augments: list[str] = []
    for row in hex_rows:
        if not isinstance(row, dict):
            continue
        aname = str(row.get("name") or "").strip()
        if not aname:
            continue
        aid = _resolve_entity(base_catalog, aname, "augments")
        if not aid:
            unresolved_augments.append(aname)
            continue
        avg_all = float(row["avgPlacement"]) if row.get("avgPlacement") is not None else None
        cnt_all = int(row.get("sampleCount") or 0)
        tier_all = _tier_from_avg(avg_all)
        flat_tiers[aid] = tier_all
        augment_tiers["All"][aid] = {
            "tier": tier_all,
            "avg": avg_all,
            "top4": round(float(row.get("top4Rate") or 0.0) / 100.0, 4),
            "win": round(float(row.get("topRate") or 0.0) / 100.0, 4),
            "count": cnt_all,
            "provider": JCC_PROVIDER,
        }
        for rs in row.get("roundStats") or []:
            if not isinstance(rs, dict):
                continue
            rlabel = str(rs.get("roundLabel") or "").strip()
            rcnt = int(rs.get("sampleCount") or 0)
            if rlabel in ("2-1", "3-2", "4-2") and rcnt >= 20 and rs.get("avgPlacement") is not None:
                ravg = float(rs["avgPlacement"])
                augment_tiers[rlabel][aid] = {
                    "tier": _tier_from_avg(ravg),
                    "avg": ravg,
                    "top4": round(float(rs.get("top4Rate") or 0.0) / 100.0, 4),
                    "win": round(float(rs.get("topRate") or 0.0) / 100.0, 4),
                    "count": rcnt,
                    "provider": JCC_PROVIDER,
                }

    # 4. Fetch detail pages (/comp/{compId}) concurrently for exact 4x7 positions, JCC gameCode, & rec hexes
    selected_rows = [r for r in comp_rows if isinstance(r, dict) and r.get("compId")][:max_comps]
    details_by_id: dict[str, tuple[dict | None, dict | None]] = {}

    def _fetch_detail(comp_id: str) -> tuple[str, dict | None, dict | None]:
        try:
            rsc = _fetch_rsc(f"{DATAJ_BASE}/comp/{comp_id}", timeout=timeout)
            comp_obj = _extract_json_after(rsc, '"initialComp":') or _extract_json_after(rsc, '"comp":')
            hex_obj = _extract_json_after(rsc, '"initialRecommendedHexes":')
            return comp_id, comp_obj if isinstance(comp_obj, dict) else None, hex_obj if isinstance(hex_obj, dict) else None
        except Exception:
            return comp_id, None, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_detail_workers) as pool:
        futs = [pool.submit(_fetch_detail, str(r["compId"])) for r in selected_rows]
        for fut in concurrent.futures.as_completed(futs):
            cid, cobj, hobj = fut.result()
            details_by_id[cid] = (cobj, hobj)

    # 5. Normalize all JCC comps into TDE-compatible structures
    normalized_comps: list[dict] = []
    raw_stats_results: list[dict] = []
    raw_cluster_details: dict[str, dict] = {}

    for idx, row in enumerate(selected_rows):
        cid = str(row["compId"])
        detail_obj, rec_hex_obj = details_by_id.get(cid, (None, None))
        src = detail_obj or row

        name = str(src.get("name") or row.get("name") or f"阵容 {cid}").strip()
        heroes = src.get("heroes") or row.get("heroes") or []
        equips = src.get("equips") or row.get("equips") or []
        traits_raw = src.get("traits") or row.get("traits") or []

        # Map compHeroId -> equips list AND heroId -> equips list
        eq_by_comp_hero: dict[str, list[str]] = {}
        eq_by_hero_id: dict[str, list[str]] = {}
        for eq in equips:
            if not isinstance(eq, dict):
                continue
            eq_tde = equip_id_to_tde.get(str(eq.get("equipId") or ""))
            if not eq_tde:
                continue
            chid = str(eq.get("compHeroId") or "")
            hid = str(eq.get("heroId") or "")
            if chid:
                eq_by_comp_hero.setdefault(chid, []).append(eq_tde)
            if hid:
                eq_by_hero_id.setdefault(hid, []).append(eq_tde)

        # Sort heroes: carries first -> sub-carries -> core -> higher price
        sorted_heroes = sorted(
            [h for h in heroes if isinstance(h, dict)],
            key=lambda h: (
                0 if h.get("isCarry") else (1 if h.get("isSubCarry") else (2 if h.get("isCore") else 3)),
                -(int(h.get("price") or 0)),
            ),
        )

        unit_ids: list[str] = []
        builds: list[dict] = []
        position_units: list[dict] = []
        three_star_ids: list[str] = []
        seen_units: set[str] = set()

        for h in sorted_heroes:
            hid_raw = str(h.get("heroId") or "")
            hname = str(h.get("heroName") or "").strip()
            uid = hero_id_to_tde.get(hid_raw) or _resolve_entity(
                base_catalog, hname, "champions", extra_aliases=_JCC_CHAMPION_ALIASES
            )
            if not uid or uid in seen_units:
                continue
            seen_units.add(uid)
            unit_ids.append(uid)

            chid = str(h.get("id") or "")
            hero_items = list(eq_by_comp_hero.get(chid) or eq_by_hero_id.get(hid_raw) or [])
            stars = 3 if h.get("heroStarNum") == 3 else 2
            if stars == 3:
                three_star_ids.append(uid)

            if hero_items or h.get("isCarry") or h.get("isSubCarry"):
                # Keep unique order while allowing duplicate craft items in detail display
                builds.append({
                    "unit": uid,
                    "items": hero_items[:3],
                    "primary": bool(h.get("isCarry")),
                })

            pos = _parse_position(h.get("position"))
            if pos is not None:
                r, c = pos
                position_units.append({
                    "id": uid,
                    "name": base_catalog.name(uid),
                    "row": r,
                    "col": c,
                    "board_index": r * 7 + c,
                    "stars": stars,
                    "items": hero_items[:3],
                })

        if len(unit_ids) < 3:
            continue

        # Traits
        trait_ids: list[str] = []
        for tr in traits_raw:
            if isinstance(tr, dict):
                tr_id = _resolve_entity(base_catalog, str(tr.get("name") or ""), "traits")
                if tr_id and tr_id not in trait_ids:
                    trait_ids.append(tr_id)

        # Stats (dataj.cc rates are 0..100 percentages -> normalize to 0..1 floats)
        count = int(src.get("sampleCount") or row.get("sampleCount") or 0)
        avg = float(src.get("avgPlacement") or row.get("avgPlacement") or 4.5)
        top4 = min(1.0, max(0.0, float(src.get("top4Rate") or row.get("top4Rate") or 0.0) / 100.0))
        win = min(top4, max(0.0, float(src.get("topRate") or row.get("topRate") or 0.0) / 100.0))
        pick_rate = float(src.get("pickRate") or row.get("pickRate") or 0.0)
        tier = str(src.get("tier") or row.get("tier") or _tier_from_avg(avg)).strip()
        game_code = str(src.get("gameCode") or "").strip()
        levelling = _infer_levelling(sorted_heroes, name)

        # Recommended augments from detail page
        rec_aug_names: list[str] = []
        if isinstance(rec_hex_obj, dict):
            for hx in (rec_hex_obj.get("hexes") or [])[:6]:
                if isinstance(hx, dict) and hx.get("name"):
                    rec_aug_names.append(str(hx["name"]).strip())
        augments_tip = ("高出场推荐强化：" + " / ".join(rec_aug_names)) if rec_aug_names else ""

        # Placement distribution (if available as list of 8 ints or percentages)
        places: list[int] = []
        pdist = src.get("placementDistribution")
        if isinstance(pdist, list) and len(pdist) == 8:
            try:
                if all(isinstance(v, dict) and "count" in v for v in pdist):
                    places = [int(v["count"]) for v in pdist]
                elif all(isinstance(v, int) for v in pdist):
                    places = list(pdist)
            except Exception:
                places = []

        comp_entry = {
            "id": f"jcc_{cid}",
            "comp_id": cid,
            "name": name,
            "tier": tier,
            "display_order": idx,
            "units": unit_ids,
            "traits": trait_ids,
            "builds": builds,
            "prefer_comp_builds": True,
            "position_units": position_units,
            "game_code": game_code,
            "recommended_augments": rec_aug_names,
            "augments_tip": augments_tip,
            "count": count,
            "min_samples": 100,
            "avg": round(avg, 2),
            "top4": round(top4, 4),
            "win": round(win, 4),
            "pick_rate": round(pick_rate, 3),
            "source_url": f"{DATAJ_BASE}/comp/{cid}",
            "source_patch": patch,
            "updated_at": now(),
        }
        normalized_comps.append(comp_entry)

        raw_stats_results.append({
            "cluster": f"jcc_{cid}",
            "count": count,
            "places": places if (len(places) == 8 and sum(places) == count) else [],
        })
        raw_cluster_details[f"jcc_{cid}"] = {
            "levelling": levelling,
            "stars": three_star_ids,
            "builds": [
                {"unit": b["unit"], "buildName": b["items"], "count": None, "avg": None}
                for b in builds if b.get("items")
            ],
            "overall": {"count": count},
        }

    return {
        "schema": 1,
        "client": "jcc",
        "provider": JCC_PROVIDER,
        "season": season,
        "patch": patch,
        "battle_count": battle_count,
        "fetched_at": now(),
        "source_url": f"{DATAJ_BASE}/comp",
        "comps": normalized_comps,
        "augment_tiers": augment_tiers,
        "tiers": flat_tiers,
        "items_stats": items_stats,
        "unit_items": {"units": unit_items_units},
        "raw_stats": {"results": raw_stats_results, "updated": int(datetime.now(timezone.utc).timestamp() * 1000)},
        "raw_cluster_details": raw_cluster_details,
        "diagnostics": {
            "comps_total": len(normalized_comps),
            "comps_with_positions": sum(1 for c in normalized_comps if c.get("position_units")),
            "comps_with_game_code": sum(1 for c in normalized_comps if c.get("game_code")),
            "equips_resolved": len(items_stats),
            "equips_unresolved": sorted(set(unresolved_items))[:20],
            "heroes_resolved": len(hero_id_to_tde),
            "heroes_unresolved": sorted(set(unresolved_heroes))[:20],
            "augments_resolved": len(flat_tiers),
            "augments_unresolved_count": len(set(unresolved_augments)),
        },
    }


def apply_jcc_snapshot(base_catalog: Catalog, jcc_snapshot: dict) -> Catalog:
    """Build a JCC-mode Catalog overlaying dataj.cc stats/comps/positions/augments onto shared S19 entities."""
    pack = deepcopy(base_catalog.pack)
    patch = str(jcc_snapshot.get("patch") or base_catalog.patch)
    pack["client_mode"] = "jcc"
    pack["patch"] = patch
    pack["fetched_at"] = jcc_snapshot.get("fetched_at") or now()
    pack["comps"] = deepcopy(jcc_snapshot.get("comps") or [])
    # Disable TFT Academy reference in JCC mode so all rankings/details stay 100% authentic CN JCC
    pack.pop("academy", None)
    pack["jcc_augment_tiers"] = deepcopy(jcc_snapshot.get("augment_tiers") or {})
    pack["jcc_items_stats"] = deepcopy(jcc_snapshot.get("items_stats") or {})
    if isinstance(jcc_snapshot.get("tiers"), dict) and jcc_snapshot["tiers"]:
        pack["tiers"] = deepcopy(jcc_snapshot["tiers"])
    pack.pop("_raw_tier_index", None)

    pack["statistics_metadata"] = {
        "provider": JCC_PROVIDER,
        "cluster_id": f"jcc-{patch}",
        "queue_id": "jcc_ranked",
        "tft_set": f"TFTSet{jcc_snapshot.get('season') or base_catalog.season}",
        "updated_at": jcc_snapshot.get("fetched_at") or now(),
        "battle_count": jcc_snapshot.get("battle_count") or 0,
        "rank_filter": "国服金铲铲排位样本",
        "region_filter": "国服金铲铲之战",
    }
    pack["statistics_scope"] = f"国服金铲铲之战 S{jcc_snapshot.get('season') or base_catalog.season} ({patch}) · {JCC_PROVIDER}"

    raw = pack.setdefault("raw", {})
    raw["stats"] = deepcopy(jcc_snapshot.get("raw_stats") or {"results": []})
    raw["comps"] = {"results": {"data": {"cluster_details": deepcopy(jcc_snapshot.get("raw_cluster_details") or {})}}}
    if isinstance(jcc_snapshot.get("unit_items"), dict):
        raw["unit_items"] = deepcopy(jcc_snapshot["unit_items"])

    return Catalog(pack)
