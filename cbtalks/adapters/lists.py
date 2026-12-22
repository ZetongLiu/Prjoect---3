"""Adapters for banks whose official listing is a JSON answer, an Atom feed or
an HTML fragment that their own pages load."""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime
from urllib.parse import quote, urlsplit, parse_qs

from .. import timeparse
from ..models import Item, Published
from ..textutil import absolute, canonical_url, clean
from .base import Context, ShapeError, blocks, need, xml_root


def _json(ctx: Context, url: str):
    doc = ctx.get(url)
    try:
        return json.loads(doc.text())
    except ValueError as err:
        raise ShapeError(f"{url}: not JSON: {err}") from err


# ---------------------------------------------------------------- Banco Central do Brasil
_BR_ROLES = (
    ("presidente", "Presidente"),
    ("diretor", "Diretor"),
    ("procurador", "Procurador-Geral"),
    ("secret", "Secretário-Executivo"),
)


def _br_kind(title: str) -> str:
    low = title.lower()
    if "entrevista coletiva" in low:
        return "press-conference"
    if "audiência pública" in low or "audiencia publica" in low:
        return "testimony"
    if low.startswith("discurso"):
        return "speech"
    if low.startswith("palestra"):
        return "lecture"
    return "remarks"  # "Apresentação", "Apontamentos": the material of a talk


def _br_role(title: str, name: str) -> str:
    at = title.find(name)
    if at < 0:
        return ""
    before = title[max(0, at - 90):at].lower()
    found = [(before.rfind(word), label) for word, label in _BR_ROLES if word in before]
    return max(found)[1] if found else ""


def bcb(ctx: Context) -> list[Item]:
    """Banco Central do Brasil speeches and presentations ("discursos").

    The bank's own site loads this list from its content service, one year
    at a time. Each entry names its speakers before a line break, followed by
    the place; the title names each speaker's office.
    """
    urls = ctx.listing_urls()
    if ctx.mode == "poll" and ctx.now.month == 1:
        # Early in January the new year's list can be short, so the poll also
        # reads last year's until the new one holds a few entries.
        urls += [ctx.fill(u) for u in ctx.route.reconcile_urls]
    out = []
    for url in urls:
        data = _json(ctx, url)
        entries = data.get("conteudo") if isinstance(data, dict) else None
        need(isinstance(entries, list), f"{url}: no 'conteudo' list")
        for entry in entries:
            title = clean(entry.get("titulo") or "")
            path = entry.get("Url") or ""
            stamp = entry.get("DataPublicacao") or ""
            need(bool(title and path and stamp and entry.get("Id") is not None),
                 "BCB entry without title, link, date or id")
            who = re.split(r"<br\s*/?>", entry.get("descricao") or "", maxsplit=1)[0]
            names = [clean(n) for n in re.split(r",|\s+e\s+", clean(who)) if clean(n)]
            link = "https://www.bcb.gov.br" + quote(path, safe="/%")
            out.append(Item(
                route_id=ctx.route.id, key=f"bcb:{entry['Id']}", url=link, title=title,
                language="pt", kind=_br_kind(title), credit=", ".join(names),
                published=timeparse.iso(stamp, ctx.route.tz, "content service DataPublicacao"),
                formats=("pdf",) if path.lower().endswith(".pdf") else ("text",),
                extra={"speakers": [(n, _br_role(title, n)) for n in names] or [("", "")]},
            ))
        if ctx.mode == "poll" and url == ctx.main_url and len(entries) >= 5:
            break
    return out


# ---------------------------------------------------------------- Bank of Russia
_RU_LEAD = {
    "выступление": "speech",
    "заявление": "press-conference",
    "интервью": "interview",
    "лекция": "lecture",
    "пресс-конференция": "press-conference",
}
_RU_TALK = re.compile(
    r"^(Выступление|Заявление|Интервью|Лекция|Пресс-конференция)\s+"
    r"(?P<role>(?:(?:первого\s+)?заместителя\s+)?Председателя\s+Банка\s+России\s+)?"
    r"(?P<name>[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё-]+)"
)


