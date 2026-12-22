"""Freshness calculation.

Intent: the freshness calculations are one of the two areas the approved
plan singles out for careful review. The plan measures publication to the
moment the reader can show the talk, only from exact upstream times, never
turns a date into midnight, reports listing brackets separately, takes the
rolling 30-day share of publications within 15 minutes against a 95% goal
with nearest-rank p50/p95 overall and by bank, marks fewer than 20 measured
talks as insufficient evidence, counts a talk the catch-up found after a
frequent check had read the listing since its publication as a missed
failure, and reports talks from sources not yet live-verified. Publication times are the
Bank of England's own for its 7 December 2026 speech.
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
            office="uk", bounds=None, readable_after_minutes=None, withdrawn=False):
        """One talk, first seen the given minutes after `published` (or after PUBLISHED for a date-only talk).

        The reader can show it from the same moment unless readable_after_minutes says later.
        """
        self.count += 1
        start = published or PUBLISHED
        first_seen = start + timedelta(minutes=seen_after_minutes)
        readable = readable_after_minutes if readable_after_minutes is not None else seen_after_minutes
        exact_at = iso(published) if published and precision in ("minute", "second") else None
        cur = self.conn.execute(
            """INSERT INTO talks(office_id, speaker, role, title, language, kind, url, published_at,
               published_local_date, published_precision, first_seen_at, available_at, withdrawn_at, historical,
               found_by, bound_absent_at, bound_present_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (office, "Andrew Bailey", "Governor", f"talk {self.count}", "en", "speech",
             f"https://www.bankofengland.co.uk/speech/{self.count}", exact_at, start.date().isoformat(),
             precision, iso(first_seen), iso(start + timedelta(minutes=readable)), iso(NOW) if withdrawn else None,
             historical, found_by, iso(bounds[0]) if bounds else None, iso(bounds[1]) if bounds else None))
        self.conn.execute(
            """INSERT INTO variants(talk_id, route_id, item_key, url, canonical_url, title, language, variant, kind,
               formats, speaker, role, first_seen_at, last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cur.lastrowid, "uk-boe-speeches", f"talk {self.count}", f"https://www.bankofengland.co.uk/speech/{self.count}",
             f"https://www.bankofengland.co.uk/speech/{self.count}", f"talk {self.count}", "en", "original", "speech",
             "text", "Andrew Bailey", "Governor", iso(first_seen), iso(first_seen)))
        return cur.lastrowid

    def poll(self, started, ok=True):
        """A frequent check of the Bank of England's speeches feed."""
        self.conn.execute("INSERT INTO checks(route_id, mode, started_at, finished_at, ok) VALUES(?,?,?,?,?)",
                          ("uk-boe-speeches", "poll", iso(started), iso(started + timedelta(seconds=2)), int(ok)))

    def report(self):
        return freshness_report(self.conn, self.registry, NOW)

    def overall(self):
        return self.report()["overall"]

    def test_readable_within_15_minutes_is_within_target(self):
        self.add(9)
        self.add(15)
        report = self.overall()
        self.assertEqual((report["measured"], report["within_target"], report["late"]), (2, 2, 0))

    def test_readable_after_15_minutes_is_late(self):
        self.add(16)
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"], report["p50_seconds"]), (0, 1, 960))

    def test_target_ends_when_the_reader_can_show_the_talk_not_when_it_was_seen(self):
        self.add(14, readable_after_minutes=16)
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"]), (0, 1))
        self.assertEqual((report["p50_seconds"], report["detection_p50_seconds"]), (960, 840))

    def test_catch_up_find_after_a_frequent_check_read_the_listing_is_a_miss_even_when_quick(self):
        self.poll(PUBLISHED + timedelta(minutes=2))
        self.add(5, found_by="reconcile")
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"], report["missed_by_frequent_check"]), (0, 1, 1))

    def test_catch_up_find_before_any_frequent_check_could_see_it_counts_by_its_lag(self):
        # The last successful frequent check started before publication; the
        # next one failed.
        self.poll(PUBLISHED - timedelta(minutes=3))
        self.poll(PUBLISHED + timedelta(minutes=2), ok=False)
        self.add(5, found_by="reconcile")
        report = self.overall()
        self.assertEqual((report["within_target"], report["late"], report["missed_by_frequent_check"]), (1, 0, 0))

    def test_date_only_catch_up_find_is_a_miss_once_a_frequent_check_ran_after_its_day(self):
        # Dated 7 December and found by the catch-up on 8 December at 09:15;
        # London's day ends at midnight UTC in December.
        self.add(24 * 60, precision="date", found_by="reconcile")
        self.poll(datetime(2026, 12, 7, 23, 58, tzinfo=timezone.utc))
        self.assertEqual(self.overall()["missed_by_frequent_check"], 0)
        self.poll(datetime(2026, 12, 8, 0, 3, tzinfo=timezone.utc))
        self.assertEqual(self.overall()["missed_by_frequent_check"], 1)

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
        self.assertEqual((report["measured"], report["unknown_clock"], report["eligible"]), (0, 1, 0))
        self.assertEqual(report["listing_brackets"], {"talks": 1, "p50_seconds": 300, "p95_seconds": 300,
                                                      "within_target": 1})

    def test_timed_talks_belong_to_the_window_by_publication(self):
        # Published 31 days ago and only recovered an hour ago: outside this window.
        self.add(31 * 24 * 60 - 60, published=NOW - timedelta(days=31))
        self.assertEqual(self.overall()["talks"], 0)
        # Published 29 days ago and recovered an hour ago: inside, and late.
        self.add(29 * 24 * 60 - 60, published=NOW - timedelta(days=29))
        report = self.overall()
        self.assertEqual((report["talks"], report["late"]), (1, 1))

    def test_untimed_talks_belong_to_the_window_by_first_sighting(self):
        self.add(0, published=None, precision="date")
        old = self.add(0, published=None, precision="date")
        self.conn.execute("UPDATE talks SET first_seen_at=? WHERE id=?", (iso(NOW - timedelta(days=31)), old))
        self.assertEqual(self.overall()["unknown_clock"], 1)

    def test_history_and_withdrawn_talks_are_left_out(self):
        self.add(5, historical=1)
        self.add(5, withdrawn=True)
        self.assertEqual(self.overall()["talks"], 0)

    def test_fewer_than_20_measured_talks_is_insufficient_evidence(self):
        for _ in range(19):
            self.add(5)
        report = self.overall()
        self.assertEqual((report["evidence"], report["result"]), ("insufficient", "insufficient evidence"))
        self.add(5)
        report = self.overall()
        self.assertEqual((report["evidence"], report["result"]), ("sufficient", "meets goal"))

    def test_goal_is_95_percent_within_target(self):
        for _ in range(19):
            self.add(5)
        self.add(30)
        report = self.overall()
        self.assertEqual((report["share_within_target"], report["result"]), (0.95, "meets goal"))
        self.add(30)
        self.assertEqual(self.overall()["result"], "below goal")  # 19 of 21

    def test_share_and_percentiles_over_twenty_talks(self):
        for k in range(1, 21):
            self.add(k)  # 1 to 20 minutes
        report = self.report()
        uk = report["by_office"]["uk"]
        self.assertEqual(uk["share_within_target"], 0.75)  # 15 of 20 within 15 minutes
        self.assertEqual((uk["p50_seconds"], uk["p95_seconds"]), (600, 1140))
        self.assertEqual(report["overall"]["measured"], 20)

    def test_every_office_is_reported_by_bank_even_without_talks(self):
        self.add(5)
        report = self.report()
        self.assertEqual(list(report["by_office"]), ["uk", "cn"])
        self.assertEqual((report["by_office"]["cn"]["bank"], report["by_office"]["cn"]["talks"]),
                         ("People's Bank of China", 0))
        self.assertEqual(report["goal_share"], 0.95)

    def test_offices_count_as_verified_only_with_a_head_and_an_exclusion(self):
        self.conn.execute(
            "INSERT INTO route_state(route_id, office_id, last_success_at, head_example, exclusion_example) "
            "VALUES(?,?,?,?,?)",
            ("uk-boe-speeches", "uk", iso(NOW), "a speech by the Governor", "non-head: a Deputy Governor's speech"))
        self.conn.execute(
            "INSERT INTO route_state(route_id, office_id, last_success_at, head_example) VALUES(?,?,?,?)",
            ("cn-pboc-news", "cn", iso(NOW), "a speech by the Governor"))
        self.add(5)
        self.add(5, office="cn")
        report = self.report()
        self.assertEqual(report["offices_without_a_verified_source"], ["cn"])
        self.assertEqual(report["talks_from_unverified_sources"], 1)

    def test_an_open_catch_up_gap_is_reported(self):
        self.conn.execute(
            "INSERT INTO route_state(route_id, office_id, gap_at, gap_kind) VALUES(?,?,?,?)",
            ("uk-boe-speeches", "uk", iso(NOW - timedelta(hours=2)), "first page only"))
        self.conn.execute(
            "INSERT INTO route_state(route_id, office_id, gap_at, gap_kind, gap_closed_at) VALUES(?,?,?,?,?)",
            ("cn-pboc-news", "cn", iso(NOW - timedelta(hours=3)), "no overlap", iso(NOW - timedelta(hours=1))))
        self.assertEqual([g["route"] for g in self.report()["incomplete_catch_up"]], ["uk-boe-speeches"])


class NearestRank(unittest.TestCase):
    def test_nearest_rank_picks_a_measured_value(self):
        # Nearest rank is the ceiling of P/100 x N: the 3rd of 5 for p50, the 5th for p95.
        self.assertEqual(nearest_rank([300, 60, 1200, 120, 600], 50), 300)
        self.assertEqual(nearest_rank([300, 60, 1200, 120, 600], 95), 1200)
        self.assertIsNone(nearest_rank([], 50))


if __name__ == "__main__":
    unittest.main()
