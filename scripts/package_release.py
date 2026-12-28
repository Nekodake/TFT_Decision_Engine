"""Build, stage portable offline data, smoke-test, and zip dist/TDE_Win64_Portable.zip."""
from __future__ import annotations

from datetime import datetime
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tft_assistant import APP_VERSION, GITHUB_REPO
from tft_assistant.augment_pillar import augment_icon_directory
from tft_assistant.data import DATA, DataStore
from tft_assistant.jcc_data import local_jcc_snapshot_path
from tft_assistant.unit_identity import jcc_reference_directory, reference_directory
from tft_assistant.updater import PATCH_ASSET_NAME, compute_runtime_fingerprint
from tft_assistant.visual_attributes import item_directory


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-pyinstaller", action="store_true")
    parser.add_argument("--write-manifest", action="store_true", help="Update root latest_release.json with version, size, and sha256")
    parser.add_argument("--pan-url", default=None, help="Optional China netdisk URL to store in latest_release.json")
    parser.add_argument("--notes", default=None, help="Optional release notes text for latest_release.json")
    args = parser.parse_args()

    dist_dir = ROOT / "dist"
    app_dir = dist_dir / "TDE"
    zip_path = dist_dir / "TDE_Win64_Portable.zip"

    # 1. Run PyInstaller
    if not args.skip_pyinstaller:
        print("[1/4] Running PyInstaller (TDE.spec)...")
        cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(ROOT / "TDE.spec")]
        res = subprocess.run(cmd, cwd=str(ROOT))
        if res.returncode != 0:
            print("PyInstaller failed with exit code:", res.returncode)
            return res.returncode
    else:
        print("[1/4] Skipping PyInstaller (reusing dist/TDE)...")

    # 2. Stage minimal portable data (active pack + active portrait/item icons + docs)
    print("[2/4] Staging active season pack, offline icons, and docs...")
    dst_data = app_dir / "data"
    if dst_data.exists():
        shutil.rmtree(dst_data)
    dst_data.mkdir(parents=True, exist_ok=True)

    current_file = DATA / "current.json"
    if not current_file.is_file():
        raise FileNotFoundError(f"Missing {current_file}")
    current = json.loads(current_file.read_text(encoding="utf-8"))
    shutil.copy2(current_file, dst_data / "current.json")

    rel_pack = Path(current.get("path") or current.get("catalog"))
    src_pack_dir = (DATA / rel_pack).parent
    dst_pack_dir = (dst_data / rel_pack).parent
    shutil.copytree(src_pack_dir, dst_pack_dir)

    catalog = DataStore().load()
    src_champs = reference_directory(catalog)
    if src_champs.is_dir():
        dst_champs = dst_data / "assets" / "champions" / src_champs.name
        shutil.copytree(src_champs, dst_champs)
    src_items = item_directory(catalog)
    if src_items.is_dir():
        dst_items = dst_data / "assets" / "items" / src_items.name
        shutil.copytree(src_items, dst_items)
    src_augs = augment_icon_directory(catalog)
    if src_augs.is_dir():
        dst_augs = dst_data / "assets" / "augments" / src_augs.name
        shutil.copytree(src_augs, dst_augs)
    src_jcc_snap = local_jcc_snapshot_path(catalog.season)
    if src_jcc_snap.is_file():
        dst_jcc_dir = dst_data / "jcc"
        dst_jcc_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_jcc_snap, dst_jcc_dir / src_jcc_snap.name)
    src_jcc_champs = jcc_reference_directory(catalog)
    if src_jcc_champs.is_dir():
        dst_jcc_champs = dst_data / "assets" / "jcc_champions" / src_jcc_champs.name
        shutil.copytree(src_jcc_champs, dst_jcc_champs)

    for doc_name in ("README.md", "USER_GUIDE.md", "LICENSE"):
        src_doc = ROOT / doc_name
        if src_doc.is_file():
            shutil.copy2(src_doc, app_dir / doc_name)

    # 3. Smoke-test the built portable TDE.exe from an unrelated working directory
    exe_path = app_dir / "TDE.exe"
    print(f"[3/4] Smoke-testing {exe_path} ...")
    smoke = subprocess.run([str(exe_path), "--smoke-test"], cwd=str(dist_dir), capture_output=True, text=True)
    if smoke.returncode != 0:
        print("Smoke test FAILED!")
        print("STDOUT:", smoke.stdout)
        print("STDERR:", smoke.stderr)
        return smoke.returncode
    # Remove any fresh log generated during smoke test so distributed zip is spotless
    logs_dir = dst_data / "logs"
    if logs_dir.exists():
        shutil.rmtree(logs_dir)
    print("Smoke test PASSED!")

    # 4. Pack dist/TDE -> dist/TDE_Win64_Portable.zip AND lightweight incremental dist/TDE_Patch.zip
    runtime_hash = compute_runtime_fingerprint(app_dir)
    print(f"[4/5] Creating full portable zip {zip_path} (runtime_hash={runtime_hash}) ...")
    if zip_path.exists():
        zip_path.unlink()
    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(app_dir.rglob("*")):
            if path.is_file():
                arcname = Path("TDE") / path.relative_to(app_dir)
                zf.write(path, arcname.as_posix())
                file_count += 1
    size_bytes = zip_path.stat().st_size
    size_mb = size_bytes / (1024 * 1024)
    digest = _sha256_file(zip_path)
    print(f"DONE! Packed {file_count} files -> {zip_path} ({size_mb:.2f} MB)")
    print(f"      Version: v{APP_VERSION}  |  SHA-256: {digest}")

    # 5. Pack lightweight incremental patch (~8 MB: TDE.exe + _internal/tft_assistant/assets + docs)
    patch_path = dist_dir / PATCH_ASSET_NAME
    print(f"[5/5] Creating lightweight incremental patch {patch_path} ...")
    if patch_path.exists():
        patch_path.unlink()
    patch_count = 0
    with zipfile.ZipFile(patch_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for top_name in ("TDE.exe", "README.md", "USER_GUIDE.md", "LICENSE"):
            fp = app_dir / top_name
            if fp.is_file():
                zf.write(fp, (Path("TDE") / top_name).as_posix())
                patch_count += 1
        assets_dir = app_dir / "_internal" / "tft_assistant" / "assets"
        if assets_dir.is_dir():
            for fp in sorted(assets_dir.rglob("*")):
                if fp.is_file():
                    arcname = Path("TDE") / fp.relative_to(app_dir)
                    zf.write(fp, arcname.as_posix())
                    patch_count += 1
    patch_size = patch_path.stat().st_size
    patch_sha = _sha256_file(patch_path)
    print(f"DONE! Packed {patch_count} files -> {patch_path} ({patch_size / (1024 * 1024):.2f} MB)")
    print(f"      Patch SHA-256: {patch_sha}  |  runtime_hash: {runtime_hash}")

    if args.write_manifest:
        manifest_path = ROOT / "latest_release.json"
        existing = {}
        if manifest_path.is_file():
            try:
                existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                existing = {}
        tag = f"v{APP_VERSION}"
        pan_url = args.pan_url if args.pan_url is not None else str(existing.get("pan_url") or "")
        baidu_url = str(existing.get("baidu_url") or "")
        notes = args.notes
        if notes is None:
            changelog_file = ROOT / "tft_assistant" / "assets" / "changelog.json"
            if changelog_file.is_file():
                try:
                    entries = json.loads(changelog_file.read_text(encoding="utf-8"))
                    for entry in entries if isinstance(entries, list) else []:
                        if isinstance(entry, dict) and str(entry.get("version") or "").strip() == APP_VERSION:
                            items = entry.get("items") or []
                            if items:
                                notes = "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1))
                            break
                except Exception:
                    pass
        if not notes:
            notes = str(existing.get("notes") or "")
        patch_download_urls = []
        # Files under 19 MB are mirrored by CI onto an immutable orphan tag `patch-<tag>`
        # so Fastly / Cloudflare / Gcore / jsDelivr CDNs serve incremental updates directly in China.
        if patch_size < 19 * 1024 * 1024:
            patch_tag = f"patch-{tag}"
            patch_download_urls.extend([
                f"https://fastly.jsdelivr.net/gh/{GITHUB_REPO}@{patch_tag}/{PATCH_ASSET_NAME}",
                f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@{patch_tag}/{PATCH_ASSET_NAME}",
                f"https://gcore.jsdelivr.net/gh/{GITHUB_REPO}@{patch_tag}/{PATCH_ASSET_NAME}",
                f"https://cdn.jsdelivr.net/gh/{GITHUB_REPO}@{patch_tag}/{PATCH_ASSET_NAME}",
            ])
        patch_download_urls.append(
            f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{PATCH_ASSET_NAME}"
        )
        manifest = {
            "version": APP_VERSION,
            "tag": tag,
            "name": f"云铲决策助手 TDE {tag}",
            "published_at": datetime.now().strftime("%Y-%m-%d"),
            "size": size_bytes,
            "sha256": digest,
            "release_url": f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}",
            "pan_url": pan_url,
            "baidu_url": baidu_url,
            "download_urls": [
                f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/TDE_Win64_Portable.zip",
            ],
            "patch": {
                "filename": PATCH_ASSET_NAME,
                "runtime_hash": runtime_hash,
                "size": patch_size,
                "sha256": patch_sha,
                "download_urls": patch_download_urls,
            },
            "notes": notes,
        }
        manifest_json = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        manifest_path.write_text(manifest_json, encoding="utf-8")
        release_manifest_asset = dist_dir / "release_manifest.json"
        release_manifest_asset.write_text(manifest_json, encoding="utf-8")
        print(f"      Manifest updated -> {manifest_path} & {release_manifest_asset}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
