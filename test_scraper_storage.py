#!/usr/bin/env python3
"""
Unit tests for scraper.py production storage, merge safety,
and advance -> boxoffice rollover guarantees.

Runs with stdlib only (no external packages needed):
    python3 -m unittest -v test_scraper_storage.py
"""

import json
import os
import sys
import tempfile
import types
import unittest

# Stub third-party HTTP deps when running pure storage tests without pip install
if "requests" not in sys.modules:
    sys.modules["requests"] = types.ModuleType("requests")
if "cloudscraper" not in sys.modules:
    cs = types.ModuleType("cloudscraper")
    cs.CloudScraper = object
    sys.modules["cloudscraper"] = cs

import scraper  # noqa: E402


class TestScraperProductionStorage(unittest.TestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self._orig_data_base = os.environ.get("DATA_BASE")
        self.tmp = tempfile.TemporaryDirectory()
        os.chdir(self.tmp.name)

    def tearDown(self):
        if self._orig_data_base is None:
            os.environ.pop("DATA_BASE", None)
        else:
            os.environ["DATA_BASE"] = self._orig_data_base
        os.chdir(self._orig_cwd)
        self.tmp.cleanup()

    def _read(self, rel_path: str):
        with open(rel_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_rollover_copies_all_advance_shows_into_boxoffice_even_if_missing_live(self):
        """
        If today's shows existed in 'australia advance/2026/12-24.json' (e.g., morning
        shows that already started or sold out), ALL of them must appear in
        'australia boxoffice/2026/12-24.json' alongside any new live shows.
        """
        adv_path = scraper.date_to_path("australia", "advance", "2026-12-24")
        scraper.write_json_atomic(
            adv_path,
            [
                ["King (Hindi)", 101, "2026-12-24T09:30:00", 240.0, 100, 10, "H"],
                ["Athimanoharam", 102, "2026-12-24T11:00:00", 160.0, 80, 10, "L"],
            ],
        )

        # Live fetch only returns show 102 (updated) + new show 103; show 101 disappeared (already started)
        live = [
            ["Athimanoharam", 102, "2026-12-24T11:00:00", 256.0, 80, 16, "L"],
            ["Dada", 103, "2026-12-24T18:00:00", 48.0, 60, 2, "S"],
        ]

        stats = scraper.reconcile_and_save_country("AU", "australia", "2026-12-24", live)
        self.assertEqual(stats["rolledOver"], 2)
        self.assertEqual(stats["added"], 1)
        self.assertEqual(stats["updated"], 1)

        bo_path = scraper.date_to_path("australia", "boxoffice", "2026-12-24")
        rows = self._read(bo_path)
        by_key = {f"{r[6]}:{r[1]}": r for r in rows}
        self.assertEqual(len(by_key), 3)
        # Show 101 preserved intact from advance!
        self.assertEqual(by_key["H:101"][5], 10)
        self.assertEqual(by_key["H:101"][3], 240.0)
        # Show 102 updated with newer sales!
        self.assertEqual(by_key["L:102"][5], 16)
        self.assertEqual(by_key["L:102"][3], 256.0)
        # Show 103 added!
        self.assertEqual(by_key["S:103"][5], 2)

    def test_rollover_handles_zero_live_records_and_missed_past_date(self):
        """
        Even if live API returns 0 records (midnight outage) or a previous day
        was skipped by CI cron, advance files with date <= today roll into boxoffice.
        """
        scraper.write_json_atomic(
            scraper.date_to_path("newzealand", "advance", "2026-12-23"),
            [["King (Hindi)", 201, "2026-12-23T19:00:00", 570.0, 120, 20, "H"]],
        )
        scraper.write_json_atomic(
            scraper.date_to_path("newzealand", "advance", "2026-12-24"),
            [["Athimanoharam", 202, "2026-12-24T17:00:00", 285.0, 100, 10, "H"]],
        )

        stats = scraper.reconcile_and_save_country("NZ", "newzealand", "2026-12-24", [])
        self.assertEqual(stats["rolledOver"], 2)
        self.assertTrue(os.path.exists(scraper.date_to_path("newzealand", "boxoffice", "2026-12-23")))
        self.assertTrue(os.path.exists(scraper.date_to_path("newzealand", "boxoffice", "2026-12-24")))

    def test_degraded_fallback_never_wipes_recorded_sales(self):
        """
        A transient fallback (sold=0, gross=0) must NOT overwrite previously
        captured real ticket sales (sold=25, gross=662.5).
        """
        old = ["King (Hindi)", 301, "2026-12-24T20:00:00", 662.5, 200, 25, "E"]
        fallback = ["King (Hindi)", 301, "2026-12-24T20:00:00", 0.0, 175, 0, "E"]
        merged, changed = scraper.merge_record(old, fallback)
        self.assertFalse(changed)
        self.assertEqual(merged[5], 25)
        self.assertEqual(merged[3], 662.5)
        self.assertEqual(merged[4], 200)

    def test_real_refund_and_price_upgrade_update_properly(self):
        old_refund = ["King (Hindi)", 302, "2026-12-24T20:00:00", 500.0, 150, 20, "H"]
        new_refund = ["King (Hindi)", 302, "2026-12-24T20:00:00", 475.0, 150, 19, "H"]
        merged, changed = scraper.merge_record(old_refund, new_refund)
        self.assertTrue(changed)
        self.assertEqual(merged[5], 19)
        self.assertEqual(merged[3], 475.0)

        old_noprice = ["King (Hindi)", 303, "2026-12-24T20:00:00", 0.0, 100, 5, "E"]
        new_priced = ["King (Hindi)", 303, "2026-12-24T20:00:00", 132.5, 100, 5, "E"]
        merged2, changed2 = scraper.merge_record(old_noprice, new_priced)
        self.assertTrue(changed2)
        self.assertEqual(merged2[3], 132.5)

    def test_future_shows_route_to_advance_and_summary_aggregates_all(self):
        live = [
            ["King (Hindi)", 401, "2026-12-24T18:00:00", 240.0, 100, 10, "H"],
            ["King (Hindi)", 402, "2026-12-25T18:00:00", 120.0, 100, 5, "H"],
        ]
        stats = scraper.reconcile_and_save_country("AU", "australia", "2026-12-24", live)
        self.assertTrue(os.path.exists(scraper.date_to_path("australia", "boxoffice", "2026-12-24")))
        self.assertTrue(os.path.exists(scraper.date_to_path("australia", "advance", "2026-12-25")))

        scraper.save_run_status([], [stats])
        summary = self._read(os.path.join("status", "summary.json"))
        self.assertEqual(summary["countries"]["AU"]["totals"]["shows"], 2)
        self.assertEqual(summary["countries"]["AU"]["totals"]["sold"], 15)
        self.assertEqual(summary["countries"]["AU"]["totals"]["gross"], 360.0)

    def test_data_base_private_repo_isolation_and_rollover(self):
        """
        When DATA_BASE='data-repo' (private data repo checkout in CI), all reads,
        advance->boxoffice rollovers, and status JSON files stay strictly inside
        'data-repo/', and nothing is created in the scraper repo root.
        """
        os.environ["DATA_BASE"] = "data-repo"
        adv_path = scraper.date_to_path("australia", "advance", "2026-12-24")
        self.assertTrue(adv_path.startswith(os.path.join("data-repo", "australia advance")))
        scraper.write_json_atomic(
            adv_path,
            [["King (Hindi)", 501, "2026-12-24T10:00:00", 240.0, 120, 10, "H"]],
        )

        # Also seed an existing boxoffice file inside data-repo with an older show
        bo_path = scraper.date_to_path("australia", "boxoffice", "2026-12-24")
        scraper.write_json_atomic(
            bo_path,
            [["Dada", 500, "2026-12-24T08:00:00", 120.0, 80, 5, "S"]],
        )

        live = [
            ["Athimanoharam", 502, "2026-12-24T19:00:00", 160.0, 100, 8, "L"],
        ]
        stats = scraper.reconcile_and_save_country("AU", "australia", "2026-12-24", live)
        scraper.save_run_status([], [stats])

        # Merged boxoffice inside data-repo has ALL 3 shows (existing + rolled + live)
        rows = self._read(bo_path)
        by_key = {f"{r[6]}:{r[1]}": r for r in rows}
        self.assertEqual(set(by_key.keys()), {"S:500", "H:501", "L:502"})

        # Advance file MUST remain intact on disk (never removed!)
        self.assertTrue(os.path.exists(adv_path))
        self.assertEqual(len(self._read(adv_path)), 1)

        # filesWritten paths are normalized relative to DATA_BASE
        self.assertEqual(
            stats["filesWritten"],
            [os.path.join("australia boxoffice", "2026", "12-24.json")],
        )

        # Status files written inside data-repo/status/
        latest = self._read(os.path.join("data-repo", "status", "latest.json"))
        summary = self._read(os.path.join("data-repo", "status", "summary.json"))
        self.assertEqual(latest["totals"]["rolledOver"], 1)
        self.assertEqual(latest["totals"]["added"], 1)
        self.assertEqual(summary["countries"]["AU"]["totals"]["shows"], 4)

        # Root directory stays completely untouched
        self.assertFalse(os.path.exists("australia boxoffice"))
        self.assertFalse(os.path.exists("australia advance"))
        self.assertFalse(os.path.exists("status"))

    def test_advance_runs_aggregate_and_update_without_overwriting(self):
        """
        While updating future advance/ files, earlier shows must be preserved
        and new/updated shows aggregated cleanly into the same date file.
        """
        os.environ["DATA_BASE"] = "data-repo"
        adv_path = scraper.date_to_path("newzealand", "advance", "2026-12-26")
        scraper.write_json_atomic(
            adv_path,
            [
                ["King", 754927, "2026-12-26T20:30:00", 40.0, 114, 2, "C"],
                ["Athimanoharam", 754928, "2026-12-26T20:20:00", 400.0, 92, 20, "C"],
            ],
        )

        # Next run sees updated Athimanoharam + brand-new Hoyts show, omits King
        live = [
            ["Athimanoharam", 754928, "2026-12-26T20:20:00", 480.0, 92, 24, "C"],
            ["King (Hindi, Eng Sub)", 91551, "2026-12-26T14:45:00", 106.9, 71, 5, "H"],
        ]
        scraper.reconcile_and_save_country("NZ", "newzealand", "2026-12-24", live)

        rows = self._read(adv_path)
        by_key = {f"{r[6]}:{r[1]}": r for r in rows}
        self.assertEqual(set(by_key.keys()), {"C:754927", "C:754928", "H:91551"})
        self.assertEqual(by_key["C:754927"][5], 2)
        self.assertEqual(by_key["C:754928"][5], 24)
        self.assertEqual(by_key["C:754928"][3], 480.0)
        self.assertEqual(by_key["H:91551"][5], 5)

    def test_parse_admit_one_seats_excludes_wheelchair_and_spacers(self):
        html = """
        <script>
        var GlobalColumnData = [[
          [0, '1', 'O', 0, '3', 0, 0, 255, 0, 0, 0, 1, '000000', 0, 'A'],
          [1, '2', 'X', -1, '3', 0, 0, 255, 0, 0, 0, 1, '000000', 0, 'A'],
          [2, '3', 'X', -1, '3', 0, 0, 255, 0, 0, 0, 1, '000000', 0, 'A'],
          [3, '',  'O', -1, '',  0, 0, 0,   0, 0, 0, 0, '000000', 0, 'A'],
          [4, '4', 'X', -1, '4', 0, 0, 255, 1, 0, 0, 1, '000000', 0, 'A']
        ]];
        </script>
        """
        total, sold = scraper.parse_admit_one_seats(html)
        self.assertEqual(total, 3)
        self.assertEqual(sold, 2)


if __name__ == "__main__":
    unittest.main()
