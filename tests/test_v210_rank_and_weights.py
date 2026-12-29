"""Unit tests for v2.1.0: MetaTFT rank-tier filtering and direction recommendation weighting overhaul."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from PySide6.QtWidgets import QApplication

from tft_assistant.board_directions import BoardScanStabilizer, _role_anchors, recommend_directions
from tft_assistant.comp_library import CompLibrary
from tft_assistant.composition import comp_metrics, data_scope
from tft_assistant.custom_comps import (
    decode_tde_share_code,
    encode_tde_share_code,
    import_comp_from_code,
    normalize_custom_comp,
)
from tft_assistant.data import (
    Catalog,
    DataStore,
    METATFT_RANK_TIERS,
    apply_metatft_rank,
    metatft_stats_url,
    normalize_metatft_rank,
)
from tft_assistant.jcc_data import apply_jcc_snapshot, load_local_jcc_snapshot
from tft_assistant.overlay_model import _shop_highlight_slots, build_overlay_payload, load_overlay_prefs, save_overlay_prefs
from tft_assistant.qt_ui.custom_comp_editor import QtCustomCompEditorDialog
from tft_assistant.qt_ui.quick_lookup import QtQuickLookupPanel
from tft_assistant.recap import RecapRecognizer
from tft_assistant.team_planner import decode_team_code, encode_team_code


def _make_ranked_catalog(base: Catalog) -> tuple[Catalog, str, str]:
    """Attach synthetic per-rank stats_by_rank with flipped rankings between all and gm."""
    pack = deepcopy(base.pack)
    raw_comps = (pack.get("raw") or {}).get("comps") or {}
    cluster_id = raw_comps.get("cluster_id")
    tft_set = raw_comps.get("tft_set") or f"TFTSet{base.season}"
    queue_id = (pack.get("raw") or {}).get("stats", {}).get("queue_id", 1100)
    details = raw_comps.get("results", {}).get("data", {}).get("cluster_details", {})
    valid_ids = [str(k) for k in details.keys() if details[k].get("units_string")][:6]
    assert len(valid_ids) >= 2
    cid_a, cid_b = valid_ids[0], valid_ids[1]

    # In 'all': cid_a is weak, cid_b is strong.
    # In 'gm': cid_a is dominant (with realistic GM sample count=60 < 1000), cid_b is weak.
    def _mk_stats(rows):
        total = sum(sum(r["places"][:8]) for r in rows)
        return {
            "cluster_id": cluster_id,
            "tft_set": tft_set,
            "queue_id": queue_id,
            "updated": 1798473543490,
            "results": [{"cluster": "", "places": [total]}, *rows],
        }

    all_rows = [
        {"cluster": cid_a, "places": [100, 150, 200, 250, 400, 500, 600, 800, 3000], "count": 3000},
        {"cluster": cid_b, "places": [900, 700, 500, 400, 200, 150, 100, 50, 3000], "count": 3000},
    ]
    gm_rows = [
        {"cluster": cid_a, "places": [22, 14, 10, 6, 4, 2, 1, 1, 60], "count": 60},
        {"cluster": cid_b, "places": [2, 3, 5, 6, 10, 12, 12, 10, 60], "count": 60},
    ]
    diamond_rows = [
        {"cluster": cid_a, "places": [80, 60, 50, 40, 30, 20, 10, 10, 300], "count": 300},
        {"cluster": cid_b, "places": [40, 40, 40, 40, 40, 40, 30, 30, 300], "count": 300},
    ]
    for extra in valid_ids[2:]:
        all_rows.append({"cluster": extra, "places": [250, 250, 250, 250, 250, 250, 250, 250, 2000], "count": 2000})
        gm_rows.append({"cluster": extra, "places": [6, 6, 6, 6, 6, 6, 6, 6, 48], "count": 48})
        diamond_rows.append({"cluster": extra, "places": [35, 35, 35, 35, 35, 35, 35, 35, 280], "count": 280})

    pack.setdefault("raw", {})["stats"] = _mk_stats(all_rows)
    pack["raw"]["stats_by_rank"] = {
        "diamond": _mk_stats(diamond_rows),
        "gm": _mk_stats(gm_rows),
    }
    from tft_assistant.data import normalize_comps, statistics_metadata
    pack["statistics_metadata"] = statistics_metadata(pack["raw"]["stats"], rank_key="all")
    pack["comps"] = normalize_comps(Catalog(pack))
    return Catalog(pack), cid_a, cid_b


class V210RankAndWeightsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.catalog = DataStore().load()

    def test_metatft_rank_url_and_normalization(self):
        self.assertEqual(normalize_metatft_rank("DIAMOND"), "diamond")
        self.assertEqual(normalize_metatft_rank("invalid_tier"), "all")
        self.assertNotIn("rank=", metatft_stats_url("all"))
        self.assertIn("rank=EMERALD,DIAMOND,MASTER,GRANDMASTER,CHALLENGER", metatft_stats_url("emerald"))
        self.assertIn("rank=MASTER,GRANDMASTER,CHALLENGER", metatft_stats_url("master"))
        self.assertIn("rank=GRANDMASTER,CHALLENGER", metatft_stats_url("gm"))

    def test_metatft_rank_overlay_adaptive_smoothing_and_fallback(self):
        base, cid_a, cid_b = _make_ranked_catalog(self.catalog)
        all_lib = CompLibrary(base, "metatft")
        all_top = all_lib.rankings["win"][0]["comp"]["id"]
        self.assertEqual(all_top, cid_b)

        gm_cat = apply_metatft_rank(base, "gm")
        self.assertEqual(gm_cat.pack.get("metatft_rank"), "gm")
        self.assertFalse(gm_cat.pack.get("metatft_rank_fallback", False))
        # Ensure original base catalog was not mutated
        self.assertEqual(base.pack.get("metatft_rank", "all"), "all")
        # GM comp with 60 samples passes adaptive GM min_samples=30 and prior_samples=80
        gm_comp_a = next(c for c in gm_cat.pack["comps"] if c["id"] == cid_a)
        self.assertEqual(gm_comp_a.get("min_samples"), METATFT_RANK_TIERS["gm"]["min_samples"])
        self.assertEqual(gm_comp_a.get("prior_samples"), METATFT_RANK_TIERS["gm"]["prior_samples"])
        m_a = comp_metrics(gm_comp_a)
        self.assertIsNotNone(m_a)
        gm_lib = CompLibrary(gm_cat, "metatft")
        self.assertEqual(gm_lib.rankings["win"][0]["comp"]["id"], cid_a)
        scope = data_scope(gm_cat, "metatft")
        self.assertEqual(scope["rank_key"], "gm")
        self.assertEqual(scope["rank_label"], "宗师+")
        self.assertIn("宗师+", scope["scope"])

        # Missing tier ('master' omitted in fixture) falls back gracefully without crashing
        fb_cat = apply_metatft_rank(base, "master")
        self.assertTrue(fb_cat.pack.get("metatft_rank_fallback"))
        self.assertIn("暂显全分段", fb_cat.pack["statistics_metadata"]["rank_filter"])

        # JCC catalog ignores MetaTFT rank overlay completely
        jcc_snap = load_local_jcc_snapshot(base.season)
        if jcc_snap:
            jcc_cat = apply_jcc_snapshot(base, jcc_snap)
            self.assertIs(apply_metatft_rank(jcc_cat, "gm"), jcc_cat)

    def test_overlay_prefs_persist_metatft_rank(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "overlay.json"
            save_overlay_prefs({"metatft_rank": "diamond"}, path=p)
            loaded = load_overlay_prefs(path=p)
            self.assertEqual(loaded["metatft_rank"], "diamond")
            save_overlay_prefs({"metatft_rank": "bogus"}, path=p)
            self.assertEqual(load_overlay_prefs(path=p)["metatft_rank"], "all")

    def test_quick_lookup_rank_combo_visibility_and_callback(self):
        base, _, _ = _make_ranked_catalog(self.catalog)
        seen_ranks = []
        panel = QtQuickLookupPanel(
            base,
            on_rank_changed=lambda rk: seen_ranks.append(rk),
            initial_rank="all",
        )
        try:
            self.assertFalse(panel.rank_combo.isHidden())
            panel.change_source("academy")
            self.assertTrue(panel.rank_combo.isHidden())
            panel.change_source("custom")
            self.assertTrue(panel.rank_combo.isHidden())
            panel.change_source("metatft")
            self.assertFalse(panel.rank_combo.isHidden())

            idx = panel.rank_combo.findData("diamond")
            self.assertGreaterEqual(idx, 0)
            panel.rank_combo.setCurrentIndex(idx)
            self.assertEqual(seen_ranks[-1], "diamond")

            d_cat = apply_metatft_rank(base, "diamond")
            panel.replace_catalog(d_cat)
            self.assertEqual(panel.rank(), "diamond")
            self.assertIn("钻石+", panel.count_label.text())

            jcc_snap = load_local_jcc_snapshot(base.season)
            if jcc_snap:
                panel.replace_catalog(apply_jcc_snapshot(base, jcc_snap))
                self.assertTrue(panel.rank_combo.isHidden())
        finally:
            panel.close()

    def test_direction_stage2_items_outweigh_shallow_filler_traits(self):
        lib = CompLibrary(self.catalog, "metatft")
        entries = lib.entries("win", limit=None)
        # Pick two eligible comps without special augment/item requirements and distinct core items/traits
        plain = [
            e for e in entries
            if not e.get("special_condition")
            and not (lib.comps[e["id"]].get("required_augments") or lib.comps[e["id"]].get("required_items"))
            and len(e.get("traits") or []) >= 2
        ]
        comp_a = comp_b = None
        items_a = []
        for ea in plain:
            _, _, _, _, _, carry_a, _ = _role_anchors(ea, lib.comps[ea["id"]], lib)
            if len(carry_a) < 2:
                continue
            for eb in plain:
                if eb["id"] == ea["id"]:
                    continue
                _, _, _, _, _, carry_b, _ = _role_anchors(eb, lib.comps[eb["id"]], lib)
                if not (carry_a & carry_b) and not (set(ea["traits"]) & set(eb["traits"])):
                    comp_a, comp_b = ea, eb
                    items_a = sorted(carry_a)[:2]
                    break
            if comp_a:
                break
        self.assertIsNotNone(comp_a)
        # Stage 2-3: 2 finished BiS items for comp_a, vs 2 shallow active traits for comp_b (no units of either).
        scan = {
            "stage": "2-3",
            "level": 4,
            "equipped_items": list(items_a),
            "inventory_items": [],
            "inventory_components": {},
            "recap_units": [{"id": "DA_Gnar19"}],
            "traits": [{"name": t, "active": True, "count": 2} for t in comp_b["traits"][:2]],
            "shop_units": [],
        }
        rec = recommend_directions(scan, self.catalog, source="metatft", goal="win", limit=10)
        by_id = rec["by_id"]
        self.assertIn(comp_a["id"], by_id)
        self.assertIn(comp_b["id"], by_id)
        self.assertGreater(
            by_id[comp_a["id"]]["fit_pct"],
            by_id[comp_b["id"]]["fit_pct"],
            f"Stage 2 BiS items ({comp_a['name']}) should outweigh shallow filler traits ({comp_b['name']})",
        )

    def test_direction_fast_level_augment_penalizes_unhit_reroll_but_exempts_2star_carry(self):
        lib = CompLibrary(self.catalog, "academy")
        entries = lib.entries("win", limit=None)
        reroll_e = next(
            (e for e in entries
             if e.get("pace_badge") in ("5级赌狗", "6级赌狗")
             and not (e.get("special_condition") or lib.comps[e["id"]]).get("required_augments")
             and not (e.get("special_condition") or lib.comps[e["id"]]).get("required_items")),
            None,
        )
        fast_e = next(
            (e for e in entries
             if e.get("pace_badge") in ("速8", "速9")
             and not (e.get("special_condition") or lib.comps[e["id"]]).get("required_augments")
             and not (e.get("special_condition") or lib.comps[e["id"]]).get("required_items")),
            None,
        )
        self.assertIsNotNone(reroll_e)
        self.assertIsNotNone(fast_e)
        carry_r, _, _, _, _, carry_items_r, _ = _role_anchors(reroll_e, lib.comps[reroll_e["id"]], lib)
        _, _, _, _, _, carry_items_f, _ = _role_anchors(fast_e, lib.comps[fast_e["id"]], lib)
        # Find an actual fast-level augment from catalog
        from tft_assistant.lookup import _analyze_augment
        fast_aug = next(
            aid for aid in self.catalog.entities["augments"]
            if _analyze_augment(self.catalog, aid).get("pace_bias") == "fast_level"
        )

        # Case 1: 1-star carry on board (not hit 2★ yet) -> fast-level augment lowers reroll and boosts fast comp
        base_scan = {
            "stage": "2-1",
            "level": 4,
            "equipped_items": list(sorted(carry_items_r)[:1]) + list(sorted(carry_items_f)[:1]),
            "inventory_components": {},
            "recap_units": [{"id": carry_r}] if carry_r else [],
            "traits": [],
            "shop_units": [],
        }
        rec_plain = recommend_directions(base_scan, self.catalog, source="academy", goal="win", limit=15)["by_id"]
        rec_fast_aug = recommend_directions(
            base_scan, self.catalog, source="academy", goal="win", limit=15, owned_augments=[fast_aug],
        )["by_id"]
        self.assertLess(rec_fast_aug[reroll_e["id"]]["fit_pct"], rec_plain[reroll_e["id"]]["fit_pct"])
        self.assertGreater(rec_fast_aug[fast_e["id"]]["fit_pct"], rec_plain[fast_e["id"]]["fit_pct"])

        # Case 2: 2-star carry already hit -> reroll comp is exempted from fast-level penalty
        starred_scan = dict(base_scan)
        starred_scan["unit_stars"] = {carry_r: 2}
        rec_star_plain = recommend_directions(starred_scan, self.catalog, source="academy", goal="win", limit=15)["by_id"]
        rec_star_fast = recommend_directions(
            starred_scan, self.catalog, source="academy", goal="win", limit=15, owned_augments=[fast_aug],
        )["by_id"]
        self.assertGreaterEqual(rec_star_fast[reroll_e["id"]]["fit_pct"], rec_star_plain[reroll_e["id"]]["fit_pct"])

    def test_direction_ad_ap_finished_item_conflict_dampening(self):
        lib = CompLibrary(self.catalog, "academy")
        entries = lib.entries("win", limit=None)
        ap_comp = ad_comp = None
        for e in entries:
            if (e.get("special_condition") or lib.comps[e["id"]]).get("required_augments"):
                continue
            _, _, _, _, _, c_items, dmg = _role_anchors(e, lib.comps[e["id"]], lib)
            wanted = {it for b in lib.comps[e["id"]].get("builds", []) for it in b.get("items", [])} | c_items
            if dmg == "ap" and ap_comp is None and "DA_InfinityEdge" not in wanted and "DA_LastWhisper" not in wanted:
                ap_comp = e
            if dmg == "ad" and ad_comp is None and "DA_JeweledGauntlet" not in wanted and "DA_RabadonsDeathcap" not in wanted:
                ad_comp = e
        self.assertIsNotNone(ap_comp)
        self.assertIsNotNone(ad_comp)

        neutral_scan = {
            "stage": "2-5",
            "level": 5,
            "equipped_items": [],
            "inventory_components": {"DA_Component_ChainVest": 1, "DA_Component_GiantsBelt": 1},
            "recap_units": [{"id": ap_comp["units"][0]["id"]}],
            "traits": [],
            "shop_units": [],
        }
        ad_slammed_scan = dict(neutral_scan)
        ad_slammed_scan["equipped_items"] = ["DA_InfinityEdge", "DA_LastWhisper"]
        r_neutral = recommend_directions(neutral_scan, self.catalog, source="academy", goal="win", limit=15)["by_id"]
        r_ad = recommend_directions(ad_slammed_scan, self.catalog, source="academy", goal="win", limit=15)["by_id"]
        self.assertLess(r_ad[ap_comp["id"]]["fit_pct"], r_neutral[ap_comp["id"]]["fit_pct"])

    def test_tft_team_code_decode_and_auto_placement_import(self):
        units = ["DA_KSante19", "DA_DrMundo19", "DA_Zeri19", "DA_TwistedFate19", "DA_Bard19", "DA_Nunu19"]
        code = encode_team_code(units, self.catalog.season, catalog=self.catalog)
        self.assertIsNotNone(code)
        # Works even when embedded inside pasted text with extra spaces/labels
        dec = decode_team_code(f"分享给你：{code} 快来玩", season=self.catalog.season, catalog=self.catalog)
        self.assertTrue(dec["ok"])
        self.assertEqual(dec["units"], units)
        # Season mismatch is rejected cleanly
        bad_season = decode_team_code(code.replace("TFTSet19", "TFTSet14"), season=19, catalog=self.catalog)
        self.assertFalse(bad_season["ok"])
        self.assertIn("S14", bad_season["error"])

        # Unified importer decodes, places frontline on row 0 and backline on row 3, and prefills items
        imp = import_comp_from_code(code, self.catalog, auto_fill_items=True)
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["kind"], "tft_planner")
        comp = imp["comp"]
        self.assertEqual(set(comp["units"]), set(units))
        pos_by_uid = {c["id"]: c["board_index"] for c in comp["position_units"]}
        # Frontline tanks (KSante / Mundo / Nunu) land on front row (0..6); backline carry (Zeri / TF) on back row (21..27)
        self.assertLess(pos_by_uid["DA_KSante19"], 7)
        self.assertGreaterEqual(pos_by_uid["DA_Zeri19"], 21)
        self.assertTrue(any(c.get("items") for c in comp["position_units"]))

    def test_tde_share_code_lossless_roundtrip_and_editor_import(self):
        orig = normalize_custom_comp({
            "name": "独家琴女九五",
            "pace_badge": "速9",
            "tempo_note": "2-1升4，连胜直冲9级开史密奇",
            "notes": "前期用合奏稳血，9级先用卡牌或泽丽过桥。",
            "position_units": [
                {"id": "DA_KSante19", "board_index": 3, "stars": 2, "items": ["DA_WarmogsArmor", "DA_GargoyleStoneplate"]},
                {"id": "DA_Zeri19", "board_index": 27, "stars": 2, "items": ["DA_GuinsoosRageblade", "DA_InfinityEdge"]},
                {"id": "DA_Sona19", "board_index": 21, "stars": 2, "items": ["DA_BlueBuff"]},
            ],
            "early_units": [
                {"id": "DA_Gnar19", "board_index": 25, "stars": 2, "items": ["DA_GuinsoosRageblade"]},
                {"id": "DA_Jax19", "board_index": 2, "stars": 2, "items": []},
            ],
        }, catalog=self.catalog)
        share_code = encode_tde_share_code(orig, catalog=self.catalog)
        self.assertTrue(share_code.startswith("TDE1:"))

        dec = decode_tde_share_code(f"【TDE攻略】{share_code}", catalog=self.catalog)
        self.assertTrue(dec["ok"])
        restored = dec["comp"]
        self.assertNotEqual(restored["id"], orig["id"])  # Always fresh custom ID so existing comps are never overwritten
        self.assertEqual(restored["name"], "独家琴女九五")
        self.assertEqual(restored["pace_badge"], "速9")
        self.assertEqual(restored["tempo_note"], orig["tempo_note"])
        self.assertEqual(restored["notes"], orig["notes"])
        self.assertEqual(restored["position_units"], orig["position_units"])
        self.assertEqual(restored["early_units"], orig["early_units"])

        # Corrupt share code fails gracefully
        bad = decode_tde_share_code("TDE1:not_valid_base64_payload", catalog=self.catalog)
        self.assertFalse(bad["ok"])

        # Editor dialog imports TDE1 share code cleanly into UI widgets & board
        dlg = QtCustomCompEditorDialog(self.catalog)
        try:
            res = dlg.apply_imported_code(share_code)
            self.assertTrue(res["ok"])
            self.assertEqual(dlg.name_input.text(), "独家琴女九五")
            self.assertEqual(dlg.pace_combo.currentText(), "速9")
            self.assertEqual(len(dlg._final_cells), 3)
            self.assertEqual(len(dlg._early_cells), 2)
        finally:
            dlg.close()

    def test_recap_clipped_bottom_row_and_mid_slide_jitter_guard(self):
        # 1) Top-aligned partial matching recovers bottom-20%-clipped JCC row 8 portrait cleanly
        from PIL import Image
        import numpy as np

        rec = RecapRecognizer(self.catalog)
        if rec.templates:
            sample = rec.templates[0]
            px = sample["pixels"]
            h_full, w_full = px.shape[:2]
            canvas = np.zeros((h_full + 40, w_full + 40, 3), dtype=np.uint8)
            canvas[10:10 + h_full, 10:10 + w_full] = px
            # Black out bottom 22% as the JCC 3-button bar does on row 8
            vis_h = int(round(h_full * 0.78))
            canvas[10 + vis_h:10 + h_full, 10:10 + w_full] = 15
            img = Image.fromarray(canvas)
            m = rec.match(img, [10, 10, w_full, vis_h], client_mode="jcc")
            self.assertEqual(m["status"], "matched")
            self.assertEqual(m["id"], sample["id"])
            self.assertGreaterEqual(m["score"], 0.90)

        # 2) Mid-combat row-slide degraded frame (recap_unconfirmed >= 2) must not wipe 8 confirmed units
        stab = BoardScanStabilizer()
        clean_units = [
            {"id": uid, "name": self.catalog.name(uid)}
            for uid in ("DA_Draven19", "DA_Bard19", "DA_Yone19", "DA_Viego19",
                        "DA_Nasus19", "DA_Galio19", "DA_Braum19", "DA_Leona19")
        ]
        f1 = {"stage": "4-3", "level": 8, "gold": 55, "in_combat": True, "recap_units": clean_units, "recap_unconfirmed": 0}
        out1 = stab.stabilize(f1, now_ts=100.0)
        self.assertEqual(len(out1["recap_units"]), 8)

        # Next frame: mid-slide animation fails 5 rows and only matches 2 rows
        f_slide = {
            "stage": "4-3", "level": 8, "gold": 55, "in_combat": True,
            "recap_units": clean_units[:2], "recap_unconfirmed": 5,
        }
        out_slide = stab.stabilize(f_slide, now_ts=105.0)
        self.assertEqual(len(out_slide["recap_units"]), 8)
        self.assertEqual(len(stab._match_recap_units), 8)

    def test_lv8_and_smeech_phase_suppress_early_and_collab_shop_highlights(self):
        # 1) For any comp at Lv8+, early-holder shop cards must never be highlighted as 'early'
        roster = ["DA_Zeri19", "DA_DrMundo19", "DA_Smeech19"]
        early = ["DA_Gnar19", "DA_Kennen19"]
        scan_lv7 = {"stage": "3-5", "level": 7, "shop_units": ["DA_Gnar19", "DA_Zeri19", None, None, None]}
        scan_lv8 = {"stage": "4-2", "level": 8, "shop_units": ["DA_Gnar19", "DA_Zeri19", None, None, None]}
        slots_7 = _shop_highlight_slots(scan_lv7, roster, [], self.catalog, early_ids=early)
        slots_8 = _shop_highlight_slots(scan_lv8, roster, [], self.catalog, early_ids=early)
        self.assertTrue(any(s["id"] == "DA_Gnar19" and s["style"] == "early" for s in slots_7))
        self.assertFalse(any(s["style"] == "early" for s in slots_8))
        self.assertTrue(any(s["id"] == "DA_Zeri19" and s["style"] == "core" for s in slots_8))

        # 2) Locked Sona 17 in 'smeech' phase must not highlight old early/collab holders as '(打工)'
        jcc_snap = load_local_jcc_snapshot(self.catalog.season)
        cat = apply_jcc_snapshot(self.catalog, jcc_snap) if jcc_snap else self.catalog
        lib = CompLibrary(cat, "metatft")
        sona_cid = next((cid for cid, c in lib.comps.items() if "DA_Sona19" in (c.get("units") or ())), None)
        if sona_cid:
            collab_pool = ["DA_Lillia19", "DA_Senna19", "DA_Varus19", "DA_Kennen19", "DA_Gnar19"]
            scan_sm = {
                "stage": "4-2", "level": 8, "gold": 40,
                "recap_units": [{"id": u} for u in ("DA_Draven19", "DA_Bard19", "DA_Yone19", "DA_Viego19", "DA_Nasus19", "DA_Galio19", "DA_Braum19", "DA_Leona19")],
                "traits": [{"id": "DA_Collab19", "name": "合奏", "count": 3, "active": True}],
                "shop_units": ["DA_Lillia19", "DA_Senna19", "DA_Varus19", "DA_Kennen19", "DA_Gnar19"],
            }
            payload = build_overlay_payload(
                scan_sm, cat, source="metatft", target_comp=sona_cid,
                collab_units=collab_pool, sona_phase_override="smeech",
            )
            hl_slots = payload.get("shop_highlight_slots") or []
            self.assertFalse(any(s.get("style") == "early" for s in hl_slots), f"Unexpected early highlight in smeech phase: {hl_slots}")

    def test_normal_overlay_anchor_snaps_back_and_body_drag_works(self):
        from unittest import mock
        from PySide6.QtCore import QPoint, QRect
        from tft_assistant.qt_ui import overlay as ov_mod
        from tft_assistant.qt_ui.overlay import QtAdviceOverlay

        from tft_assistant.overlay_model import DEFAULT_OVERLAY_PREFS
        fake_sr = QRect(0, 0, 1920, 800)
        fake_prefs = {**DEFAULT_OVERLAY_PREFS, "x": 400, "y": 560}
        with mock.patch.object(ov_mod, "_screen_rect_for", return_value=fake_sr), \
             mock.patch.object(ov_mod, "save_overlay_prefs", side_effect=lambda d: d) as m_save, \
             mock.patch.object(ov_mod, "load_overlay_prefs", return_value=dict(fake_prefs)):
            ov = QtAdviceOverlay(on_close=lambda: None)
            try:
                ov._full_anchor_pos = QPoint(400, 560)
                ov.move(400, 560)

                # 1) Tall content temporarily clamps the overlay upward so bottom stays on screen
                tall_text = "\n".join([f"实时建议行 {i}：请留意经济与站位节奏调整" for i in range(28)])
                ov.update(tall_text, True)
                self.assertLess(ov.y(), 560)
                self.assertLessEqual(ov.y() + ov.height(), fake_sr.bottom() + 1)

                # Saving prefs while temporarily clamped must preserve the user's anchor (560), not the pushed-up y
                ov._save_prefs()
                saved = m_save.call_args[0][0]
                self.assertEqual(saved["y"], 560)

                # 2) Once content shrinks back, overlay automatically snaps back to the user's original anchor
                ov.update("简短提示", True)
                self.assertEqual(ov.y(), 560)

                # 3) Non-interactive body/label area can start a drag (even if header is squeezed at top edge)
                body_pt = ov.plain_label.mapTo(ov, QPoint(4, 4))
                self.assertTrue(ov._can_start_drag_at(body_pt, ov.mapToGlobal(body_pt)))
            finally:
                ov.close_overlay()

    def test_custom_comp_editor_picker_click_does_not_segfault_and_preserves_scroll(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from tft_assistant.qt_ui.widgets import GlassCard

        dlg = QtCustomCompEditorDialog(self.catalog)
        try:
            dlg.show()
            QApplication.processEvents()

            # 1) Filter to 1-cost champions and click via real mouse event (reproduces Olaf click crash)
            dlg._set_cost_filter("1")
            QApplication.processEvents()
            cards = dlg.picker_host.findChildren(GlassCard)
            self.assertGreater(len(cards), 0)
            QTest.mouseClick(cards[0], Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            self.assertGreaterEqual(len(dlg.board.placed_unit_ids()), 1)

            # 2) Switch to early-holder tab and click a card via real mouse event without crashing
            dlg._on_picker_tab_changed("early")
            QApplication.processEvents()
            early_cards = dlg.picker_host.findChildren(GlassCard)
            self.assertGreater(len(early_cards), 0)
            QTest.mouseClick(early_cards[0], Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            self.assertEqual(len(dlg.early_unit_ids), 1)
        finally:
            dlg.close()

    def test_xayah_early_and_midgame_guofeng_boost_with_ap_conflict_guard(self):
        # 1) Stage 3-2 early Xayah on board + Guinsoo strongly boosts Guofeng into #1
        scan_early = {
            "stage": "3-2", "level": 5, "gold": 30, "hp": 86,
            "recap_units": [{"id": "DA_Xayah19", "stars": 1}, {"id": "DA_Illaoi19", "stars": 2}],
            "traits": [{"id": "DA_Heavenscale19", "name": "国风", "count": 1, "active": False}],
            "equipped_items": ["DA_GuinsoosRageblade"],
            "inventory_items": ["DA_BFSword"],
            "shop_units": [],
        }
        res_early = recommend_directions(scan_early, self.catalog, goal="win")
        top_early = res_early["candidates"][0]
        self.assertIn("国风", top_early["name"])
        self.assertTrue(any("霞" in r for r in top_early["reasons"]))

        # 2) Stage 4-2 2* Xayah + Wukong + Janna on board with AD items must rank Guofeng #1
        scan_mid = {
            "stage": "4-2", "level": 8, "gold": 30, "hp": 65,
            "recap_units": [
                {"id": "DA_Xayah19", "stars": 2},
                {"id": "DA_Wukong19", "stars": 2},
                {"id": "DA_Janna19", "stars": 2},
                {"id": "DA_Illaoi19", "stars": 2},
            ],
            "traits": [
                {"id": "DA_Heavenscale19", "name": "国风", "count": 3, "active": True},
                {"id": "DA_Hitmaker19", "name": "音乐制作人", "count": 2, "active": True},
            ],
            "equipped_items": ["DA_GuinsoosRageblade", "DA_LastWhisper", "DA_InfinityEdge"],
            "inventory_items": [],
            "shop_units": [],
        }
        res_mid = recommend_directions(scan_mid, self.catalog, goal="win")
        self.assertIn("国风", res_mid["candidates"][0]["name"])
        self.assertGreaterEqual(res_mid["candidates"][0]["score"], 85.0)

        # 3) Pure AP items (Blue Buff + JG) with Xayah only in shop must NOT force Guofeng to #1
        scan_ap_shop = {
            "stage": "3-2", "level": 6, "gold": 30, "hp": 80,
            "recap_units": [{"id": "DA_19_Ahri", "stars": 1}, {"id": "DA_Leona19", "stars": 1}],
            "traits": [{"id": "DA_KDA19", "name": "K/DA", "count": 3, "active": True}],
            "equipped_items": ["DA_BlueBuff", "DA_JeweledGauntlet"],
            "inventory_items": [],
            "shop_units": ["DA_Xayah19", None, None, None, None],
        }
        res_ap = recommend_directions(scan_ap_shop, self.catalog, goal="win")
        self.assertNotIn("国风", res_ap["candidates"][0]["name"])


if __name__ == "__main__":
    unittest.main()
