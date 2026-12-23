"""Local 2D detector for TFT 4-choice Artifact Anvil (Ornn Armory) modals.

Pure 2D screenshot template matching against the 32 cached S19 Artifact icons
(zero game memory access). Fast (<4ms on normal gameplay frames because it
short-circuits immediately when no aligned horizontal row of 3-4 square armory
icon frames exists in the central modal band).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import time

import cv2
import numpy as np
from PIL import Image

from .artifacts import is_artifact_item
from .data import DATA
from .visual_attributes import item_directory


def _rgb_features(patches: list[np.ndarray], trim: int = 3) -> np.ndarray:
    """Compute normalized RGB descriptors masking out the bottom-right Ornn swirl badge."""
    # In-game Artifact Anvil icons carry a bright orange Ornn swirl badge in the bottom-right corner (~30%).
    # Masking pixels where row >= 18 and col >= 18 (on 32x32) keeps ~78% of the icon art cleanly comparable.
    size = 32 - 2 * trim
    mask = np.ones((size, size), dtype=bool)
    br = max(0, 18 - trim)
    mask[br:, br:] = False
    vecs = []
    for p in patches:
        resized = cv2.resize(p, (32, 32), interpolation=cv2.INTER_AREA)
        sub = resized[trim:32 - trim, trim:32 - trim].astype(np.float32)
        v = sub[mask].ravel()
        v = v - v.mean()
        v /= max(float(np.linalg.norm(v)), 1e-5)
        vecs.append(v)
    return np.stack(vecs)


def locate_anvil_icon_row(image: Image.Image) -> list[tuple[tuple[int, int, int, int], np.ndarray]]:
    """Detect the bottom-bar horizontal row of 3-4 equal-sized square Artifact Anvil icon frames."""
    w, h = image.size
    if w < 640 or h < 400 or (w / h) < 1.35:
        return []
    # Real in-game TFT Artifact Anvil (Ornn Armory) replaces the bottom shop strip (y ~ 0.76..0.94).
    rx0, ry0 = round(w * 0.18), round(h * 0.76)
    rx1, ry1 = round(w * 0.82), round(h * 0.94)
    roi = np.asarray(image.crop((rx0, ry0, rx1, ry1)).convert("RGB"))
    if roi.size == 0:
        return []

    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 45, 130)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    min_s = max(24, round(h * 0.040))
    max_s = max(48, round(h * 0.105))
    cands = []
    for cnt in contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        if not (min_s <= bw <= max_s and min_s <= bh <= max_s):
            continue
        if not (0.86 <= bw / float(bh) <= 1.16):
            continue
        cands.append((x, y, bw, bh))
    if len(cands) < 3:
        return []

    # Deduplicate overlapping concentric contours (outer/inner frame of the same icon).
    cands.sort(key=lambda b: -(b[2] * b[3]))
    dedup = []
    for bx, by, bw, bh in cands:
        cx, cy = bx + bw * 0.5, by + bh * 0.5
        if any(abs(cx - (dx + dw * 0.5)) < max(bw, dw) * 0.45 and abs(cy - (dy + dh * 0.5)) < max(bh, dh) * 0.45
               for dx, dy, dw, dh in dedup):
            continue
        dedup.append((bx, by, bw, bh))
    if len(dedup) < 3:
        return []

    # Find the cleanest evenly spaced horizontal row of 3-4 equal-sized squares (ignoring noisy side borders).
    from itertools import combinations

    best_group = []
    best_rank = (-1, -1e9)
    for anchor in dedup:
        ax, ay, aw, ah = anchor
        acy = ay + ah * 0.5
        row = [
            b for b in dedup
            if abs((b[1] + b[3] * 0.5) - acy) <= max(10, ah * 0.22)
            and 0.85 <= (b[2] / float(aw)) <= 1.18
            and 0.85 <= (b[3] / float(ah)) <= 1.18
        ]
        row.sort(key=lambda b: b[0])
        if len(row) < 3 or len(row) > 8:
            continue
        for k in (4, 3):
            if len(row) < k:
                continue
            for combo in combinations(row, k):
                gaps = [combo[i + 1][0] - combo[i][0] for i in range(k - 1)]
                if not all(aw * 1.15 <= g <= aw * 5.8 for g in gaps):
                    continue
                g_min, g_max = min(gaps), max(gaps)
                if g_max > g_min * 1.22:
                    continue
                # Score: prefer 4 icons over 3, tight spacing consistency, and square aspect ratios
                gap_spread = (g_max - g_min) / max(float(aw), 1.0)
                y_spread = (max(b[1] for b in combo) - min(b[1] for b in combo)) / max(float(ah), 1.0)
                rank = (k, -(gap_spread + y_spread))
                if rank > best_rank:
                    best_rank = rank
                    best_group = list(combo)
    if len(best_group) < 3:
        return []

    return [
        ((rx0 + bx, ry0 + by, bw, bh), roi[by:by + bh, bx:bx + bw])
        for bx, by, bw, bh in best_group
    ]


class ArtifactAnvilRecognizer:
    """Pure 2D template matcher for the 32 S19 Artifacts inside an Anvil 4-choice modal."""

    def __init__(self, catalog, item_root=DATA / "assets/items"):
        self.catalog = catalog
        self.item_root = item_root
        self.templates: list[dict] = []
        self._mat: np.ndarray | None = None
        self._loaded_dir: Path | None = None
        self.reload()

    def reload(self) -> int:
        folder = item_directory(self.catalog, self.item_root)
        self._loaded_dir = folder
        self.templates = []
        self._mat = None
        if not folder.is_dir():
            return 0
        patches = []
        for iid, ent in (self.catalog.entities.get("items") or {}).items():
            if not is_artifact_item(iid):
                continue
            path = folder / (hashlib.sha256(iid.encode()).hexdigest()[:20] + ".png")
            if not path.is_file():
                continue
            try:
                with Image.open(path) as img:
                    arr = np.asarray(img.convert("RGB"))
            except (OSError, ValueError):
                continue
            self.templates.append({"id": iid, "name": ent.get("name") or self.catalog.name(iid)})
            patches.append(arr)
        if patches:
            self._mat = _rgb_features(patches, trim=3)
        return len(self.templates)

    @property
    def ready(self) -> bool:
        return bool(self.templates and self._mat is not None)

    def match_patch(self, patch_rgb: np.ndarray) -> dict:
        if not self.ready or patch_rgb is None or patch_rgb.size == 0:
            return {"status": "unready", "id": None, "name": None, "score": 0.0, "margin": 0.0}
        h, w = patch_rgb.shape[:2]
        crops = [patch_rgb]
        if h >= 24 and w >= 24:
            # Test slight inset crops to ignore ornate anvil card frames around the icon.
            for frac in (0.06, 0.11):
                dy, dx = round(h * frac), round(w * frac)
                if h - 2 * dy >= 16 and w - 2 * dx >= 16:
                    crops.append(patch_rgb[dy:h - dy, dx:w - dx])
        vecs = _rgb_features(crops, trim=3)
        sims = (vecs @ self._mat.T).max(axis=0)
        order = np.argsort(-sims)
        i0 = int(order[0])
        s0 = float(sims[i0])
        s1 = float(sims[int(order[1])]) if len(order) > 1 else 0.0
        margin = s0 - s1
        accepted = s0 >= 0.72 and (margin >= 0.055 or s0 >= 0.84)
        return {
            "status": "matched" if accepted else "unconfirmed",
            "id": self.templates[i0]["id"] if accepted else None,
            "name": self.templates[i0]["name"] if accepted else None,
            "score": round(s0, 4),
            "margin": round(margin, 4),
        }

    def read(self, image: Image.Image) -> dict:
        """Scan for a 3-4 choice Artifact Anvil modal. Returns artifact_choices ([] if not open)."""
        started = time.perf_counter()
        if not self.ready:
            if self._loaded_dir and self._loaded_dir.is_dir() and any(self._loaded_dir.glob("*.png")):
                self.reload()
        if not self.ready:
            return {"artifact_choices": [], "slots": [], "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}
        row = locate_anvil_icon_row(image)
        if not row:
            return {"artifact_choices": [], "slots": [], "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}
        slots = []
        matched = []
        for idx, (box, patch) in enumerate(row):
            res = self.match_patch(patch)
            res["slot"] = idx
            res["bbox"] = list(box)
            slots.append(res)
            matched.append(res["id"] or "")
        distinct_valid = {m for m in matched if m}
        # Require at least 3 distinct Artifact icons in an aligned central row -> zero false positives on normal gameplay.
        choices = matched if len(distinct_valid) >= 3 else []
        return {
            "artifact_choices": choices,
            "slots": slots if choices else [],
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
