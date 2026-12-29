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
from urllib.parse import unquote
import urllib.request

from . import GITHUB_REPO, diagnostics as debug
from .data import ASSETS, DATA, HTTP_HEADERS, Catalog, normalized
from .models import now

JCC_PROVIDER = "金铲铲大数据 (dataj.cc)"
JCC_GUIDE_PROVIDER = "金铲铲攻略 (datatft.com)"
DATAJ_BASE = "https://www.dataj.cc"
DATATFT_JCC_BASE = "https://jcc.datatft.com"
DATATFT_API_BASE = "https://api.datatft.com"
DATATFT_JCC_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": f"{DATATFT_JCC_BASE}/",
    "Origin": DATATFT_JCC_BASE,
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN",
    "App-Platform": "jcc",
}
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


_JCC_AUGMENT_ALIASES: dict[str, str] = {
    "拼盘天梯": "羁绊天梯",
    "核心位的觉悟": "C位的觉悟",
    "交给运气": "光明无赖",
    "爆点": "Drop",
    "爆点 I": "Drop",
    "爆点 II": "Drop II",
    "嘀嘀街区": "DD街区",
    "嘀嘀街区加强版": "DD街区+",
    "嘀个痛快！ I": "D个痛快！",
    "嘀个痛快！": "D个痛快！",
    "8级嘀干的传说": "8级D干的传说",
    "金鳞精粹": "金鳞精萃",
    "秘法帮派": "窃贼帮派",
    "秘法帮派 II": "窃贼帮派 II",
    "秘法帮派 II+": "窃贼帮派 II+",
    "秘法帮派 II++": "窃贼帮派 II++",
    "纹章树": "羁绊树",
    "纹章树+": "羁绊树+",
}


_JCC_HERO_AUGMENT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("他是电", "凯南强化", "凯南专属"), "DA_Kennen19_HeroAugment"),
    (("提伯斯", "安妮专属", "安妮强化"), "DA_Annie19_HeroAugment"),
    (("狂斧渐强音", "奥拉夫强化", "奥拉夫专属"), "DA_Olaf19_HeroAugment"),
    (("救生员", "雷克顿强化", "雷克顿专属"), "DA_Renekton19_HeroAugment"),
    (("爆梗重拳", "瑟提强化", "瑟提专属"), "DA_Sett19_HeroAugment"),
    (("齿痕", "伊莉丝强化", "伊莉丝专属"), "DA_Elise19_HeroAugment"),
    (("我又蹦又唱", "莉莉娅强化", "莉莉娅专属"), "DA_Lillia19_HeroAugment"),
)


def _infer_jcc_required_augments(comp_name: str, catalog: Catalog) -> list[str]:
    text = str(comp_name or "").strip()
    if not text:
        return []
    aug_entities = catalog.entities.get("augments") or {}
    for keywords, aug_id in _JCC_HERO_AUGMENT_RULES:
        if any(kw in text for kw in keywords) and aug_id in aug_entities:
            return [aug_id]
    return []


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


def _guide_counts(guides):
    comps = (guides or {}).get("comps") or []
    return {
        "guides_total": len(comps),
        "guides_with_positions": sum(1 for comp in comps if comp.get("position_units")),
        "guides_with_early": sum(1 for comp in comps if comp.get("early_units")),
    }


