"""Polite HTTP reads of official pages.

Every request names this tracker honestly, waits between requests to the
same host, honours robots.txt (RFC 9309) and Retry-After, and never retries
around a refusal: a refused source is reported, not worked around.
"""
from __future__ import annotations

import gzip
import os
import threading
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import urlsplit

from .robots import RobotsTxt

PRODUCT = "cbtalks"
DEFAULT_AGENT = "cbtalks/0.1 (central bank talks tracker; reads official listings every few minutes)"


def user_agent() -> str:
    contact = os.environ.get("CBTALKS_CONTACT", "").strip()
    return f"{DEFAULT_AGENT[:-1]}; contact {contact})" if contact else DEFAULT_AGENT


@dataclass
class Document:
    url: str
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)

    def text(self, fallback: str = "utf-8") -> str:
        charset = None
        ctype = self.headers.get("content-type", "")
        if "charset=" in ctype:
            charset = ctype.split("charset=")[-1].split(";")[0].strip().strip('"')
        body = self.body
        if body.startswith(b"\xef\xbb\xbf"):
            body = body[3:]
            charset = "utf-8"
        try:
            return body.decode(charset or fallback, errors="replace")
        except LookupError:
            return body.decode(fallback, errors="replace")


class FetchError(Exception):
    """A read that did not produce a usable page.

    kind is one of: blocked (refused by the site or robots.txt), not-modified,
    http (other status), network (no answer), shape (answer in an unexpected form).
    """

    def __init__(self, kind: str, message: str, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after


def _retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _decode(body: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if encoding == "gzip":
        return gzip.decompress(body)
    if encoding == "deflate":
        return zlib.decompress(body)
    return body


class HttpFetcher:
    def __init__(self, timeout: float = 20.0, host_spacing: float = 5.0, respect_robots: bool = True):
        self.timeout = timeout
        self.host_spacing = host_spacing
        self.respect_robots = respect_robots
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._robots: dict[str, tuple[float, Optional[RobotsTxt], bool]] = {}
        self._guard = threading.Lock()

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(host, threading.Lock())

    def _raw(self, url: str, headers: dict) -> tuple[int, bytes, dict, str]:
        request = urllib.request.Request(url, headers={
            "User-Agent": user_agent(),
            "Accept-Encoding": "gzip, deflate",
            "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml,application/json;q=0.9,*/*;q=0.8",
            **headers,
        })
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                body = _decode(resp.read(), hdrs.get("content-encoding", ""))
                return resp.status, body, hdrs, resp.geturl()
        except urllib.error.HTTPError as err:
            hdrs = {k.lower(): v for k, v in (err.headers or {}).items()}
            try:
                body = _decode(err.read(), hdrs.get("content-encoding", ""))
            except Exception:
                body = b""
            return err.code, body, hdrs, url

    def _robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = time.time()
        cached = self._robots.get(origin)
        if not cached or now - cached[0] > 86400:
            try:
                status, body, _, _ = self._raw(origin + "/robots.txt", {})
            except Exception:
                status, body = 0, b""
            parser: Optional[RobotsTxt] = None
            allow_all = False
            if 200 <= status < 300:
                parser = RobotsTxt(body.decode("utf-8", errors="replace"), PRODUCT)
            elif 400 <= status < 500 and status != 429:
                allow_all = True  # RFC 9309 2.3.1.3: unavailable robots.txt allows crawling
            # Unreachable or 5xx robots.txt: RFC 9309 2.3.1.4 says assume full disallow.
            cached = (now, parser, allow_all)
            self._robots[origin] = cached
        _, parser, allow_all = cached
        if allow_all:
            return True
        if parser is None:
            return False
        return parser.allows(url)

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None) -> Document:
        host = urlsplit(url).netloc
        with self._host_lock(host):
            wait = self._last.get(host, 0) + self.host_spacing - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                if self.respect_robots and not self._robots_allows(url):
                    raise FetchError("blocked", f"robots.txt does not allow {url}")
                headers = {}
                if etag:
                    headers["If-None-Match"] = etag
                if last_modified:
                    headers["If-Modified-Since"] = last_modified
                try:
                    status, body, hdrs, final = self._raw(url, headers)
                except (urllib.error.URLError, TimeoutError, OSError) as err:
                    raise FetchError("network", f"{type(err).__name__}: {err}") from err
            finally:
                self._last[host] = time.monotonic()
        if status == 304:
            raise FetchError("not-modified", "not modified", status=304)
        if status in (401, 403, 451):
            raise FetchError("blocked", f"HTTP {status} refused", status=status)
        if status == 429 or status == 503:
            raise FetchError("http", f"HTTP {status}", status=status, retry_after=_retry_after(hdrs.get("retry-after")))
        if not 200 <= status < 300:
            raise FetchError("http", f"HTTP {status}", status=status)
        return Document(url=final, status=status, body=body, headers=hdrs)
