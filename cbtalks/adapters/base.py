from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from ..fetch import Document
from ..registry_types import Office, Route


class ShapeError(Exception):
    """The page answered but no longer has the shape the adapter expects."""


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
    # Kept by the worker for the life of the process, per route: detail pages
    # already read, so each is read once.
    route_cache: dict = field(default_factory=dict)

    @property
    def main_url(self) -> str:
        """The route's listing; "{year}" stands for the current year."""
        return self.route.url.replace("{year}", str(self.now.year))

    def listing_urls(self) -> list[str]:
        urls = [self.main_url]
        if self.mode == "reconcile":
            year = self.now.year
            extra = [u.replace("{year}", str(year)) for u in self.route.reconcile_urls]
            urls += [u for u in extra if u not in urls]
        return urls

    def get(self, url: str) -> Document:
        """Read a page. The route's own listing is read conditionally when polling."""
        if url == self.main_url and self.mode == "poll":
            doc = self._get(url, etag=self.etag, last_modified=self.last_modified)
            self.main_headers = doc.headers
            return doc
        doc = self._get(url)
        if url == self.main_url:
            self.main_headers = doc.headers
        return doc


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

