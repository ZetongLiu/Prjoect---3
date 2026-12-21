"""Polite HTTP reads of official pages.

Every request names this tracker honestly, waits between requests to the
same host, honours robots.txt (RFC 9309) and Retry-After, and never retries
around a refusal: a refused source is reported, not worked around.
"""
from __future__ import annotations

import os
import threading
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

from .robots import RobotsTxt

PRODUCT = "cbtalks"
DEFAULT_AGENT = "cbtalks/0.1 (central bank talks tracker; reads official listings every few minutes)"

# Listings are far smaller than these; an answer past them is not a listing.
MAX_WIRE_BYTES = 8 * 1024 * 1024
MAX_DECODED_BYTES = 16 * 1024 * 1024
MAX_REDIRECTS = 5
# robots.txt answers kept: a real answer for a day, an outage only briefly.
ROBOTS_KEEP = 24 * 3600
ROBOTS_OUTAGE_KEEP = 3600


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


def _read_capped(resp) -> bytes:
    body = resp.read(MAX_WIRE_BYTES + 1)
    if len(body) > MAX_WIRE_BYTES:
        raise FetchError("shape", f"answer larger than {MAX_WIRE_BYTES} bytes")
    return body


def _decode(body: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if encoding not in ("gzip", "deflate"):
        return body
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS)
    try:
        out = inflater.decompress(body, MAX_DECODED_BYTES + 1)
    except zlib.error as err:
        raise FetchError("shape", f"undecodable {encoding} body: {err}") from err
    if len(out) > MAX_DECODED_BYTES or inflater.unconsumed_tail:
        raise FetchError("shape", f"answer expands past {MAX_DECODED_BYTES} bytes")
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Each hop is read by get() itself, so robots.txt and pacing apply to it.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class HttpFetcher:
    def __init__(self, timeout: float = 20.0, host_spacing: float = 5.0, respect_robots: bool = True):
        self.timeout = timeout
        self.host_spacing = host_spacing
        self.respect_robots = respect_robots
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        # origin -> (expires, parser, verdict, error); verdict is rules, allow or outage
        self._robots: dict[str, tuple] = {}
        self._guard = threading.Lock()

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(host, threading.Lock())

    def _paced(self, host: str, read):
        """Run one request to host no sooner than host_spacing after the last one."""
        with self._host_lock(host):
            wait = self._last.get(host, 0) + self.host_spacing - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                return read()
            finally:
                self._last[host] = time.monotonic()

    def _raw(self, url: str, headers: dict) -> tuple[int, bytes, dict, str]:
        """One request, redirects not followed, body size capped."""
        request = urllib.request.Request(url, headers={
            "User-Agent": user_agent(),
            "Accept-Encoding": "gzip, deflate",
            "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml,application/json;q=0.9,*/*;q=0.8",
            **headers,
        })
        try:
            with _OPENER.open(request, timeout=self.timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, _decode(_read_capped(resp), hdrs.get("content-encoding", "")), hdrs, url
        except urllib.error.HTTPError as err:
            hdrs = {k.lower(): v for k, v in (err.headers or {}).items()}
            try:
                body = _decode(_read_capped(err), hdrs.get("content-encoding", ""))
            except Exception:
                body = b""
            return err.code, body, hdrs, url

    def _robots_verdict(self, url: str, allow: Optional[Callable[[str], bool]] = None) -> None:
        """Raise unless robots.txt allows url; an unreachable robots.txt is a transient failure.

        robots.txt is read only at addresses allow() admits, redirects included;
        one that leads elsewhere cannot be read, which keeps the source closed.
        """
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = time.time()
        cached = self._robots.get(origin)
        if not cached or now >= cached[0]:
            status, body, hdrs, error = 0, b"", {}, None
            target = origin + "/robots.txt"
            try:
                for _ in range(MAX_REDIRECTS + 1):  # RFC 9309 2.3.1.2: follow at least five
                    hop = target
                    if allow is not None and not allow(hop):
                        raise FetchError("blocked", f"robots.txt leads to an address this source may not read: {hop}")
                    status, body, hdrs, _ = self._paced(urlsplit(hop).netloc, lambda: self._raw(hop, {}))
                    if status not in (301, 302, 303, 307, 308) or not hdrs.get("location"):
                        break
                    target = urljoin(hop, hdrs["location"])
            except (urllib.error.URLError, TimeoutError, OSError, FetchError) as err:
                status, body, hdrs, error = 0, b"", {}, err
            if 200 <= status < 300:
                cached = (now + ROBOTS_KEEP, RobotsTxt(body.decode("utf-8", errors="replace"), PRODUCT), "rules", None)
            elif 400 <= status < 500 and status != 429:
                # RFC 9309 2.3.1.3: an unavailable robots.txt allows crawling.
                cached = (now + ROBOTS_KEEP, None, "allow", None)
            else:
                # RFC 9309 2.3.1.4: unreachable means assume full disallow, but
                # only until it answers again, so it is kept briefly and reported
                # as an outage, not as a refusal.
                after = _retry_after(hdrs.get("retry-after"))
                keep = min(max(after, 60.0), ROBOTS_KEEP) if after is not None else ROBOTS_OUTAGE_KEEP
                if isinstance(error, FetchError):
                    failure = error
                elif error is not None:
                    failure = FetchError("network", f"robots.txt unreachable: {type(error).__name__}: {error}")
                else:
                    failure = FetchError("http", f"robots.txt answered HTTP {status}", status=status,
                                         retry_after=after)
                cached = (now + keep, None, "outage", failure)
            self._robots[origin] = cached
        _, parser, verdict, failure = cached
        if verdict == "outage":
            raise FetchError(failure.kind, str(failure), status=failure.status, retry_after=failure.retry_after)
        if verdict == "rules" and not parser.allows(url):
            raise FetchError("blocked", f"robots.txt does not allow {url}")

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None,
            allow: Optional[Callable[[str], bool]] = None) -> Document:
        """Read url, following redirects one hop at a time; allow(address) says
        which addresses the caller may read, and is asked before every hop."""
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        for _ in range(MAX_REDIRECTS + 1):
            if urlsplit(url).scheme not in ("http", "https"):
                raise FetchError("shape", f"not a web address: {url}")
            if allow is not None and not allow(url):
                raise FetchError("blocked", f"not an address this source may read: {url}")
            if self.respect_robots:
                self._robots_verdict(url, allow)
            try:
                status, body, hdrs, _ = self._paced(urlsplit(url).netloc, lambda: self._raw(url, headers))
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                raise FetchError("network", f"{type(err).__name__}: {err}") from err
            if status in (301, 302, 303, 307, 308) and hdrs.get("location"):
                url = urljoin(url, hdrs["location"])
                headers = {}
                continue
            break
        else:
            raise FetchError("http", f"more than {MAX_REDIRECTS} redirects", status=status)
        if status == 304:
            raise FetchError("not-modified", "not modified", status=304)
        if status in (401, 403, 451):
            raise FetchError("blocked", f"HTTP {status} refused", status=status)
        if status == 429 or status == 503:
            raise FetchError("http", f"HTTP {status}", status=status, retry_after=_retry_after(hdrs.get("retry-after")))
        if not 200 <= status < 300:
            raise FetchError("http", f"HTTP {status}", status=status)
        return Document(url=url, status=status, body=body, headers=hdrs)
