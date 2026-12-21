"""The worker's schedule: backoff, slow banks and conditional reads.

Intent: the approved plan polls every source on its own schedule so one slow
or failing bank never holds up the others, backs off politely after failures
and honours Retry-After, keeps checking entries still waiting for material,
and reads the pages behind settled entries again for corrections. Readings
are the Bank of England's and the ECB's recorded feeds and BCRA's recorded
news listing.
"""
import dataclasses
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
from datetime import timedelta

from cbtalks.clock import FakeClock
from cbtalks.fetch import FetchError
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.store import Store, iso, open_store
from cbtalks.worker import MAX_BACKOFF, MAX_RETRY_AFTER, Worker, backoff

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)


class Backoff(unittest.TestCase):
    def test_doubles_from_the_interval_up_to_an_hour(self):
        self.assertEqual([backoff(300, n) for n in (1, 2, 3, 4, 5)],
                         [timedelta(minutes=m) for m in (5, 10, 20, 40, 60)])

    def test_a_source_down_for_days_stays_at_the_ceiling(self):
        self.assertEqual(backoff(300, 2000), MAX_BACKOFF)

    def test_retry_after_is_honoured_up_to_a_day(self):
        self.assertEqual(backoff(300, 1, retry_after=7200), timedelta(hours=2))
        self.assertEqual(backoff(300, 1, retry_after=float("9" * 400)), MAX_RETRY_AFTER)
        self.assertEqual(backoff(300, 1, retry_after=-5), timedelta(minutes=5))


class Schedule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(open_store(os.path.join(self.tmp, "cbtalks.sqlite3")))
        self.clock = FakeClock(NOW)
        self.registry = Registry([REGISTRY.office("uk"), REGISTRY.office("ea")])
        self.calls = []
        self.release = threading.Event()
        self.release.set()

    def tearDown(self):
        self.release.set()
        self.store.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, url, etag=None, last_modified=None, allow=None):
        self.calls.append((url, etag))
        if "bankofengland" in url:
            self.release.wait(10)
        return REC.get(url, allow=allow)

    def worker(self, parallel):
        worker = Worker(self.registry, self.store, self.get, self.clock, parallel=parallel)
        for _, route in self.registry.routes():
            self.store.conn.execute("UPDATE route_state SET next_due_at=? WHERE route_id=?", (iso(NOW), route.id))
        return worker

    def test_a_slow_bank_holds_up_only_itself(self):
        worker = self.worker(parallel=2)
        self.release.clear()
        try:
            worker.step(timeout=5)  # the ECB answers; the Bank of England hangs
            ecb = self.store.route_state("ea-ecb-press")
            self.assertEqual(ecb["last_success_at"], iso(NOW))
            self.clock.advance(60)
            worker.step(timeout=0.2)  # nothing new is started for the bank still reading
            self.assertEqual(sum(1 for url, _ in self.calls if "bankofengland" in url), 1)
            self.clock.advance(60)
            self.release.set()
            worker.step(timeout=5)
        finally:
            worker.pool.shutdown(wait=True)
        self.assertEqual(self.store.route_state("uk-boe-speeches")["last_success_at"], iso(NOW + timedelta(minutes=2)))
        self.assertEqual(self.store.route_state("ea-ecb-press")["last_success_at"], iso(NOW))

    def test_a_listing_with_entries_still_waiting_is_read_in_full(self):
        worker = self.worker(parallel=1)
        self.store.conn.execute("UPDATE route_state SET etag='\"v1\"', open_items=? WHERE route_id='uk-boe-speeches'",
                                (1,))
        worker.run_once()
        self.store.conn.execute("UPDATE route_state SET etag='\"v1\"', open_items=0, next_due_at=? "
                                "WHERE route_id='uk-boe-speeches'", (iso(NOW),))
        worker.run_once()
        etags = [etag for url, etag in self.calls if url == "https://www.bankofengland.co.uk/rss/speeches"]
        self.assertEqual(etags, [None, '"v1"'])


