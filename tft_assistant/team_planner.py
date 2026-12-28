"""Riot TFT Team Planner code encoder & decoder (02 + 10x3-hex + TFTSetXX)."""
import json
from pathlib import Path
import re
import urllib.request

from .data import ASSETS, DATA, atomic_json


_CACHE_DIR = DATA / "config"
_BUNDLED_DIR = ASSETS
_MEMORY_CACHE = {}


def cache_path(season):
    return _CACHE_DIR / f"team_planner_s{season}.json"


def bundled_path(season):
    return _BUNDLED_DIR / f"team_planner_s{season}.json"


def fetch_hex_map(season, timeout=15):
    """Fetch official 3-hex-digit champion Team Planner indices for a TFT season."""
    url = f"https://tftacademy.com/api/assets/champions?set={season}"
    req = urllib.request.Request(url, headers={"User-Agent": "TFT-Decision-Engine/2.0"})
    raw = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
    rows = next(iter(raw.values())) if isinstance(raw, dict) else raw
    mapping = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        api_name = str(row.get("apiName") or "").strip()
        hex_idx = str(row.get("hexIndex") or "").strip().lower()
        if api_name and len(hex_idx) == 3 and all(ch in "0123456789abcdef" for ch in hex_idx):
            mapping[api_name] = hex_idx
    if mapping:
        atomic_json(cache_path(season), {"season": int(season), "codes": mapping})
        _MEMORY_CACHE[int(season)] = mapping
    return mapping


def load_hex_map(season, catalog=None):
    season = int(season)
    if season in _MEMORY_CACHE:
        return _MEMORY_CACHE[season]
    if catalog:
        embedded = (catalog.pack.get("academy") or {}).get("champion_hex")
        if isinstance(embedded, dict) and embedded:
            _MEMORY_CACHE[season] = embedded
            return embedded
    for path in (cache_path(season), bundled_path(season)):
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                codes = payload.get("codes", payload) if isinstance(payload, dict) else {}
                if isinstance(codes, dict) and codes:
                    _MEMORY_CACHE[season] = codes
                    return codes
            except (OSError, ValueError):
                pass
    return {}


def encode_team_code(unit_ids, season, catalog=None, hex_map=None):
    """Encode up to 10 champion IDs into an importable TFT Team Planner code."""
    codes = hex_map if hex_map is not None else load_hex_map(season, catalog=catalog)
    if not codes:
        return None
    slots = []
    seen = set()
    for uid in unit_ids or ():
        key = uid.get("id") if isinstance(uid, dict) else uid
        if not key or key in seen:
            continue
        seen.add(key)
        hex_code = codes.get(key)
        if hex_code and len(hex_code) == 3:
            slots.append(hex_code.lower())
        if len(slots) >= 10:
            break
    if not slots:
        return None
    while len(slots) < 10:
        slots.append("000")
    return "02" + "".join(slots) + f"TFTSet{int(season)}"


_TEAM_CODE_RE = re.compile(r"02([0-9a-fA-F]{30})TFTSet(\d+)", re.IGNORECASE)


def decode_team_code(code_text, season=None, catalog=None, hex_map=None):
    """Decode a Riot TFT Team Planner code (02 + 10x3-hex + TFTSetXX) back into champion IDs."""
    text = str(code_text or "").strip()
    match = _TEAM_CODE_RE.search(text)
    if not match:
        return {"ok": False, "error": "未检测到有效的云顶官方阵容码（应为 02...TFTSet19 格式）"}
    hex_body = match.group(1).lower()
    code_season = int(match.group(2))
    target_season = int(season) if season is not None else (int(catalog.season) if catalog else code_season)
    if target_season != code_season:
        return {
            "ok": False,
            "error": f"该阵容码属于 S{code_season} 赛季，与当前 S{target_season} 不匹配，无法导入。",
            "season": code_season,
        }
    codes = hex_map if hex_map is not None else load_hex_map(target_season, catalog=catalog)
    if not codes:
        return {"ok": False, "error": f"缺少 S{target_season} 赛季英雄码表，无法解码阵容码。"}
    reverse_map = {str(v).strip().lower(): k for k, v in codes.items() if k and v}
    valid_champs = set(catalog.entities["champions"]) if catalog else None
    units = []
    seen = set()
    unknown_slots = []
    for i in range(0, 30, 3):
        slot = hex_body[i:i + 3]
        if slot == "000":
            continue
        uid = reverse_map.get(slot)
        if uid and catalog and valid_champs is not None and uid not in valid_champs:
            uid = catalog.resolve(uid, "champions")
        if uid and (valid_champs is None or uid in valid_champs):
            if uid not in seen:
                seen.add(uid)
                units.append(uid)
        else:
            unknown_slots.append(slot)
    if not units:
        return {"ok": False, "error": "阵容码中未解析到当前赛季的有效英雄。"}
    return {
        "ok": True,
        "kind": "tft_planner",
        "season": code_season,
        "code": f"02{hex_body}TFTSet{code_season}",
        "units": units,
        "unknown_slots": unknown_slots,
    }
