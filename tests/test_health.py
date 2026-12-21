"""Coverage states and worker liveness.

Intent: the approved plan's coverage view shows each office as quiet,
healthy, stale, blocked or unverified; an office counts as verified only once
a reading showed both a talk by the head and an entry credibly left out; a
quiet office is judged by the dates the bank gives its talks; a source is
overdue after three missed check cycles; incomplete catch-up is shown; and
the worker's liveness is shown. Readings use the Bank of England's, the
Bundesbank's and the Bank of Canada's recorded listings.
"""
import os
import shutil
import tempfile
import unittest
from datetime import timedelta

from cbtalks.adapters import ADAPTERS, Context
from cbtalks.health import health
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.store import Store, open_store

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)


class Coverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(open_store(os.path.join(self.tmp, "cbtalks.sqlite3")))
        self.registry = Registry([REGISTRY.office(o) for o in ("uk", "de", "ca", "cn", "sa")])
        for office, route in self.registry.routes():
            self.store.ensure_route(office, route, NOW)

    def tearDown(self):
        self.store.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, office_id, when, entries=slice(None)):
        office = REGISTRY.office(office_id)
        route = office.routes[0]
        items = ADAPTERS[route.adapter](Context(office=office, route=route, now=NOW, mode="poll", _get=REC.get))[entries]
        self.store.apply_check(office, route, items, mode="poll", started=when, observed=when, clock=lambda: when,
                               next_due=when + timedelta(seconds=route.interval_s), etag=None, last_modified=None,
                               tz_date=lambda instant: instant.date())

    def status(self, when):
        return {o["office"]: (o["status"], o["reason"]) for o in health(self.store.conn, self.registry, when)["offices"]}

    def catch_up(self, office_id, when):
        office = next(o for o in health(self.store.conn, self.registry, when)["offices"] if o["office"] == office_id)
        return office["routes"][0]["catch_up"]["status"]

    def test_channel_never_read_is_unverified(self):
        self.assertEqual(self.status(NOW)["uk"], ("unverified", "not read yet"))

    def test_office_without_a_channel_is_unverified_with_its_reason(self):
        status, reason = self.status(NOW)["sa"]
        self.assertEqual(status, "unverified")
        self.assertIn("SharePoint", reason)

    def test_recent_reading_with_a_recent_head_talk_is_healthy(self):
        self.read("uk", NOW)  # Governor's speech of 2026-12-07 is within 14 days
        self.assertEqual(self.status(NOW + timedelta(minutes=10))["uk"][0], "healthy")

    def test_quiet_follows_the_banks_own_dates_not_when_the_tracker_first_saw_a_talk(self):
        # The Bundesbank dates speeches by the day given; the President's newest is from 7 December.
        later = NOW + timedelta(days=1)
        self.read("de", NOW)
        self.read("de", later)
        self.assertEqual(self.status(later + timedelta(minutes=10))["de"],
                         ("quiet", "no talk by the President since 2026-12-07"))

    def test_channel_showing_no_entry_credibly_left_out_is_unverified(self):
        self.read("ca", NOW)  # every entry on the Bank of Canada's feed is the Governor's
        status, reason = self.status(NOW + timedelta(minutes=10))["ca"]
        self.assertEqual(status, "unverified")
        self.assertIn("(head only)", reason)

    def test_reading_that_shares_no_entry_with_the_last_shows_incomplete_catch_up(self):
        self.read("uk", NOW, slice(0, 5))
        self.assertEqual(self.catch_up("uk", NOW), "first page only")
        self.read("uk", NOW + timedelta(minutes=5), slice(5, 10))
        self.assertTrue(self.catch_up("uk", NOW + timedelta(minutes=5)).startswith("incomplete"))

    def test_overdue_after_three_missed_cycles(self):
        self.read("uk", NOW)
        self.assertEqual(self.status(NOW + timedelta(minutes=15))["uk"][0], "healthy")
        self.assertEqual(self.status(NOW + timedelta(minutes=15, seconds=1))["uk"][0], "stale")

    def test_refusal_is_blocked(self):
        self.store.record_failure("cn-pboc-news", "poll", NOW, NOW, "blocked",
                                  "FetchError: robots.txt does not allow the page", NOW + timedelta(hours=1))
        self.assertEqual(self.status(NOW)["cn"][0], "blocked")

    def test_worker_is_alive_only_while_its_heartbeat_is_recent(self):
        self.store.beat(4242, NOW, NOW, 1)
        self.assertTrue(health(self.store.conn, self.registry, NOW + timedelta(seconds=90))["worker"]["alive"])
        late = health(self.store.conn, self.registry, NOW + timedelta(seconds=91))
        self.assertFalse(late["worker"]["alive"])
        self.assertFalse(late["ok"])


if __name__ == "__main__":
    unittest.main()
