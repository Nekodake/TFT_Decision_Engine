"""User-authored custom compositions: storage, normalization, template cloning, and share/team code import."""
import base64
from datetime import datetime
import json
from pathlib import Path
import re
import uuid
import zlib

from .data import DATA, atomic_json
from .s19_mechanics import evaluate_board_traits, load_s19_mechanics
from .team_planner import decode_team_code

CUSTOM_COMPS_PATH = DATA / "config/custom_comps.json"
CUSTOM_PROVIDER = "我的阵容"
PACE_CHOICES = ("5级赌狗", "6级赌狗", "7级赌狗", "速8", "速9", "灵活运营")


def load_custom_comps(path=None, *, season=None) -> list[dict]:
    """Load persisted custom compositions, optionally filtered to the active season."""
    target = Path(CUSTOM_COMPS_PATH if path is None else path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    rows = raw.get("comps") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    result = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        row_season = row.get("season")
        if season is not None and row_season is not None and row_season != season:
            continue
        result.append(dict(row))
    return result


def save_custom_comps(comps: list[dict], path=None) -> list[dict]:
    clean = [dict(c) for c in (comps or []) if isinstance(c, dict) and c.get("id")]
    target = Path(CUSTOM_COMPS_PATH if path is None else path)
    try:
        atomic_json(target, {"schema": 1, "comps": clean})
    except OSError:
        pass
    return clean


def normalize_custom_comp(raw: dict, catalog=None) -> dict:
    """Validate and expand a custom comp editor payload into full CompLibrary-compatible form."""
    cid = str(raw.get("id") or "").strip()
    if not cid.startswith("custom:"):
        cid = f"custom:{uuid.uuid4().hex[:8]}"

    name = str(raw.get("name") or "").strip() or "未命名自建阵容"
    pace_badge = str(raw.get("pace_badge") or "灵活运营").strip() or "灵活运营"
    tempo_note = str(raw.get("tempo_note") or "").strip()
    notes = str(raw.get("notes") or "").strip()
    season = raw.get("season") if raw.get("season") is not None else (catalog.season if catalog else None)

    valid_champs = set(catalog.entities["champions"]) if catalog else None
    valid_items = set(catalog.entities["items"]) if catalog else None

    # Deduplicate board positions (0..27) and preserve placement order
    pos_units = []
    used_cells = set()
    seen_unit_ids = []
    for entry in (raw.get("position_units") or raw.get("final_units") or []):
        if not isinstance(entry, dict):
            continue
        uid = str(entry.get("id") or "").strip()
        if not uid or (valid_champs is not None and uid not in valid_champs):
            continue
        bidx = entry.get("board_index")
        if not isinstance(bidx, int) or not (0 <= bidx < 28) or bidx in used_cells:
            continue
        used_cells.add(bidx)
        stars = 3 if entry.get("stars") == 3 else (2 if entry.get("stars") == 2 else 1)
        items = []
        for iid in (entry.get("items") or [])[:3]:
            s_iid = str(iid or "").strip()
            if s_iid and (valid_items is None or s_iid in valid_items):
                items.append(s_iid)
        pos_units.append({"id": uid, "board_index": bidx, "stars": stars, "items": items})
        if uid not in seen_unit_ids:
            seen_unit_ids.append(uid)

    # Also allow units passed without positions (e.g. legacy/programmatic input)
    for uid in (raw.get("units") or []):
        s_uid = str(uid or "").strip()
        if s_uid and (valid_champs is None or s_uid in valid_champs) and s_uid not in seen_unit_ids:
            seen_unit_ids.append(s_uid)

    # Builds: prioritize units that have items (keep carry/most-equipped units first)
    builds = []
    seen_build_u = set()
    for pu in sorted(pos_units, key=lambda r: (-len(r["items"]), -(r["stars"] == 3), -(r["board_index"] >= 14))):
        if pu["items"] and pu["id"] not in seen_build_u:
            seen_build_u.add(pu["id"])
            builds.append({"unit": pu["id"], "items": list(pu["items"])})
    for b in (raw.get("builds") or []):
        if not isinstance(b, dict):
            continue
        uid = str(b.get("unit") or "").strip()
        if not uid or uid in seen_build_u or uid not in seen_unit_ids:
            continue
        its = [str(i) for i in (b.get("items") or [])[:3] if i and (valid_items is None or str(i) in valid_items)]
        if its:
            seen_build_u.add(uid)
            builds.append({"unit": uid, "items": its})

    def _normalize_phase_units(raw_list):
        out_units = []
        seen_ids = set()
        used_cells = set()
        for eu in (raw_list or []):
            uid = str(eu.get("id") if isinstance(eu, dict) else eu or "").strip()
            if not uid or uid in seen_ids or (valid_champs is not None and uid not in valid_champs):
                continue
            seen_ids.add(uid)
            e_items = [str(i) for i in (eu.get("items") or [])[:3] if i and (valid_items is None or str(i) in valid_items)] if isinstance(eu, dict) else []
            e_stars = (3 if eu.get("stars") == 3 else (2 if eu.get("stars") == 2 else 1)) if isinstance(eu, dict) else 1
            e_bidx = eu.get("board_index") if isinstance(eu, dict) else None
            if isinstance(e_bidx, int) and 0 <= e_bidx < 28 and e_bidx not in used_cells:
                used_cells.add(e_bidx)
            else:
                e_bidx = None
            out_units.append({"id": uid, "stars": e_stars, "items": e_items, "board_index": e_bidx})
        return out_units

    # Early & optional Mid transition boards (4x7 board_index, stars & transition items)
    early_units = _normalize_phase_units(raw.get("early_units"))
    mid_units = _normalize_phase_units(raw.get("mid_units"))

    # Auto-evaluate active S19 traits from placed units
    traits = []
    if seen_unit_ids:
        try:
            mech = load_s19_mechanics()
            ev = evaluate_board_traits(seen_unit_ids, mechanics=mech)
            active_rows = list(ev.get("non_unique_active") or []) + list(ev.get("unique_active") or [])
            active_rows.sort(key=lambda row: (-row.get("count", 0), row.get("name", "")))
            traits = [row["name"] for row in active_rows if row.get("name")]
        except Exception:
            traits = [str(t) for t in (raw.get("traits") or []) if t]

    tips = []
    if tempo_note:
        tips.append({"stage": "节奏", "tip": tempo_note})
    for line in notes.splitlines():
        clean_line = line.strip()
        if clean_line:
            tips.append({"stage": "运营", "tip": clean_line})

    guide_text = notes or tempo_note or "玩家自建阵容：可在编辑器随时调整站位、装备与运营注释。"

    result = {
        "id": cid,
        "provider": CUSTOM_PROVIDER,
        "season": season,
        "name": name,
        "pace_badge": pace_badge,
        "tempo_note": tempo_note,
        "notes": notes,
        "guide": guide_text,
        "tips": tips,
        "units": seen_unit_ids,
        "position_units": pos_units,
        "final_units": pos_units,
        "builds": builds,
        "early_units": early_units,
        "traits": traits,
        "tier": "自建",
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    if raw.get("smeech_helper"):
        result["smeech_helper"] = True
    if mid_units:
        result["mid_units"] = mid_units
    if raw.get("early_tab_label"):
        result["early_tab_label"] = str(raw["early_tab_label"]).strip()
    if raw.get("mid_tab_label"):
        result["mid_tab_label"] = str(raw["mid_tab_label"]).strip()
    return result


def upsert_custom_comp(raw: dict, catalog=None, path=None) -> dict:
    entry = normalize_custom_comp(raw, catalog=catalog)
    existing = load_custom_comps(path=path)
    replaced = False
    for idx, row in enumerate(existing):
        if str(row.get("id")) == entry["id"]:
            existing[idx] = entry
            replaced = True
            break
    if not replaced:
        existing.insert(0, entry)
    save_custom_comps(existing, path=path)
    return entry


def delete_custom_comp(comp_id: str, path=None) -> bool:
    cid = str(comp_id or "")
    existing = load_custom_comps(path=path)
    kept = [row for row in existing if str(row.get("id")) != cid]
    if len(kept) == len(existing):
        return False
    save_custom_comps(kept, path=path)
    return True


def clone_from_existing_comp(catalog, comp_id: str, source: str = "auto") -> dict:
    """Clone any MetaTFT, Academy, or custom comp into a fresh editable draft."""
    from .comp_library import CompLibrary
    from .lookup import find_comp
    from .overlay_model import resolve_early_board, resolve_positioning

    comp = find_comp(catalog, comp_id)
    if not comp:
        return normalize_custom_comp({"name": "我的新阵容"}, catalog=catalog)

    if comp.get("provider") == CUSTOM_PROVIDER or str(comp_id).startswith("custom:"):
        draft = dict(comp)
        draft["id"] = f"custom:{uuid.uuid4().hex[:8]}"
        draft["name"] = f"{comp.get('name', '自建阵容')} (副本)"
        return draft

    src = source if source in ("metatft", "academy") else (
        "academy" if comp.get("provider") == "TFT Academy" else "metatft"
    )
    lib = CompLibrary(catalog, src)
    details = lib.details(str(comp_id)) if str(comp_id) in lib.comps else None
    if not details:
        return normalize_custom_comp({
            "name": comp.get("name", "我的新阵容"), "units": comp.get("units", []),
            "smeech_helper": comp.get("smeech_helper"),
        }, catalog=catalog)

    # Extract items per unit from details gear/source_builds
    academy = details.get("provider") == "TFT Academy"
    item_map = {}
    if academy:
        for b in details.get("source_builds") or []:
            uid = (b.get("unit") or {}).get("id")
            if uid:
                item_map[uid] = [it["id"] for it in (b.get("items") or [])[:3] if it.get("id")]
    for g in details.get("gear") or []:
        uid = (g.get("unit") or {}).get("id")
        if uid and uid not in item_map:
            item_map[uid] = [it["id"] for it in (g.get("summary") or [])[:3] if it.get("id")]

    three_stars = {u["id"] for u in (details.get("three_star_targets") or []) if u.get("id")}
    mini = resolve_positioning(details, catalog)
    pos_units = []
    placed_ids = set()
    used_cells = set()
    if mini and mini.get("cells"):
        for cell in mini["cells"]:
            uid = cell.get("id")
            if not uid or uid not in catalog.entities["champions"]:
                continue
            bidx = cell.get("board_index")
            if not isinstance(bidx, int):
                bidx = int(cell.get("row", 0)) * 7 + int(cell.get("column", 0))
            if not (0 <= bidx < 28) or bidx in used_cells:
                continue
            used_cells.add(bidx)
            placed_ids.add(uid)
            stars = 3 if (cell.get("stars") == 3 or uid in three_stars) else 2
            pos_units.append({"id": uid, "board_index": bidx, "stars": stars, "items": item_map.get(uid, [])})

    # Place any unpositioned roster units onto sensible open hexes (front row 0..6, back row 21..27)
    open_slots = [idx for idx in (*range(0, 7), *range(21, 28), *range(7, 21)) if idx not in used_cells]
    for u in details.get("units") or []:
        uid = u.get("id")
        if not uid or uid in placed_ids or not open_slots:
            continue
        bidx = open_slots.pop(0)
        used_cells.add(bidx)
        placed_ids.add(uid)
        pos_units.append({"id": uid, "board_index": bidx, "stars": 3 if uid in three_stars else 2, "items": item_map.get(uid, [])})

    early = resolve_early_board(details, catalog)
    early_src = ((early or {}).get("early_cells") or (early or {}).get("early_units") or [])
    early_units = [
        {
            "id": u["id"],
            "stars": u.get("stars", 1),
            "items": [it["id"] for it in (u.get("items") or [])[:3] if isinstance(it, dict) and it.get("id")],
            "board_index": u.get("board_index"),
        }
        for u in early_src if u.get("id")
    ]
    note_lines = []
    if details.get("guide"):
        note_lines.append(details["guide"].strip())
    for tip in (details.get("tips") or [])[:4]:
        if tip.get("tip"):
            prefix = f"[{tip['stage']}] " if tip.get("stage") else ""
            note_lines.append(prefix + tip["tip"].strip())

    pace = details.get("pace_badge") or "灵活运营"
    if pace not in PACE_CHOICES:
        pace = "灵活运营"

    return normalize_custom_comp({
        "id": f"custom:{uuid.uuid4().hex[:8]}",
        "season": catalog.season,
        "name": f"{details['name']}（自改）",
        "pace_badge": pace,
        "tempo_note": details.get("guide_title") or "",
        "notes": "\n".join(note_lines),
        "smeech_helper": (
            comp.get("smeech_helper") or details.get("smeech_helper")
            or (details.get("reference") or {}).get("smeech_helper")
        ),
        "position_units": pos_units,
        "early_units": early_units,
    }, catalog=catalog)


_TDE_SHARE_PREFIX = "TDE1:"
_TDE_SHARE_RE = re.compile(r"TDE1:([A-Za-z0-9_\-]+)")
_TDE_SHARE_MAX_BYTES = 65536
_FRONTLINE_TRAIT_NAMES = frozenset({
    "护卫", "格斗家", "斗士", "主宰", "舞者", "重装战士", "堡垒卫士", "坦克", "守望者",
})


def encode_tde_share_code(comp: dict, catalog=None) -> str:
    """Encode custom boards, items, stars, helper settings, tempo and notes as TDE1."""
    norm = normalize_custom_comp(comp or {}, catalog=catalog)

    def _pack_units(rows):
        packed = []
        for r in (rows or []):
            if not isinstance(r, dict) or not r.get("id"):
                continue
            row_arr = [
                str(r["id"]),
                int(r["board_index"]) if isinstance(r.get("board_index"), int) else -1,
                int(r.get("stars") or 2),
                [str(it) for it in (r.get("items") or [])[:3] if it],
            ]
            packed.append(row_arr)
        return packed

    payload = {
        "v": 1,
        "s": norm.get("season") if norm.get("season") is not None else (catalog.season if catalog else 19),
        "n": str(norm.get("name") or "")[:60],
        "p": str(norm.get("pace_badge") or "灵活运营"),
        "t": str(norm.get("tempo_note") or "")[:300],
        "d": str(norm.get("notes") or "")[:2000],
        "f": _pack_units(norm.get("position_units")),
        "e": _pack_units(norm.get("early_units")),
    }
    if norm.get("smeech_helper"):
        payload["sm"] = 1
    if norm.get("mid_units"):
        payload["m"] = _pack_units(norm["mid_units"])
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    token = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    return _TDE_SHARE_PREFIX + token


def decode_tde_share_code(text: str, catalog=None) -> dict:
    """Decode a TDE1:... share code into a fresh editable custom composition draft."""
    match = _TDE_SHARE_RE.search(str(text or "").strip())
    if not match:
        return {"ok": False, "error": "未检测到有效的 TDE 分享码（应以 TDE1: 开头）。"}
    token = match.group(1)
    padded = token + ("=" * ((4 - len(token) % 4) % 4))
    try:
        compressed = base64.urlsafe_b64decode(padded.encode("ascii"))
        decomp = zlib.decompressobj()
        raw = decomp.decompress(compressed, _TDE_SHARE_MAX_BYTES + 1)
        if len(raw) > _TDE_SHARE_MAX_BYTES or decomp.unconsumed_tail:
            return {"ok": False, "error": "TDE 分享码体积异常，已拒绝导入。"}
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return {"ok": False, "error": "TDE 分享码已损坏或格式不正确，请确认复制完整。"}

    if not isinstance(payload, dict) or payload.get("v") != 1:
        return {"ok": False, "error": "不支持的 TDE 分享码版本。"}

    code_season = payload.get("s")
    if catalog is not None and isinstance(code_season, int) and code_season != int(catalog.season):
        return {
            "ok": False,
            "error": f"该 TDE 分享码属于 S{code_season} 赛季，与当前 S{catalog.season} 不匹配。",
        }

    def _unpack_units(rows):
        out = []
        for item in (rows or []):
            if not isinstance(item, list) or len(item) < 4:
                continue
            uid, bidx, stars, items = item[0], item[1], item[2], item[3]
            if not isinstance(uid, str) or not uid:
                continue
            out.append({
                "id": uid,
                "board_index": int(bidx) if isinstance(bidx, int) and 0 <= bidx < 28 else None,
                "stars": int(stars) if isinstance(stars, int) else 2,
                "items": [str(x) for x in (items or [])[:3] if isinstance(x, str) and x],
            })
        return out

    final_units = _unpack_units(payload.get("f"))
    early_units = _unpack_units(payload.get("e"))
    pace = str(payload.get("p") or "灵活运营")
    if pace not in PACE_CHOICES:
        pace = "灵活运营"

    comp = normalize_custom_comp({
        "id": f"custom:{uuid.uuid4().hex[:8]}",
        "season": code_season if isinstance(code_season, int) else (catalog.season if catalog else None),
        "name": str(payload.get("n") or "").strip() or "导入的自建阵容",
        "pace_badge": pace,
        "tempo_note": str(payload.get("t") or "").strip(),
        "notes": str(payload.get("d") or "").strip(),
        "smeech_helper": payload.get("sm") == 1,
        "mid_units": _unpack_units(payload.get("m")),
        "position_units": final_units,
        "early_units": early_units,
    }, catalog=catalog)
    if not comp.get("position_units"):
        return {"ok": False, "error": "TDE 分享码中未包含当前赛季的有效棋子。"}
    return {"ok": True, "kind": "tde_share", "comp": comp}


def _recommended_craftable_items_for_unit(catalog, uid: str, limit: int = 3) -> list[str]:
    """Return up to `limit` standard craftable recommended items for `uid` from local MetaTFT/JCC unit_items."""
    if not catalog or not uid:
        return []
    raw_units = ((catalog.pack.get("raw") or {}).get("unit_items") or {}).get("units") or {}
    entry = raw_units.get(uid) or {}
    recipes = (catalog.pack.get("academy") or {}).get("recipes") or catalog.pack.get("recipes") or {}
    items_meta = catalog.entities.get("items") or {}
    picked = []
    for row in (entry.get("items") or []):
        raw_id = row.get("itemName") if isinstance(row, dict) else (row if isinstance(row, str) else None)
        if not raw_id:
            continue
        iid = catalog.resolve(str(raw_id), "items") or (str(raw_id) if str(raw_id) in items_meta else None)
        if not iid or iid in picked:
            continue
        if "Component_" in iid or "Radiant" in iid or "Emblem" in iid or "Artifact" in iid:
            continue
        if len(recipes.get(iid) or []) != 2:
            continue
        picked.append(iid)
        if len(picked) >= limit:
            break
    return picked


def _find_local_jcc_comp_by_game_code(catalog, text: str) -> tuple[str, str] | None:
    """If pasted text contains a JCC 【阵容码】 matching a locally cached JCC comp, return (source, comp_id)."""
    if not catalog or "阵容码" not in text:
        return None
    m_b64 = re.search(r"#([A-Za-z0-9+/=]{16,})", text)
    token = m_b64.group(1) if m_b64 else ""
    candidates = []
    for src, rows in (
        ("academy", ((catalog.pack.get("academy") or {}).get("comps") or [])),
        ("metatft", (catalog.pack.get("comps") or [])),
    ):
        for comp in rows:
            gc = str(comp.get("game_code") or "").strip()
            if not gc:
                continue
            if gc in text or (token and token in gc):
                candidates.append((src, str(comp["id"])))
    return candidates[0] if candidates else None


def import_comp_from_code(text: str, catalog, *, auto_fill_items: bool = True) -> dict:
    """Unified importer supporting TDE1 full share codes, Riot TFT 02...TFTSetXX codes, and cached JCC codes."""
    raw = str(text or "").strip()
    if not raw:
        return {"ok": False, "error": "请先粘贴阵容码（支持云顶 02...TFTSet19 阵容码或 TDE1: 完整分享码）。"}

    # 1) Full-fidelity TDE share code (board + early board + items + stars + tempo + notes)
    if _TDE_SHARE_RE.search(raw):
        res = decode_tde_share_code(raw, catalog=catalog)
        if res.get("ok"):
            comp = res["comp"]
            res["summary"] = (
                f"已从 TDE 分享码导入「{comp['name']}」（最终 {len(comp['position_units'])} 人"
                + (f" · 前期 {len(comp['early_units'])} 人" if comp.get("early_units") else "")
                + " · 含站位/装备/笔记）。"
            )
        return res

    # 2) Riot TFT official Team Planner code (02 + 10x3-hex + TFTSetXX)
    if re.search(r"02[0-9a-fA-F]{30}TFTSet\d+", raw, re.IGNORECASE):
        decoded = decode_team_code(raw, season=catalog.season if catalog else None, catalog=catalog)
        if not decoded.get("ok"):
            return decoded
        units = list(decoded["units"])
        mech = load_s19_mechanics()
        champs_mech = (mech or {}).get("champions") or {}
        champs_meta = catalog.entities.get("champions") or {}

        def _is_frontline(uid: str) -> bool:
            c_mech = champs_mech.get(uid) or {}
            trait_names = set()
            for t in (c_mech.get("traits") or ()):
                tn = catalog.name(t) or str(t)
                trait_names.add(tn)
            return bool(trait_names & _FRONTLINE_TRAIT_NAMES)

        front_units = [u for u in units if _is_frontline(u)]
        back_units = [u for u in units if u not in front_units]
        # Sort higher-cost units closer to center/key slots
        front_units.sort(key=lambda u: -int((champs_meta.get(u) or {}).get("cost") or 1))
        back_units.sort(key=lambda u: -int((champs_meta.get(u) or {}).get("cost") or 1))

        front_slots = [3, 2, 4, 1, 5, 0, 6]
        back_slots = [27, 21, 26, 22, 25, 23, 24]
        mid_slots = [10, 9, 11, 8, 12, 7, 13, 17, 16, 18, 15, 19, 14, 20]
        used = set()
        pos_units = []

        def _place(uid_list, primary_slots):
            pool = list(primary_slots) + [s for s in mid_slots if s not in primary_slots] + [s for s in front_slots + back_slots]
            for uid in uid_list:
                slot = next((s for s in pool if s not in used), None)
                if slot is None:
                    break
                used.add(slot)
                pos_units.append({"id": uid, "board_index": slot, "stars": 2, "items": []})

        _place(front_units, front_slots)
        _place(back_units, back_slots)

        # Optional auto-fill recommended items for primary backline carry + primary frontline tank
        filled_item_units = 0
        if auto_fill_items and pos_units:
            targets = []
            if back_units:
                targets.append(back_units[0])
            if front_units:
                targets.append(front_units[0])
            if len(targets) < 2:
                for u in sorted(units, key=lambda x: -int((champs_meta.get(x) or {}).get("cost") or 1)):
                    if u not in targets:
                        targets.append(u)
                    if len(targets) >= 2:
                        break
            target_set = set(targets[:2])
            for cell in pos_units:
                if cell["id"] in target_set:
                    rec_its = _recommended_craftable_items_for_unit(catalog, cell["id"], limit=3)
                    if rec_its:
                        cell["items"] = rec_its
                        filled_item_units += 1

        # Infer friendly comp name from top active trait + main carry
        ev = evaluate_board_traits(units, mechanics=mech)
        act = sorted(
            list(ev.get("non_unique_active") or []) + list(ev.get("unique_active") or []),
            key=lambda r: (-r.get("count", 0), r.get("name", "")),
        )
        lead_unit = (back_units[0] if back_units else (front_units[0] if front_units else units[0]))
        lead_name = catalog.name(lead_unit)
        auto_name = f"{act[0]['name']} · {lead_name}" if act else f"{lead_name} 阵容"

        comp = normalize_custom_comp({
            "id": f"custom:{uuid.uuid4().hex[:8]}",
            "season": catalog.season if catalog else decoded["season"],
            "name": auto_name,
            "pace_badge": "灵活运营",
            "tempo_note": "",
            "notes": "",
            "position_units": pos_units,
            "early_units": [],
        }, catalog=catalog)
        extra_note = f"（已按前/后排自动摆盘并预填 {filled_item_units} 位核心推荐装，可继续拖拽微调）" if filled_item_units else "（云顶官方码不含站位与装备，已按前/后排自动摆盘，请微调站位和装备）"
        return {
            "ok": True,
            "kind": "tft_planner",
            "comp": comp,
            "unknown_slots": decoded.get("unknown_slots") or [],
            "summary": f"已从云顶阵容码导入 {len(pos_units)} 名英雄{extra_note}。",
        }

    # 3) Local JCC 【阵容码】 lookup fallback
    if "阵容码" in raw:
        hit = _find_local_jcc_comp_by_game_code(catalog, raw)
        if hit:
            src, cid = hit
            comp = clone_from_existing_comp(catalog, cid, source=src)
            return {
                "ok": True,
                "kind": "jcc_local",
                "comp": comp,
                "summary": f"已从本地攻略库匹配金铲铲阵容码并导入「{comp['name']}」（含完整站位与装备）。",
            }
        return {
            "ok": False,
            "error": "该金铲铲【阵容码】为游戏服务器云端 ID，本地库未收录无法离线反解；请使用「TDE1: 分享码」或从上方攻略模板克隆微调。",
        }

    return {
        "ok": False,
        "error": "未识别到有效阵容码：请粘贴云顶官方阵容码（02...TFTSet19）或 TDE 完整分享码（TDE1:...）。",
    }
