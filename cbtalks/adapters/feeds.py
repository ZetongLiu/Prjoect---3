"""Adapters for banks that publish an RSS or RSS-CB feed."""
from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlsplit

from .. import timeparse
from ..models import Item
from ..textutil import absolute, canonical_url, clean
from .base import Context, detail, need, xml_root

RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
RSS1 = "{http://purl.org/rss/1.0/}"
DC = "{http://purl.org/dc/elements/1.1/}"
CB = "{http://www.cbwiki.net/wiki/index.php/Specification_1.2/}"


def _rss_items(ctx: Context, url: str):
    root = xml_root(ctx.get(url))
    items = root.findall("./channel/item")
    need(root.tag == "rss" and items, f"{url}: expected an RSS 2.0 channel with items")
    return items


# ---------------------------------------------------------------- Federal Reserve
_FED_DATE = re.compile(r"/([a-z]+)(\d{8})[a-z]?\.htm$")


def fed(ctx: Context) -> list[Item]:
    """Federal Reserve Board speeches and testimony feed.

    Titles read "Surname, Title"; the feed names Board members only, never
    Reserve Bank presidents. The link's file name carries the delivery date.
    """
    out = []
    for url in ctx.listing_urls():
        for node in _rss_items(ctx, url):
            title_full = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            need(bool(title_full and link), "Fed item without title or link")
            surname, _, title = title_full.partition(",")
            category = (node.findtext("category") or "").strip().lower()
            path = urlsplit(link).path
            kind = "testimony" if (category == "testimony" or "/testimony/" in path) else "speech"
            event = None
            m = _FED_DATE.search(path)
            if m:
                event = datetime.strptime(m.group(2), "%Y%m%d").date()
            out.append(Item(
                route_id=ctx.route.id,
                key=canonical_url(link),
                url=link,
                title=title.strip() or title_full,
                language="en",
                kind=kind,
                credit=surname.strip(),
                published=timeparse.rfc822(node.findtext("pubDate") or "", ctx.route.tz, "RSS pubDate"),
                event_date=event,
                formats=("text",),
                extra={"speakers": [(surname.strip(), "")], "description": clean(node.findtext("description") or "")},
            ))
    return out


# ---------------------------------------------------------------- Bank of England
_BOE_CREDIT = re.compile(
    r"\s[-\u2013\u2014\u2212]\s*(?:speech|remarks|panel remarks|lecture|keynote|keynote speech|panel|"
    r"opening remarks|closing remarks|fireside chat|interview|statement)s?\s+(?:by|from)\s+(.+)$",
    re.I,
)


def boe(ctx: Context) -> list[Item]:
    """Bank of England speeches feed: "Title - speech by Name"."""
    out = []
    for url in ctx.listing_urls():
        for node in _rss_items(ctx, url):
            title_full = clean(node.findtext("title") or "")
            link = (node.findtext("link") or "").strip()
            need(bool(title_full and link), "BoE item without title or link")
            m = _BOE_CREDIT.search(title_full)
            names: list[str] = []
            title = title_full
            if m:
                title = title_full[: m.start()].strip()
                names = [n.strip() for n in re.split(r",\s*|\s+and\s+", m.group(1)) if n.strip()]
            description = clean(node.findtext("description") or "")
            out.append(Item(
                route_id=ctx.route.id,
                key=canonical_url(link),
                url=link,
                title=title,
                language="en",
                kind="speech",
                credit=", ".join(names),
                published=timeparse.rfc822(node.findtext("pubDate") or "", ctx.route.tz, "RSS pubDate"),
                formats=("text",),
                extra={"speakers": [(n, "") for n in names] or [("", "")], "description": description},
            ))
    return out


# ---------------------------------------------------------------- European Central Bank
_ECB_KINDS = (
    ("/press/press_conference/", "press-conference"),
    ("/press/inter/", "interview"),
    ("/press/key/", "speech"),
    ("/press/tvservices/podcast/", "interview"),
    ("/press/blog/", "blog"),
    ("/press/pr/", "press-release"),
    ("/press/govcdec/", "press-release"),
)
_ECB_DOC = re.compile(r"/(ecb\.[a-z]+\d{6}[^/~]*~[0-9a-f]+)\.[a-z]{2}\.(?:html|pdf)$")


