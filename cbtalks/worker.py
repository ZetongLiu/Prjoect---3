"""The polling worker: reads each route on its schedule, independent of readers.

Reads run in a pool that lives as long as the worker, so a slow bank holds up
only itself: each reading is recorded when it finishes, with its own times,
while the schedule and the heartbeat carry on. Every write happens on the
worker's own thread, one transaction per reading.
"""
from __future__ import annotations

import logging
import math
import os
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from .adapters import ADAPTERS, Context, ShapeError
from .adapters.base import DETAIL_KEEP
from .fetch import FetchError
from .registry_types import Office, Registry, Route
from .store import Store, parse_iso
from .timeparse import zone

log = logging.getLogger("cbtalks.worker")

RECONCILE_EVERY = timedelta(hours=24)
MAX_BACKOFF = timedelta(hours=1)
BLOCKED_RECHECK = timedelta(hours=1)
# A server's Retry-After is honoured up to this long.
MAX_RETRY_AFTER = timedelta(hours=24)
# Beyond this many doublings the backoff is at its ceiling anyway; capping the
# exponent keeps the arithmetic small however long a source stays down.
_MAX_DOUBLINGS = 16


@dataclass
class Reading:
    office: Office
    route: Route
    mode: str
    started: datetime
    observed: Optional[datetime] = None  # when the reading finished seeing its entries
    items: Optional[list] = None
    error: Optional[FetchError | ShapeError | Exception] = None
    headers: Optional[dict] = None


def _local_date_fn(tz: str):
    z = zone(tz)
    return lambda instant: instant.astimezone(z).date()


