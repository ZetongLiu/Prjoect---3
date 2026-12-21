"""How quickly the tracker shows a head's new talk after the bank publishes it.

The target: a talk shows in the tracker within 15 minutes of the bank's own
publication time. Only talks whose source states a publication time to the
minute with a known zone can be measured against it; for the rest the
report counts them and, where the listing was read just before and just after
the entry appeared, reports that bracket separately. Dates are never turned
into midnights.

A talk found by the daily reconciliation was missed by the frequent check,
so it counts as a failure even when its measured lag looks short. A talk
found when a source came back after an outage counts by its real lag, which
is usually long.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from .models import EXACT_PRECISIONS
from .registry_types import Registry
from .store import iso, parse_iso

TARGET = timedelta(minutes=15)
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


def publication_clock(talk: sqlite3.Row, variants: list[sqlite3.Row]) -> tuple[Optional[datetime], str]:
    """The upstream publication instant a talk is measured from.

    The earliest exact time among its variants that is not after the talk's
    first detection (a translation published later does not move the clock);
    failing that, the first variant's own value.
    """
    first_seen = parse_iso(talk["first_seen_at"])
    exact = [parse_iso(v["published_at"]) for v in variants
             if v["published_at"] and v["published_precision"] in EXACT_PRECISIONS]
    usable = [t for t in exact if t <= first_seen + SKEW]
    if usable:
        return min(usable), "earliest exact variant time"
    if talk["published_at"] and talk["published_precision"] in EXACT_PRECISIONS:
        return parse_iso(talk["published_at"]), "first variant's time"
    return None, "no exact time"


def _bucket() -> dict:
    return {"lags": [], "within": 0, "late": 0, "missed_by_poll": 0, "unknown_clock": 0,
            "inconsistent": 0, "bounded": [], "talks": 0}


def _finish(bucket: dict) -> dict:
    lags = bucket.pop("lags")
    bounded = bucket.pop("bounded")
    measured = len(lags)
    return {
        "talks": bucket["talks"],
        "measured": measured,
        "within_target": bucket["within"],
        "late": bucket["late"],
        "missed_by_frequent_check": bucket["missed_by_poll"],
        "share_within_target": round(bucket["within"] / measured, 4) if measured else None,
        "p50_seconds": nearest_rank(lags, 50),
        "p95_seconds": nearest_rank(lags, 95),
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
    talks = conn.execute(
        "SELECT * FROM talks WHERE historical=0 AND first_seen_at>=? AND first_seen_at<=? ORDER BY first_seen_at",
        (iso(since), iso(now)),
    ).fetchall()
    overall = _bucket()
    by_office: dict[str, dict] = {}
    rows = []
    for talk in talks:
        variants = conn.execute(
            "SELECT * FROM variants WHERE talk_id=? ORDER BY first_seen_at, id", (talk["id"],)
        ).fetchall()
        bucket = by_office.setdefault(talk["office_id"], _bucket())
        first_seen = parse_iso(talk["first_seen_at"])
        missed = talk["found_by"] == "reconcile"
        clock, basis = publication_clock(talk, variants)
        row = {"talk_id": talk["id"], "office": talk["office_id"], "found_by": talk["found_by"],
               "clock_basis": basis, "lag_seconds": None, "result": None}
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
        lag = first_seen - clock
        if lag < -SKEW:
            for b in (overall, bucket):
                b["inconsistent"] += 1
            row["result"] = "inconsistent-clock"
            row["lag_seconds"] = lag.total_seconds()
            rows.append(row)
            continue
        seconds = max(0.0, lag.total_seconds())
        on_time = seconds <= TARGET.total_seconds() and not missed
        for b in (overall, bucket):
            b["lags"].append(seconds)
            if on_time:
                b["within"] += 1
            else:
                b["late"] += 1
        row["lag_seconds"] = seconds
        row["result"] = "within-target" if on_time else ("missed-by-frequent-check" if missed else "late")
        rows.append(row)

    unverified = []
    for office in registry.offices:
        states = [conn.execute("SELECT last_success_at FROM route_state WHERE route_id=?", (r.id,)).fetchone()
                  for r in office.routes]
        if not any(s and s["last_success_at"] for s in states):
            unverified.append(office.id)

    return {
        "generated_at": iso(now),
        "window_days": WINDOW.days,
        "target_seconds": int(TARGET.total_seconds()),
        "minimum_evidence": MIN_EVIDENCE,
        "overall": _finish(overall),
        "by_office": {office_id: _finish(b) for office_id, b in sorted(by_office.items())},
        "offices_without_a_verified_source": unverified,
        "talks": rows,
    }
