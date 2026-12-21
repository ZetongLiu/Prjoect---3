"""Record official pages as they were read, and serve them back later.

`check-sources --record DIR` keeps every page a live check read, compressed,
with a manifest of where and when it came from. Tests and the replay read
those pages instead of the network, so they exercise the adapters against
what the banks really published.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from .adapters import Context
from .fetch import Document, FetchError
from .registry_types import Registry

MANIFEST = "manifest.json"
KEPT_HEADERS = ("content-type", "etag", "last-modified")


def _name(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + ".gz"


# Parts of an HTML page no adapter reads, which carry most of its weight and
# whatever the site personalises: scripts, styles, comments, form controls and
# their hidden tokens, and the site's navigation and footer. Headers stay: an
# article's own header holds its speaker and date.
_DROP = [
    re.compile(rb"<!--.*?-->", re.S),
    re.compile(rb"<(script|style|noscript|svg|template|nav|footer|select|textarea|button)\b.*?</\1\s*>", re.S | re.I),
    re.compile(rb"</?form\b[^>]*>|<input\b[^>]*>", re.I),
    re.compile(rb"<(?:script|style)\b[^>]*/>", re.I),
]
# A page with a main element keeps its head (language versions, metadata) and
# that element; the rest of its body is the site around the content.
_HEAD = re.compile(rb"<head\b.*?</head\s*>", re.S | re.I)
_MAIN = re.compile(rb"<main\b.*?</main\s*>", re.S | re.I)
# On a listing, a paragraph with this much visible text is prose: only the
# first is kept, and shorter ones are the listing's own lines. On an entry's
# page (a speech, an article, a news item) every paragraph and list item is
# prose, and only the first ENTRY_LEAD_CHARS of it are kept - the lead that
# may name who spoke - unless it holds a player. The fixtures do not
# republish the rest, and their tags stay. A block's own text ends at its end
# tag or where another block opens inside it, such as a list item's sub-list,
# whose items are blocks of their own.
PROSE_CHARS = 300
ENTRY_LEAD_CHARS = 300
_BLOCK = re.compile(
    rb"(<(p|li)\b[^>]*>)((?:(?!</?(?:p|li|div|ul|ol|dl|table|article|section|header|main|h[1-6])\b).)*?)"
    rb"(</\2\s*>|(?=<(?:p|li|div|ul|ol|dl|table|article|section|header|main|h[1-6])\b))",
    re.S | re.I)
_TAG = re.compile(rb"<[^>]*>")
_PLAYER = re.compile(rb"<(?:iframe|video|audio)\b", re.I)


def _drop_prose(body: bytes, entry: bool) -> bytes:
    kept = 0
    full = False

    def one(m: re.Match) -> bytes:
        nonlocal kept, full
        chars = len(_TAG.sub(b"", m.group(3)).strip())
        if entry:
            if chars and not _PLAYER.search(m.group(3)):
                full = full or kept + chars > ENTRY_LEAD_CHARS
                if full:
                    return m.group(1) + m.group(4)
                kept += chars
            return m.group(0)
        if m.group(2).lower() != b"p" or chars < PROSE_CHARS:
            return m.group(0)
        if not kept:
            kept = chars
            return m.group(0)
        return m.group(1) + m.group(4)

    return _BLOCK.sub(one, body)


_BETWEEN_TAGS = re.compile(rb">\s+<")


def minimise(body: bytes, content_type: str, entry: bool) -> bytes:
    """An HTML page without the parts listed above; other documents unchanged.

    entry says the page is an entry's own page rather than a listing. Works on
    bytes, so the page's own encoding is kept whatever it is.
    """
    if "html" not in (content_type or "").lower() and not body.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
        return body
    for pattern in _DROP:
        body = pattern.sub(b" ", body)
    main = _MAIN.search(body)
    if main:
        head = _HEAD.search(body)
        body = b"<!doctype html>\n<html>" + (head.group(0) if head else b"") + b"<body>" + main.group(0) + b"</body></html>"
    body = _drop_prose(body, entry)
    return _BETWEEN_TAGS.sub(b">\n<", body)


def listing_addresses(registry: Registry, now: datetime) -> frozenset[str]:
    """Every main and deeper listing a source check reads; any other page is an entry's."""
    return frozenset(url for office, route in registry.routes()
                     for url in Context(office=office, route=route, now=now, mode="check", _get=None).listing_urls())


class Recorder:
    """Wraps a fetcher's get and keeps a trimmed copy of every page it returns.

    listings are the addresses of listings; every other page is trimmed as an
    entry's page.
    """

    def __init__(self, get: Callable[..., Document], directory: str, now: Callable[[], datetime],
                 listings: frozenset[str]):
        self._get = get
        self.directory = directory
        self.now = now
        self.listings = listings
        self._lock = threading.Lock()
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, MANIFEST)
        self.manifest = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}

    def __call__(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None,
                 allow: Optional[Callable[[str], bool]] = None) -> Document:
        doc = self._get(url, etag=etag, last_modified=last_modified, allow=allow)
        with self._lock:
            name = _name(url)
            with open(os.path.join(self.directory, name), "wb") as fh:
                # mtime=0 keeps the file identical when the page has not changed.
                fh.write(gzip.compress(minimise(doc.body, doc.headers.get("content-type", ""),
                                                entry=url not in self.listings), mtime=0))
            self.manifest[url] = {
                "file": name, "status": doc.status, "final_url": doc.url,
                "headers": {k: v for k, v in doc.headers.items() if k in KEPT_HEADERS},
                "fetched_at": self.now().astimezone(timezone.utc).isoformat(timespec="seconds"),
            }
            with open(os.path.join(self.directory, MANIFEST), "w", encoding="utf-8") as fh:
                json.dump(self.manifest, fh, indent=1, sort_keys=True, ensure_ascii=False)
        return doc


class Recorded:
    """Serves recorded pages by URL; an unrecorded URL reads as a network failure."""

    def __init__(self, directory: str):
        self.directory = directory
        with open(os.path.join(directory, MANIFEST), encoding="utf-8") as fh:
            self.manifest = json.load(fh)

    def fetched_at(self, url: str) -> datetime:
        return datetime.fromisoformat(self.manifest[url]["fetched_at"])

    def body(self, url: str) -> bytes:
        with open(os.path.join(self.directory, self.manifest[url]["file"]), "rb") as fh:
            return gzip.decompress(fh.read())

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None,
            allow: Optional[Callable[[str], bool]] = None) -> Document:
        entry = self.manifest.get(url)
        if entry is None:
            raise FetchError("network", f"not recorded: {url}")
        # A recording keeps only where its redirects ended, so that is the hop checked.
        if allow is not None and not allow(entry["final_url"]):
            raise FetchError("blocked", f"not an address this source may read: {entry['final_url']}")
        return Document(url=entry["final_url"], status=entry["status"], body=self.body(url),
                        headers=dict(entry["headers"]))
