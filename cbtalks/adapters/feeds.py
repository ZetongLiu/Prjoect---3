"""Adapters for banks that publish an RSS or RSS-CB feed."""
from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlsplit

from .. import timeparse
from ..models import Item
from ..textutil import absolute, canonical_url, clean, fold
from .base import Context, ShapeError, need, xml_root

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
                formats=("pdf",) if path.endswith(".pdf") else ("text",),
                variant="original" if not lang or lang.group(1) == "en" else "translation",
                talk_ref=m.group(1) if m else None,
                extra={"speakers": [(n, "") for n in names] or [("", "")]},
            ))
    return out


# ---------------------------------------------------------------- Bank of Canada
_BOC_ROLE = re.compile(
    r"(Senior Deputy Governor|Deputy Governor|Governor|External Deputy Governor)\s+"
    r"([A-Z][\w.'\u2019-]+(?:\s+[A-Z][\w.'\u2019-]+){1,3})"
)
_BOC_ET = re.compile(r"\((\d{1,2}):(\d{2}) \(ET\)")


def _boc_wall(value: str) -> datetime:
    """dc:date with its offset removed.

    The Bank of Canada stamps entries with Eastern wall-clock time but labels
    them +00:00: an entry announced for "14:35 (ET)" carries 14:35:23+00:00.
    """
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=None)


def boc(ctx: Context) -> list[Item]:
    """Bank of Canada speeches feed in RSS-CB 1.2.

    cb:speech entries are texts with a cb:person credit. cb:news entries are
    webcast pages ("Speech: ...", "Press Conference: ...") whose description
    starts with the title of the speech they carry; that title links them to
    the same talk.
    """
    out = []
    raw = []
    for url in ctx.listing_urls():
        root = xml_root(ctx.get(url))
        nodes = root.findall(f"{RSS1}item")
        need(root.tag == f"{RDF}RDF" and nodes, f"{url}: expected an RSS-CB feed with items")
        raw.extend(nodes)

    # Check the zone correction against the times the bank writes in words.
    agree = disagree = 0
    for node in raw:
        m = _BOC_ET.search(node.findtext(f"{RSS1}description") or "")
        stamp = node.findtext(f"{DC}date") or ""
        if m and stamp:
            wall = _boc_wall(stamp)
            if (wall.hour, wall.minute) == (int(m.group(1)), int(m.group(2))):
                agree += 1
            else:
                disagree += 1
    zone_trusted = disagree == 0

    for node in raw:
        link = (node.findtext(f"{RSS1}link") or node.get(f"{RDF}about") or "").strip()
        title = clean(node.findtext(f"{RSS1}title") or "")
        description = clean(node.findtext(f"{RSS1}description") or "")
        stamp = (node.findtext(f"{DC}date") or "").strip()
        need(bool(link and title and stamp), "Bank of Canada item without link, title or date")
        if zone_trusted:
            published = timeparse.from_wall_time(
                _boc_wall(stamp), ctx.route.tz,
                f"dc:date read as Eastern wall time ({agree} entries confirm it in words)",
            )
        else:
            published = timeparse.from_date(
                _boc_wall(stamp).date(), "dc:date zone no longer matches the times in words; date only"
            )
        occurrence = node.findtext(f".//{CB}occurrenceDate")
        event = date.fromisoformat(occurrence) if occurrence else None
        speech = node.find(f"{CB}speech")
        if speech is not None:
            people = [clean(p.text or "") for p in speech.iter(f"{CB}nameAsWritten")]
            roles = {name: role for role, name in _BOC_ROLE.findall(description)}
            speakers = [(p, roles.get(p, "")) for p in people if p]
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="en",
                kind="speech", credit=", ".join(p for p, _ in speakers), published=published,
                event_date=event, formats=("text",), talk_ref=fold(title),
                extra={"speakers": speakers or [("", "")], "description": description},
            ))
            continue
        # A webcast page. It carries material from the moment its stream starts.
        lead = title.split(":", 1)[0].strip().lower()
        kind = {"speech": "speech", "press conference": "press-conference",
                "media availability": "press-conference", "remarks": "remarks"}.get(lead, "other")
        carried, _, rest = description.partition(" \u2014 ")
        pairs = _BOC_ROLE.findall(description)
        speakers = [(name, role) for role, name in pairs]
        starts = published.at
        out.append(Item(
            route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="en",
            kind=kind, credit=", ".join(f"{r} {n}" for r, n in pairs), published=published,
            event_date=event, formats=("video",), variant="recording",
            talk_ref=fold(carried) if rest and kind == "speech" else None,
            upcoming=bool(starts and starts > ctx.now),
            extra={"speakers": speakers or [("", "")], "description": description},
        ))
    return out
