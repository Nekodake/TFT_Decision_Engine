"""Unit tests for bundled sponsor data normalization, loading, and QtSponsorsDialog."""
from __future__ import annotations

import os
import unittest

from tft_assistant import AIFADIAN_URL
from tft_assistant.qt_ui.dialogs import _normalize_sponsors_payload, load_local_sponsors


class TestSponsors(unittest.TestCase):
    def test_load_local_sponsors_bundled_asset(self):
        payload = load_local_sponsors()
        self.assertEqual(payload["aifadian_url"], AIFADIAN_URL)
        self.assertEqual(payload["qq_group"], "1051977533")
        self.assertGreaterEqual(payload["anonymous_count"], 0)
        names = [row["name"] for row in payload["sponsors"]]
        self.assertIn("AAA直升机批发科比", names)
        self.assertIn("六百个提莫", names)

    def test_normalize_sponsors_payload_handles_strings_and_bad_input(self):
        norm = _normalize_sponsors_payload(
            {
                "sponsors": ["Alice", {"name": "Bob", "note": "Keep going!"}, {"name": "  "}, 123],
                "anonymous_count": "2",
            }
        )
        self.assertEqual(norm["sponsors"], [{"name": "Alice", "note": ""}, {"name": "Bob", "note": "Keep going!"}])
        self.assertEqual(norm["anonymous_count"], 2)
        self.assertEqual(norm["aifadian_url"], AIFADIAN_URL)

        fallback = _normalize_sponsors_payload(None)
        self.assertEqual(fallback["sponsors"], [])
        self.assertEqual(fallback["anonymous_count"], 0)

    def test_qt_sponsors_dialog_renders_offline(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tft_assistant.qt_ui.dialogs import QtSponsorsDialog, SponsorsPanel

        app = QApplication.instance() or QApplication([])
        panel = SponsorsPanel(fetch_remote=False)
        panel.show()
        app.processEvents()
        self.assertIn("AAA直升机批发科比", [s["name"] for s in panel._payload["sponsors"]])
        self.assertIn("六百个提莫", [s["name"] for s in panel._payload["sponsors"]])
        panel.close()

        dlg = QtSponsorsDialog(fetch_remote=False)
        dlg.show()
        app.processEvents()
        self.assertIn("AAA直升机批发科比", [s["name"] for s in dlg._payload["sponsors"]])
        dlg.close()


if __name__ == "__main__":
    unittest.main()
