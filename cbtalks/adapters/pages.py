"""Adapters for banks that publish an HTML listing.

Each reads only the listing pages named by its route, plus a bounded number of
detail pages where the listing does not show who spoke.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from .. import timeparse
from ..models import Item, Published
from ..textutil import absolute, canonical_url, clean, fold
from .base import Context, blocks, detail, need


def _main_text(page: str) -> str:
    """Visible text of a detail page's main content."""
    start = page.find("<main")
    page = page[start:] if start >= 0 else page
    page = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", page, flags=re.S | re.I)
    return clean(page)


# ---------------------------------------------------------------- Deutsche Bundesbank
def bundesbank(ctx: Context) -> list[Item]:
    """Bundesbank speeches: one entry per speech with date, place and speaker.

    The date is the day of the speech; the page shows no publication date.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        found = blocks(r'<li class="resultlist__item[^"]*">(.*?)</li>', page)
        need(bool(found), f"{url}: no resultlist entries")
        for m in found:
            body = m.group(1)
            title_m = re.search(r'<div class="h2">(.*?)</div>', body, re.S)
            link_m = re.search(r'<a href="([^"]+)" class="teasable__link"', body)
            date_m = re.search(r'metadata__date">([\d.]+)<', body)
            who_m = re.search(r'metadata__authors">(.*?)</span>', body, re.S)
            need(bool(title_m and link_m and date_m), "Bundesbank entry without title, link or date")
            title_html = title_m.group(1)
            subtitle = re.search(r"<small[^>]*>(.*?)</small>", title_html, re.S)
            title = clean(re.sub(r"<small.*?</small>", "", title_html, flags=re.S))
            link = absolute(url, link_m.group(1))
            day = datetime.strptime(date_m.group(1), "%d.%m.%Y").date()
            names = [clean(n) for n in re.split(r",|\bund\b", clean(who_m.group(1)) if who_m else "") if clean(n)]
            english = "/en/" in link
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title,
                language="en" if english else "de", kind="speech", credit=", ".join(names),
                published=Published(provenance="listing shows the day of the speech only"),
                event_date=day, formats=("text",),
                extra={"speakers": [(n, "") for n in names] or [("", "")],
                       "subtitle": clean(subtitle.group(1)) if subtitle else ""},
            ))
    return out


# ---------------------------------------------------------------- Banca d'Italia
_IT_MONTHS = {m: i for i, m in enumerate(
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split(), 1)}


def _it_date(text: str) -> date:
    d, month, y = text.split()
    return date(int(y), _IT_MONTHS[month.lower()], int(d))


# The yearly listings put a hidden label before each date.
_IT_LABEL = r'(?:<div class="sr-only">[^<]*</div>\s*)?'


def bancaditalia(ctx: Context) -> list[Item]:
    """The Governor's own remarks index; each entry credits "di Name, Role"."""
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        found = blocks(
            r"<(?:p|div|span)[^>]*>\s*" + _IT_LABEL + r"(\d{1,2} (?:gennaio|febbraio|marzo|aprile|maggio|giugno|"
            r"luglio|agosto|settembre|ottobre|novembre|dicembre) \d{4})\s*</(?:p|div|span)>\s*(?:<[^a][^>]*>\s*)*"
            r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<(?:p|div|span)[^>]*>\s*' + _IT_LABEL
            + r'\d{1,2} [a-z]+ \d{4}\s*<|</ul>|</ol>|</section>|$)',
            page,
        )
        need(bool(found), f"{url}: no dated entries")
        for m in found:
            link = absolute(url, m.group(2))
            title = clean(m.group(3))
            # The yearly listings put the credit and the place in separate blocks.
            author = re.search(r'class="bdi-author"[^>]*>(.*?)</div>', m.group(4), re.S)
            byline = clean(author.group(1) if author else m.group(4))
            credit_m = re.search(r"di ([^,]+),\s*([^-–]+?)(?:\s+-\s+|$)", byline)
            speakers = [(credit_m.group(1).strip(), credit_m.group(2).strip())] if credit_m else [("", "")]
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="it",
                kind="speech", credit=byline[:200],
                published=Published(provenance="listing shows the day of the remarks only"),
                event_date=_it_date(m.group(1)), formats=("text",),
                extra={"speakers": speakers},
            ))
    return out


