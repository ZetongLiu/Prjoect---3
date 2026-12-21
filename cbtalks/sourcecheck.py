"""Live check of every office's official channels, main and deeper listings.

An office counts as covered only when its channels answer in the expected
shape and show both a real entry credited to the head in office and an entry
credibly left out (see cbtalks.verification).
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Optional

from .adapters import ADAPTERS, Context, ShapeError
from .attribution import decide
from .fetch import FetchError
from .registry_types import Registry
from .verification import CREDIBLE_EXCLUSIONS, verdict


@dataclass
class OfficeCheck:
    office: str
    jurisdiction: str
    bank: str
    status: str  # covered | head only | exclusion only | unverified | blocked | failed | not-integrated
    detail: str = ""
    routes: list[str] = field(default_factory=list)
    entries: int = 0
    outcomes: dict = field(default_factory=dict)
    precision: dict = field(default_factory=dict)
    head_example: Optional[dict] = None
    excluded_example: Optional[dict] = None


def _example(item, decision) -> dict:
    pub = item.published
    return {
        "title": item.title[:160],
        "url": item.url,
        "credit": item.credit[:160],
        "kind": item.kind,
        "outcome": decision.outcome,
        "reason": decision.reason[:200],
        "published": pub.at.isoformat() if pub.at else (pub.local_date.isoformat() if pub.local_date else None),
        "precision": pub.precision,
        "event_date": item.event_date.isoformat() if item.event_date else None,
    }


def check_sources(registry: Registry, get, clock, only: Optional[list[str]] = None) -> list[OfficeCheck]:
    results = []
    for office in registry.offices:
        if only and office.id not in only:
            continue
        result = OfficeCheck(office.id, office.jurisdiction, office.bank, status="not-integrated",
                             detail=office.gap or "no route")
        routes = [r for r in office.routes if r.adapter in ADAPTERS]
        if not routes:
            if office.routes:
                result.detail = "route has no adapter yet"
            results.append(result)
            continue
        outcomes: Counter = Counter()
        precision: Counter = Counter()
        errors = []
        for route in routes:
            ctx = Context(office=office, route=route, now=clock.now(), mode="check", _get=get)
            result.routes.extend(ctx.listing_urls())
            try:
                items = ADAPTERS[route.adapter](ctx)
            except FetchError as err:
                errors.append((err.kind, f"{route.url}: {err}"))
                continue
            except ShapeError as err:
                errors.append(("shape", f"{route.url}: {err}"))
                continue
            except Exception as err:
                errors.append(("adapter", f"{route.url}: {type(err).__name__}: {err}"))
                continue
            # A check reads the main and the deeper listings, which repeat entries.
            seen: set[str] = set()
            for item in items:
                if item.key in seen:
                    continue
                seen.add(item.key)
                decision = decide(office, item)
                outcomes[decision.outcome] += 1
                precision[item.published.precision or "unknown"] += 1
                if decision.accepted and result.head_example is None:
                    result.head_example = _example(item, decision)
                if result.excluded_example is None and decision.outcome in CREDIBLE_EXCLUSIONS:
                    result.excluded_example = _example(item, decision)
                result.entries += 1
        result.outcomes = dict(outcomes)
        result.precision = dict(precision)
        if result.entries == 0 and errors:
            kinds = {k for k, _ in errors}
            result.status = "blocked" if kinds == {"blocked"} else "failed"
            result.detail = "; ".join(m for _, m in errors)
        else:
            found = verdict(result.head_example, result.excluded_example)
            result.status = "covered" if found == "verified" else found
            missing = {"head only": "no entry credibly left out",
                       "exclusion only": "no entry credited to the head in office",
                       "unverified": "neither an entry credited to the head nor one credibly left out"}
            notes = ([f"channel read, but {missing[found]}"] if found in missing else []) + [m for _, m in errors]
            result.detail = "; ".join(notes)
        results.append(result)
    return results


def render(results: list[OfficeCheck]) -> str:
    lines = []
    covered = sum(1 for r in results if r.status == "covered")
    lines.append(f"Live-verified offices: {covered} of {len(results)}")
    lines.append("")
    for r in results:
        lines.append(f"[{r.status}] {r.jurisdiction} - {r.bank}: {r.entries} entries {r.outcomes}")
        lines.extend(f"    read: {url}" for url in r.routes)
        if r.detail:
            lines.append(f"    note: {r.detail}")
        if r.head_example:
            e = r.head_example
            lines.append(f"    head: {e['title']} | {e['credit']} | published {e['published']} ({e['precision']}) | {e['url']}")
        if r.excluded_example:
            e = r.excluded_example
            lines.append(f"    excluded ({e['outcome']}): {e['title']} | {e['reason']} | {e['url']}")
    return "\n".join(lines)


def to_json(results: list[OfficeCheck]) -> str:
    return json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2)
