"""Persistent store: talks, their variants, every entry seen and source health.

All instants are stored as ISO 8601 UTC strings. The worker is the only
writer; the reader opens the file read-only.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional

from .attribution import decide
from .models import Item, Published
from .registry_types import Office, Route
from .textutil import canonical_url

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS talks(
  id INTEGER PRIMARY KEY,
  office_id TEXT NOT NULL,
  speaker TEXT NOT NULL,
  role TEXT NOT NULL,
  co_speakers TEXT NOT NULL DEFAULT '[]',
  title TEXT NOT NULL,
  language TEXT NOT NULL,
  kind TEXT NOT NULL,
  url TEXT NOT NULL,
  event_date TEXT,
  published_at TEXT,
  published_local_date TEXT,
  published_precision TEXT,
  published_provenance TEXT,
  first_seen_at TEXT NOT NULL,
  available_at TEXT,
  updated_at TEXT,
  historical INTEGER NOT NULL DEFAULT 0,
  found_by TEXT NOT NULL,
  bound_absent_at TEXT,
  bound_present_at TEXT
);
CREATE INDEX IF NOT EXISTS talks_seen ON talks(first_seen_at);
CREATE TABLE IF NOT EXISTS variants(
  id INTEGER PRIMARY KEY,
  talk_id INTEGER NOT NULL REFERENCES talks(id),
  route_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  url TEXT NOT NULL,
  canonical_url TEXT NOT NULL,
  group_key TEXT,
  title TEXT NOT NULL,
  language TEXT NOT NULL,
  variant TEXT NOT NULL,
  formats TEXT NOT NULL,
  published_at TEXT,
  published_local_date TEXT,
  published_precision TEXT,
  published_provenance TEXT,
  first_seen_at TEXT NOT NULL,
  available_at TEXT,
  last_seen_at TEXT NOT NULL,
  UNIQUE(route_id, item_key)
);
CREATE INDEX IF NOT EXISTS variants_url ON variants(canonical_url);
CREATE INDEX IF NOT EXISTS variants_group ON variants(group_key);
CREATE TABLE IF NOT EXISTS observations(
  route_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  url TEXT,
  title TEXT,
  credit TEXT,
  kind TEXT,
  outcome TEXT NOT NULL,
  reason TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  PRIMARY KEY(route_id, item_key)
);
CREATE TABLE IF NOT EXISTS route_state(
  route_id TEXT PRIMARY KEY,
  office_id TEXT NOT NULL,
  monitor_since TEXT,
  last_attempt_at TEXT,
  last_success_at TEXT,
  last_error TEXT,
  last_error_kind TEXT,
  last_error_at TEXT,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  next_due_at TEXT,
  etag TEXT,
  last_modified TEXT,
  last_item_count INTEGER,
  last_reconcile_at TEXT
);
CREATE TABLE IF NOT EXISTS checks(
  id INTEGER PRIMARY KEY,
  route_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  ok INTEGER NOT NULL,
  error_kind TEXT,
  items INTEGER,
  new_talks INTEGER,
  error TEXT
);
CREATE INDEX IF NOT EXISTS checks_route ON checks(route_id, started_at);
CREATE TABLE IF NOT EXISTS heartbeat(
  id INTEGER PRIMARY KEY CHECK (id = 1),
  pid INTEGER,
  started_at TEXT,
  beat_at TEXT,
  cycles INTEGER
);
"""


def iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.fromisoformat(value)


@dataclass
class CheckOutcome:
    items: int
    new_talks: list[int]
    accepted: int


