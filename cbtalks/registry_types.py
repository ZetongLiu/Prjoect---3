from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Optional
from urllib.parse import urlsplit

from .textutil import fold


@dataclass(frozen=True)
class Head:
    """A person who holds, or held, the head office of a bank."""

    name: str
    aliases: tuple[str, ...]  # spellings the bank uses, native script included
    since: Optional[date]  # first day in office (acting included), None if not established
    until: Optional[date] = None  # last day in office, None while serving
    acting: bool = False
    evidence: str = ""  # official page that states the appointment

    def in_office(self, day: date) -> bool:
        if self.since and day < self.since:
            return False
        if self.until and day > self.until:
            return False
        return True


# Video services banks embed or link as the recording of a talk.
MEDIA_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


@dataclass(frozen=True)
class Route:
    """One official channel the worker reads for an office."""

    id: str
    url: str
    adapter: str  # name in cbtalks.adapters.ADAPTERS
    language: str
    tz: str  # the bank's own zone, used to read local dates and wall times
    interval_s: int = 300
    # Deeper listing pages read once a day to find talks the frequent check missed.
    reconcile_urls: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Office:
    id: str
    jurisdiction: str
    bank: str
    title: str  # the head's title in English
    heads: tuple[Head, ...]
    head_roles: tuple[str, ...]  # regexes over folded text that name the head's title
    deputy_roles: tuple[str, ...]  # regexes over folded text that name other titles
    routes: tuple[Route, ...] = ()
    gap: str = ""  # why the office has no working route, when it has none
    # Official channels for the head's talks that no route reads, so the
    # coverage view can say which talks the tracker cannot see.
    unread: str = ""
    leadership_url: str = ""
    # Hosts outside the bank's own sites that its listings link as the
    # material itself, such as a video service or a parliament's transcripts.
    link_hosts: tuple[str, ...] = ()

    def sites(self) -> tuple[str, ...]:
        """The bank's own domains, from its routes, and the hosts its listings link as material."""
        hosts = {urlsplit(u).hostname or "" for r in self.routes for u in (r.url, *r.reconcile_urls)}
        own = {h[4:] if h.startswith("www.") else h for h in hosts if h}
        return tuple(sorted(own | set(MEDIA_HOSTS) | set(self.link_hosts)))

    def links_officially(self, url: str) -> bool:
        """True for an http(s) address on the bank's sites or a host its listings link as material."""
        parts = urlsplit(url or "")
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            return False
        return any(host == d or host.endswith("." + d) for d in self.sites())

    # Patterns go through the same folding as the text they are matched
    # against, so they can be written with accents and capitals.
    def role_is_deputy(self, folded_role: str) -> bool:
        return any(re.search(fold(p), folded_role) for p in self.deputy_roles)

    def role_is_head(self, folded_role: str) -> bool:
        if self.role_is_deputy(folded_role):
            return False
        return any(re.search(fold(p), folded_role) for p in self.head_roles)


@dataclass
class Registry:
    offices: list[Office] = field(default_factory=list)

    def office(self, office_id: str) -> Office:
        for office in self.offices:
            if office.id == office_id:
                return office
        raise KeyError(office_id)

    def routes(self):
        for office in self.offices:
            for route in office.routes:
                yield office, route

    def route(self, route_id: str):
        for office, route in self.routes():
            if route.id == route_id:
                return office, route
        raise KeyError(route_id)