def restore_cached_guides(snapshot, guides):
    snapshot["guides"] = deepcopy(guides)
    snapshot.setdefault("diagnostics", {}).update(_guide_counts(guides), guides_source="cached")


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
    chosen = deepcopy(cands[0])
    # Never let a transient datatft.com hiccup wipe out the DataTFT guides tab:
    # if the newest snapshot lacks guides, inherit them from the bundled/older snapshot.
    if not (isinstance(chosen.get("guides"), dict) and chosen["guides"].get("comps")):
        for fallback in cands[1:]:
            fb_guides = fallback.get("guides")
            if isinstance(fb_guides, dict) and fb_guides.get("comps"):
                restore_cached_guides(chosen, fb_guides)
                break
    else:
        # Older local snapshots retained guides after a fetch failure but stored zero counts.
        diag = chosen.setdefault("diagnostics", {})
        counts = _guide_counts(chosen["guides"])
        if diag.get("guides_error") and not diag.get("guides_total"):
            diag["guides_source"] = "cached"
        diag.update(counts)
    return chosen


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
    include_guides: bool = True,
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

    # 2. Build heroId -> resolved_id + per-hero unit_items + official JCC portrait URLs
    hero_id_to_tde: dict[str, str] = {}
    hero_portraits: dict[str, str] = {}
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
            pic = str(row.get("picture") or "").strip()
            if pic.startswith(("https://", "http://")) and tid not in hero_portraits:
                hero_portraits[tid] = pic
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
            if rec_items or row.get("avgRank") is not None:
                entry_u: dict = {"items": rec_items}
                if row.get("avgRank") is not None:
                    entry_u["avg"] = round(float(row.get("avgRank") or 4.5), 2)
                if row.get("playRate") is not None:
                    entry_u["pick"] = round(float(row.get("playRate") or 0.0) / 100.0, 4)
                if row.get("sampleCount") is not None:
                    entry_u["count"] = int(row.get("sampleCount") or 0)
                if row.get("top4Rate") is not None:
                    entry_u["top4"] = round(float(row.get("top4Rate") or 0.0) / 100.0, 4)
                if row.get("topRate") is not None:
                    entry_u["win"] = round(float(row.get("topRate") or 0.0) / 100.0, 4)
                unit_items_units[tid] = entry_u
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
        aid = _resolve_entity(base_catalog, aname, "augments", extra_aliases=_JCC_AUGMENT_ALIASES)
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

        req_augs = _infer_jcc_required_augments(name, base_catalog)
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
            "required_augments": req_augs,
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

    guides_payload: dict | None = None
    guides_error: str | None = None
    if include_guides:
        try:
            guides_payload = fetch_datatft_jcc_guides(
                base_catalog,
                max_comps=max_comps,
                max_workers=max_detail_workers,
                timeout=min(timeout, 15.0),
            )
        except Exception as err:
            guides_error = str(err)
            debug.record("jcc.datatft_guides_skipped", error=guides_error)

    diag = {
        "comps_total": len(normalized_comps),
        "comps_with_positions": sum(1 for c in normalized_comps if c.get("position_units")),
        "comps_with_game_code": sum(1 for c in normalized_comps if c.get("game_code")),
        "equips_resolved": len(items_stats),
        "equips_unresolved": sorted(set(unresolved_items))[:20],
        "heroes_resolved": len(hero_id_to_tde),
        "heroes_unresolved": sorted(set(unresolved_heroes))[:20],
        "hero_portraits_count": len(hero_portraits),
        "augments_resolved": len(flat_tiers),
        "augments_unresolved_count": len(set(unresolved_augments)),
        **_guide_counts(guides_payload),
    }
    if guides_error:
        diag["guides_error"] = guides_error

    return {
        "schema": 2,
        "client": "jcc",
        "provider": JCC_PROVIDER,
        "season": season,
        "patch": patch,
        "battle_count": battle_count,
        "fetched_at": now(),
        "source_url": f"{DATAJ_BASE}/comp",
        "comps": normalized_comps,
        "guides": guides_payload,
        "hero_portraits": hero_portraits,
        "augment_tiers": augment_tiers,
        "tiers": flat_tiers,
        "items_stats": items_stats,
        "unit_items": {"units": unit_items_units},
        "raw_stats": {"results": raw_stats_results, "updated": int(datetime.now(timezone.utc).timestamp() * 1000)},
        "raw_cluster_details": raw_cluster_details,
        "diagnostics": diag,
    }


# ---- jcc.datatft.com curated guides & hex-board decoder ----

_DATATFT_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_DATATFT_MAP_CHARS = _DATATFT_ALPHA + "!<>" + "."
_DATATFT_EXCLUDED_EQUIP_IDS = {612, 545, 573, 2252}
_DATATFT_TAIL_EQUIP_IDS = {31004, 31005, 31006, 31007}


