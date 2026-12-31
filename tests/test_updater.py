"""Unit tests for tft_assistant.updater and QtUpdateDialog."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from tft_assistant.updater import (
    PRESERVED_DATA_DIRS,
    UpdateCancelledError,
    UpdateError,
    build_download_candidates,
    compute_file_sha256,
    compute_runtime_fingerprint,
    download_release_zip,
    fetch_latest_release_info,
    launch_updater_script,
    rank_download_candidates,
    select_download_plan,
    stage_and_build_updater_script,
    validate_patch_zip,
    validate_portable_zip,
)


def _make_portable_zip(zip_path: Path, *, prefix: str = "TDE/", exe_bytes: bytes = b"NEW_EXE_V120") -> str:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}TDE.exe", exe_bytes)
        zf.writestr(f"{prefix}_internal/new_runtime.dll", b"NEW_DLL")
        zf.writestr(f"{prefix}data/current.json", json.dumps({"patch": "19.3"}))
        zf.writestr(f"{prefix}data/packs/s19/catalog.json", json.dumps({"season": 19}))
        zf.writestr(f"{prefix}README.md", "# TDE v1.2.0\n")
    return compute_file_sha256(zip_path)


class UpdaterTests(unittest.TestCase):
    def test_preserved_data_dirs_includes_history(self):
        self.assertIn("history", PRESERVED_DATA_DIRS)

    def test_build_download_candidates_adds_china_mirrors_for_github(self):
        info = {
            "download_urls": [
                "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.2.0/TDE_Win64_Portable.zip",
                "https://cdn.example.com/TDE_Win64_Portable.zip",
            ]
        }
        cands = build_download_candidates(info)
        urls = [u for _, u in cands]
        self.assertEqual(urls[0], "https://cdn.example.com/TDE_Win64_Portable.zip")
        self.assertEqual(
            urls[1],
            "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.2.0/TDE_Win64_Portable.zip",
        )
        self.assertTrue(any("gh-proxy.com" in u for u in urls[2:]))
        self.assertEqual(len(urls), len(set(urls)))

    def test_fetch_latest_release_falls_back_to_manifest_when_github_fails(self):
        manifest_payload = {
            "version": "1.3.0",
            "tag": "v1.3.0",
            "notes": "新增自动更新",
            "size": 12345678,
            "sha256": "a" * 64,
            "pan_url": "https://pan.example.com/s/tde",
            "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.3.0/TDE_Win64_Portable.zip"],
        }

        def fake_get(url, timeout=4.0):
            if "api.github.com" in url:
                return None
            if "fastly.jsdelivr.net" in url:
                return manifest_payload
            return None

        with patch("tft_assistant.updater._http_get_json", side_effect=fake_get):
            info = fetch_latest_release_info(current_version="1.2.0")
        self.assertIsNotNone(info)
        self.assertEqual(info["tag"], "v1.3.0")
        self.assertEqual(info["pan_url"], "https://pan.example.com/s/tde")
        self.assertEqual(info["sha256"], "a" * 64)
        self.assertTrue(info["is_newer"])

    def test_validate_portable_zip_rejects_zip_slip_and_bad_layout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good = root / "good.zip"
            _make_portable_zip(good)
            self.assertEqual(validate_portable_zip(good), "TDE")

            flat = root / "flat.zip"
            _make_portable_zip(flat, prefix="")
            self.assertEqual(validate_portable_zip(flat), "")

            slip = root / "slip.zip"
            with zipfile.ZipFile(slip, "w") as zf:
                zf.writestr("TDE/TDE.exe", b"x")
                zf.writestr("TDE/_internal/a.dll", b"x")
                zf.writestr("../evil.cmd", b"echo bad")
            with self.assertRaises(UpdateError):
                validate_portable_zip(slip)

            incomplete = root / "incomplete.zip"
            with zipfile.ZipFile(incomplete, "w") as zf:
                zf.writestr("README.md", "hi")
            with self.assertRaises(UpdateError):
                validate_portable_zip(incomplete)

    def test_download_fallback_and_sha256_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good_zip = root / "server_good.zip"
            good_sha = _make_portable_zip(good_zip)
            good_bytes = good_zip.read_bytes()

            bad_zip = root / "server_bad.zip"
            _make_portable_zip(bad_zip, exe_bytes=b"TAMPERED_EXE")
            bad_bytes = bad_zip.read_bytes()

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_GET(self):
                    if self.path == "/bad.zip":
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(bad_bytes)))
                        self.end_headers()
                        self.wfile.write(bad_bytes)
                    elif self.path == "/good.zip":
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(good_bytes)))
                        self.end_headers()
                        self.wfile.write(good_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

            srv = HTTPServer(("127.0.0.1", 0), Handler)
            port = srv.server_port
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                info = {
                    "sha256": good_sha,
                    "size": len(good_bytes),
                    "download_urls": [
                        f"http://127.0.0.1:{port}/missing.zip",
                        f"http://127.0.0.1:{port}/bad.zip",
                        f"http://127.0.0.1:{port}/good.zip",
                    ],
                }
                dest = root / "downloaded.zip"
                res = download_release_zip(info, dest, min_bytes=64)
                self.assertEqual(res["sha256"], good_sha)
                self.assertTrue(dest.is_file())

                # Verify cancellation raises UpdateCancelledError cleanly
                ev = threading.Event()
                ev.set()
                with self.assertRaises(UpdateCancelledError):
                    download_release_zip(info, root / "cancelled.zip", cancel_event=ev, min_bytes=64)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_download_range_resume_recovers_truncated_stream(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good_zip = root / "full.zip"
            good_sha = _make_portable_zip(good_zip, exe_bytes=b"RESUME_OK_" * 4000)
            good_bytes = good_zip.read_bytes()
            split_at = len(good_bytes) // 2
            req_count = {"n": 0}

            class RangeHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_GET(self):
                    req_count["n"] += 1
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        start = int(rng.split("=")[1].split("-")[0])
                        chunk = good_bytes[start:]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{len(good_bytes)-1}/{len(good_bytes)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    # First un-ranged request intentionally truncates mid-stream!
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(good_bytes)))
                    self.end_headers()
                    self.wfile.write(good_bytes[:split_at])

            srv = HTTPServer(("127.0.0.1", 0), RangeHandler)
            port = srv.server_port
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                info = {
                    "sha256": good_sha,
                    "size": len(good_bytes),
                    "download_urls": [f"http://127.0.0.1:{port}/full.zip"],
                }
                dest = root / "resumed.zip"
                res = download_release_zip(info, dest, min_bytes=64, race=False)
                self.assertEqual(res["sha256"], good_sha)
                self.assertGreaterEqual(req_count["n"], 2)
                self.assertEqual(dest.read_bytes(), good_bytes)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_updater_script_applies_update_and_preserves_user_config(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            install = root / "云顶助手 TDE 安装目录"
            (install / "_internal").mkdir(parents=True)
            (install / "data" / "config").mkdir(parents=True)
            (install / "data" / "logs").mkdir(parents=True)
            (install / "TDE.exe").write_bytes(b"OLD_EXE_V110")
            (install / "_internal" / "stale_old.dll").write_bytes(b"STALE")
            (install / "data" / "current.json").write_text('{"patch": "19.2"}', encoding="utf-8")
            (install / "data" / "config" / "custom_comps.json").write_text('{"comps": [{"id": "custom:mine"}]}', encoding="utf-8")
            (install / "data" / "logs" / "last.log").write_text("keep-me", encoding="utf-8")

            pkg = root / "update_v120.zip"
            _make_portable_zip(pkg, exe_bytes=b"NEW_EXE_V120")

            staged = stage_and_build_updater_script(
                pkg,
                install,
                pid=999999,  # non-existent pid so wait_loop exits immediately
                staging_root=root / "tmp_stage",
                launch_exe=False,
            )
            script = staged["script_path"]
            self.assertTrue(script.is_file())

            # Execute via the real launch_updater_script() detached launcher (catches Win11 DETACHED_PROCESS + CREATE_NO_WINDOW bugs!).
            proc = launch_updater_script(script)
            rc = proc.wait(timeout=25)
            self.assertEqual(rc, 0)

            # New binary, new runtime DLL, updated pack data installed; stale DLL removed; updater.log recorded!
            self.assertEqual((install / "TDE.exe").read_bytes(), b"NEW_EXE_V120")
            self.assertTrue((install / "_internal" / "new_runtime.dll").is_file())
            self.assertFalse((install / "_internal" / "stale_old.dll").exists())
            self.assertTrue((install / "data" / "logs" / "updater.log").is_file())
            self.assertIn("Replaced TDE.exe OK", (install / "data" / "logs" / "updater.log").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((install / "data" / "current.json").read_text(encoding="utf-8"))["patch"], "19.3")

            # CRITICAL: User custom comps & logs MUST be 100% preserved untouched!
            self.assertEqual(
                json.loads((install / "data" / "config" / "custom_comps.json").read_text(encoding="utf-8"))["comps"][0]["id"],
                "custom:mine",
            )
            self.assertEqual((install / "data" / "logs" / "last.log").read_text(encoding="utf-8"), "keep-me")

    def test_qt_update_dialog_offscreen_render(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.dialogs import QtUpdateDialog

        app = QApplication.instance() or QApplication([])
        info = {
            "tag": "v1.3.0",
            "version": "1.3.0",
            "notes": "1. 测试自动更新弹窗",
            "size": 170 * 1024 * 1024,
            "is_newer": True,
            "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.3.0/TDE_Win64_Portable.zip"],
            "pan_url": "https://pan.example.com/s/tde",
        }
        dlg = QtUpdateDialog(release_info=info)
        self.assertIn("v1.3.0", dlg.title_label.text())
        self.assertIn("网盘", dlg.open_page_btn.text())
        # In source-mode (non-frozen), install button must be safely disabled
        self.assertFalse(dlg.install_btn.isEnabled())
        dlg.close()

        from tft_assistant.qt_ui.dialogs import QtChangelogDialog, load_local_changelog
        entries = load_local_changelog()
        self.assertGreaterEqual(len(entries), 8)
        from tft_assistant import APP_VERSION
        self.assertEqual(entries[0]["version"], APP_VERSION)
        cdlg = QtChangelogDialog(on_check_update=lambda: None)
        self.assertIn("更新日志", cdlg.windowTitle())
        cdlg.close()
        app.processEvents()

    def test_incremental_patch_plan_abi_guard_and_inplace_apply(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            install = root / "TDE_Patch_Test"
            (install / "_internal" / "tft_assistant" / "assets").mkdir(parents=True)
            (install / "data" / "config").mkdir(parents=True)
            (install / "TDE.exe").write_bytes(b"OLD_EXE_V127")
            (install / "_internal" / "python312.dll").write_bytes(b"PY312_BINARY_STUB" * 100)
            (install / "_internal" / "qt6core.dll").write_bytes(b"QT6_BINARY_STUB" * 100)
            (install / "_internal" / "tft_assistant" / "assets" / "changelog.json").write_text("[]", encoding="utf-8")
            (install / "data" / "config" / "custom_comps.json").write_text('{"comps": ["keep"]}', encoding="utf-8")

            rhash = compute_runtime_fingerprint(install)
            self.assertEqual(len(rhash), 16)
            # Asset edits must NOT invalidate the runtime ABI fingerprint
            (install / "_internal" / "tft_assistant" / "assets" / "changelog.json").write_text('[{"v":"1"}]', encoding="utf-8")
            self.assertEqual(compute_runtime_fingerprint(install), rhash)

            # Build a lightweight patch zip (only TDE.exe + assets + README, NO runtime DLLs)
            patch_zip = root / "TDE_Patch.zip"
            with zipfile.ZipFile(patch_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("TDE/TDE.exe", b"NEW_EXE_V128_PATCH")
                zf.writestr("TDE/_internal/tft_assistant/assets/changelog.json", '[{"version": "1.2.8"}]')
                zf.writestr("TDE/README.md", "# TDE v1.2.8\n")
            patch_sha = compute_file_sha256(patch_zip)
            self.assertEqual(validate_patch_zip(patch_zip), "TDE")

            info = {
                "tag": "v1.2.8",
                "version": "1.2.8",
                "size": 160 * 1024 * 1024,
                "sha256": "f" * 64,
                "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.2.8/TDE_Win64_Portable.zip"],
                "patch": {
                    "filename": "TDE_Patch.zip",
                    "runtime_hash": rhash,
                    "size": patch_zip.stat().st_size,
                    "sha256": patch_sha,
                    "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.2.8/TDE_Patch.zip"],
                },
            }
            # Matching runtime hash -> selects lightweight patch plan
            plan_ok = select_download_plan(info, install)
            self.assertTrue(plan_ok["patch_mode"])
            self.assertEqual(plan_ok["kind"], "patch")

            # Execute real incremental patch script via launch_updater_script()
            staged = stage_and_build_updater_script(
                patch_zip, install, pid=999999, staging_root=root / "stg", launch_exe=False, patch_mode=True,
            )
            rc = launch_updater_script(staged["script_path"]).wait(timeout=25)
            self.assertEqual(rc, 0)
            self.assertEqual((install / "TDE.exe").read_bytes(), b"NEW_EXE_V128_PATCH")
            self.assertIn("1.2.8", (install / "_internal" / "tft_assistant" / "assets" / "changelog.json").read_text(encoding="utf-8"))
            # Runtime DLLs and user config MUST remain 100% untouched!
            self.assertTrue((install / "_internal" / "python312.dll").is_file())
            self.assertTrue((install / "_internal" / "qt6core.dll").is_file())
            self.assertIn("keep", (install / "data" / "config" / "custom_comps.json").read_text(encoding="utf-8"))

            # Mismatched runtime hash (e.g. Python 3.13 vs 3.12) -> MUST fall back to full portable zip!
            (install / "_internal" / "python312.dll").write_bytes(b"DIFFERENT_ABI")
            plan_full = select_download_plan(info, install)
            self.assertFalse(plan_full["patch_mode"])
            self.assertEqual(plan_full["kind"], "full")

    def test_concurrent_node_racing_and_low_speed_failover(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "patch_fast.zip"
            with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("TDE/TDE.exe", b"Z" * (220 * 1024))
            pkg_bytes = pkg.read_bytes()
            pkg_sha = compute_file_sha256(pkg)

            class RaceHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_GET(self):
                    if self.path == "/html_err.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(b"<html>rate limited</html>")
                    elif self.path == "/slow.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(pkg_bytes)))
                        self.end_headers()
                        # Trickle slowly so low-speed failover triggers cleanly
                        for off in range(0, len(pkg_bytes), 32768):
                            time.sleep(0.18)
                            try:
                                self.wfile.write(pkg_bytes[off:off + 32768])
                                self.wfile.flush()
                            except OSError:
                                break
                    elif self.path == "/fast.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(pkg_bytes)))
                        self.end_headers()
                        self.wfile.write(pkg_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

            srv = ThreadingHTTPServer(("127.0.0.1", 0), RaceHandler)
            port = srv.server_port
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                cands = [
                    ("坏节点", f"http://127.0.0.1:{port}/html_err.zip"),
                    ("慢节点", f"http://127.0.0.1:{port}/slow.zip"),
                    ("快节点", f"http://127.0.0.1:{port}/fast.zip"),
                ]
                ranked = rank_download_candidates(cands, probe_timeout=2.0)
                self.assertEqual(ranked[0][0], "快节点")

                # Even with race=False and slow node first, low-speed failover switches to fast node!
                info = {
                    "sha256": pkg_sha,
                    "size": len(pkg_bytes),
                    "download_urls": [
                        f"http://127.0.0.1:{port}/slow.zip",
                        f"http://127.0.0.1:{port}/fast.zip",
                    ],
                }
                dest = root / "out_patch.zip"
                res = download_release_zip(
                    info, dest, min_bytes=1024, patch_mode=True,
                    race=False, min_speed_bps=800 * 1024, slow_check_after=0.15,
                )
                self.assertEqual(res["sha256"], pkg_sha)
                self.assertTrue(res["patch_mode"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_github_release_body_runtime_hash_selects_patch_even_when_cdn_stale(self):
        rhash = "f6e472ed31d59067"
        gh_sha = "1" * 64
        patch_sha = "2" * 64
        gh_payload = {
            "tag_name": "v1.4.4",
            "name": "TDE v1.4.4",
            "body": "1. 修复增量更新回退完整包\n\n<!-- tde-runtime-hash: f6e472ed31d59067 -->",
            "html_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/tag/v1.4.4",
            "assets": [
                {
                    "name": "TDE_Win64_Portable.zip",
                    "size": 152000000,
                    "digest": f"sha256:{gh_sha}",
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Win64_Portable.zip",
                },
                {
                    "name": "TDE_Patch.zip",
                    "size": 9100000,
                    "digest": f"sha256:{patch_sha}",
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Patch.zip",
                },
            ],
        }
        stale_cdn = {
            "version": "1.4.3",
            "tag": "v1.4.3",
            "size": 152000000,
            "sha256": "9" * 64,
            "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.3/TDE_Win64_Portable.zip"],
            "patch": {
                "filename": "TDE_Patch.zip",
                "runtime_hash": rhash,
                "size": 9000000,
                "sha256": "8" * 64,
                "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.3/TDE_Patch.zip"],
            },
        }

        def fake_get(url, timeout=4.0):
            if "api.github.com" in url:
                return gh_payload
            return stale_cdn

        with patch("tft_assistant.updater._http_get_json", side_effect=fake_get):
            info = fetch_latest_release_info(current_version="1.4.3")
        self.assertIsNotNone(info)
        self.assertEqual(info["tag"], "v1.4.4")
        self.assertEqual(info["patch"]["runtime_hash"], rhash)
        self.assertEqual(info["patch"]["sha256"], patch_sha)
        # HTML comment marker must be stripped from visible release notes
        self.assertNotIn("tde-runtime-hash", info["notes"])

        with patch("tft_assistant.updater.compute_runtime_fingerprint", return_value=rhash):
            plan = select_download_plan(info, Path("C:/fake_tde"))
        self.assertTrue(plan["patch_mode"])
        self.assertEqual(plan["kind"], "patch")
        self.assertEqual(plan["info"]["sha256"], patch_sha)

    def test_immutable_release_manifest_asset_hydrates_runtime_hash_and_pan_url(self):
        rhash = "abcdef0123456789"
        patch_sha = "3" * 64
        gh_payload = {
            "tag_name": "v1.4.4",
            "name": "TDE v1.4.4",
            "body": "1. 常规更新",
            "html_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/tag/v1.4.4",
            "assets": [
                {
                    "name": "TDE_Win64_Portable.zip",
                    "size": 152000000,
                    "digest": "sha256:" + ("4" * 64),
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Win64_Portable.zip",
                },
                {
                    "name": "TDE_Patch.zip",
                    "size": 9100000,
                    "digest": f"sha256:{patch_sha}",
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Patch.zip",
                },
                {
                    "name": "release_manifest.json",
                    "size": 950,
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/release_manifest.json",
                },
            ],
        }
        rel_manifest = {
            "version": "1.4.4",
            "tag": "v1.4.4",
            "size": 152000000,
            "sha256": "4" * 64,
            "pan_url": "https://pan.quark.cn/s/fresh",
            "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Win64_Portable.zip"],
            "patch": {
                "filename": "TDE_Patch.zip",
                "runtime_hash": rhash,
                "size": 9100000,
                "sha256": "0" * 64,  # even if stale, GitHub asset digest must win!
                "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.4/TDE_Patch.zip"],
            },
        }

        def fake_get(url, timeout=4.0):
            if "api.github.com" in url:
                return gh_payload
            if url.endswith("release_manifest.json"):
                return rel_manifest
            return None

        with patch("tft_assistant.updater._http_get_json", side_effect=fake_get):
            info = fetch_latest_release_info(current_version="1.4.3")
        self.assertIsNotNone(info)
        self.assertEqual(info["pan_url"], "https://pan.quark.cn/s/fresh")
        self.assertEqual(info["patch"]["runtime_hash"], rhash)
        # Authoritative GitHub Release asset digest must NOT be overwritten
        self.assertEqual(info["patch"]["sha256"], patch_sha)

    def test_four_line_cdn_candidates_prioritized_before_github_and_proxies(self):
        info = {
            "download_urls": [
                "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v1.4.6/TDE_Patch.zip",
                "https://fastly.jsdelivr.net/gh/Nekodake/TFT_Decision_Engine@patch-v1.4.6/TDE_Patch.zip",
                "https://testingcf.jsdelivr.net/gh/Nekodake/TFT_Decision_Engine@patch-v1.4.6/TDE_Patch.zip",
                "https://gcore.jsdelivr.net/gh/Nekodake/TFT_Decision_Engine@patch-v1.4.6/TDE_Patch.zip",
                "https://cdn.jsdelivr.net/gh/Nekodake/TFT_Decision_Engine@patch-v1.4.6/TDE_Patch.zip",
            ]
        }
        cands = build_download_candidates(info)
        labels = [lbl for lbl, _ in cands]
        self.assertEqual(
            labels[:5],
            [
                "高速 CDN (Fastly)",
                "高速 CDN (Cloudflare)",
                "高速 CDN (Gcore)",
                "高速 CDN (jsDelivr)",
                "GitHub 官方源",
            ],
        )
        # Dead/throttled mirrors must be absent from fallback proxy prefixes
        all_urls = " ".join(u for _, u in cands)
        self.assertNotIn("ghfast.top", all_urls)
        self.assertNotIn("gh.ddlc.top", all_urls)
        self.assertNotIn("ghproxy.net", all_urls)
        self.assertIn("edgeone.gh-proxy.com", all_urls)

    def test_parallel_range_download_and_v147_features(self):
        from tft_assistant.academy import same_patch
        from tft_assistant.autostart import build_autostart_command
        from tft_assistant.data import DataStore, rankings_mirror_urls
        from tft_assistant.overlay_model import load_overlay_prefs, save_overlay_prefs

        # 1. Letter hotfix patches within the same base patch must be compatible (19.2a -> 19.2b)
        self.assertTrue(same_patch("19.2b", "19.2a"))
        self.assertTrue(same_patch("19.2b", "19.2"))
        self.assertFalse(same_patch("19.3", "19.2"))

        # 2. Rankings CDN mirror URLs include EdgeOne + jsDelivr + gh-proxy
        murls = rankings_mirror_urls(19)
        self.assertTrue(any("edgeone.gh-proxy.com" in u for u in murls))
        self.assertTrue(any("fastly.jsdelivr.net" in u and "rankings-s19" in u for u in murls))

        # 3. Autostart command includes --minimized & overlay prefs persist tray/startup toggles
        cmd = build_autostart_command(minimized=True)
        self.assertIn("--minimized", cmd)
        with tempfile.TemporaryDirectory() as td:
            pref_path = Path(td) / "overlay.json"
            save_overlay_prefs({"launch_at_startup": True, "minimize_to_tray": True}, path=pref_path)
            loaded = load_overlay_prefs(path=pref_path)
            self.assertTrue(loaded["launch_at_startup"])
            self.assertTrue(loaded["minimize_to_tray"])

        # 4. DataStore.refresh_comps automatically falls back to CDN rankings mirror when direct fetch fails
        with tempfile.TemporaryDirectory() as td:
            store = DataStore(Path(td))
            base_cat = DataStore().load()
            store._publish(base_cat.pack)
            local_cat = store.load()
            fake_mirror = {
                "season": local_cat.season,
                "patch": "19.2b",
                "academy": {
                    **(local_cat.pack.get("academy") or {}),
                    "source_patch": "19.2b",
                    "updated_at": "2026-12-26T00:00:00+00:00",
                },
                "comps": local_cat.pack.get("comps") or [],
                "recipes": local_cat.pack.get("recipes") or {},
                "_mirror_url": "https://edgeone.gh-proxy.com/mock/rankings_s19.json.gz",
            }
            with patch("tft_assistant.academy.fetch", side_effect=OSError("simulated China TLS reset")):
                with patch("tft_assistant.data.fetch_rankings_mirror", return_value=fake_mirror):
                    refreshed = store.refresh_comps(local_cat)
            self.assertEqual(refreshed.patch, "19.2b")
            self.assertEqual(refreshed.pack.get("rankings_sync_source"), "mirror")

        # 5. Parallel 4-thread Range chunk downloader assembles identical zip & SHA-256
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "big_patch.zip"
            with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("TDE/TDE.exe", b"P" * (2 * 1024 * 1024 + 12345))
            good_bytes = pkg.read_bytes()
            good_sha = compute_file_sha256(pkg)

            class RangeHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        s, e = rng[6:].split("-", 1)
                        start = int(s)
                        end = int(e) if e else len(good_bytes) - 1
                        end = min(end, len(good_bytes) - 1)
                        body = good_bytes[start:end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(good_bytes)}")
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(good_bytes)))
                        self.end_headers()
                        self.wfile.write(good_bytes)

                def log_message(self, format, *args):
                    pass

            srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]
                info = {
                    "size": len(good_bytes),
                    "sha256": good_sha,
                    "download_urls": [
                        f"http://127.0.0.1:{port}/patch1.zip",
                        f"http://127.0.0.1:{port}/patch2.zip",
                    ],
                }
                dest = root / "parallel_out.zip"
                res = download_release_zip(info, dest, min_bytes=1024, patch_mode=True, race=True)
                self.assertEqual(res["sha256"], good_sha)
                self.assertEqual(dest.read_bytes(), good_bytes)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_probe_ranks_high_throughput_higher_ttfb_above_throttled_low_ttfb_proxy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "probe_sample.zip"
            with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("TDE/TDE.exe", b"B" * (300 * 1024))
            pkg_bytes = pkg.read_bytes()

            class ProbeHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_GET(self):
                    rng = self.headers.get("Range")
                    start, end = 0, len(pkg_bytes) - 1
                    if rng and rng.startswith("bytes="):
                        s, e = rng[6:].split("-", 1)
                        start = int(s)
                        end = min(int(e) if e else end, len(pkg_bytes) - 1)
                    body = pkg_bytes[start:end + 1]
                    if self.path == "/github_direct.zip":
                        # High TTFB (simulating GitHub 302 redirect + TLS), very fast body throughput
                        time.sleep(0.45)
                        self.send_response(206)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(pkg_bytes)}")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path == "/throttled_proxy.zip":
                        # Low TTFB, throttled ~280 KB/s body throughput
                        time.sleep(0.02)
                        self.send_response(206)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(pkg_bytes)}")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        for off in range(0, len(body), 32768):
                            time.sleep(0.11)
                            try:
                                self.wfile.write(body[off:off + 32768])
                                self.wfile.flush()
                            except OSError:
                                break
                    else:
                        self.send_response(404)
                        self.end_headers()

            srv = ThreadingHTTPServer(("127.0.0.1", 0), ProbeHandler)
            port = srv.server_port
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                cands = [
                    ("国内加速节点 3", f"http://127.0.0.1:{port}/throttled_proxy.zip"),
                    ("GitHub 官方源", f"http://127.0.0.1:{port}/github_direct.zip"),
                ]
                ranked = rank_download_candidates(cands, probe_timeout=3.5, probe_bytes=262144)
                self.assertEqual(ranked[0][0], "GitHub 官方源")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_parallel_chunk_download_triggers_low_speed_failover(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "parallel_failover.zip"
            with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("TDE/TDE.exe", b"Q" * (2 * 1024 * 1024 + 4096))
            pkg_bytes = pkg.read_bytes()
            pkg_sha = compute_file_sha256(pkg)
            hits = {"slow_full": 0, "fast": 0}

            class ParallelFailoverHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_GET(self):
                    rng = self.headers.get("Range")
                    start, end = 0, len(pkg_bytes) - 1
                    is_range = bool(rng and rng.startswith("bytes="))
                    if is_range:
                        s, e = rng[6:].split("-", 1)
                        start = int(s)
                        end = min(int(e) if e else end, len(pkg_bytes) - 1)
                    body = pkg_bytes[start:end + 1]
                    if self.path == "/slow206.zip":
                        if not is_range:
                            hits["slow_full"] += 1
                        self.send_response(206 if is_range else 200)
                        self.send_header("Content-Type", "application/zip")
                        if is_range:
                            self.send_header("Content-Range", f"bytes {start}-{end}/{len(pkg_bytes)}")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        for off in range(0, len(body), 65536):
                            time.sleep(0.16)
                            try:
                                self.wfile.write(body[off:off + 65536])
                                self.wfile.flush()
                            except OSError:
                                break
                    elif self.path == "/fast206.zip":
                        hits["fast"] += 1
                        self.send_response(206 if is_range else 200)
                        self.send_header("Content-Type", "application/zip")
                        if is_range:
                            self.send_header("Content-Range", f"bytes {start}-{end}/{len(pkg_bytes)}")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        self.send_response(404)
                        self.end_headers()

            srv = ThreadingHTTPServer(("127.0.0.1", 0), ParallelFailoverHandler)
            port = srv.server_port
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                info = {
                    "size": len(pkg_bytes),
                    "sha256": pkg_sha,
                    "download_urls": [
                        f"http://127.0.0.1:{port}/slow206.zip",
                        f"http://127.0.0.1:{port}/fast206.zip",
                    ],
                }
                # Force parallel path on slow206 first by patching _probe_download_candidate to return slow206 first
                with patch(
                    "tft_assistant.updater._probe_download_candidate",
                    side_effect=lambda lbl, u, **kw: (
                        True,
                        2_000_000.0 if "slow206" in u else 1_000_000.0,
                        lbl,
                        u,
                        True,
                        len(pkg_bytes),
                    ),
                ):
                    dest = root / "out_parallel_failover.zip"
                    res = download_release_zip(
                        info,
                        dest,
                        min_bytes=1024,
                        patch_mode=True,
                        race=True,
                        min_speed_bps=2 * 1024 * 1024,
                        slow_check_after=0.15,
                        parallel_chunks=True,
                    )
                self.assertEqual(res["sha256"], pkg_sha)
                self.assertGreater(hits["fast"], 0)
                # Slow mirror must fail over directly to the next node rather than retrying single-thread on slow206!
                self.assertEqual(hits["slow_full"], 0)
            finally:
                srv.shutdown()
                srv.server_close()


    def test_manifest_chinese_notes_override_github_autogen_and_extract_retries(self):
        gh_payload = {
            "tag_name": "v2.1.4",
            "name": "TDE v2.1.4",
            "body": "## What's Changed\n* fix: pr #9\n\n<!-- tde-runtime-hash: d076bc03fb6bc740 -->",
            "html_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/tag/v2.1.4",
            "assets": [
                {
                    "name": "TDE_Win64_Portable.zip",
                    "size": 157312084,
                    "digest": "sha256:" + ("a" * 64),
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v2.1.4/TDE_Win64_Portable.zip",
                },
                {
                    "name": "release_manifest.json",
                    "size": 1200,
                    "browser_download_url": "https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v2.1.4/release_manifest.json",
                },
            ],
        }
        man_payload = {
            "version": "2.1.4",
            "tag": "v2.1.4",
            "notes": "1. 自建阵容适配史密奇解锁悬浮窗\n2. 修复海克斯去重",
            "size": 157312084,
            "sha256": "a" * 64,
            "pan_url": "https://pan.quark.cn/s/tde",
            "download_urls": ["https://github.com/Nekodake/TFT_Decision_Engine/releases/download/v2.1.4/TDE_Win64_Portable.zip"],
        }

        def fake_get(url, timeout=4.0):
            if "api.github.com" in url:
                return gh_payload
            if "release_manifest.json" in url:
                return man_payload
            return None

        with patch("tft_assistant.updater._http_get_json", side_effect=fake_get):
            info = fetch_latest_release_info(current_version="2.0.0")
        self.assertIsNotNone(info)
        self.assertIn("自建阵容适配史密奇解锁悬浮窗", info["notes"])
        self.assertNotIn("What's Changed", info["notes"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            install_dir = root / "install"
            install_dir.mkdir()
            good_zip = root / "pkg.zip"
            _make_portable_zip(good_zip)

            real_extractall = zipfile.ZipFile.extractall
            calls = {"extract": 0, "testzip": 0}

            def flaky_extractall(zf_self, path=None, members=None, pwd=None):
                calls["extract"] += 1
                if calls["extract"] == 1:
                    raise zipfile.BadZipFile("Bad CRC-32 for file 'TDE/_internal/PySide6/QtGui.pyd'")
                return real_extractall(zf_self, path=path, members=members, pwd=pwd)

            def spy_testzip(zf_self):
                calls["testzip"] += 1
                return None

            with patch.object(zipfile.ZipFile, "extractall", flaky_extractall), patch.object(
                zipfile.ZipFile, "testzip", spy_testzip
            ):
                staged = stage_and_build_updater_script(
                    good_zip, install_dir, staging_root=root / "staging", already_verified=True,
                )
            self.assertEqual(calls["testzip"], 0)
            self.assertEqual(calls["extract"], 2)
            self.assertTrue(Path(staged["script_path"]).is_file())

            with patch.object(
                zipfile.ZipFile,
                "extractall",
                side_effect=zipfile.BadZipFile("Bad CRC-32 for file 'TDE/_internal/PySide6/QtGui.pyd'"),
            ):
                with self.assertRaises(UpdateError) as ctx:
                    stage_and_build_updater_script(
                        good_zip, install_dir, staging_root=root / "staging2", already_verified=True,
                    )
            self.assertIn("解压更新包失败", str(ctx.exception))
            self.assertIn("杀软", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
