"""The read-only reader's filters and health endpoint.

Intent: the approved plan's read-only reader - newest detections first,
filters by bank and by speaker, a health check an operator can poll, talks
the bank corrected away no longer shown, and a reader that never writes and
says it is waiting until the worker has created the database. Talks come
from the Bank of England's and the ECB's recorded listings.
"""
import dataclasses
import json
import os
import shutil
import signal
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from unittest import mock

from cbtalks import cli
from cbtalks.adapters import ADAPTERS, Context
from cbtalks.clock import FakeClock
from cbtalks.reader import make_server
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.store import Store, open_store

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)


def read_recorded(store, office_id, when, change=None):
    """Store one reading of the office's recorded listing at `when`, optionally changing its entries first."""
    office = REGISTRY.office(office_id)
    route = office.routes[0]
    items = ADAPTERS[route.adapter](Context(office=office, route=route, now=NOW, mode="poll", _get=REC.get))
    store.ensure_route(office, route, when)
    store.apply_check(office, route, change(items) if change else items, mode="poll", started=when, observed=when, clock=lambda: when,
                      next_due=when + timedelta(minutes=5), etag=None, last_modified=None,
                      tz_date=lambda instant: instant.date())


class Served(unittest.TestCase):
    registry = Registry([REGISTRY.office("uk"), REGISTRY.office("ea")])

    @classmethod
    def serve(cls, db):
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


class Reader(Served):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        db = os.path.join(cls.tmp, "cbtalks.sqlite3")
        store = Store(open_store(db))
        # The ECB is read a minute after the Bank of England, so its talks are the newest detections.
        read_recorded(store, "uk", NOW)
        read_recorded(store, "ea", NOW + timedelta(minutes=1))
        store.conn.close()
        cls.serve(db)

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


class Correction(Served):
    """The Bank of England corrects one Governor's speech to a Deputy Governor's after it was shown."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        db = os.path.join(cls.tmp, "cbtalks.sqlite3")
        store = Store(open_store(db))
        read_recorded(store, "uk", NOW)
        cls.title = store.conn.execute("SELECT title FROM talks ORDER BY id LIMIT 1").fetchone()[0]

        def corrected(items):
            deputy = [("Sarah Breeden", "Deputy Governor")]
            return [dataclasses.replace(i, credit="Sarah Breeden", extra={**i.extra, "speakers": deputy})
                    if i.title == cls.title else i for i in items]

        read_recorded(store, "uk", NOW + timedelta(minutes=1), corrected)
        store.conn.close()
        cls.serve(db)

    def test_corrected_talk_is_no_longer_shown(self):
        talks = self.get("/api/talks?history=1&bank=uk")
        self.assertEqual(len(talks["talks"]), 7)
        self.assertNotIn(self.title, [t["title"] for t in talks["talks"]])
        self.assertEqual([s["speaker"] for s in talks["speakers"]], ["Andrew Bailey"])


class BeforeTheWorker(Served):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.serve(os.path.join(cls.tmp, "cbtalks.sqlite3"))

    def test_reader_waits_for_the_database_and_creates_nothing(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/api/talks", timeout=10)
        self.assertEqual(caught.exception.code, 503)
        caught.exception.close()
        self.assertEqual(os.listdir(self.tmp), [])


class CombinedCommand(unittest.TestCase):
    def test_page_that_cannot_start_stops_the_command_before_any_reading(self):
        taken = socket.socket()
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        handlers = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
        tmp = tempfile.mkdtemp()
        try:
            with mock.patch.object(cli, "cmd_worker", return_value=0) as worker:
                with self.assertRaises(OSError):
                    cli.main(["--data", tmp, "run", "--port", str(taken.getsockname()[1])])
            self.assertFalse(worker.called)
        finally:
            signal.signal(signal.SIGINT, handlers[0])
            signal.signal(signal.SIGTERM, handlers[1])
            taken.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
