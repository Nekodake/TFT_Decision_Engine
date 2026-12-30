"""Golden Spatula armories, with generated icons for asset-free CI runs."""
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from tft_assistant.artifact_anvil import ArtifactAnvilRecognizer
from tft_assistant.board_scanner import FastBoardScanner, _reference_view
from tft_assistant.data import DataStore
from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot


FRAMES = Path(
    r"C:\Users\93545\.gemini\antigravity\brain\d457049e-88d1-4ff2-96d2-04adc6a1428b"
    r"\scratch\audit_2018"
)
COMPLETED = [
    "DA_EdgeOfNight", "DA_RedBuff", "DA_InfinityEdge", "DA_SunfireCape", "DA_AdaptiveHelm",
]


class SyntheticJccAnvilTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ids = {
            "artifact": [f"DA_Artifact_{i}" for i in range(4)],
            "component": [f"DA_Component_{i}" for i in range(5)],
            "completed": COMPLETED,
            "radiant": [item + "Radiant" for item in COMPLETED],
        }
        items = {iid: {"name": iid} for group in cls.ids.values() for iid in group}
        catalog = SimpleNamespace(
            pack={"client_mode": "jcc", "recipes": dict.fromkeys(COMPLETED)},
            season=19, version="synthetic", entities={"items": items}, name=str,
        )
        rng = np.random.default_rng(19)
        cls.icons = {}
        for iid in items:
            # Radiants share the base artwork and add a gold ring and badge.
            if iid.endswith("Radiant"):
                icon = cls.icons[iid.removesuffix("Radiant")].copy()
                draw = ImageDraw.Draw(icon)
                draw.rectangle((0, 0, 41, 41), outline="#ffcc44", width=4)
                draw.rectangle((32, 32, 41, 41), fill="#ffcc44")
            else:
                pixels = rng.integers(0, 170, (8, 8, 3), dtype=np.uint8)
                icon = Image.fromarray(pixels).resize((42, 42))
            cls.icons[iid] = icon
        # Keep the icon cache in memory while exercising the real bank loader.
        cache = {hashlib.sha256(iid.encode()).hexdigest()[:20] + ".png": icon
                 for iid, icon in cls.icons.items()}
        with patch("tft_assistant.artifact_anvil.item_directory", return_value=Path(".")), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(Image, "open", side_effect=lambda path: cache[path.name].copy()):
            cls.rec = ArtifactAnvilRecognizer(catalog)

    def render(self, picks, *, hover=None, pitch=122, modal=True, cards=True):
        image = Image.new("RGB", (1280, 720), "#98bfd4")
        draw = ImageDraw.Draw(image)
        if modal:
            draw.rectangle((289, 603, 1107, 719), fill="#0b191e")
        for i, iid in enumerate(picks):
            cx = round(659 + (i - (len(picks) - 1) / 2) * pitch)
            cy = 630 if i == hover else 635
            if cards:
                draw.rectangle((cx - 50, cy - 14, cx + 49, cy + 75), fill="#45391b",
                               outline="#ffce70" if i == hover else None, width=2)
                draw.rectangle((cx - 16, cy + 44, cx + 16, cy + 48), fill="white")
            if iid:
                image.paste(self.icons[iid], (cx - 21, cy - 21))
        return image

    def assert_empty(self, image):
        result = self.rec.read(image)
        self.assertIsNone(result["armory_kind"])
        for key in ("armory_choices", "artifact_choices", "slots"):
            self.assertEqual(result[key], [])

    def test_four_and_five_choice_banks(self):
        for kind, picks in self.ids.items():
            with self.subTest(kind=kind):
                picks = picks[::-1]
                result = self.rec.read(self.render(picks, hover=2))
                self.assertEqual(result["armory_kind"], kind)
                self.assertEqual(result["armory_choices"], picks)
                self.assertEqual(result["artifact_choices"], picks if kind == "artifact" else [])
                self.assertEqual([s["slot"] for s in result["slots"]], list(range(len(picks))))
                self.assertEqual(result["slots"][2]["bbox"][1], 609)

    def test_four_choice_wider_spacing_without_hover(self):
        picks = self.ids["radiant"][:4]
        result = self.rec.read(self.render(picks, pitch=150).resize((1920, 1080)))
        self.assertEqual(result["armory_kind"], "radiant")
        self.assertEqual(result["armory_choices"], picks)

    def test_modal_and_card_faces_required_even_with_matching_icons(self):
        self.assert_empty(self.render(COMPLETED, modal=False))
        self.assert_empty(self.render(COMPLETED, cards=False))
        image = self.render(COMPLETED)
        ImageDraw.Draw(image).rectangle((593, 615, 603, 696), fill="white")
        self.assert_empty(image)

    def test_reject_partial_duplicate_or_mixed_rows(self):
        for replacement in (None, COMPLETED[1], self.ids["component"][0]):
            with self.subTest(replacement=replacement):
                self.assert_empty(self.render(COMPLETED[:-1] + [replacement]))
        self.assert_empty(self.render(COMPLETED[:3]))

    def test_reject_blank_and_tiny_views(self):
        self.assert_empty(Image.new("RGB", (1280, 720)))
        self.assert_empty(self.render(COMPLETED).resize((320, 180)))


@unittest.skipUnless(FRAMES.is_dir(), "Local JCC capture directory unavailable")
class JccAnvilScreenshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = apply_jcc_snapshot(DataStore().load(), load_local_jcc_snapshot(19))
        cls.scanner = FastBoardScanner(catalog)

    def frame(self, seconds):
        path = FRAMES / f"frame_{seconds}s.jpg"
        if not path.is_file():
            self.skipTest(f"Local capture unavailable: {path.name}")
        with Image.open(path) as image:
            return image.crop((0, 31, image.width, 1390))

    def test_completed_full_scan(self):
        result = self.scanner.scan(self.frame(2040))
        self.assertEqual(result["armory_kind"], "completed")
        self.assertEqual(result["armory_choices"], COMPLETED)
        self.assertEqual(result["artifact_choices"], [])

    def test_client_reference_and_scaled_views(self):
        client = self.frame(2040)
        reference = _reference_view(client)
        self.assertEqual(reference.size, (2416, 1359))
        for view in (client, reference, reference.resize((1280, 720)), client.resize((1920, 1080))):
            with self.subTest(size=view.size):
                result = self.scanner.anvil.read(view)
                self.assertEqual(result["armory_kind"], "completed")
                self.assertEqual(result["armory_choices"], COMPLETED)
                boxes = [s["bbox"] for s in result["slots"]]
                self.assertLess(boxes[0][1], boxes[1][1])
                if view is reference:
                    self.assertEqual(boxes[0], [743, 1149, 80, 80])

    def test_shops_rejected_before_and_after_scanner_guard(self):
        for seconds in (1440, 1560):
            with self.subTest(seconds=seconds):
                client = self.frame(seconds)
                for result in (self.scanner.anvil.read(_reference_view(client)), self.scanner.scan(client)):
                    self.assertIsNone(result["armory_kind"])
                    self.assertEqual(result["armory_choices"], [])
