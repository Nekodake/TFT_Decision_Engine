from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tft_assistant.daily_update import BEIJING, DailyCompUpdater, update_lock
from tft_assistant.data import Catalog, DataStore, SOURCES
from test_core import catalog


class DailyUpdateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.instant = datetime(2026, 12, 4, 15, 59, tzinfo=timezone.utc)
        self.store = Mock(directory=Path(self.folder.name))
        self.catalog = catalog()
        self.store.refresh_comps.return_value = self.catalog
        self.updater = DailyCompUpdater(self.store, clock=lambda: self.instant)

    def test_beijing_midnight_triggers_new_day_even_when_utc_day_has_not_changed(self):
        self.assertTrue(self.updater.due(self.catalog))
        self.updater.run(self.catalog)
        self.assertFalse(self.updater.due(self.catalog))
        self.instant += timedelta(minutes=1)
        self.assertEqual(self.instant.day, 4)
        self.assertEqual(self.instant.astimezone(BEIJING).day, 5)
        self.assertTrue(self.updater.due(self.catalog))
        self.updater.run(self.catalog)
        self.assertEqual(self.store.refresh_comps.call_count, 2)

    def test_restart_does_not_repeat_success_and_catches_up_missed_days(self):
        self.updater.run(self.catalog)
        restarted = DailyCompUpdater(self.store, clock=lambda: self.instant)
        self.assertEqual(restarted.run(self.catalog).status, "not_due")
        self.instant += timedelta(days=3)
        self.assertEqual(restarted.run(self.catalog).status, "updated")
        self.assertEqual(self.store.refresh_comps.call_count, 2)

    def test_failure_preserves_success_date_and_retry_survives_restart(self):
        self.store.refresh_comps.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.updater.run(self.catalog)
        restarted = DailyCompUpdater(self.store, clock=lambda: self.instant)
        self.assertFalse(restarted.due(self.catalog))
        self.assertIn("保留旧榜单", restarted.describe(self.catalog))
        self.instant += timedelta(minutes=5)
        self.assertTrue(restarted.due(self.catalog))
        self.store.refresh_comps.side_effect = None
        restarted.run(self.catalog)
        self.assertFalse(restarted.due(self.catalog))

    def test_manual_update_can_refresh_again_after_daily_success(self):
        self.updater.run(self.catalog)
        self.updater.run(self.catalog, force=True)
        self.assertEqual(self.store.refresh_comps.call_count, 2)

    def test_failed_manual_refresh_can_retry_even_after_todays_success(self):
        self.updater.run(self.catalog)
        self.store.refresh_comps.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.updater.run(self.catalog, force=True)
        self.assertFalse(self.updater.due(self.catalog))
        self.instant += timedelta(minutes=5)
        self.assertTrue(self.updater.due(self.catalog))

    def test_retry_backoff_is_capped_at_one_hour(self):
        self.store.refresh_comps.side_effect = OSError("offline")
        for minutes in (5, 10, 20, 40, 60, 60):
            with self.assertRaises(OSError):
                self.updater.run(self.catalog)
            self.instant += timedelta(minutes=minutes - 1)
            self.assertFalse(self.updater.due(self.catalog))
            self.instant += timedelta(minutes=1)
            self.assertTrue(self.updater.due(self.catalog))

    def test_other_instance_lock_prevents_duplicate_fetch(self):
        with update_lock(self.updater.lock_path) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(self.updater.run(self.catalog).status, "locked")
        self.store.refresh_comps.assert_not_called()

    def test_season_and_patch_have_independent_daily_success(self):
        self.updater.run(self.catalog)
        other = Catalog({**self.catalog.pack, "season": 20, "patch": "20.1"})
        self.assertTrue(self.updater.due(other))

    def test_job_finishing_after_midnight_counts_as_new_day(self):
        def finish(catalog):
            self.instant += timedelta(minutes=2)
            return catalog
        self.store.refresh_comps.side_effect = finish
        self.updater.run(self.catalog)
        self.assertFalse(self.updater.due(self.catalog))
        state = json.loads(self.updater.path.read_text(encoding="utf-8"))
        self.assertEqual(next(iter(state["scopes"].values()))["success_day"], "2026-12-05")

    def test_corrupt_checkpoint_can_be_rebuilt(self):
        self.updater.path.parent.mkdir(parents=True)
        self.updater.path.write_text("broken", encoding="utf-8")
        self.assertTrue(self.updater.due(self.catalog))
        self.updater.run(self.catalog)
        self.assertFalse(self.updater.due(self.catalog))


def stat_sources(updated=2000):
    base = {"tft_set": "TFTSet19", "queue_id": 1100, "updated": updated}
    return {
        "comps": {**base, "cluster_id": 8, "results": {"data": {"cluster_details": {
            str(i): {"units_string": "DA_19_Ahri, DA_Garen19", "name": [], "builds": [
                {"unit": "DA_19_Ahri", "buildName": ["DA_InfinityEdge"], "count": 100}]} for i in range(3)}}}},
        "stats": {**base, "cluster_id": 8, "results": [
            {"cluster": str(i), "places": [200, 150, 150, 125, 100, 100, 100, 75, 1000]} for i in range(3)]},
        "unit_items": {**base, "units": {"DA_19_Ahri": {"items": [{"itemName": "DA_InfinityEdge"}]}}},
    }