def backoff(interval_s: int, failures: int, retry_after: Optional[float] = None, blocked: bool = False) -> timedelta:
    """Wait before the next attempt after failures consecutive failures."""
    if blocked:
        delay = BLOCKED_RECHECK
    else:
        doublings = min(max(failures - 1, 0), _MAX_DOUBLINGS)
        delay = min(timedelta(seconds=interval_s * 2 ** doublings), MAX_BACKOFF)
    if retry_after is not None and not math.isnan(retry_after):
        # Bounded as a number first: a header of many digits reads as infinity.
        seconds = min(max(retry_after, 0.0), MAX_RETRY_AFTER.total_seconds())
        delay = max(delay, timedelta(seconds=seconds))
    return delay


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
        self.pool: Optional[ThreadPoolExecutor] = None
        self.in_flight: dict[Future, tuple[str, str]] = {}
        now = clock.now()
        routes = list(registry.routes())
        for index, (office, route) in enumerate(routes):
            # Spread first readings over the first minute; hosts are paced anyway.
            self.store.ensure_route(office, route, now + timedelta(seconds=60 * index / max(1, len(routes))))

    # ------------------------------------------------------------------ schedule
    def due(self, now: datetime) -> list[tuple[Office, Route, str]]:
        """Readings due now, at most one per route: its poll first, then its catch-up."""
        busy = {route_id for route_id, _ in self.in_flight.values()}
        out = []
        for office, route in self.registry.routes():
            if route.adapter not in ADAPTERS or route.id in busy:
                continue
            state = self.store.route_state(route.id)
            if state is None:
                continue
            poll_due = parse_iso(state["next_due_at"])
            if poll_due is None or poll_due <= now:
                out.append((office, route, "poll"))
                continue
            catch_up = parse_iso(state["reconcile_due_at"])
            if route.reconcile_urls and catch_up is not None and catch_up <= now:
                out.append((office, route, "reconcile"))
        return out

    def next_wake(self, now: datetime) -> datetime:
        dues = []
        for _, route in self.registry.routes():
            state = self.store.route_state(route.id)
            for column in ("next_due_at", "reconcile_due_at"):
                if state and state[column]:
                    dues.append(parse_iso(state[column]))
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
            reading.observed = self.clock.now()
        except (FetchError, ShapeError) as err:
            reading.error = err
        except Exception as err:  # an adapter bug must not stop the other banks
            log.exception("adapter %s failed", route.adapter)
            reading.error = err
        return reading

    def _job(self, office: Office, route: Route, mode: str, now: datetime) -> tuple:
        state = self.store.route_state(route.id)
        # A listing whose entries can change without the page changing (a
        # detail page not read yet, a credit the registry may learn) is read in
        # full, never as "not modified"; so is one this process has not read in
        # full for a day, which reads its settled detail pages again.
        listed = self.caches.get(route.id, {}).get("listing_read_at")
        conditional = (mode == "poll" and state is not None and not state["open_items"]
                       and listed is not None and now - listed < DETAIL_KEEP)
        etag = state["etag"] if conditional else None
        last_modified = state["last_modified"] if conditional else None
        return office, route, mode, now, etag, last_modified

    def record(self, reading: Reading) -> list[int]:
        now = self.clock.now()
        route = reading.route
        catch_up = reading.mode == "reconcile"
        if reading.error is not None:
            err = reading.error
            if isinstance(err, FetchError) and err.kind == "not-modified":
                self.store.record_not_modified(route.id, reading.mode, reading.started, now,
                                               now + timedelta(seconds=route.interval_s))
                return []
            state = self.store.route_state(route.id)
            failures = (state["reconcile_failures" if catch_up else "consecutive_failures"] if state else 0) + 1
            if isinstance(err, FetchError):
                kind = err.kind
            elif isinstance(err, ShapeError):
                kind = "shape"
            else:
                kind = "adapter"
            delay = backoff(route.interval_s, failures, getattr(err, "retry_after", None), kind == "blocked")
            self.store.record_failure(route.id, reading.mode, reading.started, now, kind,
                                      f"{type(err).__name__}: {err}", now + delay)
            return []
        headers = reading.headers or {}
        outcome = self.store.apply_check(
            reading.office, route, reading.items or [], mode=reading.mode, started=reading.started,
            observed=reading.observed or now, clock=self.clock.now,
            next_due=now + (RECONCILE_EVERY if catch_up else timedelta(seconds=route.interval_s)),
            etag=headers.get("etag"), last_modified=headers.get("last-modified"),
            tz_date=_local_date_fn(route.tz),
        )
        return outcome.new_talks

    def run_once(self) -> list[int]:
        """Read every due route once, one after another. Returns the ids of talks created."""
        created: list[int] = []
        for office, route, mode in self.due(self.clock.now()):
            created += self.record(self.read(*self._job(office, route, mode, self.clock.now())))
        self.cycles += 1
        return created

    def step(self, timeout: float) -> list[int]:
        """Start due readings in the pool, then record those finished within timeout seconds."""
        if self.pool is None:
            self.pool = ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix="cbtalks-read")
        for office, route, mode in self.due(self.clock.now()):
            future = self.pool.submit(self.read, *self._job(office, route, mode, self.clock.now()))
            self.in_flight[future] = (route.id, mode)
        created: list[int] = []
        if self.in_flight:
            done, _ = wait(list(self.in_flight), timeout=timeout, return_when=FIRST_COMPLETED)
            for future in done:
                self.in_flight.pop(future)
                created += self.record(future.result())
        self.cycles += 1
        return created

    def beat(self) -> None:
        self.store.beat(os.getpid(), self.started, self.clock.now(), self.cycles)

    def run_forever(self, stop: threading.Event, max_sleep: float = 15.0) -> None:
        try:
            while not stop.is_set():
                if self.parallel <= 1:
                    created = self.run_once()
                else:
                    wake = (self.next_wake(self.clock.now()) - self.clock.now()).total_seconds()
                    created = self.step(max(1.0, min(max_sleep, wake)))
                if created:
                    log.info("new talks: %s", created)
                self.beat()
                if self.parallel <= 1 or not self.in_flight:
                    wake = (self.next_wake(self.clock.now()) - self.clock.now()).total_seconds()
                    stop.wait(max(1.0, min(max_sleep, wake)))
        finally:
            if self.pool is not None:
                self.pool.shutdown(wait=False, cancel_futures=True)
