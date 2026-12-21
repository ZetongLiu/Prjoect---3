"""Persistent store: talks, their versions, every entry seen and source health.

All instants are stored as ISO 8601 UTC strings. The worker is the only
writer; the reader opens the file read-only.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from .attribution import decide
from .models import Decision, Item, Published
from .registry_types import Office, Route
from .textutil import canonical_url
from .verification import CREDIBLE_EXCLUSIONS

SCHEMA_VERSION = "3"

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
  revision INTEGER NOT NULL DEFAULT 1,
  withdrawn_at TEXT,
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
  title TEXT NOT NULL,
  language TEXT NOT NULL,
  variant TEXT NOT NULL,
  kind TEXT NOT NULL,
  formats TEXT NOT NULL,
  speaker TEXT NOT NULL,
  role TEXT NOT NULL,
  co_speakers TEXT NOT NULL DEFAULT '[]',
  event_date TEXT,
  published_at TEXT,
  published_local_date TEXT,
  published_precision TEXT,
  published_provenance TEXT,
  first_seen_at TEXT NOT NULL,
  available_at TEXT,
  last_seen_at TEXT NOT NULL,
  withdrawn_at TEXT,
  UNIQUE(route_id, item_key)
);
CREATE INDEX IF NOT EXISTS variants_talk ON variants(talk_id);
CREATE TABLE IF NOT EXISTS talk_refs(
  office_id TEXT NOT NULL,
  ref TEXT NOT NULL,
  talk_id INTEGER NOT NULL REFERENCES talks(id),
  PRIMARY KEY(office_id, ref)
);
CREATE INDEX IF NOT EXISTS talk_refs_talk ON talk_refs(talk_id);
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
  last_keys TEXT,
  open_items INTEGER NOT NULL DEFAULT 0,
  reconcile_since TEXT,
  reconcile_attempt_at TEXT,
  last_reconcile_at TEXT,
  reconcile_error TEXT,
  reconcile_error_kind TEXT,
  reconcile_error_at TEXT,
  reconcile_failures INTEGER NOT NULL DEFAULT 0,
  reconcile_due_at TEXT,
  gap_at TEXT,
  gap_kind TEXT,
  gap_keys TEXT,
  gap_closed_at TEXT,
  head_example TEXT,
  head_example_at TEXT,
  exclusion_example TEXT,
  exclusion_example_at TEXT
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

# Outcomes that can change while the listing stays the same: a detail page is
# read or changes, or the registry learns a name. An entry waiting for its
# material holds the listing open only when its adapter reads a page again for
# it (extra "recheck"); a scheduled stream nothing can confirm, or an entry
# listed with no material, changes only with the listing.
OPEN_OUTCOMES = frozenset({"pending", "ambiguous"})
# Outcomes that only wait for more material and say nothing against a talk
# already shown, so they never withdraw it.
WAITING_OUTCOMES = frozenset({"pending", "upcoming"})
# The outcome of an entry whose material did not exist yet when it was seen.
NO_MATERIAL = "upcoming"
_NOTICE_ONLY = Published(provenance="listed before its material appeared; the listing's date is the notice's")


def iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _iso_ceil(dt: datetime) -> str:
    """Whole seconds rounded up, so a row is never stamped readable before it was."""
    return iso(dt + timedelta(microseconds=(1_000_000 - dt.microsecond) % 1_000_000))


@dataclass
class CheckOutcome:
    items: int
    new_talks: list[int]
    accepted: int


def open_store(path: str) -> sqlite3.Connection:
    """Open the worker's database, creating it when the file is new.

    A file written by another version, including the first one, which kept no
    schema version, is refused before anything in it is changed.
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone() if "meta" in tables else None
    if tables and (found is None or found[0] != SCHEMA_VERSION):
        conn.close()
        written = f"schema {found[0]}" if found else "no schema version"
        raise RuntimeError(f"{path} was written by another version of cbtalks ({written}); "
                           f"start a new database file")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    if not tables:
        conn.execute("INSERT INTO meta(key, value) VALUES('schema', ?)", (SCHEMA_VERSION,))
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


