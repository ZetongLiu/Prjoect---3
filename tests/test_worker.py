"""The worker's schedule: backoff, slow banks and conditional reads.

Intent: the approved plan polls every source on its own schedule so one slow
or failing bank never holds up the others, backs off politely after failures
and honours Retry-After, and keeps checking entries still waiting for
material. Readings are the Bank of England's and the ECB's recorded feeds.
"""
import os
import shutil
import tempfile
import threading
import unittest
from datetime import timedelta

from cbtalks.clock import FakeClock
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
            self.release.set()
            self.clock.advance(60)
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


if __name__ == "__main__":
    unittest.main()
