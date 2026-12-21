"""Coverage and liveness: which offices the tracker is really watching.

Each office is in one state:
  healthy     its channel was read successfully within three check intervals
  quiet       healthy, but no talk by the head has appeared for 14 days
  stale       no successful reading for more than three check intervals
  blocked     the bank refuses the tracker (HTTP 401/403/451 or robots.txt)
  unverified  no channel, its channel has never been read successfully, or no
              reading has yet shown both a talk by the head and an entry
              credibly left out (see cbtalks.verification)
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .registry_types import Registry
from .store import iso, parse_iso
from .verification import office_verdicts

OVERDUE_CYCLES = 3
QUIET_AFTER = timedelta(days=14)
# The worker writes its heartbeat after every pass, at least every 15 seconds.
WORKER_SILENT_AFTER = timedelta(seconds=90)


def _route_status(state: sqlite3.Row | None, interval_s: int, now: datetime) -> tuple[str, str]:
    if state is None or not state["last_attempt_at"]:
        return "unverified", "not read yet"
    success = parse_iso(state["last_success_at"])
    error_at = parse_iso(state["last_error_at"])
    failing = error_at is not None and (success is None or error_at > success)
    if failing and state["last_error_kind"] == "blocked":
        return "blocked", state["last_error"] or "refused"
    if success is None:
        return "unverified", state["last_error"] or "never read successfully"
    if now - success > timedelta(seconds=interval_s * OVERDUE_CYCLES):
        reason = f"last good reading {iso(success)}"
        if failing:
            reason += f"; since then: {state['last_error']}"
        return "stale", reason
    return "healthy", ""


_RANK = {"healthy": 0, "stale": 1, "blocked": 2, "unverified": 3}


def _catch_up(state: sqlite3.Row | None, route) -> dict:
    """Whether a gap between readings could be caught up on this route."""
    if state is None:
        return {"status": "not read yet"}
    if state["gap_at"] and not state["gap_closed_at"]:
        status = ("incomplete: a reading shared no entry with the one before, and only the first page is read"
                  if state["gap_kind"] == "first page only" else
                  "incomplete: a reading shared no entry with the one before; deeper listings not read since")
    elif not route.reconcile_urls:
        status = "first page only"
    elif state["reconcile_error_at"] and (not state["last_reconcile_at"]
                                          or state["reconcile_error_at"] > state["last_reconcile_at"]):
        status = "failing"
    elif state["last_reconcile_at"]:
        status = "deeper listings read"
    else:
        status = "deeper listings not read yet"
    return {
        "status": status, "gap_at": state["gap_at"], "gap_closed_at": state["gap_closed_at"],
        "last_reconcile_at": state["last_reconcile_at"], "reconcile_error": state["reconcile_error"],
        "reconcile_due_at": state["reconcile_due_at"],
    }


def health(conn: sqlite3.Connection, registry: Registry, now: datetime) -> dict:
    beat = conn.execute("SELECT * FROM heartbeat WHERE id=1").fetchone()
    beat_at = parse_iso(beat["beat_at"]) if beat else None
    worker_alive = beat_at is not None and now - beat_at <= WORKER_SILENT_AFTER
    verdicts = office_verdicts(conn)
    offices = []
    for office in registry.offices:
        routes = []
        for route in office.routes:
            state = conn.execute("SELECT * FROM route_state WHERE route_id=?", (route.id,)).fetchone()
            status, reason = _route_status(state, route.interval_s, now)
            routes.append({
                "route": route.id, "url": route.url, "status": status, "reason": reason,
                "last_success_at": state["last_success_at"] if state else None,
                "last_attempt_at": state["last_attempt_at"] if state else None,
                "next_due_at": state["next_due_at"] if state else None,
                "consecutive_failures": state["consecutive_failures"] if state else 0,
                "last_item_count": state["last_item_count"] if state else None,
                "head_example": state["head_example"] if state else None,
                "exclusion_example": state["exclusion_example"] if state else None,
                "catch_up": _catch_up(state, route),
                "note": route.note,
            })
        if routes:
            # An office is as good as its best channel.
            best = min(routes, key=lambda r: _RANK[r["status"]])
            status, reason = best["status"], best["reason"]
        else:
            status, reason = "unverified", office.gap or "no channel"
        verification = verdicts.get(office.id, "unverified")
        if status == "healthy" and verification != "verified":
            status = "unverified"
            reason = ("channel read, but no reading has yet shown both a talk by the head and an entry "
                      f"credibly left out ({verification})")
        # The day the bank dates its latest talk; when the tracker first saw a
        # talk says nothing about how recently the head spoke.
        latest = conn.execute(
            """SELECT MAX(COALESCE(published_at, published_local_date, event_date)) AS last
               FROM talks WHERE office_id=? AND withdrawn_at IS NULL""", (office.id,)).fetchone()["last"]
        if status == "healthy":
            last_day = latest[:10] if latest else None
            if last_day is None or last_day < (now - QUIET_AFTER).date().isoformat():
                status = "quiet"
                reason = (f"no talk by the {office.title} since {last_day}" if last_day
                          else "no dated talk by the head yet")
        talks = conn.execute("SELECT COUNT(*) FROM talks WHERE office_id=? AND withdrawn_at IS NULL",
                             (office.id,)).fetchone()[0]
        offices.append({
            "office": office.id, "jurisdiction": office.jurisdiction, "bank": office.bank,
            "title": office.title, "status": status, "reason": reason, "latest_talk": latest,
            "verification": verification, "unread": office.unread,
            "talks": talks, "routes": routes,
        })
    counts: dict[str, int] = {}
    for o in offices:
        counts[o["status"]] = counts.get(o["status"], 0) + 1
    return {
        "generated_at": iso(now),
        "ok": worker_alive and counts.get("stale", 0) == 0,
        "worker": {
            "alive": worker_alive,
            "last_beat_at": beat["beat_at"] if beat else None,
            "started_at": beat["started_at"] if beat else None,
            "cycles": beat["cycles"] if beat else 0,
            "pid": beat["pid"] if beat else None,
        },
        "counts": counts,
        "offices": offices,
    }
