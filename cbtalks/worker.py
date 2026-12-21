"""The polling worker: reads each route on its schedule, independent of readers.

Reads run in a small thread pool so one slow bank does not hold up the others;
every write happens on the worker's own thread, one transaction per reading.
"""
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from .adapters import ADAPTERS, Context, ShapeError
from .fetch import FetchError
from .registry_types import Office, Registry, Route
from .store import Store, parse_iso
from .timeparse import zone

log = logging.getLogger("cbtalks.worker")

RECONCILE_EVERY = timedelta(hours=24)
MAX_BACKOFF = timedelta(hours=1)
BLOCKED_RECHECK = timedelta(hours=1)


@dataclass
class Reading:
    office: Office
    route: Route
    mode: str
    started: datetime
    items: Optional[list] = None
    error: Optional[FetchError | ShapeError | Exception] = None
    headers: Optional[dict] = None


def _local_date_fn(tz: str):
    z = zone(tz)
    return lambda instant: instant.astimezone(z).date()


class Worker:
    def __init__(self, registry: Registry, store: Store, get: Callable, clock, parallel: int = 6):
        self.registry = registry
        self.store = store
        self.get = get
        self.clock = clock
        self.parallel = parallel
        self.caches: dict[str, dict] = {}
        self.started = clock.now()
        self.cycles = 0
        now = clock.now()
        routes = list(registry.routes())
        for index, (office, route) in enumerate(routes):
            # Spread first readings over the first minute; hosts are paced anyway.
            self.store.ensure_route(office, route, now + timedelta(seconds=60 * index / max(1, len(routes))))

    # ------------------------------------------------------------------ schedule
    def due(self, now: datetime) -> list[tuple[Office, Route, str]]:
        out = []
        for office, route in self.registry.routes():
            if route.adapter not in ADAPTERS:
                continue
            state = self.store.route_state(route.id)
            next_due = parse_iso(state["next_due_at"]) if state else None
            if next_due and next_due > now:
                continue
            mode = "poll"
            since = parse_iso(state["last_reconcile_at"] or state["monitor_since"]) if state else None
            if since and now - since >= RECONCILE_EVERY:
                mode = "reconcile"
            out.append((office, route, mode))
        return out

    def next_wake(self, now: datetime) -> datetime:
        dues = []
        for _, route in self.registry.routes():
            state = self.store.route_state(route.id)
            if state and state["next_due_at"]:
                dues.append(parse_iso(state["next_due_at"]))
        return min(dues) if dues else now + timedelta(seconds=30)

    # ------------------------------------------------------------------ reading
    def read(self, office: Office, route: Route, mode: str, started: datetime,
             etag: Optional[str] = None, last_modified: Optional[str] = None) -> Reading:
        """Fetch and parse one route. Runs on pool threads: touches no database."""
        ctx = Context(
            office=office, route=route, now=started, mode=mode, _get=self.get,
            etag=etag, last_modified=last_modified,
            route_cache=self.caches.setdefault(route.id, {}),
        )
        reading = Reading(office, route, mode, started)
        try:
            reading.items = ADAPTERS[route.adapter](ctx)
            reading.headers = ctx.main_headers
        except (FetchError, ShapeError) as err:
            reading.error = err
        except Exception as err:  # an adapter bug must not stop the other banks
            log.exception("adapter %s failed", route.adapter)
            reading.error = err
        return reading

    def record(self, reading: Reading) -> list[int]:
        now = self.clock.now()
        route = reading.route
        if reading.error is not None:
            err = reading.error
            if isinstance(err, FetchError) and err.kind == "not-modified":
                self.store.record_not_modified(route.id, reading.mode, reading.started, now,
                                               now + timedelta(seconds=route.interval_s))
                return []
            state = self.store.route_state(route.id)
            failures = (state["consecutive_failures"] if state else 0) + 1
            if isinstance(err, FetchError):
                kind = err.kind
            elif isinstance(err, ShapeError):
                kind = "shape"
            else:
                kind = "adapter"
            if kind == "blocked":
                delay = BLOCKED_RECHECK
            else:
                delay = min(timedelta(seconds=route.interval_s * 2 ** (failures - 1)), MAX_BACKOFF)
            if isinstance(err, FetchError) and err.retry_after:
                delay = max(delay, timedelta(seconds=err.retry_after))
            self.store.record_failure(route.id, reading.mode, reading.started, now, kind,
                                      f"{type(err).__name__}: {err}", now + delay)
            return []
        headers = reading.headers or {}
        outcome = self.store.apply_check(
            reading.office, route, reading.items or [], mode=reading.mode, started=reading.started, now=now,
            next_due=now + timedelta(seconds=route.interval_s),
            etag=headers.get("etag"), last_modified=headers.get("last-modified"),
            tz_date=_local_date_fn(route.tz),
        )
        self.store.mark_available(self.clock.now())
        return outcome.new_talks

    def run_once(self) -> list[int]:
        """Read every due route once. Returns the ids of talks created."""
        now = self.clock.now()
        due = self.due(now)
        created: list[int] = []
        if not due:
            return created
        jobs = []
        for office, route, mode in due:
            state = self.store.route_state(route.id)
            validators = (state["etag"], state["last_modified"]) if state else (None, None)
            jobs.append((office, route, mode, *validators))
        if self.parallel <= 1:
            readings = [self.read(o, r, m, now, e, lm) for o, r, m, e, lm in jobs]
        else:
            with ThreadPoolExecutor(max_workers=self.parallel) as pool:
                readings = list(pool.map(lambda j: self.read(j[0], j[1], j[2], now, j[3], j[4]), jobs))
        for reading in readings:
            created += self.record(reading)
        self.cycles += 1
        return created

    def beat(self) -> None:
        self.store.beat(os.getpid(), self.started, self.clock.now(), self.cycles)

    def run_forever(self, stop: threading.Event, max_sleep: float = 15.0) -> None:
        while not stop.is_set():
            created = self.run_once()
            if created:
                log.info("new talks: %s", created)
            self.beat()
            wait = (self.next_wake(self.clock.now()) - self.clock.now()).total_seconds()
            stop.wait(max(1.0, min(max_sleep, wait)))