# ---------------------------------------------------------------- Reserve Bank of India
_RBI_CREDIT = re.compile(
    r"\bby\s+(?:Shri|Smt\.?|Dr\.?|Prof\.?|Ms\.?|Mr\.?)?\s*([^,\[]+?),\s*"
    r"(Deputy Governor|Governor|Executive Director|Chief General Manager)\b",
    re.I,
)
# A Hindi title that opens with the office, as in "गवर्नर का स्वागत संबोधन"
# (the Governor's welcome address). Anywhere else in a title the office may
# name a subject or another person's role, so it credits no one.
_RBI_HINDI_LEAD = re.compile(r"^(उप\s*गवर्नर|गवर्नर|कार्यपालक निदेशक)\s+(?:का|की|के)\s")
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), 1)}
_RBI_DELIVERED = re.compile(
    r"\bon\s+(?:([A-Z][a-z]+)\s+(\d{1,2}),?\s+(\d{4})|(\d{1,2})(?:st|nd|rd|th)?\s+([A-Z][a-z]+),?\s+(\d{4}))"
)


def _rbi_delivered(title: str, posted: date) -> date | None:
    """The delivery day a title states ("... on December 1, 2026"), if it is plausible."""
    for m in reversed(list(_RBI_DELIVERED.finditer(title))):
        month, day, year = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(4), m.group(6))
        if month.lower() not in _MONTHS:
            continue
        try:
            given = date(int(year), _MONTHS[month.lower()], int(day))
        except ValueError:
            continue
        if given <= posted:
            return given
    return None


