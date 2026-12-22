from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

# Kinds of listing entry. Only TALK_KINDS can become a talk; the rest are kept
# as observations so an operator can see why something was left out.
TALK_KINDS = frozenset(
    {"speech", "testimony", "interview", "press-conference", "panel", "remarks", "lecture"}
)
NON_TALK_KINDS = frozenset({"notice", "press-release", "news", "blog", "publication", "other"})

# Precision of an upstream publication time. Only "second" and "minute" with a
# known zone are exact enough for the freshness target.
EXACT_PRECISIONS = frozenset({"second", "minute"})


@dataclass(frozen=True)
class Published:
    """When the bank published an entry, as far as the source shows it."""

    at: Optional[datetime] = None  # aware UTC instant; None when only a date is known
    local_date: Optional[date] = None  # the bank's own calendar date
    precision: Optional[str] = None  # "second" | "minute" | "date" | None
    provenance: str = ""  # which field the value came from and any correction

    @property
    def exact(self) -> bool:
        return self.at is not None and self.precision in EXACT_PRECISIONS


@dataclass
class Item:
    """One entry on an official listing, before attribution."""

    route_id: str
    key: str  # stable identity within the route: guid or canonical URL
    url: str
    title: str
    language: str
    kind: str  # see TALK_KINDS and NON_TALK_KINDS
    credit: str  # the speaker credit as the bank wrote it
    published: Published = field(default_factory=Published)
    event_date: Optional[date] = None
    formats: tuple[str, ...] = ("text",)  # text | pdf | video | audio; empty while nothing is linked
    # original | version (another language; the source does not say which came
    # first) | translation | transcript | summary (the bank's own, of a talk
    # whose text it also publishes) | recording | slides
    variant: str = "original"
    # Set when the source gives an identifier this entry shares with the same
    # talk's other entries, such as the document id in every language's ECB
    # link or the Turkish central bank's document code.
    talk_ref: Optional[str] = None
    # Addresses of the same talk's other versions that the source names, such
    # as a page's link to its version in the other official language.
    refs: tuple[str, ...] = ()
    upcoming: bool = False  # a scheduled event or stream, not material yet
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    """Whether an item is a talk by the head in office, and why."""

    accepted: bool
    # head | non-head | not-talk | notice | upcoming | pending | outside-tenure | ambiguous
    outcome: str
    speaker: str = ""
    role: str = ""
    co_speakers: tuple[str, ...] = ()
    reason: str = ""
