"""Decide whether a listing entry is a talk by the head in office.

Withholding is preferred to misattribution: an entry is accepted only when its
credit names a head of the office who served on the entry's date, or credits
the head's title alone on a day exactly one head served.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from functools import lru_cache
from typing import Optional

from .models import NON_TALK_KINDS, TALK_KINDS, Decision, Item
from .registry_types import Head, Office
from .textutil import fold


def item_day(item: Item) -> Optional[date]:
    if item.event_date:
        return item.event_date
    if item.published.local_date:
        return item.published.local_date
    if item.published.at:
        return item.published.at.date()
    return None


# A listing that gives only its posting date may post a talk this long after it
# was given, so a change of head inside that span leaves the speaker's term
# unprovable.
POSTING_LAG = timedelta(days=30)

# Scripts written without spaces between words (kana, CJK, Hangul syllables and
# the jamo that folding decomposes them into): a title follows the name
# directly, as in 植田総裁, so these aliases match anywhere in the credit.
_UNSPACED = re.compile(r"[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7af]")


@lru_cache(maxsize=None)
def _alias_pattern(alias: str) -> re.Pattern:
    """Whole-word pattern for an alias; a trailing * marks a stem that takes endings."""
    stem = alias.endswith("*")
    text = fold(alias.rstrip("*"))
    if _UNSPACED.search(text):
        return re.compile(re.escape(text))
    return re.compile(r"(?<!\w)" + re.escape(text) + ("" if stem else r"(?!\w)"))


def _match_heads(office: Office, name: str) -> list[Head]:
    folded = fold(name)
    if not folded:
        return []
    return [h for h in office.heads if any(_alias_pattern(a).search(folded) for a in h.aliases)]


def _span(day: date, dated: bool) -> tuple[date, date]:
    """The days the talk may have been given on: its own day, or the lag before a posting date."""
    return (day, day) if dated else (day - POSTING_LAG, day)


def _coverage(terms: list[Head], span: tuple[date, date]) -> str:
    """all, none or some: whether these terms of office cover every day of the span."""
    first, last = span
    days = {first, last}
    for h in terms:
        for edge in (h.since, h.until and h.until + timedelta(days=1)):
            if edge and first < edge <= last:
                days.update((edge, edge - timedelta(days=1)))
    covered = [any(h.in_office(d) for h in terms) for d in days]
    return "all" if all(covered) else "none" if not any(covered) else "some"


def decide(office: Office, item: Item) -> Decision:
    # upcoming: the material does not exist yet, or nothing shows that it does;
    # pending: it may exist, but a page that would show it is not read yet.
    if item.upcoming:
        return Decision(False, "upcoming",
                        reason=item.extra.get("no_material") or "scheduled event or stream with no material yet")
    if item.extra.get("pending"):
        return Decision(False, "pending", reason=item.extra["pending"])
    if not item.formats:
        return Decision(False, "upcoming", reason="listed with no text or recording yet")
    if item.kind in NON_TALK_KINDS:
        outcome = "notice" if item.kind == "notice" else "not-talk"
        return Decision(False, outcome, reason=f"entry kind is {item.kind}")
    if item.kind not in TALK_KINDS:
        return Decision(False, "ambiguous", reason=f"unknown entry kind {item.kind!r}")
    if not office.links_officially(item.url):
        return Decision(False, "ambiguous", reason=f"material link is not on the bank's sites: {item.url!r}")
    if item.extra.get("undecided"):
        return Decision(False, "ambiguous", reason=item.extra["undecided"])

    speakers = item.extra.get("speakers") or [(item.credit, "")]
    if not any((name or "").strip() or (role or "").strip() for name, role in speakers):
        return Decision(False, "ambiguous", reason="no speaker named")
    day = item_day(item)
    dated = item.event_date is not None
    span = _span(day, dated) if day else None
    posted = "" if dated or not day else f" (posted {day.isoformat()}; the source gives no delivery date)"
    credited: list[tuple[Head, str]] = []  # (head, role as written)
    others: list[str] = []
    problems: list[tuple[str, str]] = []  # (outcome, reason)

    for name, role in speakers:
        folded_role = fold(role)
        heads = _match_heads(office, name)
        if not heads:
            if folded_role and office.role_is_head(folded_role):
                if name:
                    # The head's title next to a name the registry does not
                    # know: the office may have changed hands.
                    problems.append(
                        ("ambiguous", f"{name} credited as {role} but is not a registered {office.title}")
                    )
                    continue
                if day is None:
                    problems.append(("ambiguous", "credited by title alone with no date"))
                    continue
                serving = [h for h in office.heads if _coverage([h], span) != "none"]
                people = {h.name for h in serving}
                if len(people) != 1 or _coverage(serving, span) != "all":
                    problems.append(
                        ("ambiguous", f"credited by title alone and {len(people)} registered heads served on {day}{posted}")
                    )
                    continue
                credited.append((next((h for h in serving if h.in_office(day)), serving[0]), role))
                continue
            if name:
                others.append(name)
            continue
        if len(heads) > 1 and day is not None:
            # One person can hold several terms, an acting one first.
            heads = [h for h in heads if h.in_office(day)] or heads[:1]
        if len({h.name for h in heads}) > 1 or (len(heads) > 1 and day is None):
            problems.append(("ambiguous", f"{name} matches more than one registered head"))
            continue
        head = heads[0]
        if folded_role and office.role_is_deputy(folded_role):
            problems.append(("non-head", f"{name} credited as {role}, not as {office.title}"))
            others.append(name)
            continue
        if day is None:
            problems.append(("ambiguous", f"{name}: no date to check the term of office"))
            continue
        served = _coverage([h for h in office.heads if h.name == head.name], span)
        if served == "none":
            problems.append(("outside-tenure", f"{name} was not {office.title} on {day.isoformat()}{posted}"))
            others.append(name)
            continue
        if served == "some":
            problems.append(("ambiguous", f"{name}'s term as {office.title} began or ended shortly before{posted}"))
            continue
        credited.append((head, role))

    if not credited:
        if problems:
            # Ambiguity outranks the other outcomes: it asks for a look.
            order = {"ambiguous": 0, "outside-tenure": 1, "non-head": 2}
            outcome = min((p[0] for p in problems), key=lambda o: order[o])
            return Decision(False, outcome, reason="; ".join(p[1] for p in problems))
        return Decision(False, "non-head", reason=f"credit names no {office.title}: {item.credit!r}")

    if len({h.name for h, _ in credited}) > 1:
        return Decision(False, "ambiguous", reason="credit names more than one registered head")
    unclear = [reason for outcome, reason in problems if outcome == "ambiguous"]
    if unclear:
        return Decision(False, "ambiguous", reason="; ".join(unclear))
    head, role = credited[0]
    role_text = role or (f"Acting {office.title}" if head.acting else office.title)
    return Decision(
        True,
        "head",
        speaker=head.name,
        role=role_text,
        co_speakers=tuple(dict.fromkeys(o for o in others if o)),
        reason="credited to the head in office",
    )