def rbi(ctx: Context) -> list[Item]:
    """RBI speeches: dated groups of entries whose titles carry the credit.

    The group date is the day the RBI posted the speech, which can be weeks
    after delivery; many titles state the delivery day, which then decides the
    speaker's term.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        need("tableheader" in page, f"{url}: no dated speech table")
        current: date | None = None
        for m in re.finditer(
            r'class="tableheader"[^>]*><b>([A-Z][a-z]{2} \d{2}, \d{4})</b>|'
            r"<a class='link2' href=([^>\s]+)>(.*?)</a>(.*?)</tr>",
            page, re.S,
        ):
            if m.group(1):
                current = datetime.strptime(m.group(1), "%b %d, %Y").date()
                continue
            need(current is not None, "RBI entry before any date")
            link = absolute(url, m.group(2).strip("'\""))
            text = clean(m.group(3))
            pdf = re.search(r'href="(https://rbidocs[^"]+\.PDF)"', m.group(4), re.I)
            credit = _RBI_CREDIT.search(text)
            if credit:
                speakers = [(credit.group(1).strip(), credit.group(2))]
            else:
                hindi = _RBI_HINDI_LEAD.search(text)
                speakers = [("", hindi.group(1))] if hindi else [("", "")]
            hindi_text = bool(re.search(r"[\u0900-\u097F]", text))
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=text,
                language="hi" if hindi_text else "en", kind="speech", credit=text,
                published=timeparse.from_date(current, "listing date the RBI posted the speech"),
                event_date=_rbi_delivered(text, current),
                formats=("text", "pdf") if pdf else ("text",),
                extra={"speakers": speakers},
            ))
    need(bool(out), "RBI listing has no entries")
    return out


# ---------------------------------------------------------------- Banco de México
def banxico(ctx: Context) -> list[Item]:
    """Board speeches: "Title", Name, Role, with a dated PDF."""
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text("latin-1")
        rows = blocks(r'<TR><TD tag="\[current\]\.bm:referenceDate"[^>]*><SPAN[^>]*>(\d{2}/\d{2}/\d{2})\s*</span></td>\s*'
                      r'<TD tag="\[current\]\.bm:linkText"[^>]*>(.*?)</td></tr>', page)
        need(bool(rows), f"{url}: no speech rows")
        for m in rows:
            cell = m.group(2)
            link_m = re.search(r'<A HREF="([^"]+)"', cell, re.I)
            need(bool(link_m), "Banxico row without a document link")
            text = clean(re.sub(r"<A .*", "", cell, flags=re.S | re.I))
            title_m = re.match(r'"(.+?)",\s*(.*)$', text)
            title, credit = (title_m.group(1), title_m.group(2)) if title_m else (text, text)
            # The credit ends with "Name, Role del Banco de México"; an English
            # title may repeat it, so read the last pair.
            pairs = re.findall(r"([A-ZÁÉÍÓÚÑ][\w.áéíóúñ]+(?: [A-ZÁÉÍÓÚÑ][\w.áéíóúñ]+)+),\s*"
                               r"((?:Subgobernador|Subgobernadora|Gobernador|Gobernadora)[^,(\"]*)", credit)
            speakers = [pairs[-1]] if pairs else [("", "")]
            link = absolute(url, link_m.group(1))
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title,
                language="en" if "sólo en inglés" in text else "es", kind="speech", credit=credit,
                published=Published(provenance="listing shows one date, not stated as publication"),
                event_date=datetime.strptime(m.group(1), "%d/%m/%y").date(), formats=("pdf",),
                extra={"speakers": speakers},
            ))
    return out


# ---------------------------------------------------------------- Banque de France
_FR_MONTHS = {m: i for i, m in enumerate(
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(), 1)}
_FR_KINDS = {"discours": "speech", "interview": "interview", "audition": "testimony",
             "conférence de presse": "press-conference", "tribune": "publication", "vidéo": "interview"}
_FR_ROLE = r"(?i:(?:premier |première |second |seconde )?(?:sous-)?gouverneure?)"
_FR_NAME = r"[A-ZÉÈ][\w’'-]+(?: [A-ZÉÈ][\w’'-]+){1,2}"
# "gouverneur de la Banque de France, Emmanuel Moulin" and
# "Denis Beau, Premier sous-gouverneur": a title next to a name, either order.
_FR_ROLE_NAME = re.compile(rf"(?P<role>{_FR_ROLE})(?: de la Banque de France)?,?\s+(?P<name>{_FR_NAME})")
_FR_NAME_ROLE = re.compile(rf"(?P<name>{_FR_NAME}),?\s+(?P<role>{_FR_ROLE})\b")


def _fr_speakers(text: str) -> list[tuple[str, str]]:
    # Card summaries are cut from the page with the line breaks removed, which
    # glues words together ("Emmanuel MoulinGouverneur"): split them again.
    text = re.sub(r"([a-zéèêàù])([A-ZÉÈ])", r"\1 \2", text)
    found: dict[str, str] = {}
    for pattern in (_FR_NAME_ROLE, _FR_ROLE_NAME):
        for m in pattern.finditer(text):
            name = re.sub(r"^(?:D|De|Par)\s+", "", m.group("name").strip())
            found.setdefault(name, m.group("role").strip())
    return list(found.items())


def _fr_page_speakers(page: str) -> tuple[tuple[str, str], ...]:
    """Speakers the detail page names in its "Intervenant" field."""
    field_m = re.search(r"Intervenants? (.{3,300}?) Mise en ligne le", _main_text(page))
    return tuple(_fr_speakers(field_m.group(1))) if field_m else ()


def banque_de_france(ctx: Context) -> list[Item]:
    """Governors' interventions (Governor and deputy governors together).

    Cards show a cut summary; when it does not credit a speaker, the detail
    page's "Intervenant" field is read.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        cards = blocks(r'<a class="[^"]*search-result-card" href="([^"]+)"[^>]*title="([^"]*)"(.*?)</a>', page)
        need(bool(cards), f"{url}: no result cards")
        for m in cards:
            link = absolute(url, m.group(1))
            body = clean(m.group(3))
            day_m = re.search(r"(\d{1,2}) ([A-Za-zéûÉÛ]+) (\d{4})", body)
            need(bool(day_m), "Banque de France card without a date")
            month = _FR_MONTHS.get(day_m.group(2).lower())
            need(month is not None, f"unknown month {day_m.group(2)!r}")
            day = date(int(day_m.group(3)), month, int(day_m.group(1)))
            cat_m = re.search(r"Catégorie (.+?)(?: Thématiques|$)", body)
            category = (cat_m.group(1).strip().lower() if cat_m else "")
            kind = _FR_KINDS.get(category, "other")
            summary = body.split("Lire la suite", 1)[-1].split("Catégorie", 1)[0].strip()
            speakers = _fr_speakers(summary)
            undecided = pending = ""
            if not speakers and kind not in ("publication", "other"):
                found = detail(ctx, link, _fr_page_speakers)
                if found is None:
                    pending = "speaker not on the card and its page is not read yet"
                elif not found:
                    undecided = "no speaker named on the card or on its page"
                speakers = list(found or [])
            credit = ", ".join(f"{n}, {r}" for n, r in speakers) if speakers else summary[:200]
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=clean(m.group(2)),
                language="fr", kind=kind, credit=credit,
                published=timeparse.from_date(day, "card date"),
                formats=("video",) if category == "vidéo" else ("text",),
                extra={"speakers": speakers or [("", "")], "undecided": undecided, "pending": pending},
            ))
    return out


