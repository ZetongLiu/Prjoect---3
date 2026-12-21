"""The offices the tracker follows and the official channels it reads.

Scope: the heads of the 19 national central banks of the G20 members plus the
President of the ECB. Each head's term was checked against the bank's own
appointment page named in `evidence`; update this file when an office changes
hands (the tracker withholds talks credited with the head's title to a name it
does not know, and the coverage view shows them).
"""
from __future__ import annotations

from datetime import date

from .registry_types import Head, Office, Registry, Route

D = date.fromisoformat

OFFICES = [
    Office(
        id="us", jurisdiction="United States", bank="Federal Reserve Board", title="Chair",
        heads=(
            Head("Jerome H. Powell", ("Powell",), D("2018-02-05"), D("2026-05-21"),
                 evidence="https://www.federalreserve.gov/newsevents/pressreleases/other20260515a.htm"),
            Head("Kevin M. Warsh", ("Warsh",), D("2026-05-22"),
                 evidence="https://www.federalreserve.gov/newsevents/pressreleases/other20260522a.htm"),
        ),
        head_roles=(r"\bchair(man)?\b",), deputy_roles=(r"vice chair", r"\bgovernor\b", r"president"),
        leadership_url="https://www.federalreserve.gov/aboutthefed/bios/board/default.htm",
        routes=(Route(
            id="us-fed-speeches", url="https://www.federalreserve.gov/feeds/speeches_and_testimony.xml",
            adapter="fed", language="en", tz="America/New_York",
            reconcile_urls=("https://www.federalreserve.gov/feeds/speeches.xml",
                            "https://www.federalreserve.gov/feeds/testimony.xml"),
            note="Board members only; Reserve Bank presidents are not in this feed.",
        ),),
        unread=("The Chair's press conferences after FOMC meetings are published on the monetary "
                "policy pages, not in this feed, and are not read."),
    ),
    Office(
        id="uk", jurisdiction="United Kingdom", bank="Bank of England", title="Governor",
        heads=(Head("Andrew Bailey", ("Andrew Bailey",), D("2020-03-16"),
                    evidence="https://www.bankofengland.co.uk/about/people/andrew-bailey-biography"),),
        head_roles=(r"\bgovernor\b",), deputy_roles=(r"deputy governor",),
        routes=(Route(id="uk-boe-speeches", url="https://www.bankofengland.co.uk/rss/speeches",
                      adapter="boe", language="en", tz="Europe/London"),),
    ),
    Office(
        id="ea", jurisdiction="Euro area", bank="European Central Bank", title="President",
        heads=(Head("Christine Lagarde", ("Christine Lagarde", "Lagarde"), D("2019-11-01"),
                    evidence="https://www.ecb.europa.eu/ecb/decisions/eb/html/index.en.html"),),
        head_roles=(r"\bpresident\b",), deputy_roles=(r"vice-?president", r"member of the executive board"),
        routes=(Route(id="ea-ecb-press", url="https://www.ecb.europa.eu/rss/press.html",
                      adapter="ecb", language="en", tz="Europe/Berlin"),),
    ),
    Office(
        id="ca", jurisdiction="Canada", bank="Bank of Canada", title="Governor",
        heads=(Head("Tiff Macklem", ("Tiff Macklem",), D("2020-06-03"),
                    evidence="https://www.bankofcanada.ca/profile/tiff-macklem/"),),
        head_roles=(r"^governor$", r"^gouverneure?$"), deputy_roles=(r"deputy governor", r"sous-gouverneur"),
        routes=(Route(id="ca-boc-speeches", url="https://www.bankofcanada.ca/content_type/speeches/feed/",
                      adapter="boc", language="en", tz="America/Toronto"),
                # Each page links its version in the other official language,
                # which joins the two versions of one talk.
                Route(id="ca-boc-discours", url="https://www.banqueducanada.ca/content_type/discours/feed/",
                      adapter="boc", language="fr", tz="America/Toronto",
                      note="The French versions of the same speeches and webcasts.")),
    ),
    Office(
        id="de", jurisdiction="Germany", bank="Deutsche Bundesbank", title="President",
        heads=(Head("Joachim Nagel", ("Joachim Nagel",), D("2022-01-01"),
                    evidence="https://www.bundesbank.de/de/bundesbank/organisation/vorstand"),),
        head_roles=(r"prasident",), deputy_roles=(r"vizeprasident", r"vorstandsmitglied"),
        routes=(Route(id="de-buba-speeches", url="https://www.bundesbank.de/de/presse/reden",
                      adapter="bundesbank", language="de", tz="Europe/Berlin"),),
    ),
    Office(
        id="fr", jurisdiction="France", bank="Banque de France", title="Governor",
        heads=(Head("Emmanuel Moulin", ("Emmanuel Moulin",), D("2026-06-02"),
                    evidence="https://www.banque-france.fr/fr/communiques-de-presse/emmanuel-moulin-est-nomme-gouverneur-de-la-banque-de-france"),),
        head_roles=(r"^gouverneure?$",), deputy_roles=(r"sous-gouverneur",),
        routes=(Route(id="fr-bdf-interventions",
                      url="https://www.banque-france.fr/fr/recherche?f%5B0%5D=global_search_facet%3Agovernance_interventions",
                      adapter="banque_de_france", language="fr", tz="Europe/Paris",
                      reconcile_urls=("https://www.banque-france.fr/fr/recherche?f%5B0%5D=global_search_facet%3Agovernance_interventions&page=1",)),),
    ),
    Office(
        id="it", jurisdiction="Italy", bank="Banca d'Italia", title="Governor",
        heads=(Head("Fabio Panetta", ("Fabio Panetta",), D("2023-11-01"),
                    evidence="https://www.bancaditalia.it/chi-siamo/organizzazione/governatore/index.html"),),
        head_roles=(r"^governatore",), deputy_roles=(r"direttore generale", r"vice direttric?e generale"),
        routes=(Route(id="it-bdi-governor", url="https://www.bancaditalia.it/pubblicazioni/interventi-governatore/",
                      adapter="bancaditalia", language="it", tz="Europe/Rome",
                      reconcile_urls=("https://www.bancaditalia.it/pubblicazioni/interventi-governatore/integov{year}/index.html",),
                      note="Governor-only index; it never lists other officials."),),
    ),
    Office(
        id="in", jurisdiction="India", bank="Reserve Bank of India", title="Governor",
        heads=(Head("Sanjay Malhotra", ("Sanjay Malhotra",), D("2024-12-11"),
                    evidence="https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=59440"),),
        head_roles=(r"^governor$", r"^गवर्नर$"), deputy_roles=(r"deputy governor", r"उप\s*गवर्नर", r"executive director"),
        routes=(Route(id="in-rbi-speeches", url="https://rbi.org.in/SCRIPTS/BS_ViewSpeeches.aspx",
                      adapter="rbi", language="en", tz="Asia/Kolkata"),),
    ),
    Office(
        id="jp", jurisdiction="Japan", bank="Bank of Japan", title="Governor",
        heads=(Head("Kazuo Ueda", ("植田", "植田和男", "Ueda"), D("2023-04-09"),
                    evidence="https://www.boj.or.jp/about/press/koen_speaker/index.htm"),),
        head_roles=(r"^総裁$",), deputy_roles=(r"副総裁", r"審議委員", r"理事"),
        routes=(Route(id="jp-boj-press", url="https://www.boj.or.jp/about/press/index.htm",
                      adapter="boj", language="ja", tz="Asia/Tokyo",
                      reconcile_urls=("https://www.boj.or.jp/about/press/koen_{year}/index.htm",)),),
    ),
    Office(
        id="mx", jurisdiction="Mexico", bank="Banco de México", title="Governor",
        heads=(
            # Earlier governors: the speech list goes back to 2006 and credits them.
            Head("Guillermo Ortiz", ("Guillermo Ortiz",), D("1998-01-01"), D("2009-12-31")),
            Head("Agustín Carstens", ("Agustín Carstens",), D("2010-01-01"), D("2017-11-30")),
            Head("Alejandro Díaz de León", ("Alejandro Díaz de León", "Díaz de León"), D("2017-12-01"), D("2021-12-31")),
            Head("Victoria Rodríguez Ceja", ("Victoria Rodríguez",), D("2022-01-01"),
                 evidence="https://www.banxico.org.mx/publicaciones-y-prensa/discursos/discursos-junta-gobierno-pala.html"),
        ),
        head_roles=(r"^gobernadora?\b",), deputy_roles=(r"subgobernador",),
        routes=(Route(id="mx-banxico-speeches",
                      url="https://www.banxico.org.mx/publicaciones-y-prensa/discursos/discursos-junta-gobierno-pala.html",
                      adapter="banxico", language="es", tz="America/Mexico_City"),),
    ),
    Office(
        id="cn", jurisdiction="China", bank="People's Bank of China", title="Governor",
        heads=(Head("Pan Gongsheng", ("潘功胜",), D("2023-07-25"),
                    evidence="https://www.pbc.gov.cn/rmyh/105226/105442/index.html"),),
        head_roles=(r"^行长$",), deputy_roles=(r"副行长",),
        routes=(Route(id="cn-pboc-news", url="https://www.pbc.gov.cn/goutongjiaoliu/113456/index.html",
                      adapter="pboc", language="zh", tz="Asia/Shanghai"),),
    ),
    Office(
        id="ar", jurisdiction="Argentina", bank="Banco Central de la República Argentina", title="President",
        heads=(Head("Santiago Bausili", ("Santiago Bausili", "Bausili"), D("2023-12-11"),
                    evidence="https://www.bcra.gob.ar/en/presidencia-y-vicepresidencia/"),),
        head_roles=(r"^presidente$",), deputy_roles=(r"vicepresidente",),
        routes=(Route(id="ar-bcra-news", url="https://www.bcra.gob.ar/noticias/",
                      adapter="bcra", language="es", tz="America/Argentina/Buenos_Aires"),),
    ),
    Office(
        id="au", jurisdiction="Australia", bank="Reserve Bank of Australia", title="Governor",
        heads=(Head("Michele Bullock", ("Michele Bullock",), D("2023-09-18"),
                    evidence="https://www.rba.gov.au/about-rba/boards/monetary-policy-board.html"),),
        head_roles=(r"^governor$",), deputy_roles=(r"deputy governor", r"assistant governor"),
        routes=(Route(id="au-rba-speeches", url="https://www.rba.gov.au/speeches/",
                      adapter="rba", language="en", tz="Australia/Sydney",
                      note="Every talk by the bank's officers, Governor's media conferences included."),),
        # Testimony entries link Parliament's own transcript.
        link_hosts=("aph.gov.au",),
    ),
    Office(
        id="br", jurisdiction="Brazil", bank="Banco Central do Brasil", title="Governor",
        heads=(Head("Gabriel Galípolo", ("Galípolo", "Galipolo"), D("2025-01-01"),
                    evidence="https://www.bcb.gov.br/acessoinformacao/diretoria"),),
        head_roles=(r"^presidente$",), deputy_roles=(r"diretor", r"procurador", r"secretário"),
        routes=(Route(id="br-bcb-discursos", url="https://www.bcb.gov.br/api/servico/sitebcb/discursos?ano={year}",
                      adapter="bcb", language="pt", tz="America/Sao_Paulo",
                      reconcile_urls=("https://www.bcb.gov.br/api/servico/sitebcb/discursos?ano={previous_year}",),
                      note="The list the bank's speeches page loads, one year at a time."),),
    ),
    Office(
        id="ru", jurisdiction="Russia", bank="Bank of Russia", title="Governor",
        # The stem matches the name in every grammatical case.
        heads=(Head("Elvira Nabiullina", ("Набиуллин*", "Nabiullina"), D("2013-06-24"),
                    evidence="https://www.cbr.ru/about_br/bor/"),),
        head_roles=(r"^председател",), deputy_roles=(r"заместител",),
        routes=(Route(id="ru-cbr-events", url="https://www.cbr.ru/rss/eventrss",
                      adapter="cbr", language="ru", tz="Europe/Moscow",
                      note="Events and comments feed: talks, statements and news together."),),
    ),
    Office(
        id="sa", jurisdiction="Saudi Arabia", bank="Saudi Central Bank", title="Governor",
        heads=(Head("Ayman Alsayari", ("أيمن السياري", "Ayman Alsayari", "Ayman Al-Sayari"), None,
                    evidence="https://www.sama.gov.sa/en-US/About/Pages/Governor.aspx"),),
        head_roles=(r"^محافظ", r"^governor$"), deputy_roles=(r"نائب", r"deputy"),
        gap=("The speeches page draws its list by script from a SharePoint list; no public "
             "machine-readable listing or feed was found, so no talks are read."),
    ),
    Office(
        id="za", jurisdiction="South Africa", bank="South African Reserve Bank", title="Governor",
        heads=(Head("Lesetja Kganyago", ("Lesetja Kganyago", "Kganyago"), D("2014-11-09"),
                    evidence="https://www.resbank.co.za/en/home/about-us/executive"),),
        head_roles=(r"^governor$",), deputy_roles=(r"deputy governor",),
        routes=(Route(id="za-sarb-speeches",
                      url=("https://www.resbank.co.za/bin/sarb/solr/searchForPublication?operator=none"
                           "&tagsListAuthored=SARB%3APublications%2Fspeeches&childTagSelected=&parentTag="
                           "&rows=25&start=0&year=&sort=publishDate_desc"),
                      adapter="sarb", language="en", tz="Africa/Johannesburg",
                      note="The search service the bank's speeches page uses."),),
    ),
    Office(
        id="kr", jurisdiction="South Korea", bank="Bank of Korea", title="Governor",
        heads=(
            Head("Rhee Chang-yong", ("이창용", "Rhee Chang-yong"), D("2022-04-21"), D("2026-04-20")),
            Head("Hyun Song Shin", ("신현송", "Hyun Song Shin", "Shin, Hyun Song"), D("2026-04-21"),
                 evidence="https://www.bok.or.kr/eng/main/contents.do?menuNo=400243"),
        ),
        head_roles=(r"^총재$", r"^governor$"), deputy_roles=(r"부총재", r"위원", r"deputy governor"),
        routes=(Route(id="kr-bok-speeches",
                      url=("https://www.bok.or.kr/portal/singl/newsData/listCont.do?pageIndex=1&targetDepth=2"
                           "&menuNo=201155&syncMenuChekKey=1&searchCnd=1&searchKwd=&depth2=201155"
                           "&sort=1&pageUnit=30"),
                      adapter="bok", language="ko", tz="Asia/Seoul",
                      note="The list the bank's speeches page loads: governor, board members and others."),),
    ),
    Office(
        id="tr", jurisdiction="Türkiye", bank="Central Bank of the Republic of Türkiye", title="Governor",
        heads=(Head("Fatih Karahan", ("Fatih Karahan",), D("2024-02-03"),
                    evidence="https://www.tcmb.gov.tr/"),),
        head_roles=(r"^başkan$", r"^governor$"), deputy_roles=(r"başkan yardımcısı", r"deputy governor"),
        routes=(Route(id="tr-tcmb-governor",
                      url="https://www.tcmb.gov.tr/wps/wcm/connect/TR/TCMB+TR/Bottom+Menu/Diger/RSS/Baskanin+Konusmalari",
                      adapter="tcmb", language="tr", tz="Europe/Istanbul",
                      note="Governor-only feed; it never lists other officials."),),
    ),
    Office(
        id="id", jurisdiction="Indonesia", bank="Bank Indonesia", title="Governor",
        heads=(
            Head("Perry Warjiyo", ("Perry Warjiyo",), D("2018-05-24"), D("2026-07-24")),
            Head("Destry Damayanti", ("Destry Damayanti",), D("2026-07-25"), D("2026-09-01"), acting=True,
                 evidence="https://www.bi.go.id/en/publikasi/ruang-media/news-release/Pages/sp_2814626.aspx"),
            Head("Destry Damayanti", ("Destry Damayanti",), D("2026-09-02"),
                 evidence="https://www.bi.go.id/id/tentang-bi/profil/details.aspx?id=63"),
        ),
        head_roles=(r"^gubernur", r"^governor$"), deputy_roles=(r"deputi gubernur", r"deputy governor"),
        routes=(Route(id="id-bi-board-speeches",
                      url="https://www.bi.go.id/id/publikasi/ruang-media/pidato-dewan-gubernur/default.aspx",
                      adapter="bank_indonesia", language="id", tz="Asia/Jakarta"),),
    ),
]

REGISTRY = Registry(OFFICES)