def _refs(item: Item) -> list[str]:
    """Every address or id the source gives for this entry's talk."""
    refs = [canonical_url(item.url)] if item.url else []
    if item.talk_ref:
        refs.append(item.talk_ref)
    refs += [r for r in item.refs if r]
    return list(dict.fromkeys(refs))


def _visible(decision: Decision, item: Item) -> dict:
    return {
        "title": item.title, "url": item.url, "language": item.language, "kind": item.kind,
        "speaker": decision.speaker, "role": decision.role,
        "co_speakers": json.dumps(list(decision.co_speakers), ensure_ascii=False),
        "event_date": item.event_date.isoformat() if item.event_date else None,
        "formats": ",".join(item.formats),
    }


class Store:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---------- route state ----------
    def route_state(self, route_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM route_state WHERE route_id=?", (route_id,)).fetchone()

    def ensure_route(self, office: Office, route: Route, first_due: datetime) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO route_state(route_id, office_id, next_due_at, reconcile_due_at) VALUES(?,?,?,?)",
            (route.id, office.id, iso(first_due), iso(first_due) if route.reconcile_urls else None),
        )

    def record_failure(
        self, route_id: str, mode: str, started: datetime, now: datetime, kind: str, error: str, next_due: datetime
    ) -> None:
        """A reading that failed. A failed catch-up leaves the main listing's state alone."""
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if mode == "reconcile":
                self.conn.execute(
                    """UPDATE route_state SET reconcile_attempt_at=?, reconcile_error=?, reconcile_error_kind=?,
                       reconcile_error_at=?, reconcile_failures=reconcile_failures+1, reconcile_due_at=?
                       WHERE route_id=?""",
                    (iso(started), error[:500], kind, iso(now), iso(next_due), route_id),
                )
            else:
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
    def _join(self, office_id: str, item: Item, talk_id: Optional[int] = None) -> tuple[Optional[int], list[int]]:
        """The talk this entry belongs to, and the talks merged into it.

        An entry can link talks that arrived apart, as a speech summary that
        links its full text does when both are already stored. They become
        the one talk detected first, which keeps its first detection and
        publication clock; the others' versions and references move to it.
        """
        refs = _refs(item)
        ids = {talk_id} if talk_id is not None else set()
        if refs:
            marks = ",".join("?" * len(refs))
            ids.update(r[0] for r in self.conn.execute(
                f"SELECT DISTINCT talk_id FROM talk_refs WHERE office_id=? AND ref IN ({marks})", (office_id, *refs)))
        if not ids:
            return None, []
        keep, *merged = [r[0] for r in self.conn.execute(
            f"SELECT id FROM talks WHERE id IN ({','.join('?' * len(ids))}) ORDER BY first_seen_at, id", tuple(ids))]
        for other in merged:
            self.conn.execute("UPDATE variants SET talk_id=? WHERE talk_id=?", (keep, other))
            self.conn.execute("UPDATE talk_refs SET talk_id=? WHERE talk_id=?", (keep, other))
            self.conn.execute("DELETE FROM talks WHERE id=?", (other,))
        for ref in refs:
            self.conn.execute("INSERT OR IGNORE INTO talk_refs(office_id, ref, talk_id) VALUES(?,?,?)",
                              (office_id, ref, keep))
        return keep, merged

    def _refresh(self, talk_id: int, stamp: str) -> None:
        """Show the talk through its preferred live version, and count the change.

        The version the bank marks as the original is preferred, then the one
        seen first; the bank's summary of a talk is shown only while nothing
        else of it is live. First detection and the publication clock stay with the
        material that created the talk; a talk with no live version left is
        withdrawn.
        """
        live = self.conn.execute(
            """SELECT * FROM variants WHERE talk_id=? AND withdrawn_at IS NULL
               ORDER BY variant='original' DESC, variant='summary', first_seen_at, id""",
            (talk_id,),
        ).fetchall()
        if not live:
            self.conn.execute(
                "UPDATE talks SET withdrawn_at=COALESCE(withdrawn_at, ?), revision=revision+1, updated_at=? WHERE id=?",
                (stamp, stamp, talk_id),
            )
            return
        shown = live[0]
        event = next((v["event_date"] for v in live if v["event_date"]), None)
        self.conn.execute(
            """UPDATE talks SET title=?, url=?, language=?, kind=?, speaker=?, role=?, co_speakers=?,
               event_date=?, withdrawn_at=NULL, revision=revision+1, updated_at=? WHERE id=?""",
            (shown["title"], shown["url"], shown["language"], shown["kind"], shown["speaker"], shown["role"],
             shown["co_speakers"], event, stamp, talk_id),
        )

    def _is_historical(self, since: Optional[datetime], item: Item, tz_date) -> bool:
        """Entries published before monitoring began never count as detections."""
        if since is None:
            return True
        pub = item.published
        if pub.at is not None:
            return pub.at < since
        if pub.local_date is not None:
            return pub.local_date < tz_date(since)
        return False

    def apply_check(
        self,
        office: Office,
        route: Route,
        items: Iterable[Item],
        *,
        mode: str,
        started: datetime,
        observed: datetime,
        clock: Callable[[], datetime],
        next_due: datetime,
        etag: Optional[str],
        last_modified: Optional[str],
        tz_date,
    ) -> CheckOutcome:
        """Store one complete, parseable reading of a route in one transaction.

        mode is poll (the main listing) or reconcile (the deeper listings, a
        catch-up). Each listing's first complete reading is a baseline:
        everything on it is historical. Later readings make a new entry a fresh
        detection, with the previous complete reading of the main listing as
        its last known absence.

        observed is when the reading saw its entries: their first detection.
        Rows become readable when this transaction commits, so they are
        stamped available from clock() read after the write lock is held and
        every row is written, never from a time taken before.
        """
        items = list(items)
        poll = mode == "poll"
        seen = iso(observed)
        created: list[int] = []
        touched: set[int] = set()
        fresh_variants: list[int] = []
        accepted = 0
        head_example = exclusion_example = None
        open_items = 0
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            state = self.route_state(route.id)
            since = parse_iso(state[("monitor_since" if poll else "reconcile_since")]) if state else None
            previous = parse_iso(state[("last_success_at" if poll else "last_reconcile_at")]) if state else None
            baseline = since is None
            # Publication before monitoring began makes an entry historical on any listing.
            monitor_since = parse_iso(state["monitor_since"]) if state else None
            pub_since = monitor_since or since
            for item in items:
                decision = decide(office, item)
                if decision.outcome in OPEN_OUTCOMES or (decision.outcome == NO_MATERIAL and item.extra.get("recheck")):
                    open_items += 1
                if decision.accepted and head_example is None:
                    head_example = f"{item.title} ({item.url})"
                if decision.outcome in CREDIBLE_EXCLUSIONS and exclusion_example is None:
                    exclusion_example = f"{decision.outcome}: {item.title} — {decision.reason}"
                prior = self.conn.execute(
                    "SELECT outcome, first_seen_at FROM observations WHERE route_id=? AND item_key=?",
                    (route.id, item.key),
                ).fetchone()
                self.conn.execute(
                    """INSERT INTO observations(route_id, item_key, url, title, credit, kind, outcome, reason, first_seen_at, last_seen_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(route_id, item_key) DO UPDATE SET url=excluded.url, title=excluded.title,
                       credit=excluded.credit, kind=excluded.kind, outcome=excluded.outcome, reason=excluded.reason,
                       last_seen_at=excluded.last_seen_at""",
                    (route.id, item.key, item.url, item.title, item.credit, item.kind,
                     decision.outcome, decision.reason, seen, seen),
                )
                existing = self.conn.execute(
                    "SELECT * FROM variants WHERE route_id=? AND item_key=?", (route.id, item.key)
                ).fetchone()
                if not decision.accepted:
                    # A shown entry the bank has changed so that it no longer
                    # qualifies is withdrawn; one only waiting for material is not.
                    if existing and existing["withdrawn_at"] is None and decision.outcome not in WAITING_OUTCOMES:
                        self.conn.execute("UPDATE variants SET withdrawn_at=?, last_seen_at=? WHERE id=?",
                                          (seen, seen, existing["id"]))
                        touched.add(existing["talk_id"])
                    continue
                accepted += 1
                shown = _visible(decision, item)
                if existing:
                    changed = existing["withdrawn_at"] is not None or any(
                        existing[k] != v for k, v in shown.items())
                    self.conn.execute(
                        """UPDATE variants SET title=?, url=?, canonical_url=?, language=?, kind=?, speaker=?, role=?,
                           co_speakers=?, event_date=?, formats=?, last_seen_at=?, withdrawn_at=NULL WHERE id=?""",
                        (shown["title"], shown["url"], canonical_url(item.url), shown["language"], shown["kind"],
                         shown["speaker"], shown["role"], shown["co_speakers"], shown["event_date"],
                         shown["formats"], seen, existing["id"]),
                    )
                    talk_id, merged = self._join(office.id, item, existing["talk_id"])
                    touched.difference_update(merged)
                    created = [t for t in created if t not in merged]
                    if changed or merged:
                        touched.add(talk_id)
                    continue
                talk_id, merged = self._join(office.id, item)
                touched.difference_update(merged)
                created = [t for t in created if t not in merged]
                if talk_id is None:
                    # Listed before its material appeared (a notice, a stream
                    # not known to have played, a page without remarks yet):
                    # the date the listing gives is the notice's, so the entry
                    # is judged by when its material came - now - and has no
                    # publication clock of its own.
                    waited = prior is not None and prior["outcome"] == NO_MATERIAL
                    historical = baseline or (not waited and (
                        self._is_historical(pub_since, item, tz_date)
                        # Listed by the baseline with its material already
                        # there, only not yet decided.
                        or (prior is not None and parse_iso(prior["first_seen_at"]) <= since)))
                    # The material was missing from the previous complete reading
                    # of the main listing and is there now: that brackets when
                    # it first became available. A catch-up reads other pages.
                    bounded = (poll and not historical and previous is not None
                               and (prior is None or prior["outcome"] in WAITING_OUTCOMES))
                    cur = self.conn.execute(
                        """INSERT INTO talks(office_id, speaker, role, co_speakers, title, language, kind, url, event_date,
                           published_at, published_local_date, published_precision, published_provenance,
                           first_seen_at, historical, found_by, bound_absent_at, bound_present_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (office.id, shown["speaker"], shown["role"], shown["co_speakers"],
                         item.title, item.language, item.kind, item.url, shown["event_date"],
                         *_pub_cols(_NOTICE_ONLY if waited else item.published), seen, 1 if historical else 0,
                         "baseline" if baseline else mode,
                         iso(previous) if bounded else None, seen if bounded else None),
                    )
                    talk_id = cur.lastrowid
                    created.append(talk_id)
                    self._join(office.id, item, talk_id)
                touched.add(talk_id)
                cur = self.conn.execute(
                    """INSERT INTO variants(talk_id, route_id, item_key, url, canonical_url, title, language, variant,
                       kind, formats, speaker, role, co_speakers, event_date, published_at, published_local_date,
                       published_precision, published_provenance, first_seen_at, last_seen_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (talk_id, route.id, item.key, item.url, canonical_url(item.url), item.title, item.language,
                     item.variant, item.kind, shown["formats"], shown["speaker"], shown["role"], shown["co_speakers"],
                     shown["event_date"], *_pub_cols(item.published), seen, seen),
                )
                fresh_variants.append(cur.lastrowid)
            # Every row of this reading is written and the lock is held, so the
            # clock now reads when they can first be read, short of the commit.
            ready = _iso_ceil(clock())
            for talk_id in sorted(touched):
                self._refresh(talk_id, ready)
            if created:
                # A talk is created at revision 1; the refresh above counted it once.
                self.conn.execute(f"UPDATE talks SET revision=1, available_at=? WHERE id IN ({','.join('?' * len(created))})",
                                  (ready, *created))
            if fresh_variants:
                self.conn.execute(
                    f"UPDATE variants SET available_at=? WHERE id IN ({','.join('?' * len(fresh_variants))})",
                    (ready, *fresh_variants))
            self._update_route(route, state, poll, items, started, observed, next_due, etag, last_modified,
                               open_items, head_example, exclusion_example)
            self.conn.execute(
                "INSERT INTO checks(route_id, mode, started_at, finished_at, ok, items, new_talks) VALUES(?,?,?,?,1,?,?)",
                (route.id, mode, iso(started), seen, len(items), len(created)),
            )
        return CheckOutcome(items=len(items), new_talks=created, accepted=accepted)

    def _update_route(self, route: Route, state, poll: bool, items: list[Item], started: datetime, now: datetime,
                      next_due: datetime, etag, last_modified, open_items: int, head_example, exclusion_example):
        stamp = iso(now)
        keys = sorted({i.key for i in items})
        if poll:
            before = json.loads(state["last_keys"]) if state and state["last_keys"] else []
            gap = bool(before) and not set(before).intersection(keys)
            self.conn.execute(
                """UPDATE route_state SET last_attempt_at=?, last_success_at=?, consecutive_failures=0,
                   next_due_at=?, etag=?, last_modified=?, last_item_count=?, last_keys=?, open_items=?,
                   monitor_since=COALESCE(monitor_since, ?) WHERE route_id=?""",
                (iso(started), stamp, iso(next_due), etag, last_modified, len(items),
                 json.dumps(keys, ensure_ascii=False), open_items, stamp, route.id),
            )
            if gap:
                # Nothing on this reading was on the one before, so entries may
                # have come and gone in between. Deeper listings are read at
                # once to catch up; without them the gap stays reported. The
                # entries from before the gap are kept to recognise a catch-up
                # that reaches back to them.
                self.conn.execute(
                    """UPDATE route_state SET gap_at=?, gap_kind=?, gap_keys=?, gap_closed_at=NULL,
                       reconcile_due_at=CASE WHEN ? THEN ? ELSE reconcile_due_at END WHERE route_id=?""",
                    (stamp, "no overlap" if route.reconcile_urls else "first page only",
                     json.dumps(before, ensure_ascii=False), 1 if route.reconcile_urls else 0, stamp, route.id),
                )
        else:
            # A catch-up closes a gap only when it started after the gap and
            # its deeper listings reach an entry from before it; one that reads
            # only newer entries leaves the gap open.
            reached = bool(state and state["gap_at"] and not state["gap_closed_at"]
                           and parse_iso(state["gap_at"]) <= started
                           and set(json.loads(state["gap_keys"] or "[]")).intersection(keys))
            self.conn.execute(
                """UPDATE route_state SET reconcile_attempt_at=?, last_reconcile_at=?, reconcile_failures=0,
                   reconcile_error=NULL, reconcile_error_kind=NULL, reconcile_error_at=NULL, reconcile_due_at=?,
                   reconcile_since=COALESCE(reconcile_since, ?),
                   gap_closed_at=CASE WHEN ? THEN ? ELSE gap_closed_at END
                   WHERE route_id=?""",
                (iso(started), stamp, iso(next_due), stamp, 1 if reached else 0, stamp, route.id),
            )
        if head_example:
            self.conn.execute("UPDATE route_state SET head_example=?, head_example_at=? WHERE route_id=?",
                              (head_example[:300], stamp, route.id))
        if exclusion_example:
            self.conn.execute("UPDATE route_state SET exclusion_example=?, exclusion_example_at=? WHERE route_id=?",
                              (exclusion_example[:300], stamp, route.id))

    def beat(self, pid: int, started: datetime, now: datetime, cycles: int) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO heartbeat(id, pid, started_at, beat_at, cycles) VALUES(1,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET pid=excluded.pid, started_at=excluded.started_at,
                   beat_at=excluded.beat_at, cycles=excluded.cycles""",
                (pid, iso(started), iso(now), cycles),
            )