# ---------------------------------------------------------------- Bank of Japan
_JP_ROLES = ("副総裁", "総裁", "審議委員", "理事")


def _jp_split(credit: str) -> tuple[str, str]:
    for role in _JP_ROLES:  # 副総裁 before 総裁: the deputy title contains the head's
        if role in credit:
            name, _, _ = credit.partition(role)
            return name.strip(), role
    return credit.strip(), ""


def _jp_date(text: str) -> date:
    m = re.search(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日", text.replace("\u00a0", " "))
    need(bool(m), f"unreadable date {text!r}")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _jp_held(title: str, posted: date) -> date | None:
    """The day in "（12月18日）": the year is the posting year, or the one before across New Year."""
    m = re.search(r"（(\d{1,2})月(\d{1,2})日）", title)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    for year in (posted.year, posted.year - 1):
        try:
            held = date(year, month, day)
        except ValueError:
            return None
        if held <= posted:
            return held
    return None


def boj(ctx: Context) -> list[Item]:
    """BOJ "speeches, press conferences, statements" page.

    Speeches are listed by the day they were given, with the speaker; press
    conference transcripts by the day they were posted. The schedule of coming
    speeches is read as upcoming and never becomes a talk.
    """
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        tables = re.findall(r'<caption class="non-caption">表　(.*?)</caption>(.*?)</table>', page, re.S)
        need(bool(tables), f"{url}: no tables")
        seen_speeches = False
        for caption, table in tables:
            rows = re.findall(r"<tr>(.*?)</tr>", table, re.S)
            for row in rows:
                cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
                if not cells:
                    continue
                if "予定" in caption:  # coming speeches
                    if len(cells) < 3:
                        continue
                    name, role = _jp_split(clean(cells[1]))
                    day = _jp_date(clean(cells[0]))
                    out.append(Item(
                        route_id=ctx.route.id, key=f"schedule:{day}:{clean(cells[1])}:{clean(cells[2])}",
                        url=url, title=clean(cells[2]), language="ja", kind="speech",
                        credit=clean(cells[1]), event_date=day, upcoming=True,
                        extra={"speakers": [(name, role)]},
                    ))
                    continue
                link_m = re.search(r'<a href="([^"]+)"', cells[-1])
                if not link_m:
                    continue
                link = absolute(url, link_m.group(1))
                if len(cells) >= 3:  # speeches: date given, speaker, title
                    seen_speeches = True
                    name, role = _jp_split(clean(cells[1]))
                    title = clean(cells[2])
                    kind = "lecture" if "【講演】" in title else "remarks"
                    out.append(Item(
                        route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="ja",
                        kind=kind, credit=clean(cells[1]),
                        published=Published(provenance="listing shows the day of the speech only"),
                        event_date=_jp_date(clean(cells[0])),
                        formats=("pdf",) if link.lower().endswith(".pdf") else ("text",),
                        extra={"speakers": [(name, role)]},
                    ))
                else:  # press conferences: date posted, "<speaker>記者会見（day held）"
                    title = clean(cells[1])
                    credit = title.split("記者会見")[0].replace("定例", "")
                    name, role = _jp_split(credit)
                    posted = _jp_date(clean(cells[0]))
                    out.append(Item(
                        route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="ja",
                        kind="press-conference", credit=credit,
                        published=timeparse.from_date(posted, "掲載日 (date posted)"),
                        event_date=_jp_held(title, posted),
                        formats=("pdf",) if link.lower().endswith(".pdf") else ("text",),
                        variant="transcript", extra={"speakers": [(name, role)]},
                    ))
        need(seen_speeches, f"{url}: no speech rows")
    return out


# ---------------------------------------------------------------- People's Bank of China
_CN_TALK = re.compile(r"(讲话|致辞|演讲|发言|答记者问|接受.{0,12}采访|新闻发布会|记者会|署名文章|主旨|座谈会上)")


def pboc(ctx: Context) -> list[Item]:
    """PBoC news releases. Only entries whose full title names a speaker and
    a talk (speech, address, interview, press conference) can be talks."""
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        rows = blocks(r'<a href="(/goutongjiaoliu/[^"]+/index\.html)"[^>]*title="([^"]+)"[^>]*>.*?</a></td>\s*'
                      r'<td[^>]*>(\d{4}-\d{2}-\d{2})</td>', page)
        need(bool(rows), f"{url}: no dated entries")
        for m in rows:
            link = absolute(url, m.group(1))
            title = clean(m.group(2))
            kind = "speech" if _CN_TALK.search(title) else "news"
            speakers = []
            role_m = _CN_ROLE_NAME.search(title)
            if role_m:
                speakers.append((role_m.group(2), role_m.group(1)))
            else:
                lead = _CN_LEAD_NAME.match(title)
                if lead:
                    speakers.append((lead.group(1), ""))
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="zh",
                kind=kind, credit=", ".join(n for n, _ in speakers),
                published=timeparse.from_date(date.fromisoformat(m.group(3)), "listing date"),
                formats=("text",), extra={"speakers": speakers or [("", "")]},
            ))
    return out


