"""One-command manual updater for Golden Spatula (金铲铲之战) rankings snapshot.

Usage:
  1. Fetch live dataj.cc S19 data & save locally (and into bundled assets):
       .\\.venv\\Scripts\\python.exe tools\\sync_jcc_rankings.py
  2. Fetch AND publish to GitHub orphan tag `rankings-jcc-s19` so all users auto-pull via 7 China CDN mirrors:
       .\\.venv\\Scripts\\python.exe tools\\sync_jcc_rankings.py --publish
"""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tft_assistant.data import DataStore
from tft_assistant.jcc_data import (
    bundled_jcc_snapshot_path,
    fetch_dataj_snapshot,
    local_jcc_snapshot_path,
    save_local_jcc_snapshot,
)


def publish_orphan_tag(gz_path: Path, season: int, patch: str) -> None:
    tag = f"rankings-jcc-s{int(season)}"
    fname = f"rankings_jcc_s{int(season)}.json.gz"
    remote_url = subprocess.check_output(
        ["git", "-C", str(ROOT), "remote", "get-url", "origin"], text=True
    ).strip()

    with tempfile.TemporaryDirectory(prefix="tde_jcc_pub_") as tmpdir:
        tmp = Path(tmpdir)
        shutil.copy2(gz_path, tmp / fname)
        cmds = [
            ["git", "init", "-b", "snapshot"],
            ["git", "config", "user.name", "TDE Release Bot"],
            ["git", "config", "user.email", "tde-bot@users.noreply.github.com"],
            ["git", "add", fname],
            ["git", "commit", "-m", f"chore(jcc): sync S{season} {patch} rankings snapshot"],
            ["git", "tag", "-f", tag],
            ["git", "remote", "add", "origin", remote_url],
            ["git", "push", "-f", "origin", f"refs/tags/{tag}"],
        ]
        for cmd in cmds:
            subprocess.run(cmd, cwd=tmp, check=True)
    print(f"Published {fname} -> origin tag '{tag}' successfully!")


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync CN Golden Spatula (dataj.cc) rankings for TDE.")
    parser.add_argument("--max-comps", type=int, default=40, help="Max comp detail pages to fetch (default: 40)")
    parser.add_argument("--no-bundle", action="store_true", help="Do not copy snapshot into tft_assistant/assets/")
    parser.add_argument("--publish", action="store_true", help="Force-push gzip snapshot to GitHub orphan tag rankings-jcc-s19")
    args = parser.parse_args()

    t0 = time.perf_counter()
    store = DataStore()
    base_catalog = store.load()
    print(f"Loaded base S{base_catalog.season} catalog (patch={base_catalog.patch}, version={base_catalog.version})")

    print("Fetching live CN Golden Spatula rankings from https://www.dataj.cc ...")
    snap = fetch_dataj_snapshot(base_catalog, max_comps=args.max_comps)
    diag = snap.get("diagnostics") or {}
    season = int(snap.get("season") or base_catalog.season)
    patch = str(snap.get("patch") or base_catalog.patch)

    local_path = save_local_jcc_snapshot(snap, season=season)
    print(f"Saved local JCC snapshot -> {local_path} ({local_path.stat().st_size / 1024:.1f} KB)")
    if not args.no_bundle:
        bundle_path = save_local_jcc_snapshot(snap, season=season, path=bundled_jcc_snapshot_path(season))
        print(f"Updated bundled JCC snapshot -> {bundle_path} ({bundle_path.stat().st_size / 1024:.1f} KB)")

    print(
        f"Summary ({time.perf_counter() - t0:.1f}s): S{season} patch={patch}, "
        f"battles={snap.get('battle_count')}, comps={diag.get('comps_total')} "
        f"(pos={diag.get('comps_with_positions')}, gameCode={diag.get('comps_with_game_code')}), "
        f"heroes={diag.get('heroes_resolved')}, equips={diag.get('equips_resolved')}, "
        f"augments={diag.get('augments_resolved')}"
    )
    if diag.get("heroes_unresolved"):
        print("  Unresolved heroes:", diag["heroes_unresolved"])
    if diag.get("equips_unresolved"):
        print("  Unresolved equips:", diag["equips_unresolved"])
    if diag.get("augments_unresolved_count"):
        print(f"  Unresolved augments count: {diag['augments_unresolved_count']}")

    if args.publish:
        publish_orphan_tag(local_path, season=season, patch=patch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