def _datatft_post(path: str, payload: dict, timeout: float = 12.0) -> dict:
    req = urllib.request.Request(
        f"{DATATFT_API_BASE}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers=DATATFT_JCC_HEADERS,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        obj = json.loads(resp.read(16 * 1024 * 1024).decode("utf-8", errors="ignore"))
    if not isinstance(obj, dict) or obj.get("code") != 1:
        raise ValueError(f"datatft {path} 返回异常: {obj.get('message') if isinstance(obj, dict) else obj}")
    return obj.get("data") or {}


def _fetch_datatft_h5_meta(season: int, timeout: float = 12.0) -> dict | None:
    """Dynamically locate and download jcc.datatft.com's static S{season} code dictionary."""
    hdrs = {"User-Agent": DATATFT_JCC_HEADERS["User-Agent"], "Referer": f"{DATATFT_JCC_BASE}/"}

    def _get_text(url: str) -> str:
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(16 * 1024 * 1024).decode("utf-8", errors="ignore")

    html = _get_text(f"{DATATFT_JCC_BASE}/")
    m_idx = re.search(r'src="(/assets/index-[^"]+\.js)"', html)
    if not m_idx:
        return None
    idx_js = _get_text(f"{DATATFT_JCC_BASE}{m_idx.group(1)}")
    m_ld = re.search(r'assets/loadData-[a-zA-Z0-9_\-]+\.js', idx_js)
    if not m_ld:
        return None
    ld_js = _get_text(f"{DATATFT_JCC_BASE}/{m_ld.group(0)}")
    m_h5 = re.search(rf'h5-data-cn-{int(season)}-[a-zA-Z0-9_\-]+\.json', ld_js)
    if not m_h5:
        return None
    return json.loads(_get_text(f"{DATATFT_JCC_BASE}/assets/{m_h5.group(0)}"))


def _build_datatft_code_tables(h5_meta: dict | None, season: int, base_catalog: Catalog) -> dict:
    """Build code -> TDE entity ID lookup maps matching jcc.datatft.com's encryptUtil."""
    hero_code_to_tde: dict[str, str] = {}
    hero_id_to_tde: dict[str, str] = {}
    equip_code_to_tde: dict[str, str] = {}
    equip_id_to_tde: dict[str, str] = {}
    hex_code_to_tde: dict[str, str] = {}
    if not isinstance(h5_meta, dict):
        return {
            "hero_code": hero_code_to_tde,
            "hero_id": hero_id_to_tde,
            "equip_code": equip_code_to_tde,
            "equip_id": equip_id_to_tde,
            "hex_code": hex_code_to_tde,
        }

    heros = h5_meta.get(f"heros{int(season)}") or []
    fallback_c = 0
    for h in heros:
        if not isinstance(h, dict):
            continue
        code = str(h.get("code") or "")
        if not code and fallback_c < len(_DATATFT_ALPHA):
            code = "z" + _DATATFT_ALPHA[fallback_c]
            fallback_c += 1
        uid = (
            base_catalog.resolve(str(h.get("key") or ""), "champions")
            or _resolve_entity(base_catalog, str(h.get("displayName") or ""), "champions", extra_aliases=_JCC_CHAMPION_ALIASES)
        )
        if uid:
            if code:
                hero_code_to_tde[code] = uid
            if h.get("chessId") is not None:
                hero_id_to_tde[str(h["chessId"])] = uid

    equips_raw = [e for e in (h5_meta.get(f"equips{int(season)}") or []) if isinstance(e, dict)]
    if int(season) == 11:
        equips_ord = equips_raw
    else:
        equips_ord = [
            e for e in equips_raw
            if e.get("equipId") not in _DATATFT_EXCLUDED_EQUIP_IDS and e.get("equipId") not in _DATATFT_TAIL_EQUIP_IDS
        ] + [e for e in equips_raw if e.get("equipId") in _DATATFT_TAIL_EQUIP_IDS]
    for idx, eq in enumerate(equips_ord):
        code = str(eq.get("code") or "")
        if not code:
            hi, lo = divmod(idx, len(_DATATFT_ALPHA))
            if hi < len(_DATATFT_ALPHA):
                code = _DATATFT_ALPHA[hi] + _DATATFT_ALPHA[lo]
        tid = (
            base_catalog.resolve(str(eq.get("key") or ""), "items")
            or _resolve_entity(base_catalog, str(eq.get("name") or ""), "items", extra_aliases=_JCC_ITEM_ALIASES)
        )
        if tid:
            if code:
                equip_code_to_tde[code] = tid
            if eq.get("equipId") is not None:
                equip_id_to_tde[str(eq["equipId"])] = tid

    hexs_raw = h5_meta.get(f"hexs{int(season)}") or []
    flat_hexs: list[dict] = []
    for bucket in hexs_raw:
        if isinstance(bucket, list):
            flat_hexs.extend(x for x in bucket if isinstance(x, dict))
        elif isinstance(bucket, dict):
            flat_hexs.append(bucket)
    for hx in flat_hexs:
        code = str(hx.get("code") or "")
        if not code:
            continue
        aid = (
            base_catalog.resolve(str(hx.get("hexId") or ""), "augments")
            or _resolve_entity(base_catalog, str(hx.get("name") or ""), "augments")
        )
        if aid:
            hex_code_to_tde[code] = aid

    return {
        "hero_code": hero_code_to_tde,
        "hero_id": hero_id_to_tde,
        "equip_code": equip_code_to_tde,
        "equip_id": equip_id_to_tde,
        "hex_code": hex_code_to_tde,
    }


def _decode_datatft_team_url(url: str | None, tables: dict, base_catalog: Catalog) -> tuple[list[dict], list[str]]:
    """Decode jcc.datatft.com team-builder URL into (board_cells, augment_ids)."""
    if not url or not isinstance(url, str):
        return [], []
    token = re.sub(r"^https?://(?:www|jcc)\.datatft\.com/(?:team-builder|simulator)/", "", url.strip(), flags=re.I)
    token = unquote(token).replace(" ", "")
    if token.endswith("."):
        token = token[:-1]
    token = re.sub(r"s\d{1,2}$", "", token)
    if not token:
        return [], []

    hero_code_map = tables.get("hero_code") or {}
    equip_code_map = tables.get("equip_code") or {}
    hex_code_map = tables.get("hex_code") or {}

    cells: list[dict] = []
    augments: list[str] = []
    i = 0
    n = len(token)
    while i < n:
        if token[i] == "|":
            i += 1
            while i + 2 <= n:
                aid = hex_code_map.get(token[i : i + 2])
                if aid and aid not in augments:
                    augments.append(aid)
                i += 2
            break
        map_ch = token[i]
        i += 1
        bidx = _DATATFT_MAP_CHARS.find(map_ch)
        if bidx < 0 or i + 2 > n:
            break
        hcode = token[i : i + 2]
        i += 2
        uid = hero_code_map.get(hcode)

        items: list[str] = []
        if i < n and token[i].isdigit():
            cnt = int(token[i])
            i += 1
            for _ in range(cnt):
                if i + 2 > n:
                    break
                eq_id = equip_code_map.get(token[i : i + 2])
                if eq_id:
                    items.append(eq_id)
                i += 2
        if i < n and token[i] == "~":
            i += 1
            if i < n and token[i].isdigit():
                pcnt = int(token[i])
                i += 1
                i += pcnt * 3
        stars = 2
        if i < n and token[i] == "*":
            i += 1
            if i < n and token[i].isdigit():
                stars = int(token[i])
                i += 1
        if i < n and token[i] == "_":
            i += 3
        while i < n and token[i] == "^":
            i += 2
        is_main = False
        if i < n and token[i] == "-":
            i += 2
            is_main = True

        if uid and 0 <= bidx < 28:
            r, c = divmod(bidx, 7)
            cells.append({
                "id": uid,
                "name": base_catalog.name(uid),
                "row": r,
                "col": c,
                "board_index": bidx,
                "stars": stars,
                "items": items[:3],
                "is_main": is_main,
            })

    return cells, augments


def _datatft_style_from_tags(tags: list[str] | None, units_info: list[dict], title: str) -> str:
    tag_text = " ".join(str(t or "") for t in (tags or []))
    if any(k in tag_text for k in ("5级", "赌1费", "1费")):
        return "lvl 5"
    if any(k in tag_text for k in ("6级", "赌2费", "2费")):
        return "lvl 6"
    if any(k in tag_text for k in ("7级", "赌3费", "3费")):
        return "lvl 7"
    if any(k in tag_text for k in ("9级", "速9", "95", "九五")):
        return "Fast 9"
    if any(k in tag_text for k in ("8级", "速8", "运营")):
        return "Fast 8"
    return _infer_levelling(units_info, title)


def _safe_float(val) -> float | None:
    try:
        num = float(val)
        return num if num == num else None
    except (TypeError, ValueError):
        return None


def fetch_datatft_jcc_guides(
    base_catalog: Catalog,
    *,
    max_comps: int = 40,
    max_workers: int = 6,
    timeout: float = 15.0,
) -> dict:
    """Fetch curated Golden Spatula S19 guides (tierlist, Chinese tips, boards, JCC codes) from jcc.datatft.com."""
    season = int(base_catalog.season)
    rank_data = _datatft_post("/team/rank", {"season": str(season)}, timeout=timeout)
    rows = [r for r in (rank_data.get("list") or []) if isinstance(r, dict) and r.get("id")][:max_comps]
    if not rows:
        raise ValueError("jcc.datatft.com 未返回有效金铲铲攻略阵容")

    patch = str(rank_data.get("version") or base_catalog.patch).strip()
    updated_at = str(rank_data.get("updateTime") or now()).strip()

    try:
        h5_meta = _fetch_datatft_h5_meta(season, timeout=timeout)
    except Exception:
        h5_meta = None
    tables = _build_datatft_code_tables(h5_meta, season, base_catalog)

    strategies: dict[int, dict] = {}

    def _fetch_strat(cid: int) -> tuple[int, dict]:
        try:
            return cid, _datatft_post("/team/strategy", {"id": cid}, timeout=timeout)
        except Exception:
            return cid, {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_fetch_strat, int(r["id"])) for r in rows]
        for fut in concurrent.futures.as_completed(futs):
            cid, sdata = fut.result()
            strategies[cid] = sdata

    tier_order = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "X": 5}
    diff_map = {"1": "简单", "2": "中等", "3": "困难"}
    comps: list[dict] = []

    for idx, row in enumerate(rows):
        cid = int(row["id"])
        strat = strategies.get(cid) or {}
        title = str(strat.get("title") or row.get("title") or f"阵容 {cid}").strip()
        tier = str(row.get("tier") or "B").strip().upper()
        if tier not in tier_order:
            tier = "B"

        pos_cells, rec_augs = _decode_datatft_team_url(strat.get("teamUrl"), tables, base_catalog)
        early_cells, _ = _decode_datatft_team_url(strat.get("earlyTeamUrl"), tables, base_catalog)

        # Build roster & builds from decoded teamUrl + /team/rank heros + /team/strategy equips
        unit_ids: list[str] = []
        seen_units: set[str] = set()
        items_by_uid: dict[str, list[str]] = {}
        primary_uid: str | None = None
        three_star_ids: set[str] = set()

        # 1. Primary champion hint from heroId
        main_hid = str(strat.get("heroId") or row.get("heroId") or "")
        if main_hid and main_hid in tables["hero_id"]:
            primary_uid = tables["hero_id"][main_hid]

        # 2. Rank-list heroes (already contain DA_* keys & tftEquips!)
        rank_hero_meta: list[dict] = []
        for h in (row.get("heros") or []):
            if not isinstance(h, dict):
                continue
            uid = (
                base_catalog.resolve(str(h.get("key") or ""), "champions")
                or tables["hero_id"].get(str(h.get("id") or ""))
            )
            if not uid:
                continue
            if uid not in seen_units:
                seen_units.add(uid)
                unit_ids.append(uid)
            eqs = [
                eid for raw_eq in (h.get("tftEquips") or [])
                if (eid := base_catalog.resolve(str(raw_eq), "items"))
            ]
            if eqs and uid not in items_by_uid:
                items_by_uid[uid] = eqs[:3]
            cinfo = (base_catalog.entities.get("champions") or {}).get(uid) or {}
            rank_hero_meta.append({
                "price": int(cinfo.get("cost") or 0),
                "isCarry": uid == primary_uid,
                "heroStarNum": 2,
            })

        # 3. Enrich with decoded board positions & star levels
        for cell in pos_cells:
            uid = cell["id"]
            if uid not in seen_units:
                seen_units.add(uid)
                unit_ids.append(uid)
            if cell.get("is_main") and not primary_uid:
                primary_uid = uid
            if cell.get("stars") == 3:
                three_star_ids.add(uid)
            if cell.get("items") and uid not in items_by_uid:
                items_by_uid[uid] = list(cell["items"][:3])

        # 4. Strategy recommended equips (fallback / supplement)
        for eq_grp in (strat.get("equips") or []):
            if not isinstance(eq_grp, dict):
                continue
            uid = tables["hero_id"].get(str(eq_grp.get("heroId") or ""))
            if not uid:
                continue
            groups = eq_grp.get("equips") or []
            if groups and isinstance(groups[0], list) and uid not in items_by_uid:
                resolved_eqs = [
                    tables["equip_id"][str(x)] for x in groups[0] if str(x) in tables["equip_id"]
                ]
                if resolved_eqs:
                    items_by_uid[uid] = resolved_eqs[:3]

        if len(unit_ids) < 3:
            continue
        if primary_uid not in seen_units:
            primary_uid = unit_ids[0]

        for hm in rank_hero_meta:
            if hm.get("isCarry") and primary_uid in three_star_ids:
                hm["heroStarNum"] = 3

        builds: list[dict] = []
        ordered_build_uids = [primary_uid] + [u for u in unit_ids if u != primary_uid and u in items_by_uid]
        for uid in ordered_build_uids:
            eqs = items_by_uid.get(uid) or []
            if eqs or uid == primary_uid:
                builds.append({
                    "unit": uid,
                    "items": eqs[:3],
                    "primary": uid == primary_uid,
                    "count": None,
                })

        # Structured Chinese strategy tips (开局 / 前期 / 中期 / 大成 / 核心)
        tips: list[dict] = []
        for stage_lbl, field in (
            ("核心", "core"),
            ("开局", "open"),
            ("前期", "earlyDesc"),
            ("中期", "midDesc"),
            ("大成", "finalDesc"),
        ):
            txt = " ".join(str(strat.get(field) or "").split())
            if txt:
                tips.append({"stage": stage_lbl, "tip": txt[:420]})

        avg_val = _safe_float(strat.get("place"))
        top4_pct = _safe_float(strat.get("top4"))
        win_pct = _safe_float(strat.get("won"))
        pick_val = _safe_float(strat.get("playRate"))
        top4_val = round(min(1.0, max(0.0, top4_pct / 100.0)), 4) if top4_pct is not None else None
        win_val = round(min(top4_val if top4_val is not None else 1.0, max(0.0, win_pct / 100.0)), 4) if win_pct is not None else None

        style = _datatft_style_from_tags(strat.get("tags"), rank_hero_meta, title)
        difficulty = diff_map.get(str(strat.get("difficulty") or "").strip(), "")
        game_code = str(strat.get("jccCode") or "").strip()

        final_units = [
            {
                "id": c["id"],
                "items": c.get("items") or [],
                "stars": c.get("stars") or (3 if c["id"] in three_star_ids else 2),
                "board_index": c.get("board_index"),
            }
            for c in pos_cells
        ]
        early_units = [
            {
                "id": c["id"],
                "items": c.get("items") or [],
                "stars": c.get("stars") or 2,
                "board_index": c.get("board_index"),
            }
            for c in early_cells
        ]

        comps.append({
            "id": f"jcc_dt_{cid}",
            "name": title,
            "units": unit_ids,
            "builds": builds,
            "count": None,
            "avg": round(avg_val, 2) if avg_val is not None else None,
            "top4": top4_val,
            "win": win_val,
            "pick_rate": round(pick_val, 3) if pick_val is not None else None,
            "provider": JCC_GUIDE_PROVIDER,
            "tier": tier,
            "source_url": f"{DATATFT_JCC_BASE}/comps/tier?id={cid}&source=rank&season={season}",
            "source_patch": patch,
            "updated_at": str(strat.get("updateTime") or updated_at),
            "display_order": idx,
            "style": style,
            "difficulty": difficulty,
            "tips": tips,
            "augments_tip": "",
            "game_code": game_code,
            "early_units": early_units,
            "final_units": final_units,
            "position_units": pos_cells,
            "flex_units": [],
            "carousel_priority": [],
            "recommended_augments": rec_augs,
            "required_augments": _infer_jcc_required_augments(title, base_catalog),
            "required_items": [],
            "requirements_unknown": False,
        })

    comps.sort(key=lambda c: (tier_order.get(c["tier"], 9), c["display_order"], c["id"]))
    return {
        "provider": JCC_GUIDE_PROVIDER,
        "schema": 2,
        "season": season,
        "source_patch": patch,
        "fetched_at": now(),
        "updated_at": updated_at,
        "comps": comps,
        "item_tiers": {},
        "augment_tiers": {},
        "recipes": {},
        "recipe_metadata": {},
    }