# "行长潘功胜" or "副行长宣昌能": a title next to a name.
_CN_ROLE_NAME = re.compile(r"(副行长|行长)([\u4e00-\u9fff]{2,3}?)(?=在|出席|接受|：|:|就|答|表示|会见|主持|署名|发表|，|,)")
# A title that opens with the speaker: "潘功胜在...上的讲话", "潘功胜接受...采访".
_CN_LEAD_NAME = re.compile(r"^([\u4e00-\u9fff]{2,3}?)(?=在|出席|接受|：|:|就|答|发表|署名)")


# ---------------------------------------------------------------- Banco Central de la República Argentina
_AR_MONTHS = {m: i for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(), 1)}
# Words for remarks or a recording of them in a Presidencia entry's title.
_AR_TALK = re.compile(r"(conferencia|discurso|palabras|exposici[oó]n|entrevista|presentaci[oó]n)", re.I)
# Material on the page itself: an embedded player, or the head's words under
# a heading such as "Palabras iniciales del presidente". A link to the bank's
# video channel or a report of the event is neither.
_AR_RECORDING = re.compile(r"<iframe\b[^>]*\bsrc=\"https://www\.youtube(?:-nocookie)?\.com/embed/|<video\b|\.mp4\b")
_AR_REMARKS = re.compile(r"<h[1-6][^>]*>\s*(?:palabras|discurso|exposici[oó]n|mensaje)\b[^<]*\bdel presidente\b"
                         r"[^<]*</h[1-6]>", re.I)
