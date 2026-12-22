"""Each office's channel, read from pages recorded from the live sites.

Intent: the approved plan's per-office channel check - a real entry by the
head in office and a credible exclusion where the channel shows one, kept as
minimal fixtures. The pages were recorded with
`cbtalks check-sources --record tests/fixtures/sources`; every expected value
below was read off those pages by hand.
"""
import dataclasses
import re
import unittest
from datetime import date, datetime, timezone
from functools import lru_cache

from cbtalks.adapters import ADAPTERS, Context
from cbtalks.attribution import decide
from cbtalks.fetch import FetchError
from cbtalks.registry import REGISTRY

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)


@lru_cache(maxsize=None)
def read(office_id):
    """Every entry on the office's recorded channel, with its attribution, by URL."""
    office = REGISTRY.office(office_id)
    out = {}
    for route in office.routes:
        ctx = Context(office=office, route=route, now=NOW, mode="check", _get=REC.get)
        for item in ADAPTERS[route.adapter](ctx):
            out.setdefault(item.url, (item, decide(office, item)))
    return out


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


class Channels(unittest.TestCase):
    def entry(self, office_id, url_part):
        found = [v for url, v in read(office_id).items() if url_part in url or url_part in v[0].title]
        self.assertEqual(len(found), 1, f"{office_id}: {url_part} found {len(found)} times")
        return found[0]

    def head(self, office_id, url_part, speaker):
        item, decision = self.entry(office_id, url_part)
        self.assertEqual((decision.outcome, decision.speaker), ("head", speaker))
        return item, decision

    def excluded(self, office_id, url_part, outcome):
        item, decision = self.entry(office_id, url_part)
        self.assertEqual(decision.outcome, outcome)
        self.assertFalse(decision.accepted)

    def test_federal_reserve(self):
        item, _ = self.head("us", "warsh20261116a", "Kevin M. Warsh")
        self.assertEqual((item.published.at, item.published.precision), (utc(2026, 11, 16, 17, 0), "minute"))
        self.excluded("us", "bowman20261218a", "non-head")

    def test_bank_of_england(self):
        item, _ = self.head("uk", "andrew-bailey-speech-at-joint-fca-and-boe-event-at-bloomberg", "Andrew Bailey")
        self.assertEqual(item.published.at, utc(2026, 12, 7, 9, 15))
        # Another Bank of England speaker named Bailey.
        self.excluded("uk", "david-bailey-speech-at-the-international-finance-and-banking-society-conference", "non-head")
        self.excluded("uk", "five-reasons-for-50-speech-by-catherine-l-mann", "non-head")

    def test_european_central_bank(self):
        item, decision = self.head("ea", "ecb.is261217~6ec8abb070.en.html", "Christine Lagarde")
        self.assertEqual(decision.co_speakers, ("Boris Vujčić",))
        # The feed does not say which language the talk was given in, so the
        # English page is one version, not the original.
        self.assertEqual((item.kind, item.variant, item.published.at),
                         ("press-conference", "version", utc(2026, 12, 17, 14, 0)))
        self.excluded("ea", "ecb.sp261221~52c73f342b.en.pdf", "non-head")
        self.excluded("ea", "ecb.pr261221_1~3342f1c4a1.en.html", "not-talk")

    def test_bank_of_canada(self):
        text, _ = self.head("ca", "/2026/12/financial-stability-in-the-age-of-ai/", "Tiff Macklem")
        # The feed's clock is Eastern wall time labelled +00:00, which nothing
        # on a text entry confirms; only its day is kept.
        self.assertEqual((text.published.at, text.published.local_date, text.published.precision),
                         (None, date(2026, 12, 15), "date"))
        # The bank publishes English and French and calls neither the original.
        # The page names its French version, which joins the two as one talk.
        self.assertEqual((text.variant, text.refs),
                         ("version", ("https://www.banqueducanada.ca/2026/12/la-stabilite-financiere-a-lere-de-lia",)))
        # The summary page says it is one and links the full speech.
        summary, _ = self.head("ca", "/2026/12/ai-brings-new-risks-to-financial-stability/", "Tiff Macklem")
        self.assertEqual(summary.variant, "summary")
        self.assertIn("https://www.bankofcanada.ca/2026/12/financial-stability-in-the-age-of-ai", summary.refs)
        opening, _ = self.head("ca", "opening-statement-2026-12-09", "Tiff Macklem")
        self.assertEqual(opening.refs, ("https://www.banqueducanada.ca/2026/12/declaration-preliminaire-2026-12-09",))
        # Neither a webcast page nor the feed says whether a stream has played,
        # so the webcast of that speech and the questions afterwards are not
        # material, even days after their start.
        self.excluded("ca", "speech-greater-vancouver-board-of-trade-2026-12-15", "upcoming")
        self.excluded("ca", "media-availability-greater-vancouver-board-trade-2026-12-15", "upcoming")
        self.excluded("ca", "speech-economic-club-of-canada-2026-11-24", "upcoming")

    def test_bank_of_canada_webcast_stays_upcoming_across_its_start(self):
        # The page embeds the same player before and after the stream; nothing
        # authorised says it played. Announced "(14:35 (ET) approx.)" on 15 Dec.
        office = REGISTRY.office("ca")
        route = office.routes[0]

        def webcast(now):
            ctx = Context(office=office, route=route, now=now, mode="check", _get=REC.get)
            item = next(i for i in ADAPTERS[route.adapter](ctx)
                        if "speech-greater-vancouver-board-of-trade-2026-12-15" in i.url)
            return decide(office, item)

        before, after = webcast(utc(2026, 12, 15, 19, 30)), webcast(utc(2026, 12, 15, 19, 40))
        self.assertEqual((before.outcome, before.accepted), ("upcoming", False))
        self.assertEqual((after.outcome, after.accepted), ("upcoming", False))
        self.assertEqual(after.reason, "webcast: no page or feed shows whether its stream has played")
        self.assertNotEqual(before.reason, after.reason)

    def test_bundesbank(self):
        item, _ = self.head("de", "aktuelle-wirtschafts-und-finanzthemen-1017890", "Joachim Nagel")
        self.assertEqual((item.event_date, item.published.at), (date(2026, 12, 7), None))
        self.excluded("de", "graduation-speech-at-goethe-university-1018780", "non-head")

    def test_banque_de_france(self):
        item, _ = self.head("fr", "france-info-nous-ne-voyons-pas-de-spirale-inflationniste", "Emmanuel Moulin")
        self.assertEqual((item.published.local_date, item.published.precision), (date(2026, 12, 21), "date"))
        self.excluded("fr", "leconomiste-au-service-de-la-politique-economique", "non-head")
        # Neither the card nor the page names a speaker: withheld, not guessed.
        self.excluded("fr", "la-crainte-dune-fuite-des-depots-liee-leuro-numerique-est-infondee", "ambiguous")

    def test_entry_whose_deciding_page_is_not_read_stays_pending(self):
        # A French entry naming no speaker on its card, and BCRA Presidencia
        # entries with and without a talk word in their titles, whose news
        # pages cannot be read this time.
        for office_id, url_part in (("fr", "la-crainte-dune-fuite-des-depots"), ("ar", "conferencia-prensa-ipom"),
                                    ("ar", "jornadas-monetarias-bancarias-2026")):
            office = REGISTRY.office(office_id)
            route = office.routes[0]

            def get(url, **kwargs):
                if url_part in url:
                    raise FetchError("network", "timed out")
                return REC.get(url, **kwargs)

            ctx = Context(office=office, route=route, now=NOW, mode="check", _get=get)
            item = next(i for i in ADAPTERS[route.adapter](ctx) if url_part in i.url)
            with self.subTest(entry=url_part):
                self.assertEqual(decide(office, item).outcome, "pending")

    def test_banca_d_italia(self):
        item, _ = self.head("it", "20261123-panetta", "Fabio Panetta")
        self.assertEqual(item.event_date, date(2026, 11, 23))

    def test_reserve_bank_of_india(self):
        item, _ = self.head("in", "BS_SpeechesView.aspx?Id=1593", "Sanjay Malhotra")
        self.assertEqual((item.event_date, item.published.local_date), (date(2026, 11, 27), date(2026, 11, 27)))
        # Posted on 7 December; the title says it was given on 20 November.
        deputy, _ = self.entry("in", "BS_SpeechesView.aspx?Id=1595")
        self.assertEqual((deputy.event_date, deputy.published.local_date), (date(2026, 11, 20), date(2026, 12, 7)))
        self.excluded("in", "BS_SpeechesView.aspx?Id=1595", "non-head")

    def test_bank_of_japan(self):
        item, _ = self.head("jp", "ko261130a", "Kazuo Ueda")
        self.assertEqual(item.event_date, date(2026, 11, 30))
        # Posted on 21 December, the transcript of the press conference held on 18 December.
        transcript, _ = self.head("jp", "kk261221a", "Kazuo Ueda")
        self.assertEqual((transcript.event_date, transcript.published.local_date, transcript.variant),
                         (date(2026, 12, 18), date(2026, 12, 21), "transcript"))
        self.excluded("jp", "ko261127a", "non-head")
        self.excluded("jp", "日本経済団体連合会審議員会における講演", "upcoming")

    def test_banco_de_mexico(self):
        self.head("mx", "{AF9CC986-7880-674E-9519-581EB6A3A899}", "Victoria Rodríguez Ceja")
        self.excluded("mx", "{1B4D6F90-A167-D43B-AA56-DB9B752874A6}", "non-head")

    def test_banco_central_de_la_republica_argentina(self):
        item, _ = self.head("ar", "conferencia-prensa-ipom-tercer-trimestre-2026", "Santiago Bausili")
        self.assertEqual((item.kind, item.formats), ("press-conference", ("text", "video")))
        self.excluded("ar", "swap-con-el-banco-popular-de-china", "not-talk")
        self.excluded("ar", "anuncio-jornadas-monetarias-y-bancarias-del-bcra-2026", "not-talk")
        # A report of a conference that links the bank's video channel but
        # carries neither remarks nor a player is news; the President of the
        # Republic it names as "presidente" is not credited either.
        self.excluded("ar", "jornadas-monetarias-bancarias-2026-crecimiento", "not-talk")

    def test_bcra_conference_page_is_a_talk_only_with_material_and_a_credit(self):
        office = REGISTRY.office("ar")
        route = office.routes[0]
        page_url = "https://www.bcra.gob.ar/noticias/conferencia-prensa-ipom-tercer-trimestre-2026/"
        credit = ("La conferencia estuvo a cargo del presidente del BCRA, Santiago Bausili, "
                  "acompañado por el vicepresidente, Vladimir Werning.")

        def decision(edit):
            def get(url, **kwargs):
                doc = REC.get(url, **kwargs)
                if url != page_url:
                    return doc
                return dataclasses.replace(doc, body=edit(doc.body.decode("utf-8")).encode("utf-8"))

            ctx = Context(office=office, route=route, now=NOW, mode="check", _get=get)
            return decide(office, next(i for i in ADAPTERS[route.adapter](ctx) if i.url == page_url))

        # Without its player and the President's opening remarks the page keeps
        # "Conferencia" in its title and its credit to Santiago Bausili: a talk
        # whose material has not appeared.
        bare = decision(lambda page: re.sub(
            r"<iframe\b.*?</iframe>|<h2>Palabras iniciales del presidente</h2>", "", page, flags=re.S))
        self.assertEqual((bare.outcome, bare.accepted), ("upcoming", False))
        # The remarks under their heading, with the President named only as absent.
        uncredited = decision(lambda page: page.replace(credit, (
            "En ausencia del presidente del BCRA, Santiago Bausili, la conferencia estuvo a cargo "
            "del vicepresidente, Vladimir Werning.")))
        self.assertEqual((uncredited.outcome, uncredited.accepted), ("ambiguous", False))

    def test_reserve_bank_of_australia(self):
        item, _ = self.head("au", "mc-gov-2026-12-08", "Michele Bullock")
        # The list gives the time the press conference began, which is not a publication time.
        self.assertEqual((item.kind, item.event_date, item.published.at, item.published.precision),
                         ("press-conference", date(2026, 12, 8), None, None))
        self.assertEqual(item.formats, ("text", "audio"))
        # A panel listed with only its video.
        video, _ = self.head("au", "From Cash to Stablecoins", "Michele Bullock")
        self.assertEqual((video.url, video.formats), ("https://youtu.be/8dTt5cLfToU", ("video",)))
        self.excluded("au", "sp-ag-2026-12-15", "non-head")

    def test_banco_central_do_brasil(self):
        item, decision = self.head("br", "REF%20outubro%202026", "Gabriel Galípolo")
        self.assertEqual(decision.co_speakers, ("Ailton Aquino", "Paulo Picchetti"))
        self.assertEqual((item.published.at, item.published.precision), (utc(2026, 10, 27, 14, 8, 33), "second"))
        self.excluded("br", "RPM%20_4T2026_17_12_26.pdf", "non-head")

    def test_bank_of_russia(self):
        item, _ = self.head("ru", "?id=33083", "Elvira Nabiullina")
        self.assertEqual(item.published.at, utc(2026, 12, 18, 12, 30))
        self.excluded("ru", "?id=33075", "notice")
        self.excluded("ru", "?id=33053", "non-head")
        self.excluded("ru", "?id=33080", "not-talk")

    def test_south_african_reserve_bank(self):
        item, _ = self.head("za", "kganyago-sunday-times-awards", "Lesetja Kganyago")
        self.assertEqual((item.published.local_date, item.published.at), (date(2026, 11, 12), None))
        self.excluded("za", "cassim-fmd-cocktail", "non-head")

    def test_bank_of_korea(self):
        item, _ = self.head("kr", "nttId=11067823", "Hyun Song Shin")
        self.assertEqual((item.kind, item.published.local_date), ("interview", date(2026, 12, 15)))
        self.excluded("kr", "nttId=10091465", "non-head")

    def test_central_bank_of_turkiye(self):
        # The speech and its slides are two pieces of one talk.
        for part in ("konusmab12_11_2026", "SunumB12_11_2026.pdf"):
            item, _ = self.head("tr", part, "Fatih Karahan")
            self.assertEqual(item.talk_ref, "tcmb:b12_11_2026")

    def test_bank_indonesia(self):
        self.head("id", "Sambutan-GBI-PTBI-2026.aspx", "Destry Damayanti")
        self.head("id", "Sambutan-GBI-PTBI-2025.aspx", "Perry Warjiyo")


if __name__ == "__main__":
    unittest.main()
