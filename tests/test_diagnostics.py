from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from tft_assistant import diagnostics as debug
from tft_assistant.data import Catalog
from tft_assistant.engine import recommend
from tft_assistant.models import GameState
from test_core import catalog


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.log = debug.DiagnosticLog(self.folder / "logs")
        self.active = patch.object(debug, "_current", self.log)
        self.active.start()

    def tearDown(self):
        self.active.stop()
        self.log.close()
        self.temporary.cleanup()

    def records(self):
        return [json.loads(line) for line in (self.log.directory / "global.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_secrets_and_nested_event_identity_redacted_without_damaging_values(self):
        debug.protect("secret-connection-token")
        debug.record("bridge.received", token="secret-connection-token", state={"local_player": "private-name"},
                     inventory=json.dumps([{"summoner": "private-name", "tag_line": "CN1", "bench_items": [{"name": "BF Sword", "count": 2}]}]),
                     error="http://127.0.0.1:12345/#secret-connection-token")
        text = (self.log.directory / "global.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("secret-connection-token", text)
        self.assertNotIn("private-name", text)
        self.assertNotIn("CN1", text)
        self.assertEqual(self.records()[0]["details"]["inventory"][0]["bench_items"][0]["count"], 2)

    def test_operation_links_worker_and_exception_with_timing(self):
        with debug.operation("capture"):
            operation = debug._operation.get()
            context = copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(context.run, debug.record, "ocr.result", value=28).result()
            with self.assertRaisesRegex(ValueError, "expected failure"):
                with debug.operation("recommend"):
                    raise ValueError("expected failure")
        rows = self.records()
        self.assertEqual(next(row for row in rows if row["event"] == "ocr.result")["operation"], operation)
        failed = next(row for row in rows if row["event"] == "operation.failed")
        self.assertIn("ValueError: expected failure", failed["details"]["traceback"])
        self.assertGreaterEqual(failed["details"]["elapsed_ms"], 0)
        self.assertIsNone(debug._operation.get())

    def test_concurrent_records_have_unique_ids_and_valid_json(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda index: debug.record("sample", index=index), range(100)))
        rows = self.records()
        self.assertEqual(len(rows), 100)
        self.assertEqual(len({row["id"] for row in rows}), 100)
        previous_match = self.log.match
        self.log.new_match("test")
        self.assertNotEqual(previous_match, self.records()[-1]["match"])

    def test_rotation_bounds_history_and_keeps_complete_lines(self):
        other = debug.DiagnosticLog(self.folder / "bounded", max_bytes=800, backup_count=2)
        try:
            for index in range(40):
                other.emit("capture", index=index, value="x" * 120)
            files = list(other.directory.glob("global.jsonl*"))
            self.assertEqual(len(files), 3)
            rows = [json.loads(line) for file in files for line in file.read_text(encoding="utf-8").splitlines()]
            self.assertLess(len(rows), 40)
            self.assertTrue(any(row["details"]["index"] == 39 for row in rows))
        finally:
            other.close()

    def test_export_can_reproduce_advice_and_excludes_images_by_default(self):
        state = GameState(gold=28, level=6)
        debug.record("url", url="http://127.0.0.1:12345/#example-token", state=state.to_dict())
        context = {"state": state.to_dict(), "catalog": catalog().pack}
        self.log.save_images = True
        frame = self.log.save_frame(Image.new("RGB", (30, 30), "red"), "frame1")
        destination = self.folder / "report.zip"
        self.log.export(destination, context)
        with zipfile.ZipFile(destination) as bundle:
            self.assertFalse(any(name.startswith("frames/") for name in bundle.namelist()))
            exported = json.loads(bundle.read("context.json"))
            restored = recommend(GameState.from_dict(exported["state"]), Catalog(exported["catalog"]))
            self.assertEqual(restored, recommend(state, catalog()))
            for line in bundle.read("logs/global.jsonl").decode("utf-8").splitlines():
                json.loads(line)
            self.assertIn("diagnostics.py", json.loads(bundle.read("environment.json"))["source_sha256"])
        self.log.export(destination, context, include_images=True)
        with zipfile.ZipFile(destination) as bundle:
            self.assertIn(frame, bundle.namelist())

    def test_frame_capture_is_opt_in_and_bounded(self):
        image = Image.new("RGB", (30, 30), "red")
        self.assertIsNone(self.log.save_frame(image, "disabled"))
        self.assertFalse((self.log.directory / "frames").exists())
        self.log.save_images = True
        for index in range(35):
            self.log.save_frame(image, f"frame{index:02d}")
        files = list((self.log.directory / "frames").glob("*.jpg"))
        self.assertEqual(len(files), 30)
        self.assertFalse(any("frame00" in file.name for file in files))

    def test_problem_frame_can_be_saved_without_enabling_continuous_recording(self):
        frame = self.log.save_frame(Image.new("RGB", (30, 30)), "issue_frame", explicit=True)
        self.assertTrue((self.log.directory / frame).exists())
        self.assertFalse(self.log.save_images)
        self.assertIsNone(self.log.save_frame(Image.new("RGB", (30, 30)), "next_frame"))

    def test_log_write_failure_does_not_stop_application(self):
        with patch.object(self.log.handler, "emit", side_effect=OSError("disk full")):
            self.assertIsNotNone(debug.record("capture.ready", size=[1920, 1080]))
        self.assertIn("disk full", self.log.last_error)


if __name__ == "__main__":
    unittest.main()
