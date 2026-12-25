"""Build offline Taiwan (zh_TW) official TFT terminology dictionary from Riot Data Dragon."""
from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tft_assistant.data import DataStore


def to_simplified(text: str) -> str:
    if not text:
        return text
    if sys.platform == "win32":
        buf = ctypes.create_unicode_buffer(len(text) * 3 + 4)
        if ctypes.windll.kernel32.LCMapStringW(0x0404, 0x02000000, text, -1, buf, len(buf)):
            return buf.value
    return text


def main() -> int:
    catalog = DataStore().load()
    version = catalog.version
    pack_entities = catalog.entities
    result: dict = {
        "season": catalog.season,
        "patch": catalog.patch,
        "version": version,
        "names": {},
        "source": {},
        "augment_text": {},
    }

    local_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    for kind, filename in (
        ("champions", "champion"),
        ("items", "item"),
        ("traits", "trait"),
        ("augments", "augments"),
    ):
        if local_dir is not None:
            payload = (local_dir / f"{filename}.json").read_bytes()
        else:
            url = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/zh_TW/tft-{filename}.json"
            print(f"Fetching {url} ...")
            with urlopen(url, timeout=30) as resp:
                payload = resp.read()
        table = json.loads(payload.decode("utf-8"))
        names = result["names"][kind] = {}
        source = result["source"][kind] = {}
        ent_map = pack_entities.get(kind) or {}
        for key, row in (table.get("data") or {}).items():
            if key not in ent_map:
                continue
            tw_name = str(row.get("name") or "").strip()
            if not tw_name:
                continue
            src_name = str(ent_map[key].get("name") or "").strip()
            if src_name:
                source[key] = src_name
            simp = to_simplified(tw_name)
            variants = [tw_name] if simp == tw_name else [tw_name, simp]
            names[key] = variants
            if kind == "augments" and row.get("description"):
                result["augment_text"][key] = str(row["description"])
        print(f"  {kind}: matched {len(names)} / {len(ent_map)} entities")

    out_path = ROOT / "tft_assistant" / "assets" / "zh_TW.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
