"""How quickly the tracker shows a head's new talk after the bank publishes it.

The target: a talk can be read in the tracker within 15 minutes of the bank's
own publication time, for 95% of measured talks over a rolling 30 days. Only
talks whose first material states a publication time to the minute with a
known zone can be measured; a later version (a translation, a recording) never
supplies the clock. For the rest the report counts them and, where the listing
was read just before and just after the material appeared, reports that
bracket separately. Dates are never turned into midnights.

The lag runs from publication to the moment the reader could serve the talk;
the moment the worker first saw it is reported beside it. A talk the daily
catch-up found after a frequent check had read the same listing since its
publication was missed by the frequent check, so it counts as a failure even
when its lag looks short; one the catch-up found before any frequent check
could have seen it counts by its lag. A talk found when a source came back
after an outage counts by its real lag, which is usually long.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .models import EXACT_PRECISIONS
from .registry_types import Registry
from .store import iso, parse_iso
from .timeparse import zone
from .verification import office_verdicts

TARGET = timedelta(minutes=15)
GOAL = 0.95
WINDOW = timedelta(days=30)
MIN_EVIDENCE = 20
# A detection up to two minutes "before" publication is clock disagreement
# between the bank's server and this one; more than that means the stated
# time is not the publication time, so the talk leaves the exact metric.
SKEW = timedelta(minutes=2)


def nearest_rank(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def publication_clock(talk: sqlite3.Row) -> Optional[datetime]:
    """The exact publication instant of the material that created the talk, if stated."""
    if talk["published_at"] and talk["published_precision"] in EXACT_PRECISIONS:
        return parse_iso(talk["published_at"])
    return None


def missed_by_frequent_check(conn: sqlite3.Connection, talk: sqlite3.Row, clock: Optional[datetime],
                             zones: dict[str, ZoneInfo]) -> bool:
    """Whether a talk the catch-up found shows that the frequent check missed it.

    It does when a successful frequent check of the route that carries the
    talk started after the talk was published - after its stated time, or
    after the end of its stated date in the route's zone - and before the
    catch-up found it. A talk with neither has no such evidence.
    """
    if talk["found_by"] != "reconcile":
        return False
    first = conn.execute("SELECT route_id FROM variants WHERE talk_id=? ORDER BY first_seen_at, id LIMIT 1",
                         (talk["id"],)).fetchone()
    if first is None:
        return False
    route_id = first[0]
    if clock is not None:
        published = clock
    elif talk["published_local_date"]:
        day = date.fromisoformat(talk["published_local_date"]) + timedelta(days=1)
        published = datetime.combine(day, time(), zones.get(route_id, timezone.utc))
    else:
        return False
    return conn.execute(
        "SELECT 1 FROM checks WHERE route_id=? AND mode='poll' AND ok=1 AND started_at>=? AND started_at<? LIMIT 1",
        (route_id, iso(published), talk["first_seen_at"])).fetchone() is not None


def _bucket() -> dict:
    return {"lags": [], "detections": [], "within": 0, "late": 0, "missed_by_poll": 0, "unknown_clock": 0,
            "inconsistent": 0, "bounded": [], "talks": 0}


def _finish(bucket: dict) -> dict:
    lags = bucket.pop("lags")
    detections = bucket.pop("detections")
    bounded = bucket.pop("bounded")
    measured = len(lags)
    share = round(bucket["within"] / measured, 4) if measured else None
    if measured < MIN_EVIDENCE:
        result = "insufficient evidence"
    else:
        result = "meets goal" if share >= GOAL else "below goal"
    return {
        "talks": bucket["talks"],
        "eligible": bucket["talks"] - bucket["unknown_clock"],
        "measured": measured,
        "within_target": bucket["within"],
        "late": bucket["late"],
        "missed_by_frequent_check": bucket["missed_by_poll"],
        "share_within_target": share,
        "result": result,
        "p50_seconds": nearest_rank(lags, 50),
        "p95_seconds": nearest_rank(lags, 95),
        "detection_p50_seconds": nearest_rank(detections, 50),
        "detection_p95_seconds": nearest_rank(detections, 95),
        "unknown_clock": bucket["unknown_clock"],
        "inconsistent_clock": bucket["inconsistent"],
        "evidence": "sufficient" if measured >= MIN_EVIDENCE else "insufficient",
        "listing_brackets": {
            "talks": len(bounded),
            "p50_seconds": nearest_rank(bounded, 50),
            "p95_seconds": nearest_rank(bounded, 95),
            "within_target": sum(1 for b in bounded if b <= TARGET.total_seconds()),
        },
    }


def freshness_report(conn: sqlite3.Connection, registry: Registry, now: datetime) -> dict:
    since = now - WINDOW
    # Timed talks belong to the window by when the bank published them; talks
    # without a stated time, by when the tracker first saw them.
    candidates = conn.execute(
        """SELECT * FROM talks WHERE historical=0 AND withdrawn_at IS NULL AND (published_at>=? OR first_seen_at>=?)
           ORDER BY first_seen_at""",
        (iso(since), iso(since)),
    ).fetchall()
    talks = [t for t in candidates if since <= (publication_clock(t) or parse_iso(t["first_seen_at"])) <= now]
    verdicts = office_verdicts(conn)
    zones = {route.id: zone(route.tz) for _, route in registry.routes()}
    overall = _bucket()
    by_office: dict[str, dict] = {office.id: _bucket() for office in registry.offices}
    rows = []
    from_unverified = 0
    for talk in talks:
        bucket = by_office.setdefault(talk["office_id"], _bucket())
        available = parse_iso(talk["available_at"] or talk["first_seen_at"])
        first_seen = parse_iso(talk["first_seen_at"])
        if verdicts.get(talk["office_id"]) != "verified":
            from_unverified += 1
        clock = publication_clock(talk)
        missed = missed_by_frequent_check(conn, talk, clock, zones)
        row = {"talk_id": talk["id"], "office": talk["office_id"], "found_by": talk["found_by"],
               "published_at": iso(clock), "lag_seconds": None, "detection_seconds": None, "result": None}
        for b in (overall, bucket):
            b["talks"] += 1
            if missed:
                b["missed_by_poll"] += 1
        if talk["bound_absent_at"] and talk["bound_present_at"]:
            width = (parse_iso(talk["bound_present_at"]) - parse_iso(talk["bound_absent_at"])).total_seconds()
            overall["bounded"].append(width)
            bucket["bounded"].append(width)
        if clock is None:
            for b in (overall, bucket):
                b["unknown_clock"] += 1
            row["result"] = "unknown-clock"
            rows.append(row)
            continue
        lag = available - clock
        if first_seen - clock < -SKEW:
            for b in (overall, bucket):
                b["inconsistent"] += 1
            row["result"] = "inconsistent-clock"
            row["lag_seconds"] = lag.total_seconds()
            rows.append(row)
            continue
        seconds = max(0.0, lag.total_seconds())
        detection = max(0.0, (first_seen - clock).total_seconds())
        on_time = seconds <= TARGET.total_seconds() and not missed
        for b in (overall, bucket):
            b["lags"].append(seconds)
            b["detections"].append(detection)
            if on_time:
                b["within"] += 1
            else:
                b["late"] += 1
        row["lag_seconds"] = seconds
        row["detection_seconds"] = detection
        row["result"] = "within-target" if on_time else ("missed-by-frequent-check" if missed else "late")
        rows.append(row)

    incomplete = [
        {"route": r["route_id"], "office": r["office_id"], "since": r["gap_at"], "kind": r["gap_kind"]}
        for r in conn.execute(
            "SELECT route_id, office_id, gap_at, gap_kind FROM route_state "
            "WHERE gap_at IS NOT NULL AND gap_closed_at IS NULL AND gap_at>=? ORDER BY gap_at",
            (iso(since),),
        )
    ]
    return {
        "generated_at": iso(now),
        "window_days": WINDOW.days,
        "target_seconds": int(TARGET.total_seconds()),
        "goal_share": GOAL,
        "minimum_evidence": MIN_EVIDENCE,
        "overall": _finish(overall),
        "by_office": {o.id: {"bank": o.bank, **_finish(by_office[o.id])} for o in registry.offices},
        "offices_without_a_verified_source": [o.id for o in registry.offices if verdicts.get(o.id) != "verified"],
        "talks_from_unverified_sources": from_unverified,
        "incomplete_catch_up": incomplete,
        "talks": rows,
    }