class StatisticsRefreshTests(unittest.TestCase):
    def setUp(self):
        self.academy_fetch = patch("tft_assistant.academy.fetch", return_value=None)
        self.academy_fetch.start()
        self.addCleanup(self.academy_fetch.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = DataStore(Path(self.folder.name))
        pack = deepcopy(catalog().pack)
        pack["raw"] = stat_sources(1000)
        self.old = self.store._publish(pack)
        self.responses = stat_sources()

    def fetch(self, url):
        key = next(key for key, value in SOURCES.items() if value == url)
        return self.responses[key]

    def test_updates_only_public_statistics_and_preserves_static_assets(self):
        with patch("tft_assistant.data.get_json", side_effect=self.fetch) as fetch, \
             patch("tft_assistant.data.get_recipes", side_effect=AssertionError("No daily static fetch")):
            fresh = self.store.refresh_comps(self.old)
        self.assertEqual(fetch.call_count, 3)
        self.assertNotEqual(fresh.snapshot, self.old.snapshot)
        self.assertEqual(fresh.entities, self.old.entities)
        self.assertEqual(fresh.pack["recipes"], self.old.pack["recipes"])
        self.assertEqual(len(fresh.pack["comps"]), 3)
        self.assertEqual(fresh.pack["comps"][0]["count"], 1000)
        self.assertEqual(fresh.pack["comps"][0]["win"], .2)
        self.assertEqual(self.store.load().snapshot, fresh.snapshot)

    def test_mismatched_sources_and_regressing_time_never_replace_cache(self):
        for source, field, value in (("comps", "tft_set", "TFTSet20"), ("unit_items", "queue_id", 999),
                                      ("comps", "cluster_id", 7), ("stats", "updated", 999)):
            with self.subTest(source=source, field=field):
                self.responses = stat_sources()
                self.responses[source][field] = value
                with patch("tft_assistant.data.get_json", side_effect=self.fetch), self.assertRaises(ValueError):
                    self.store.refresh_comps(self.old)
                self.assertEqual(self.store.load().snapshot, self.old.snapshot)

    def test_network_failure_and_empty_stats_preserve_old_cache(self):
        with patch("tft_assistant.data.get_json", side_effect=OSError("offline")), self.assertRaises(OSError):
            self.store.refresh_comps(self.old)
        self.responses["stats"]["results"] = []
        with patch("tft_assistant.data.get_json", side_effect=self.fetch), self.assertRaises(ValueError):
            self.store.refresh_comps(self.old)
        self.assertEqual(self.store.load().snapshot, self.old.snapshot)

    def test_same_season_minor_patch_auto_upgrades_while_downgrade_and_cross_season_reject(self):
        from tft_assistant.academy import PatchMismatchError, newer_same_season_patch
        self.assertEqual(newer_same_season_patch("19.2", "19.1", 19), "19.2")
        self.assertEqual(newer_same_season_patch("19.2b", "19.1", 19), "19.2")
        self.assertIsNone(newer_same_season_patch("19.1", "19.2", 19))
        self.assertIsNone(newer_same_season_patch("20.1", "19.1", 19))

        upgraded_pack = deepcopy(self.old.pack)
        upgraded_pack.update(patch="19.2", version="16.24.1")
        upgraded = self.store._publish(upgraded_pack)
        self.store._publish(self.old.pack)
        mismatch = PatchMismatchError("TFT Academy 为 19.2，本地为 19.1", source_patch="19.2", local_patch="19.1", season=19)
        with patch("tft_assistant.academy.fetch", side_effect=mismatch), \
             patch("tft_assistant.data.latest_ddragon_version", return_value="16.24.1"), \
             patch.object(self.store, "_sync", return_value=upgraded) as sync_call, \
             patch("tft_assistant.data.get_json", side_effect=self.fetch):
            result = self.store.refresh_comps(self.old)
        self.assertEqual(result.patch, "19.2")
        sync_call.assert_called_once_with(19, "19.2", "16.24.1")

        cross_season = PatchMismatchError("wrong season", source_patch="20.1", local_patch="19.1", season=19)
        with patch("tft_assistant.academy.fetch", side_effect=cross_season), \
             patch("tft_assistant.data.get_json", side_effect=self.fetch), \
             self.assertRaises(PatchMismatchError):
            self.store.refresh_comps(self.old)

        updater = DailyCompUpdater(self.store, clock=lambda: datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
        with patch.object(self.store, "refresh_comps", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                updater.run(self.old, force=True)
        with patch.object(self.store, "refresh_comps", return_value=upgraded):
            res = updater.run(self.old, force=True)
        self.assertEqual(res.status, "updated")
        self.assertEqual(res.catalog.patch, "19.2")
        self.assertFalse(updater.due(upgraded))
        self.assertNotIn("更新失败", updater.describe(upgraded))


if __name__ == "__main__":
    unittest.main()
