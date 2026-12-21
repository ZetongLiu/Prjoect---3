"""The read-only reader's filters and health endpoint.

Intent: the approved plan's reader - newest detections first, filters by
bank and by speaker, and a health check an operator can poll. Talks come
from the Bank of England's and the ECB's recorded listings.
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta

from cbtalks.adapters import ADAPTERS, Context
from cbtalks.clock import FakeClock
from cbtalks.reader import make_server
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.store import Store, open_store

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)


class Reader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        db = os.path.join(cls.tmp, "cbtalks.sqlite3")
        store = Store(open_store(db))
        cls.registry = Registry([REGISTRY.office("uk"), REGISTRY.office("ea")])
        # The ECB is read a minute after the Bank of England, so its talks are the newest detections.
        for minutes, office_id in ((0, "uk"), (1, "ea")):
            office = REGISTRY.office(office_id)
            route = office.routes[0]
            when = NOW + timedelta(minutes=minutes)
            items = ADAPTERS[route.adapter](Context(office=office, route=route, now=NOW, mode="poll", _get=REC.get))
            store.ensure_route(office, route, when)
            store.apply_check(office, route, items, mode="poll", started=when, now=when,
                              next_due=when + timedelta(minutes=5), etag=None, last_modified=None,
                              tz_date=lambda instant: instant.date())
        store.conn.close()
        cls.server = make_server(db, cls.registry, FakeClock(NOW + timedelta(minutes=2)), port=0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_first_readings_are_history_and_hidden_by_default(self):
        self.assertEqual(self.get("/api/talks")["talks"], [])

    def test_newest_detections_come_first(self):
        offices = [t["office"] for t in self.get("/api/talks?history=1")["talks"]]
        self.assertEqual(offices, ["ea"] * offices.count("ea") + ["uk"] * offices.count("uk"))
        self.assertEqual((offices.count("ea"), offices.count("uk")), (1, 8))

    def test_bank_filter(self):
        talks = self.get("/api/talks?history=1&bank=uk")["talks"]
        self.assertEqual({t["speaker"] for t in talks}, {"Andrew Bailey"})
        self.assertEqual(len(talks), 8)

    def test_speaker_filter(self):
        talks = self.get("/api/talks?history=1&speaker=Christine%20Lagarde")["talks"]
        self.assertEqual([t["title"] for t in talks], ["Monetary policy statement (with Q&A)"])

    def test_health_check_fails_while_no_worker_has_beaten(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/healthz", timeout=10)
        self.assertEqual(caught.exception.code, 503)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