def cbr(ctx: Context) -> list[Item]:
    """Bank of Russia "events and comments" feed.

    Talks open with the kind of talk and the speaker in the genitive case
    ("Выступление Эльвиры Набиуллиной ..."); an announcement of a coming
    event says "состоится" (will take place).
    """
    out = []
    for url in ctx.listing_urls():
        root = xml_root(ctx.get(url))
        nodes = root.findall("./channel/item")
        need(root.tag == "rss" and bool(nodes), f"{url}: expected an RSS 2.0 channel with items")
        for node in nodes:
            title = clean(node.findtext("title") or "")
            link = (node.findtext("link") or "").strip()
            need(bool(title and link), "Bank of Russia item without title or link")
            m = _RU_TALK.match(title)
            speakers = [("", "")]
            if "состоится" in title.lower():
                kind = "notice"
            elif m:
                kind = _RU_LEAD[m.group(1).lower()]
                role = (m.group("role") or "").strip()
                role = ("заместитель Председателя" if "заместител" in role.lower()
                        else "Председатель" if role else "")
                speakers = [(m.group("name"), role)]
            else:
                kind = "news"
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title,
                language="ru", kind=kind, credit=speakers[0][0],
                published=timeparse.rfc822(node.findtext("pubDate") or "", ctx.route.tz, "RSS pubDate"),
                formats=("text",), upcoming=False,
                extra={"speakers": speakers},
            ))
    return out


# ---------------------------------------------------------------- Bank of Korea
_KR_ROLES = ("부총재보", "부총재", "총재", "금통위원", "위원")


