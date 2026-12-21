"""Decide whether a listing entry is a talk by the head in office.

Withholding is preferred to misattribution: an entry is accepted only when its
credit names a head of the office who served on the entry's date, or credits
the head's title alone on a day exactly one head served.
"""
from __future__ import annotations

from datetime import date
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


def _match_heads(office: Office, name: str) -> list[Head]:
    folded = fold(name)
    if not folded:
        return []
    return [h for h in office.heads if any(fold(a) in folded for a in h.aliases)]


def decide(office: Office, item: Item) -> Decision:
    if item.upcoming:
        return Decision(False, "upcoming", reason="scheduled event or stream with no material yet")
    if item.kind in NON_TALK_KINDS:
        outcome = "notice" if item.kind == "notice" else "not-talk"
        return Decision(False, outcome, reason=f"entry kind is {item.kind}")
    if item.kind not in TALK_KINDS:
        return Decision(False, "ambiguous", reason=f"unknown entry kind {item.kind!r}")
    if item.extra.get("undecided"):
        return Decision(False, "ambiguous", reason=item.extra["undecided"])

    speakers = item.extra.get("speakers") or [(item.credit, "")]
    day = item_day(item)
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
                serving = [h for h in office.heads if h.in_office(day)]
                if len(serving) != 1:
                    problems.append(
                        ("ambiguous", f"credited by title alone and {len(serving)} registered heads served on {day}")
                    )
                    continue
                credited.append((serving[0], role))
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
        if not head.in_office(day):
            problems.append(("outside-tenure", f"{name} was not {office.title} on {day.isoformat()}"))
            others.append(name)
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
