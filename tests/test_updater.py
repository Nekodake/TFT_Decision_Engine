"""Unit tests for tft_assistant.updater and QtUpdateDialog."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from tft_assistant.updater import (
    UpdateCancelledError,
    UpdateError,
    build_download_candidates,
    compute_file_sha256,
    download_release_zip,
    fetch_latest_release_info,
    launch_updater_script,
    stage_and_build_updater_script,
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
        self.assertGreaterEqual(len(entries), 7)
        self.assertEqual(entries[0]["version"], "1.2.6")
        cdlg = QtChangelogDialog(on_check_update=lambda: None)
        self.assertIn("更新日志", cdlg.windowTitle())
        cdlg.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