def open_store(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def open_readonly(path: str) -> sqlite3.Connection:
    uri = "file:" + os.path.abspath(path).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _pub_cols(p: Published) -> tuple:
    return (
        iso(p.at),
        p.local_date.isoformat() if p.local_date else None,
        p.precision,
        p.provenance,
    )


class Store:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---------- route state ----------
    def route_state(self, route_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM route_state WHERE route_id=?", (route_id,)).fetchone()

    def ensure_route(self, office: Office, route: Route, first_due: datetime) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO route_state(route_id, office_id, next_due_at) VALUES(?,?,?)",
            (route.id, office.id, iso(first_due)),
        )

    def record_failure(
        self, route_id: str, mode: str, started: datetime, now: datetime, kind: str, error: str, next_due: datetime
    ) -> None:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute(
                """UPDATE route_state SET last_attempt_at=?, last_error=?, last_error_kind=?, last_error_at=?,
                   consecutive_failures=consecutive_failures+1, next_due_at=? WHERE route_id=?""",
                (iso(started), error[:500], kind, iso(now), iso(next_due), route_id),
            )
            self.conn.execute(
                "INSERT INTO checks(route_id, mode, started_at, finished_at, ok, error_kind, error) VALUES(?,?,?,?,0,?,?)",
                (route_id, mode, iso(started), iso(now), kind, error[:500]),
            )

    def record_not_modified(self, route_id: str, mode: str, started: datetime, now: datetime, next_due: datetime) -> None:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute(
                """UPDATE route_state SET last_attempt_at=?, last_success_at=?, consecutive_failures=0,
                   next_due_at=? WHERE route_id=?""",
                (iso(started), iso(now), iso(next_due), route_id),
            )
            self.conn.execute(
                "INSERT INTO checks(route_id, mode, started_at, finished_at, ok, items, new_talks, error_kind) VALUES(?,?,?,?,1,NULL,0,'not-modified')",
                (route_id, mode, iso(started), iso(now)),
            )

    # ---------- talks ----------
    def _find_talk(self, office_id: str, item: Item) -> Optional[int]:
        row = self.conn.execute(
            """SELECT v.talk_id FROM variants v JOIN talks t ON t.id=v.talk_id
               WHERE t.office_id=? AND v.canonical_url=? LIMIT 1""",
            (office_id, canonical_url(item.url)),
        ).fetchone()
        if row:
            return row[0]
        if item.talk_ref:
            row = self.conn.execute(
                """SELECT v.talk_id FROM variants v JOIN talks t ON t.id=v.talk_id
                   WHERE t.office_id=? AND v.group_key=? LIMIT 1""",
                (office_id, item.talk_ref),
            ).fetchone()
            if row:
                return row[0]
        return None

    def _is_historical(self, monitor_since: Optional[datetime], item: Item, tz_date) -> bool:
        """Entries published before monitoring began never count as detections."""
        if monitor_since is None:
            return True
        pub = item.published
        if pub.at is not None:
            return pub.at < monitor_since
        if pub.local_date is not None:
            return pub.local_date < tz_date(monitor_since)
        return False

    def apply_check(
        self,
        office: Office,
        route: Route,
        items: Iterable[Item],
        *,
        mode: str,
        started: datetime,
        now: datetime,
        next_due: datetime,
        etag: Optional[str],
        last_modified: Optional[str],
        tz_date,
    ) -> CheckOutcome:
        """Store one complete, parseable reading of a route in one transaction.

        A route's first complete reading is a baseline: everything on it is
        historical. Later readings make a new entry a fresh detection, with the
        previous complete reading as the listing's last known absence.
        """
        items = list(items)
        state = self.route_state(route.id)
        monitor_since = parse_iso(state["monitor_since"]) if state else None
        previous_success = parse_iso(state["last_success_at"]) if state else None
        baseline = monitor_since is None
        created: list[int] = []
        accepted = 0
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            for item in items:
                decision = decide(office, item)
                prior = self.conn.execute(
                    "SELECT outcome FROM observations WHERE route_id=? AND item_key=?", (route.id, item.key)
                ).fetchone()
                self.conn.execute(
                    """INSERT INTO observations(route_id, item_key, url, title, credit, kind, outcome, reason, first_seen_at, last_seen_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(route_id, item_key) DO UPDATE SET url=excluded.url, title=excluded.title,
                       credit=excluded.credit, kind=excluded.kind, outcome=excluded.outcome, reason=excluded.reason,
                       last_seen_at=excluded.last_seen_at""",
                    (route.id, item.key, item.url, item.title, item.credit, item.kind,
                     decision.outcome, decision.reason, iso(now), iso(now)),
                )
                if not decision.accepted:
                    continue
                accepted += 1
                existing = self.conn.execute(
                    "SELECT id, talk_id, title, formats FROM variants WHERE route_id=? AND item_key=?",
                    (route.id, item.key),
                ).fetchone()
                formats = ",".join(item.formats)
                if existing:
                    changed = existing["title"] != item.title or existing["formats"] != formats
                    self.conn.execute(
                        "UPDATE variants SET last_seen_at=?, title=?, formats=? WHERE id=?",
                        (iso(now), item.title, formats, existing["id"]),
                    )
                    if changed:
                        self.conn.execute("UPDATE talks SET updated_at=? WHERE id=?", (iso(now), existing["talk_id"]))
                    continue
                talk_id = self._find_talk(office.id, item)
                if talk_id is None:
                    historical = baseline or self._is_historical(monitor_since, item, tz_date)
                    # The entry was missing from the previous complete reading of
                    # this same listing, and is there now: that brackets when the
                    # listing first showed it. A reconciliation reads other pages,
                    # and an entry seen earlier under another outcome was present.
                    bounded = mode == "poll" and not historical and prior is None and previous_success is not None
                    cur = self.conn.execute(
                        """INSERT INTO talks(office_id, speaker, role, co_speakers, title, language, kind, url, event_date,
                           published_at, published_local_date, published_precision, published_provenance,
                           first_seen_at, updated_at, historical, found_by, bound_absent_at, bound_present_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (office.id, decision.speaker, decision.role, json.dumps(list(decision.co_speakers), ensure_ascii=False),
                         item.title, item.language, item.kind, item.url,
                         item.event_date.isoformat() if item.event_date else None,
                         *_pub_cols(item.published), iso(now), None, 1 if historical else 0,
                         "baseline" if baseline else mode,
                         iso(previous_success) if bounded else None, iso(now) if bounded else None),
                    )
                    talk_id = cur.lastrowid
                    created.append(talk_id)
                else:
                    self.conn.execute("UPDATE talks SET updated_at=? WHERE id=?", (iso(now), talk_id))
                self.conn.execute(
                    """INSERT INTO variants(talk_id, route_id, item_key, url, canonical_url, group_key, title, language, variant,
                       formats, published_at, published_local_date, published_precision, published_provenance,
                       first_seen_at, last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (talk_id, route.id, item.key, item.url, canonical_url(item.url), item.talk_ref, item.title,
                     item.language, item.variant, formats, *_pub_cols(item.published), iso(now), iso(now)),
                )
            self.conn.execute(
                """UPDATE route_state SET last_attempt_at=?, last_success_at=?, consecutive_failures=0,
                   next_due_at=?, etag=COALESCE(?, etag), last_modified=COALESCE(?, last_modified),
                   last_item_count=?, monitor_since=COALESCE(monitor_since, ?),
                   last_reconcile_at=CASE WHEN ?='reconcile' THEN ? ELSE last_reconcile_at END
                   WHERE route_id=?""",
                (iso(started), iso(now), iso(next_due), etag, last_modified, len(items), iso(now),
                 mode, iso(now), route.id),
            )
            self.conn.execute(
                "INSERT INTO checks(route_id, mode, started_at, finished_at, ok, items, new_talks) VALUES(?,?,?,?,1,?,?)",
                (route.id, mode, iso(started), iso(now), len(items), len(created)),
            )
        return CheckOutcome(items=len(items), new_talks=created, accepted=accepted)

    def mark_available(self, when: datetime) -> None:
        """Stamp rows the reader can now serve.

        Call right after apply_check returns: its transaction has committed, so
        every row still unstamped became readable at that commit. The worker is
        the only writer, so no other transaction's rows are stamped here.
        """
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("UPDATE talks SET available_at=? WHERE available_at IS NULL", (iso(when),))
            self.conn.execute("UPDATE variants SET available_at=? WHERE available_at IS NULL", (iso(when),))

    def beat(self, pid: int, started: datetime, now: datetime, cycles: int) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO heartbeat(id, pid, started_at, beat_at, cycles) VALUES(1,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET pid=excluded.pid, started_at=excluded.started_at,
                   beat_at=excluded.beat_at, cycles=excluded.cycles""",
                (pid, iso(started), iso(now), cycles),
            )