def bok(ctx: Context) -> list[Item]:
    """Bank of Korea speeches and lectures (governor, board members, others).

    The bank's list page loads this fragment by script. Each title opens
    with the speaker and office ("신현송 총재 ..."); the date shown is the
    day the entry was posted.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        rows = blocks(r'<li class="bbsRowCls">(.*?)</li>', page)
        need(bool(rows), f"{url}: not the speech list fragment, or no entries")
        for row in rows:
            body = row.group(1)
            date_m = re.search(r"등록일</span>\s*([\d.]+)", body)
            link_m = re.search(r'<a href="([^"]+)" class="title">(.*?)</a>', body, re.S)
            need(bool(date_m and link_m), "Bank of Korea entry without date or link")
            title = clean(re.sub(r"<!--.*?-->", "", link_m.group(2), flags=re.S))
            href = html.unescape(link_m.group(1))
            parts = urlsplit(href)
            query = parse_qs(parts.query)
            ntt = (query.get("nttId") or [""])[0]
            menu = (query.get("menuNo") or [""])[0]
            need(bool(ntt), "Bank of Korea entry without an article id")
            link = absolute(url, f"{parts.path}?nttId={ntt}" + (f"&menuNo={menu}" if menu else ""))
            words = title.split()
            name, role = "", ""
            if len(words) > 1 and words[1] in _KR_ROLES:
                name, role = words[0], words[1]
            kind = "speech"
            if re.search(r"인터뷰|대담", title):
                kind = "interview"
            elif "기자간담회" in title:
                kind = "press-conference"
            day = datetime.strptime(date_m.group(1), "%Y.%m.%d").date()
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title,
                language="ko", kind=kind, credit=f"{name} {role}".strip(),
                published=timeparse.from_date(day, "posting date (등록일) shown in the list; date only"),
                formats=("text",),
                extra={"speakers": [(name, role)]},
            ))
    return out


# ---------------------------------------------------------------- Central Bank of the Republic of Türkiye
_TR_MONTHS = {m: i for i, m in enumerate(
    "oca şub mar nis may haz tem ağu eyl eki kas ara".split(), 1)}
_TR_CREDIT = re.compile(r"^(Başkan Yardımcısı|Başkan)\s+(.+?)(?:['’]|\s*$)")
ATOM = "{http://www.w3.org/2005/Atom}"


def _tr_day(value: str) -> date:
    m = re.match(r"\s*(\d{1,2})\s+(\S+)\s+(\d{4})", value or "")
    if not m or m.group(2).lower()[:3] not in _TR_MONTHS:
        raise ShapeError(f"unreadable Turkish date {value!r}")
    return date(int(m.group(3)), _TR_MONTHS[m.group(2).lower()[:3]], int(m.group(1)))


def tcmb(ctx: Context) -> list[Item]:
    """Central Bank of the Republic of Türkiye: the Governor's speeches feed.

    The feed's times carry no zone, so only their dates are kept. A speech
    text (Konusma...) and its slides (Sunum...) posted under the same code
    are one talk.
    """
    out = []
    for url in ctx.listing_urls():
        root = xml_root(ctx.get(url))
        entries = root.findall(f"{ATOM}entry")
        need(root.tag == f"{ATOM}feed" and bool(entries), f"{url}: expected an Atom feed with entries")
        for entry in entries:
            title = clean(html.unescape(entry.findtext(f"{ATOM}title") or ""))
            link_el = entry.find(f"{ATOM}link")
            link = (link_el.get("href") if link_el is not None else "") or ""
            link = re.sub(r"^http://", "https://", link.strip())
            ident = (entry.findtext(f"{ATOM}id") or "").strip()
            need(bool(title and link and ident), "TCMB entry without title, link or id")
            code = ident.rstrip("/").rsplit("/", 1)[-1]
            m = _TR_CREDIT.match(title)
            speakers = [(m.group(2).strip(), m.group(1))] if m else [("", "")]
            low = code.lower()
            kind = "speech" if low.startswith("konusma") else "remarks" if low.startswith("sunum") else (
                "interview" if re.search(r"röportaj|mülakat", title.lower()) else "speech")
            ref = re.sub(r"^(?i:konusma|sunum)", "", code)
            out.append(Item(
                route_id=ctx.route.id, key=ident.lower(), url=link, title=title,
                language="en" if "/en/" in ident.lower() else "tr", kind=kind,
                credit=speakers[0][0],
                published=timeparse.from_date(
                    _tr_day(entry.findtext(f"{ATOM}published") or ""),
                    "Atom published; the feed states no zone, date only"),
                formats=("pdf",) if ".pdf" in link.lower() else ("text",),
                talk_ref=f"tcmb:{ref.lower()}" if ref != code else None,
                extra={"speakers": speakers},
            ))
    return out


# ---------------------------------------------------------------- South African Reserve Bank
_SA_PERSON = r"([A-Z][\w'-]+(?:\s+[A-Z][\w'-]+){1,3})"
_SA_NAMED = re.compile(
    rf"\bby\s+(?:Dr\.?\s+|Mr\.?\s+|Ms\.?\s+)?{_SA_PERSON},?\s+((?:Deputy )?Governor)\b"
    rf"|\b((?:Deputy )?Governor)\s+{_SA_PERSON}"
)


def sarb(ctx: Context) -> list[Item]:
    """South African Reserve Bank speeches, from the search service its
    publication pages use. Titles read "Name | Title"; the description, or
    failing that the category tags, says whether the speaker is a Governor or
    a Deputy Governor."""
    out = []
    for url in ctx.listing_urls():
        data = _json(ctx, url)
        docs = data.get("solrDocumentList") if isinstance(data, dict) else None
        need(isinstance(docs, list) and bool(docs), f"{url}: no solrDocumentList")
        for doc in docs:
            full = clean(doc.get("title") or "")
            path = doc.get("url") or ""
            stamp = doc.get("publishDate") or ""
            need(bool(full and path and stamp), "SARB entry without title, link or date")
            name, sep, title = full.partition(" | ")
            if not sep:
                name, title = "", full
            # The description states the office in words ("Remarks by Rashad
            # Cassim, Deputy Governor of ..."); the category tags are sometimes
            # wrong, so they only decide when the words say nothing.
            description = clean(doc.get("description") or "")
            categories = doc.get("categories") or ""
            near = name.strip() and re.search(
                rf"(?:{re.escape(name.strip())},?\s+((?:Deputy )?Governor)\b|\b((?:Deputy )?Governor)\s+{re.escape(name.strip())})",
                description)
            if near:
                role = near.group(1) or near.group(2)
            elif not name.strip():
                # No name in the title: only a name the description gives can
                # be credited, since a category tag alone would credit whoever
                # holds the office.
                named = _SA_NAMED.search(description)
                name, role = (named.group(1) or named.group(4), named.group(2) or named.group(3)) if named else ("", "")
            else:
                role = ("Deputy Governor" if "Speeches by Deputy Governors" in categories
                        else "Governor" if "Speeches by Governors" in categories else "")
            try:
                day = datetime.strptime(stamp.split(",")[0] + "," + stamp.split(",")[1], "%b %d, %Y").date()
            except (ValueError, IndexError) as err:
                raise ShapeError(f"unreadable SARB date {stamp!r}") from err
            link = absolute("https://www.resbank.co.za/", path)
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title.strip(),
                language="en", kind="speech", credit=name.strip(),
                published=timeparse.from_date(day, "publishDate states no zone; date only"),
                formats=("text",),
                extra={"speakers": [(name.strip(), role)], "description": description},
            ))
    return out


# ---------------------------------------------------------------- Bank Indonesia
_ID_MONTHS = {m: i for i, m in enumerate(
    "januari februari maret april mei juni juli agustus september oktober november desember".split(), 1)}
_ID_CREDIT = re.compile(
    r"(Deputi Gubernur Senior|Deputi Gubernur|Gubernur)(?: Bank Indonesia)?,?\s+"
    r"([A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+){0,3})"
)


def bank_indonesia(ctx: Context) -> list[Item]:
    """Bank Indonesia board speeches (Pidato Dewan Gubernur)."""
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        rows = blocks(r'<div class="berita-item">(.*?)class="info2-berita-item"', page)
        need(bool(rows), f"{url}: no berita-item entries")
        for row in rows:
            body = row.group(1)
            link_m = re.search(r'<a href="([^"]+)" class="link-berita-item-sp">(.*?)</a>', body, re.S)
            date_m = re.search(r'info1-berita-item">\s*(\d{1,2}) (\w+) (\d{4})', body)
            need(bool(link_m and date_m), "Bank Indonesia entry without link or date")
            title = clean(link_m.group(2))
            month = _ID_MONTHS.get(date_m.group(2).lower())
            need(month is not None, f"unreadable Indonesian month {date_m.group(2)!r}")
            day = date(int(date_m.group(3)), month, int(date_m.group(1)))
            link = absolute(url, link_m.group(1))
            m = _ID_CREDIT.search(title)
            speakers = [(m.group(2).strip(), m.group(1))] if m else [("", "")]
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title,
                language="id", kind="speech", credit=speakers[0][0],
                published=timeparse.from_date(day, "date shown in the list; date only"),
                formats=("text",),
                extra={"speakers": speakers},
            ))
    return out


# ---------------------------------------------------------------- Reserve Bank of Australia
_AU_KINDS = {"speech": "speech", "media conference": "press-conference", "testimony": "testimony",
             "panel participation": "panel", "interview": "interview", "fireside chat": "interview",
             "podcast": "interview", "lecture": "lecture"}


def rba(ctx: Context) -> list[Item]:
    """Reserve Bank of Australia speeches page: every talk by its officers,
    each with its type, speakers and positions, and the time it began.

    That time is when the talk was given, not when the bank posted it, so it
    is the event date and the publication time stays unknown. The material is
    whatever the entry links: its own page (text), an audio file, a video, or
    a transcript elsewhere such as Parliament's; an entry linking nothing has
    no material yet.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        arts = blocks(r'<article id="([^"]+)"[^>]*class="item [^"]*"(.*?)</article>', page)
        need(bool(arts), f"{url}: no speech articles")
        for art in arts:
            article_id, body = art.group(1), art.group(2)
            title_m = re.search(r'<span itemprop="headline">(.*?)</span>', body, re.S)
            when_m = re.search(r'<time[^>]*datetime="([^"]+)"', body)
            need(bool(title_m and when_m), "RBA entry without headline or time")
            own = re.search(r'<a href="([^"]+)"[^>]*itemprop="url">', body)
            other = re.search(r'<ul class="links">.*?<a href="([^"]+)"', body, re.S)
            href = own.group(1) if own else other.group(1) if other else ""
            formats = tuple(f for f, present in (
                ("text", bool(own) or bool(other and not re.search(r'class="anchor-(?:audio|video)', body))),
                ("audio", "anchor-audio" in body),
                ("video", "anchor-video" in body),
            ) if present)
            type_m = re.search(r'class="event-type">(.*?)<', body)
            event_type = clean(type_m.group(1)).lower() if type_m else ""
            pairs = re.findall(
                r'author-name[^>]*>(.*?)</strong>\s*,?\s*(?:<span class="author-position[^>]*>(.*?)</span>)?',
                body, re.S)
            speakers = [(clean(re.sub(r"<abbr.*?</abbr>", "", n, flags=re.S)), clean(r)) for n, r in pairs]
            began = timeparse.iso(when_m.group(1), ctx.route.tz, "time the talk began")
            out.append(Item(
                route_id=ctx.route.id, key=f"rba:{article_id}", url=absolute(url, href) if href else "",
                title=clean(title_m.group(1)),
                language="en", kind=_AU_KINDS.get(event_type, "remarks"),
                credit=", ".join(n for n, _ in speakers),
                published=Published(provenance="the list gives only the time the talk began, not when it was posted"),
                event_date=began.local_date, formats=formats,
                extra={"speakers": speakers or [("", "")]},
            ))
    return out