def ecb(ctx: Context) -> list[Item]:
    """ECB combined press feed: talks read "Name[, Name]: Title".

    The document id in the link is shared by every language version of one
    document, so it groups translations under one talk.
    """
    out = []
    for url in ctx.listing_urls():
        for node in _rss_items(ctx, url):
            title_full = clean(node.findtext("title") or "")
            link = (node.findtext("link") or "").strip()
            need(bool(title_full and link), "ECB item without title or link")
            path = urlsplit(link).path.replace("//", "/")
            kind = next((k for marker, k in _ECB_KINDS if marker in path), "other")
            names: list[str] = []
            title = title_full
            head, sep, rest = title_full.partition(": ")
            if sep and kind not in ("press-release",) and len(head) < 120:
                names = [n.strip() for n in re.split(r",\s*|\s+and\s+", head) if n.strip()]
                title = rest.strip()
            m = _ECB_DOC.search(path)
            lang = re.search(r"\.([a-z]{2})\.(?:html|pdf)$", path)
            out.append(Item(
                route_id=ctx.route.id,
                key=canonical_url(link),
                url=link,
                title=title,
                language=lang.group(1) if lang else "en",
                kind=kind,
                credit=", ".join(names),
                published=timeparse.rfc822(node.findtext("pubDate") or "", ctx.route.tz, "RSS pubDate"),
                formats=("audio",) if "/podcast/" in path else ("pdf",) if path.endswith(".pdf") else ("text",),
                # The feed does not say which language a talk was given in,
                # English included, so every language's page is a version.
                variant="version",
                talk_ref=m.group(1) if m else None,
                extra={"speakers": [(n, "") for n in names] or [("", "")]},
            ))
    return out


# ---------------------------------------------------------------- Bank of Canada
_BOC_ROLE = re.compile(
    r"(External Deputy Governor|Senior Deputy Governor|Deputy Governor|Governor"
    r"|premi[eè]re? sous-gouverneure?|sous-gouverneure?|gouverneure?)\s+"
    r"([A-Z][\w.'\u2019-]+(?:\s+[A-Z][\w.'\u2019-]+){1,3})"
)
_BOC_KINDS = {"speech": "speech", "discours": "speech", "press conference": "press-conference",
              "conférence de presse": "press-conference", "media availability": "press-conference",
              "point de presse": "press-conference", "remarks": "remarks", "remarques": "remarks"}
_BOC_ALTERNATE = re.compile(r"<link\b(?=[^>]*\brel=\"alternate\")(?=[^>]*\bhreflang=\"([A-Za-z-]+)\")"
                            r"(?=[^>]*\bhref=\"([^\"]+)\")[^>]*>")
_BOC_TYPE = re.compile(r'<div class="post-type">(.*?)</div>', re.S)
# A speech summary's notice that links the speech it summarises.
_BOC_FULL = re.compile(r'<a href="([^"]+)" class="bocss-notice__anchor">.*?'
                       r'(?:Read the full speech|Lisez le discours complet)', re.S)
_BOC_SUMMARY_TYPES = ("speech summary", "sommaire du discours")


def _boc_wall(value: str) -> datetime:
    """dc:date with its offset removed.

    The Bank of Canada stamps entries with Eastern wall-clock time but labels
    them +00:00: a webcast announced for "14:35 (ET)" carries 14:35:23+00:00.
    """
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=None)


def _boc_page(page: str) -> dict:
    """What a text page says of itself: its type, its other-language versions
    and, for a summary, the full speech it links."""
    alternates = tuple(sorted({(lang.lower(), href) for lang, href in _BOC_ALTERNATE.findall(page)
                               if lang.lower() != "x-default"}))
    kind = _BOC_TYPE.search(page)
    full = _BOC_FULL.search(page)
    return {"alternates": alternates, "type": clean(kind.group(1)).lower() if kind else "",
            "full": full.group(1) if full else ""}


