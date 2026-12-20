"""Riot TFT Team Planner code encoder (02 + 10x3-hex + TFTSetXX)."""
import json
from pathlib import Path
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
