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
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from .fetch import Document, FetchError

MANIFEST = "manifest.json"
KEPT_HEADERS = ("content-type", "etag", "last-modified")


def _name(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + ".gz"


class Recorder:
    """Wraps a fetcher's get and keeps a copy of every page it returns."""

    def __init__(self, get: Callable[..., Document], directory: str, now: Callable[[], datetime]):
        self._get = get
        self.directory = directory
        self.now = now
        self._lock = threading.Lock()
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, MANIFEST)
        self.manifest = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}

    def __call__(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None) -> Document:
        doc = self._get(url, etag=etag, last_modified=last_modified)
        with self._lock:
            name = _name(url)
            with open(os.path.join(self.directory, name), "wb") as fh:
                # mtime=0 keeps the file identical when the page has not changed.
                fh.write(gzip.compress(doc.body, mtime=0))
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

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None) -> Document:
        entry = self.manifest.get(url)
        if entry is None:
            raise FetchError("network", f"not recorded: {url}")
        return Document(url=entry["final_url"], status=entry["status"], body=self.body(url),
                        headers=dict(entry["headers"]))