class DetailRecheck(unittest.TestCase):
    """BCRA's recorded news listing: its press conference page settles the
    entry, so only a full reading of the listing reads that page again."""

    LISTING = "https://www.bcra.gob.ar/noticias/"
    PAGE = "https://www.bcra.gob.ar/noticias/conferencia-prensa-ipom-tercer-trimestre-2026/"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(open_store(os.path.join(self.tmp, "cbtalks.sqlite3")))
        self.clock = FakeClock(NOW)
        self.calls = []
        self.worker = Worker(Registry([REGISTRY.office("ar")]), self.store, self.get, self.clock, parallel=1)

    def tearDown(self):
        self.store.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def get(self, url, etag=None, last_modified=None, allow=None):
        """The listing never changes: asked with its tag, it answers 304."""
        self.calls.append(url)
        if url == self.LISTING and etag == '"v1"':
            raise FetchError("not-modified", "304 Not Modified", status=304)
        doc = REC.get(url, allow=allow)
        return dataclasses.replace(doc, headers={**doc.headers, "etag": '"v1"'}) if url == self.LISTING else doc

    def reading_at(self, when):
        self.clock.set(when)
        self.store.conn.execute("UPDATE route_state SET next_due_at=? WHERE route_id='ar-bcra-news'", (iso(when),))
        self.calls.clear()
        self.worker.run_once()
        return list(self.calls)

    def test_an_unchanged_listing_is_read_in_full_once_a_day_and_reads_settled_pages_again(self):
        self.assertIn(self.PAGE, self.reading_at(NOW))
        self.assertEqual(self.reading_at(NOW + timedelta(minutes=5)), [self.LISTING])
        self.assertEqual(self.reading_at(NOW + timedelta(hours=23, minutes=55)), [self.LISTING])
        self.assertEqual(self.store.route_state("ar-bcra-news")["open_items"], 0)
        self.assertIn(self.PAGE, self.reading_at(NOW + timedelta(hours=24)))


class Readability(unittest.TestCase):
    """The 15-minute target ends when a talk can be read, so the readable
    moment is stamped once the reading holds the write lock and has written
    every row, not when the reading saw the page."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "cbtalks.sqlite3")
        self.store = Store(open_store(self.path))
        self.clock = FakeClock(NOW)
        self.uk = REGISTRY.office("uk")

    def tearDown(self):
        self.store.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_reading_held_behind_the_write_lock_is_readable_only_when_written(self):
        worker = Worker(Registry([self.uk]), self.store,
                        lambda url, etag=None, last_modified=None, allow=None: REC.get(url, allow=allow), self.clock,
                        parallel=1)
        reading = worker.read(self.uk, self.uk.routes[0], "poll", NOW)  # the page is seen at NOW
        self.clock.advance(60)  # the worker gets to it a minute later
        locked, waiting = threading.Event(), threading.Event()

        def hold_the_lock_past_minute_15():
            other = sqlite3.connect(self.path, isolation_level=None)
            other.execute("BEGIN IMMEDIATE")
            locked.set()
            waiting.wait(10)
            self.clock.advance(16 * 60)
            other.execute("COMMIT")
            other.close()

        holder = threading.Thread(target=hold_the_lock_past_minute_15)
        holder.start()
        locked.wait(10)
        # Called as the worker's BEGIN IMMEDIATE starts, before it waits for the lock.
        self.store.conn.set_trace_callback(lambda sql: waiting.set() if sql == "BEGIN IMMEDIATE" else None)
        try:
            worker.record(reading)
        finally:
            self.store.conn.set_trace_callback(None)
            holder.join(10)
        seen = {tuple(r) for r in self.store.conn.execute("SELECT first_seen_at, available_at FROM talks")}
        self.assertEqual(seen, {(iso(NOW), iso(NOW + timedelta(minutes=17)))})


if __name__ == "__main__":
    unittest.main()