def boc(ctx: Context) -> list[Item]:
    """Bank of Canada speeches feed in RSS-CB 1.2, in English or French.

    cb:speech entries are texts with a cb:person credit; each page says
    whether it is the speech or a summary of it, names its version in the
    other official language (hreflang) and, for a summary, links the full
    speech, which joins them as one talk. The bank publishes both languages
    and says neither is the original.

    cb:news entries are webcast pages. A page embeds its video player before
    the stream starts as well as after it ends (a summary posted ahead of the
    speech embeds the same video), and neither the page nor the feed says
    whether the stream has played, so a webcast is never counted as material.

    dc:date carries Eastern wall time behind a +00:00 label, which only a
    webcast's announced time in words shows; a text entry gives no time in
    words, so its publication is kept to the date.
    """
    out = []
    language = ctx.route.language
    for url in ctx.listing_urls():
        root = xml_root(ctx.get(url))
        nodes = root.findall(f"{RSS1}item")
        need(root.tag == f"{RDF}RDF" and nodes, f"{url}: expected an RSS-CB feed with items")
        for node in nodes:
            link = (node.findtext(f"{RSS1}link") or node.get(f"{RDF}about") or "").strip()
            title = clean(node.findtext(f"{RSS1}title") or "")
            description = clean(node.findtext(f"{RSS1}description") or "")
            stamp = (node.findtext(f"{DC}date") or "").strip()
            need(bool(link and title and stamp), "Bank of Canada item without link, title or date")
            wall = _boc_wall(stamp)
            occurrence = node.findtext(f".//{CB}occurrenceDate")
            event = date.fromisoformat(occurrence) if occurrence else wall.date()
            speech = node.find(f"{CB}speech")
            own = canonical_url(link)

            if speech is not None:
                page = detail(ctx, link, _boc_page)
                refs = [canonical_url(h) for _, h in (page["alternates"] if page else ())]
                if page and page["full"]:
                    refs.append(canonical_url(absolute(link, page["full"])))
                summary = bool(page and page["type"] in _BOC_SUMMARY_TYPES)
                people = [clean(p.text or "") for p in speech.iter(f"{CB}nameAsWritten")]
                roles = {name: role for role, name in _BOC_ROLE.findall(description)}
                speakers = [(p, roles.get(p, "")) for p in people if p]
                out.append(Item(
                    route_id=ctx.route.id, key=own, url=link, title=title, language=language,
                    kind="speech", credit=", ".join(p for p, _ in speakers),
                    published=timeparse.from_date(
                        wall.date(), "dc:date: Eastern wall time behind a +00:00 label, unconfirmed for this entry"),
                    event_date=event, formats=("text",), variant="summary" if summary else "version",
                    refs=tuple(r for r in dict.fromkeys(refs) if r != own),
                    extra={"speakers": speakers or [("", "")], "description": description,
                           "pending": "" if page else "its page, which says what it is and links its versions, "
                                                      "is not read yet"},
                ))
                continue

            lead = re.split(r"\s*:", title, maxsplit=1)[0].strip().lower()
            pairs = _BOC_ROLE.findall(description)
            starts = timeparse.from_wall_time(wall, ctx.route.tz, "announced start").at
            out.append(Item(
                route_id=ctx.route.id, key=own, url=link, title=title, language=language,
                kind=_BOC_KINDS.get(lead, "other"), credit=", ".join(f"{r} {n}" for r, n in pairs),
                published=timeparse.from_date(event, "the feed gives only the announced start of the webcast"),
                event_date=event, formats=("video",), variant="recording", upcoming=True,
                extra={"speakers": [(n, r) for r, n in pairs] or [("", "")], "description": description,
                       "no_material": "" if starts is None or starts > ctx.now else
                       "webcast: no page or feed shows whether its stream has played"},
            ))
    return out
