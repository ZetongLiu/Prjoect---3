from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import urljoin, urlsplit, urlunsplit

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean(fragment: str) -> str:
    """Visible text of an HTML fragment on one line."""
    text = _TAG.sub(" ", fragment or "")
    text = html.unescape(text).replace("\u00a0", " ").replace("\u200b", "")
    return _WS.sub(" ", text).strip()


def fold(text: str) -> str:
    """Case- and accent-insensitive form for matching names and roles.

    Combining marks are dropped so "Vujčić" matches "Vujcic"; CJK, Arabic and
    Cyrillic letters are left as they are.
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _WS.sub(" ", stripped.casefold()).strip()


def absolute(base: str, href: str) -> str:
    return urljoin(base, html.unescape(href.strip()))


def canonical_url(url: str) -> str:
    """One spelling per page: lower-case host, single slashes, no fragment."""
    parts = urlsplit(url.strip())
    path = re.sub(r"/{2,}", "/", parts.path) or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))