# The credit for taking part: "La conferencia estuvo a cargo del presidente
# del BCRA, Santiago Bausili". A name next to "presidente" elsewhere on the
# page, such as the President of the Republic closing an event, is no credit.
_AR_WHO = re.compile(r"(?i:a cargo del|encabezad[ao] por el|palabras(?: \w+)? del|discurso del|expuso el) "
                     r"(?:presidente|gobernador)(?: del (?:BCRA|Banco Central[^,]*))?,?\s+"
                     r"([A-ZÁÉÍÓÚ][a-záéíóú]+ [A-ZÁÉÍÓÚ][a-záéíóú]+)")


def _ar_page(page: str) -> dict:
    """Who the news page credits with taking part, and the material it carries."""
    who = _AR_WHO.search(clean(page))
    return {"speaker": who.group(1) if who else "", "recording": bool(_AR_RECORDING.search(page)),
            "remarks": bool(_AR_REMARKS.search(page))}


def bcra(ctx: Context) -> list[Item]:
    """BCRA news. Entries filed under Presidencia are read for a credit and for
    material - the head's remarks or a recording. A Presidencia page carrying
    neither waits for its material when its title names a talk, and is news
    otherwise; everything else is news."""
    out = []
    for url in ctx.listing_urls():
        page = ctx.get(url).text()
        entries = blocks(r"(\d{2}) de ([a-z]+) de (\d{4})\s*</[^>]+>\s*(?:<[^>]+>\s*)*"
                         r'<a[^>]+href="(https://www\.bcra\.gob\.ar/noticias/[^"]+)"[^>]*>(.*?)</a>(.*?)'
                         r"(?=\d{2} de [a-z]+ de \d{4}\s*</|$)", page)
        need(bool(entries), f"{url}: no dated news entries")
        for m in entries:
            month = _AR_MONTHS.get(m.group(2))
            need(month is not None, f"unknown month {m.group(2)!r}")
            day = date(int(m.group(3)), month, int(m.group(1)))
            link = m.group(4)
            title = clean(m.group(5))
            tail = clean(m.group(6))[:400]
            presidency = "Presidencia" in tail
            kind = "news"
            speakers = [("", "")]
            formats: tuple[str, ...] = ("text",)
            pending = ""
            recheck = False
            if presidency:
                found = detail(ctx, link, _ar_page,
                               settled=lambda v: bool(v["speaker"] and (v["remarks"] or v["recording"])))
                if found is None:
                    pending = "the news page, which shows its credit and any remarks or recording, is not read yet"
                elif found["remarks"] or found["recording"] or _AR_TALK.search(title):
                    kind = "press-conference" if "conferencia" in title.lower() else "speech"
                    if found["speaker"]:
                        speakers = [(found["speaker"], "presidente")]
                    formats = (("text",) if found["remarks"] else ()) + (("video",) if found["recording"] else ())
                    # A talk whose page shows no remarks or recording yet: the
                    # page is read again for them while the listing is unchanged.
                    recheck = not formats
            out.append(Item(
                route_id=ctx.route.id, key=canonical_url(link), url=link, title=title, language="es",
                kind=kind, credit=", ".join(n for n, _ in speakers if n),
                published=timeparse.from_date(day, "listing date"), formats=formats,
                extra={"speakers": speakers, "presidency": presidency, "pending": pending, "recheck": recheck},
            ))
    return out
