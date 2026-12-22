from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from ..fetch import Document, FetchError
from ..registry_types import Office, Route


class ShapeError(Exception):
    """The page answered but no longer has the shape the adapter expects."""


# Detail pages read in one reading of a route, so a first reading of a long
# listing spreads its detail reads over several cycles.
DETAILS_PER_READING = 6
# How long a detail page's answer is kept: one that settled the entry for a
# day, one that left it open (no speaker yet, no material yet) until the
# recheck. The worker reads a listing in full at least once a day, even when
# it has not changed, so a settled page is read again for corrections.
DETAIL_KEEP = timedelta(hours=24)
DETAIL_RECHECK = timedelta(minutes=30)


@dataclass
class Context:
    office: Office
    route: Route
    now: datetime
    mode: str  # poll | reconcile | check
    _get: Callable[..., Document]
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    main_headers: dict = field(default_factory=dict)
    # Kept by the worker for the life of the process, per route: what detail
    # pages said, so each is read again only when its answer may have changed.
    route_cache: dict = field(default_factory=dict)
    details_left: int = DETAILS_PER_READING
    # A source check reads one listing at a time, so one listing's failure
    # keeps what the others showed.
    listing: Optional[str] = None

    def fill(self, url: str) -> str:
        """A route address with "{year}" and "{previous_year}" filled in."""
        return url.replace("{year}", str(self.now.year)).replace("{previous_year}", str(self.now.year - 1))

    @property
    def main_url(self) -> str:
        return self.fill(self.route.url)

    def listing_urls(self) -> list[str]:
        """What this reading reads: a poll the main listing, a catch-up only the
        deeper listings, a source check both."""
        if self.listing:
            return [self.listing]
        extra = [u for u in dict.fromkeys(self.fill(u) for u in self.route.reconcile_urls) if u != self.main_url]
        if self.mode == "poll":
            return [self.main_url]
        if self.mode == "reconcile":
            return extra
        return [self.main_url, *extra]

    def get(self, url: str) -> Document:
        """Read a page on the bank's sites, every redirect hop included. The
        main listing is read conditionally when polling."""
        allow = self.office.links_officially
        if url == self.main_url and self.mode == "poll":
            doc = self._get(url, etag=self.etag, last_modified=self.last_modified, allow=allow)
        else:
            doc = self._get(url, allow=allow)
        if url == self.main_url:
            self.main_headers = doc.headers
            self.route_cache["listing_read_at"] = self.now
        return doc


def detail(ctx: Context, url: str, extract: Callable[[str], Any],
           settled: Callable[[Any], bool] = bool, recheck: timedelta = DETAIL_RECHECK) -> Any:
    """What extract() finds on a detail page, or None while the page is unread.

    Only the extracted value is kept, never the page. A page that cannot be
    read now leaves the entry open, as if not read yet, without failing the
    listing.
    """
    cache = ctx.route_cache.setdefault("details", {})
    for key in [k for k, (at, _, _) in cache.items() if ctx.now - at >= DETAIL_KEEP]:
        del cache[key]
    hit = cache.get(url)
    if hit and ctx.now - hit[0] < (DETAIL_KEEP if hit[2] else recheck):
        return hit[1]
    if ctx.details_left <= 0:
        return hit[1] if hit else None
    ctx.details_left -= 1
    try:
        value = extract(ctx.get(url).text())
    except FetchError:
        return hit[1] if hit else None
    cache[url] = (ctx.now, value, bool(settled(value)))
    return value


def xml_root(doc: Document) -> ET.Element:
    body = doc.body.lstrip(b"\xef\xbb\xbf").strip()
    try:
        return ET.fromstring(body)
    except ET.ParseError as err:
        raise ShapeError(f"not well-formed XML: {err}") from err


def blocks(pattern: str, text: str) -> list[re.Match]:
    return list(re.finditer(pattern, text, flags=re.S | re.I))


def need(condition: bool, message: str) -> None:
    if not condition:
        raise ShapeError(message)

