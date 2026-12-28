"""Build a compact gzipped S19 rankings snapshot (rankings_s19.json.gz) for Mainland China CDN mirrors."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tft_assistant.data import DataStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "rankings_s19.json.gz")
    parser.add_argument("--no-fetch", action="store_true", help="Package local bundled catalog without network refresh")
    args = parser.parse_args()

    store = DataStore()
    catalog = store.load()
    if not args.no_fetch:
        catalog = store.refresh_comps(catalog, allow_mirror=False)

    pack = catalog.pack
    snapshot = {
        "schema": 1,
        "season": int(catalog.season),
        "patch": str(catalog.patch),
        "version": str(catalog.version),
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fetched_at": pack.get("fetched_at"),
        "academy": pack.get("academy"),
        "comps": pack.get("comps") or [],
        "recipes": pack.get("recipes") or {},
        "recipe_source": pack.get("recipe_source"),
        "statistics_metadata": pack.get("statistics_metadata"),
        "statistics_scope": pack.get("statistics_scope"),
        "raw": {
            k: v
            for k, v in (pack.get("raw") or {}).items()
            if k in ("comps", "stats", "stats_by_rank", "unit_items", "items_stats")
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(args.output, "wb", compresslevel=9) as gz:
        gz.write(raw_bytes)
    gz_kb = args.output.stat().st_size / 1024.0
    comps_n = len((snapshot.get("academy") or {}).get("comps") or snapshot.get("comps") or [])
    print(
        f"Snapshot ready -> {args.output} ({gz_kb:.1f} KB gz, {len(raw_bytes)/1024:.1f} KB json, "
        f"S{catalog.season} patch={catalog.patch} academy_comps={comps_n})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
