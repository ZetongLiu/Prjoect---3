"""Freshness calculation.

Intent: the freshness calculations are one of the two areas the approved
plan singles out for careful review. The plan measures only exact upstream
times, never turns a date into midnight, reports listing brackets separately, takes the
rolling 30-day share within 15 minutes with nearest-rank p50/p95, marks
fewer than 20 measured talks as insufficient evidence, and counts
reconciliation misses as failures. Publication times are the Bank of
England's own for its 7 December 2026 speech.
"""
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from cbtalks.freshness import freshness_report, nearest_rank
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.store import iso, open_store

PUBLISHED = datetime(2026, 12, 7, 9, 15, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = open_store(os.path.join(self.tmp, "cbtalks.sqlite3"))
        self.registry = Registry([REGISTRY.office("uk"), REGISTRY.office("cn")])
        self.count = 0

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, seen_after_minutes, published=PUBLISHED, precision="minute", found_by="poll", historical=0,
            office="uk", bounds=None, variants=None):
        """One talk, first seen the given minutes after `published` (or after PUBLISHED for a date-only talk)."""
        self.count += 1
        first_seen = (published or PUBLISHED) + timedelta(minutes=seen_after_minutes)
        exact_at = iso(published) if precision in ("minute", "second") else None
        cur = self.conn.execute(
            """INSERT INTO talks(office_id, speaker, role, title, language, kind, url, published_at,
               published_local_date, published_precision, first_seen_at, historical, found_by,
               bound_absent_at, bound_present_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (office, "Andrew Bailey", "Governor", f"talk {self.count}", "en", "speech",
             f"https://www.bankofengland.co.uk/speech/{self.count}", exact_at, (published or PUBLISHED).date().isoformat(),
             precision, iso(first_seen), historical, found_by,
             iso(bounds[0]) if bounds else None, iso(bounds[1]) if bounds else None))
        talk_id = cur.lastrowid
        for n, (language, at, at_precision, seen) in enumerate(variants or [("en", published, precision, first_seen)]):
            self.conn.execute(
                """INSERT INTO variants(talk_id, route_id, item_key, url, canonical_url, title, language, variant,
                   formats, published_at, published_precision, first_seen_at, last_seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (talk_id, "uk-boe-speeches", f"{self.count}-{n}", f"u{self.count}-{n}", f"u{self.count}-{n}",
                 "talk", language, "original" if n == 0 else "translation", "text",
                 iso(at) if at_precision in ("minute", "second") else None, at_precision, iso(seen), iso(seen)))
        return first_seen

    def overall(self):
        return freshness_report(self.conn, self.registry, NOW)["overall"]

    def test_detection_within_15_minutes_is_within_target(self):
        self.add(9)
        self.add(15)
        report = self.overall()
        self.assertEqual((report["measured"], report["within_target"], report["late"]), (2, 2, 0))

    def test_detection_after_15_minutes_is_late(self):
        self.add(16)
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"], report["p50_seconds"]), (0, 1, 960))

    def test_reconciliation_find_counts_as_a_miss_even_when_quick(self):
        self.add(5, found_by="reconcile")
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"], report["missed_by_frequent_check"]), (0, 1, 1))

    def test_small_clock_disagreement_reads_as_no_delay(self):
        self.add(-1)
        report = self.overall()
        self.assertEqual((report["within_target"], report["p50_seconds"]), (1, 0))

    def test_detection_well_before_the_stated_time_leaves_the_measure(self):
        self.add(-10)
        report = self.overall()
        self.assertEqual((report["measured"], report["inconsistent_clock"]), (0, 1))

    def test_date_only_talk_has_no_clock_and_reports_its_listing_bracket(self):
        start = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)
        self.add(0, published=None, precision="date", bounds=(start, start + timedelta(minutes=5)))
        report = self.overall()
        self.assertEqual((report["measured"], report["unknown_clock"]), (0, 1))
        self.assertEqual(report["listing_brackets"], {"talks": 1, "p50_seconds": 300, "p95_seconds": 300,
                                                      "within_target": 1})

    def test_later_translation_time_is_not_taken_as_the_talks_publication(self):
        first_seen = PUBLISHED + timedelta(minutes=10)
        later = PUBLISHED + timedelta(hours=7)
        self.add(10, published=None, precision="date", variants=[
            ("en", None, "date", first_seen), ("de", later, "minute", later + timedelta(minutes=3))])
        report = self.overall()
        self.assertEqual((report["measured"], report["unknown_clock"], report["inconsistent_clock"]), (0, 1, 0))

    def test_history_and_talks_older_than_30_days_are_left_out(self):
        self.add(5, historical=1)
        self.add(5, published=NOW - timedelta(days=31))
        self.assertEqual(self.overall()["talks"], 0)

    def test_fewer_than_20_measured_talks_is_insufficient_evidence(self):
        for _ in range(19):
            self.add(5)
        self.assertEqual(self.overall()["evidence"], "insufficient")
        self.add(5)
        self.assertEqual(self.overall()["evidence"], "sufficient")

    def test_share_and_percentiles_over_twenty_talks(self):
        for k in range(1, 21):
            self.add(k)  # 1 to 20 minutes
        report = freshness_report(self.conn, self.registry, NOW)
        uk = report["by_office"]["uk"]
        self.assertEqual(uk["share_within_target"], 0.75)  # 15 of 20 within 15 minutes
        self.assertEqual((uk["p50_seconds"], uk["p95_seconds"]), (600, 1140))
        self.assertEqual(report["overall"]["measured"], 20)

    def test_offices_never_read_successfully_are_listed(self):
        self.conn.execute("INSERT INTO route_state(route_id, office_id, last_success_at) VALUES(?,?,?)",
                          ("uk-boe-speeches", "uk", iso(NOW)))
        report = freshness_report(self.conn, self.registry, NOW)
        self.assertEqual(report["offices_without_a_verified_source"], ["cn"])


class NearestRank(unittest.TestCase):
    def test_nearest_rank_picks_a_measured_value(self):
        self.assertEqual(nearest_rank([300, 60, 1200, 120], 50), 120)
        self.assertEqual(nearest_rank([300, 60, 1200, 120], 95), 1200)
        self.assertIsNone(nearest_rank([], 50))


if __name__ == "__main__":
    unittest.main()