def apply_jcc_snapshot(base_catalog: Catalog, jcc_snapshot: dict) -> Catalog:
    """Build a JCC-mode Catalog overlaying dataj.cc stats + jcc.datatft.com guides onto shared S19 entities."""
    pack = deepcopy(base_catalog.pack)
    patch = str(jcc_snapshot.get("patch") or base_catalog.patch)
    pack["client_mode"] = "jcc"
    pack["patch"] = patch
    pack["fetched_at"] = jcc_snapshot.get("fetched_at") or now()
    pack["comps"] = deepcopy(jcc_snapshot.get("comps") or [])
    guides = jcc_snapshot.get("guides")
    if isinstance(guides, dict) and guides.get("comps"):
        guide_copy = deepcopy(guides)
        guide_copy["source_patch"] = patch
        pack["academy"] = guide_copy
    else:
        pack.pop("academy", None)
    pack["jcc_augment_tiers"] = deepcopy(jcc_snapshot.get("augment_tiers") or {})
    pack["jcc_items_stats"] = deepcopy(jcc_snapshot.get("items_stats") or {})
    pack["jcc_hero_portraits"] = deepcopy(jcc_snapshot.get("hero_portraits") or {})
    # Backfill Hero Augment gates even when loading an older cached snapshot
    for comp in pack["comps"]:
        if isinstance(comp, dict) and not comp.get("required_augments"):
            req = _infer_jcc_required_augments(comp.get("name", ""), base_catalog)
            if req:
                comp["required_augments"] = req
    if isinstance(pack.get("academy"), dict):
        for comp in pack["academy"].get("comps") or []:
            if isinstance(comp, dict) and not comp.get("required_augments"):
                req = _infer_jcc_required_augments(comp.get("name", ""), base_catalog)
                if req:
                    comp["required_augments"] = req
    if isinstance(jcc_snapshot.get("tiers"), dict) and jcc_snapshot["tiers"]:
        pack["tiers"] = deepcopy(jcc_snapshot["tiers"])
    pack.pop("_raw_tier_index", None)

    has_guides = bool(isinstance(guides, dict) and guides.get("comps"))
    scope_sources = f"{JCC_PROVIDER} + {JCC_GUIDE_PROVIDER}" if has_guides else JCC_PROVIDER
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
    pack["statistics_scope"] = f"国服金铲铲之战 S{jcc_snapshot.get('season') or base_catalog.season} ({patch}) · {scope_sources}"

    raw = pack.setdefault("raw", {})
    raw["stats"] = deepcopy(jcc_snapshot.get("raw_stats") or {"results": []})
    raw["comps"] = {"results": {"data": {"cluster_details": deepcopy(jcc_snapshot.get("raw_cluster_details") or {})}}}
    if pack["jcc_items_stats"]:
        # Clear inherited TFT PC MetaTFT item stats so JCC mode always reads CN dataj.cc equipment statistics.
        raw["items_stats"] = {"results": [], "provider": JCC_PROVIDER}
    # Strip inherited TFT PC MetaTFT augment tierList while keeping static functional tags (econ/combat/item).
    if isinstance(raw.get("tiers"), dict):
        old_inner = (raw["tiers"].get("content") or {}).get("content") or {}
        static_tags = deepcopy(old_inner.get("tags") or raw["tiers"].get("tags") or {})
        raw["tiers"] = {"content": {"content": {"tierList": [], "tags": static_tags}}, "tags": static_tags}
    if isinstance(jcc_snapshot.get("unit_items"), dict):
        raw["unit_items"] = deepcopy(jcc_snapshot["unit_items"])

    return Catalog(pack)
