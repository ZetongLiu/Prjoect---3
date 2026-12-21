"""Adapters for banks that publish an RSS or RSS-CB feed."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from .. import timeparse
from ..models import Item
from ..textutil import absolute, canonical_url, clean, fold
from .base import DETAIL_RECHECK, Context, ShapeError, detail, need, xml_root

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
                # English is the ECB's working language; the feed does not say
                # whether another language's page is the original or a
                # translation, so it is only another version.
                variant="original" if not lang or lang.group(1) == "en" else "version",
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
# The time a webcast or speech is announced for, as the description writes it
# in English, "(14:35 (ET)", or in French, "(vers 14 h 35, heure de l’Est)".
_BOC_ET = re.compile(r"\((\d{1,2}):(\d{2}) \(ET\)|\(vers (\d{1,2}) h (\d{2}), heure de l[’']Est\)")
_BOC_KINDS = {"speech": "speech", "discours": "speech", "press conference": "press-conference",
              "conférence de presse": "press-conference", "media availability": "press-conference",
              "point de presse": "press-conference", "remarks": "remarks", "remarques": "remarks"}
_BOC_ALTERNATE = re.compile(r"<link\b(?=[^>]*\brel=\"alternate\")(?=[^>]*\bhreflang=\"([A-Za-z-]+)\")"
                            r"(?=[^>]*\bhref=\"([^\"]+)\")[^>]*>")
_BOC_PLAYER = re.compile(r"<iframe\b[^>]*\bsrc=\"https://www\.youtube(?:-nocookie)?\.com/embed/([A-Za-z0-9_-]{6,})")
# A webcast's player usually appears when its stream starts; until a day after
# the announced start, its page is read at every reading that finds none.
_BOC_PLAYER_WATCH = timedelta(hours=24)


def _boc_wall(value: str) -> datetime:
    """dc:date with its offset removed.

    The Bank of Canada stamps entries with Eastern wall-clock time but labels
    them +00:00: an entry announced for "14:35 (ET)" carries 14:35:23+00:00.
    """
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=None)


def _boc_page(page: str) -> dict:
    """The language versions a page links, and the video id of its player if it has one."""
    alternates = tuple(sorted({(lang.lower(), href) for lang, href in _BOC_ALTERNATE.findall(page)
                               if lang.lower() != "x-default"}))
    player = _BOC_PLAYER.search(page)
    return {"alternates": alternates, "player": player.group(1) if player else ""}


def boc(ctx: Context) -> list[Item]:
    """Bank of Canada speeches feed in RSS-CB 1.2, in English or French.

    cb:speech entries are texts with a cb:person credit. cb:news entries are
    webcast pages ("Speech: ...", "Discours : ...") whose description starts
    with the title of the speech they carry, which links them to that text on
    the same day. Each page names its other-language version (hreflang), which
    links the English and French versions of one talk, and pages that embed
    the same video player belong to one talk. A webcast counts as material
    only once its page carries a player.
    """
    out = []
    raw = []
    for url in ctx.listing_urls():
        root = xml_root(ctx.get(url))
        nodes = root.findall(f"{RSS1}item")
        need(root.tag == f"{RDF}RDF" and nodes, f"{url}: expected an RSS-CB feed with items")
        raw.extend(nodes)

    # The zone correction holds only while the times written in words confirm
    # it and none contradicts it.
    agree = disagree = 0
    for node in raw:
        m = _BOC_ET.search(node.findtext(f"{RSS1}description") or "")
        stamp = node.findtext(f"{DC}date") or ""
        if m and stamp:
            wall = _boc_wall(stamp)
            hour, minute = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            if (wall.hour, wall.minute) == (int(hour), int(minute)):
                agree += 1
            else:
                disagree += 1
    zone_trusted = agree > 0 and disagree == 0

    language = ctx.route.language
    for node in raw:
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

        def versions(page: dict | None) -> tuple[str, ...]:
            alts = page["alternates"] if page else ()
            found = [c for c in (canonical_url(h) for _, h in alts) if c != own]
            if page and page["player"]:
                # Pages that play the same recording are material of one
                # talk: a speech summary carries the speech's webcast.
                found.append(f"https://www.youtube.com/watch?v={page['player']}")
            return tuple(found)

        if speech is not None:
            if zone_trusted:
                published = timeparse.from_wall_time(
                    wall, ctx.route.tz, f"dc:date read as Eastern wall time ({agree} entries confirm it in words)")
            else:
                published = timeparse.from_date(
                    wall.date(), "dc:date zone not confirmed by the times in words; date only")
            page = detail(ctx, link, _boc_page)
            people = [clean(p.text or "") for p in speech.iter(f"{CB}nameAsWritten")]
            roles = {name: role for role, name in _BOC_ROLE.findall(description)}
            speakers = [(p, roles.get(p, "")) for p in people if p]
            out.append(Item(
                route_id=ctx.route.id, key=own, url=link, title=title, language=language,
                kind="speech", credit=", ".join(p for p, _ in speakers), published=published,
                event_date=event, formats=("text",), variant="original" if language == "en" else "version",
                talk_ref=f"boc:{fold(title)}|{event.isoformat()}", refs=versions(page),
                extra={"speakers": speakers or [("", "")], "description": description,
                       "pending": "" if page else "its page, which names the other-language version, is not read yet"},
            ))
            continue

        # A webcast page, announced for a time that is not a publication time.
        lead = re.split(r"\s*:", title, maxsplit=1)[0].strip().lower()
        kind = _BOC_KINDS.get(lead, "other")
        carried, _, rest = description.partition(" \u2014 ")
        pairs = _BOC_ROLE.findall(description)
        starts = timeparse.from_wall_time(wall, ctx.route.tz, "announced start").at
        pending = ""
        page = None
        upcoming = bool(starts and starts > ctx.now)
        if not upcoming:
            watching = starts is not None and ctx.now - starts < _BOC_PLAYER_WATCH
            page = detail(ctx, link, _boc_page, settled=lambda v: bool(v["player"]),
                          recheck=timedelta(0) if watching else DETAIL_RECHECK)
            if page is None:
                pending = "webcast page not read yet"
            elif not page["player"]:
                pending = "webcast page has no player yet"
        out.append(Item(
            route_id=ctx.route.id, key=own, url=link, title=title, language=language,
            kind=kind, credit=", ".join(f"{r} {n}" for r, n in pairs),
            published=timeparse.from_date(event, "the feed gives only the announced start of the webcast"),
            event_date=event, formats=("video",), variant="recording",
            talk_ref=f"boc:{fold(carried)}|{event.isoformat()}" if rest and kind == "speech" else None,
            refs=versions(page), upcoming=upcoming,
            extra={"speakers": [(n, r) for r, n in pairs] or [("", "")], "description": description,
                   "pending": pending},
        ))
    return out
