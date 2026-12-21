"""Each office's channel, read from pages recorded from the live sites.

Intent: the approved plan's per-office channel check - a real entry by the
head in office and a credible exclusion where the channel shows one, kept as
minimal fixtures. The pages were recorded with
`cbtalks check-sources --record tests/fixtures/sources`; every expected value
below was read off those pages by hand.
"""
import unittest
from datetime import date, datetime, timezone
from functools import lru_cache

from cbtalks.adapters import ADAPTERS, Context
from cbtalks.attribution import decide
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
        self.assertEqual((item.kind, item.published.at), ("press-conference", utc(2026, 12, 17, 14, 0)))
        self.excluded("ea", "ecb.sp261221~52c73f342b.en.pdf", "non-head")
        self.excluded("ea", "ecb.pr261221_1~3342f1c4a1.en.html", "not-talk")

    def test_bank_of_canada(self):
        item, _ = self.head("ca", "/2026/12/ai-brings-new-risks-to-financial-stability/", "Tiff Macklem")
        self.assertEqual((item.published.at, item.published.precision), (utc(2026, 12, 15, 19, 20, 46), "second"))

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

    def test_banca_d_italia(self):
        item, _ = self.head("it", "20261123-panetta", "Fabio Panetta")
        self.assertEqual(item.event_date, date(2026, 11, 23))

    def test_reserve_bank_of_india(self):
        self.head("in", "BS_SpeechesView.aspx?Id=1593", "Sanjay Malhotra")
        self.excluded("in", "BS_SpeechesView.aspx?Id=1595", "non-head")

    def test_bank_of_japan(self):
        item, _ = self.head("jp", "ko261130a", "Kazuo Ueda")
        self.assertEqual(item.event_date, date(2026, 11, 30))
        self.excluded("jp", "ko261127a", "non-head")
        self.excluded("jp", "日本経済団体連合会審議員会における講演", "upcoming")

    def test_banco_de_mexico(self):
        self.head("mx", "{AF9CC986-7880-674E-9519-581EB6A3A899}", "Victoria Rodríguez Ceja")
        self.excluded("mx", "{1B4D6F90-A167-D43B-AA56-DB9B752874A6}", "non-head")

    def test_banco_central_de_la_republica_argentina(self):
        item, _ = self.head("ar", "conferencia-prensa-ipom-tercer-trimestre-2026", "Santiago Bausili")
        self.assertEqual(item.kind, "press-conference")
        self.excluded("ar", "swap-con-el-banco-popular-de-china", "not-talk")

    def test_reserve_bank_of_australia(self):
        item, _ = self.head("au", "mc-gov-2026-12-08", "Michele Bullock")
        self.assertEqual((item.kind, item.published.at), ("press-conference", utc(2026, 12, 8, 4, 30)))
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
        speech, _ = self.head("tr", "konusmab12_11_2026", "Fatih Karahan")
        slides, _ = self.head("tr", "SunumB12_11_2026.pdf", "Fatih Karahan")
        self.assertEqual(speech.talk_ref, slides.talk_ref)

    def test_bank_indonesia(self):
        self.head("id", "Sambutan-GBI-PTBI-2026.aspx", "Destry Damayanti")
        self.head("id", "Sambutan-GBI-PTBI-2025.aspx", "Perry Warjiyo")


if __name__ == "__main__":
    unittest.main()
