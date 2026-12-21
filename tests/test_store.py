"""How readings become talks: corrections, versions, catch-up readings and gaps.

Intent: the approved plan keeps corrections and withdrawals on the visible
record without resetting first detection, treats translations and other
versions as variants of one talk whose publication clock stays with the first
material, prefers the bank's original, excludes initial backfill from every
listing, keeps the daily catch-up apart from the frequent check, and reports
when a catch-up could not cover a gap. Under the first-material decision an
entry listed before its material is new when the material comes, and only
entries a later reading can decide keep a listing from being read as
unchanged. Entries are modelled on the ECB's press feed (Christine Lagarde,
President; Luis de Guindos, Vice-President) and the Federal Reserve Board's
feeds (Kevin M. Warsh, Chair); other readings use the recorded listings and
pages of Banca d'Italia, the Bank of Canada and the BCRA.
"""
import dataclasses
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from cbtalks.adapters import ADAPTERS, Context
from cbtalks.models import Item, Published
from cbtalks.registry import REGISTRY
from cbtalks.store import Store, iso, open_store

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)

ECB = REGISTRY.office("ea")
ECB_FEED = ECB.routes[0]
FED = REGISTRY.office("us")
FED_FEED = FED.routes[0]
START = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
HEARING = "Hearing at the Committee on Economic and Monetary Affairs of the European Parliament"
PAGE = "https://www.ecb.europa.eu/press/key/date/2026/html/ecb.sp261201~5d1a7b2c3e.{}.html"


def exact(at):
    return Published(at=at, local_date=at.date(), precision="minute", provenance="feed pubDate")


def ecb_entry(key, *, title=HEARING, speaker="Christine Lagarde", language="en", variant="original",
              published=None, refs=(), formats=("text",)):
    return Item(route_id=ECB_FEED.id, key=key, url=PAGE.format(language), title=title, language=language,
                kind="speech", credit=speaker, published=published or exact(START + timedelta(hours=6)),
                formats=formats, variant=variant, refs=refs, extra={"speakers": [(speaker, "")]})


def fed_entry(key, day, posted=True):
    """A listing entry dated `day`: its posting date, or with posted=False only the day it was given."""
    return Item(route_id=FED_FEED.id, key=key, url=f"https://www.federalreserve.gov/newsevents/speech/{key}.htm",
                title=f"Speech {key}", language="en", kind="speech", credit="Chair Kevin M. Warsh",
                published=Published(local_date=day, precision="date", provenance="feed date") if posted else Published(),
                event_date=None if posted else day, extra={"speakers": [("Kevin M. Warsh", "Chair")]})


class Readings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(open_store(os.path.join(self.tmp, "cbtalks.sqlite3")))
        for office in (ECB, FED):
            for route in office.routes:
                self.store.ensure_route(office, route, START)

    def tearDown(self):
        self.store.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, office, route, items, when, mode="poll"):
        return self.store.apply_check(office, route, items, mode=mode, started=when, observed=when, clock=lambda: when,
                                      next_due=when + timedelta(minutes=5), etag=None, last_modified=None,
                                      tz_date=lambda instant: instant.date())

    def ecb(self, items, minutes):
        return self.read(ECB, ECB_FEED, items, START + timedelta(minutes=minutes))

    def talks(self):
        return self.store.conn.execute("SELECT * FROM talks ORDER BY id").fetchall()


class Corrections(Readings):
    def setUp(self):
        super().setUp()
        self.ecb([], 0)  # baseline: monitoring starts here

    def test_entry_corrected_to_a_deputy_is_withdrawn(self):
        self.ecb([ecb_entry("a")], 400)
        self.ecb([ecb_entry("a", speaker="Luis de Guindos")], 405)
        talk = self.talks()[0]
        self.assertEqual((talk["withdrawn_at"], talk["revision"]), (iso(START + timedelta(minutes=405)), 2))

    def test_accepted_correction_updates_the_shown_talk_but_not_its_first_detection(self):
        self.ecb([ecb_entry("a", title="Hearing at the ECON Committee")], 400)
        self.ecb([ecb_entry("a")], 405)
        talk = self.talks()[0]
        self.assertEqual((talk["title"], talk["revision"]), (HEARING, 2))
        self.assertEqual((talk["first_seen_at"], talk["available_at"]),
                         (iso(START + timedelta(minutes=400)),) * 2)

    def test_unchanged_entry_is_not_a_revision(self):
        self.ecb([ecb_entry("a")], 400)
        self.ecb([ecb_entry("a")], 405)
        self.assertEqual(self.talks()[0]["revision"], 1)

    def test_entry_only_waiting_for_material_keeps_the_talk(self):
        self.ecb([ecb_entry("a")], 400)
        self.ecb([ecb_entry("a", formats=())], 405)
        self.assertIsNone(self.talks()[0]["withdrawn_at"])


class Files(unittest.TestCase):
    def test_database_of_the_first_version_is_refused_untouched(self):
        # The first version kept no schema version in meta and had no talk_refs.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "cbtalks.sqlite3")
        old = sqlite3.connect(path)
        old.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
                          "CREATE TABLE talks(id INTEGER PRIMARY KEY, office_id TEXT NOT NULL);")
        old.close()
        with self.assertRaises(RuntimeError):
            open_store(path)
        check = sqlite3.connect(path)
        tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        check.close()
        self.assertEqual(tables, {"meta", "talks"})


class Baseline(Readings):
    """Entries already listed when monitoring starts are history unless their material came later."""

    def test_material_appearing_after_the_baseline_is_a_new_talk(self):
        # Listed at the baseline with nothing linked yet, a notice; its text
        # appears later, a release made while monitoring.
        self.ecb([ecb_entry("a", formats=())], 0)
        self.ecb([ecb_entry("a")], 400)
        talk = self.talks()[0]
        self.assertEqual((talk["historical"], talk["first_seen_at"]), (0, iso(START + timedelta(minutes=400))))

    def test_entry_undecided_at_the_baseline_stays_history_when_decided(self):
        # Its text was already there at the baseline; only the credit was missing.
        self.ecb([ecb_entry("a", speaker="")], 0)
        self.ecb([ecb_entry("a")], 400)
        self.assertEqual(self.talks()[0]["historical"], 1)


class Versions(Readings):
    def setUp(self):
        super().setUp()
        self.ecb([], 0)

    def test_original_arriving_later_is_shown_without_moving_first_detection(self):
        self.ecb([ecb_entry("de", language="de", variant="version", title="Anhörung im ECON-Ausschuss",
                            refs=(PAGE.format("en"),))], 400)
        self.ecb([ecb_entry("en")], 405)
        (talk,) = self.talks()
        self.assertEqual((talk["language"], talk["title"]), ("en", HEARING))
        self.assertEqual(talk["first_seen_at"], iso(START + timedelta(minutes=400)))

    def test_later_translation_does_not_supply_the_publication_clock(self):
        dated = Published(local_date=date(2026, 12, 1), precision="date", provenance="feed date")
        self.ecb([ecb_entry("en", published=dated, refs=(PAGE.format("de"),))], 400)
        self.ecb([ecb_entry("de", language="de", variant="translation", title="Anhörung im ECON-Ausschuss",
                            published=exact(START + timedelta(minutes=398)))], 405)
        (talk,) = self.talks()
        self.assertEqual((talk["published_at"], talk["published_precision"]), (None, "date"))


class RecordedVersions(Readings):
    def setUp(self):
        super().setUp()
        self.office = REGISTRY.office("ca")
        for route in self.office.routes:
            self.store.ensure_route(self.office, route, NOW)

    def test_versions_and_summaries_of_one_speech_join_and_its_webcasts_are_not_material(self):
        # The Bank of Canada's English and French feeds on 15 December, recorded
        # from the live sites: the Governor's speech text, its summary and its
        # webcast in each language, then a media availability on its own video.
        for route in self.office.routes:
            items = ADAPTERS[route.adapter](Context(office=self.office, route=route, now=NOW, mode="poll",
                                                    _get=REC.get))
            self.read(self.office, route, items, NOW)
        talks = {}
        for row in self.store.conn.execute("SELECT talk_id, url FROM variants WHERE event_date='2026-12-15'"):
            talks.setdefault(row["talk_id"], set()).add(row["url"].rstrip("/").rsplit("/", 1)[1])
        # Nothing shows that either webcast's stream played.
        self.assertEqual(list(talks.values()), [
            {"financial-stability-in-the-age-of-ai", "la-stabilite-financiere-a-lere-de-lia",
             "ai-brings-new-risks-to-financial-stability", "lia-pose-nouveaux-risques-stabilite-financiere"},
        ])
        (shown,) = self.store.conn.execute("SELECT title FROM talks WHERE id=?", tuple(talks)).fetchone()
        self.assertIn(shown, {"Financial stability in the age of AI", "La stabilité financière à l’ère de l’IA"})

    def test_summary_linking_the_speech_later_joins_its_talk_and_keeps_the_first_detection(self):
        # The summary page as first posted without its link to the full speech,
        # then as recorded with it.
        route = self.office.routes[0]

        def unlinked(url, **kwargs):
            doc = REC.get(url, **kwargs)
            return dataclasses.replace(doc, body=doc.body.replace(b'class="bocss-notice__anchor"', b""))

        def entries(get):
            ctx = Context(office=self.office, route=route, now=NOW, mode="poll", _get=get)
            found = {i.url.rstrip("/").rsplit("/", 1)[1]: i for i in ADAPTERS[route.adapter](ctx)}
            return found["ai-brings-new-risks-to-financial-stability"], found["financial-stability-in-the-age-of-ai"]

        summary, text = entries(REC.get)
        early_summary, _ = entries(unlinked)
        self.read(self.office, route, [], NOW)
        self.read(self.office, route, [early_summary], NOW + timedelta(minutes=5))
        self.read(self.office, route, [early_summary, text], NOW + timedelta(minutes=10))
        self.assertEqual(len(self.talks()), 2)
        self.read(self.office, route, [summary, text], NOW + timedelta(minutes=15))
        (talk,) = self.talks()
        self.assertEqual((talk["first_seen_at"], talk["title"]), (iso(NOW + timedelta(minutes=5)), text.title))
        rows = self.store.conn.execute("SELECT talk_id, variant FROM variants").fetchall()
        self.assertCountEqual([tuple(r) for r in rows], [(talk["id"], "summary"), (talk["id"], "version")])
        refs = self.store.conn.execute("SELECT DISTINCT talk_id FROM talk_refs").fetchall()
        self.assertEqual([r[0] for r in refs], [talk["id"]])


class WaitingForMaterial(Readings):
    """Entries seen before their material, read from recorded listings and pages."""

    IPOM = "https://www.bcra.gob.ar/noticias/conferencia-prensa-ipom-tercer-trimestre-2026/"

    def items(self, office, route, edit=None):
        def get(url, **kwargs):
            doc = REC.get(url, **kwargs)
            if edit is None or url != self.IPOM:
                return doc
            return dataclasses.replace(doc, body=edit(doc.body.decode("utf-8")).encode("utf-8"))

        return ADAPTERS[route.adapter](Context(office=office, route=route, now=NOW, mode="poll", _get=get))

    def test_canadian_webcasts_do_not_hold_the_listing_open(self):
        # The recorded English feed lists five webcasts, three speeches whose
        # pages were recorded and two whose pages were not, which stay open.
        office = REGISTRY.office("ca")
        route = office.routes[0]
        self.store.ensure_route(office, route, NOW)
        self.read(office, route, self.items(office, route), NOW)
        self.assertEqual(self.store.route_state(route.id)["open_items"], 2)

    def test_bcra_talk_listed_before_its_material_is_new_when_the_material_comes(self):
        # The IPOM press conference page as it would read before its player and
        # the President's opening remarks were added, then as recorded. The
        # listing dates it 29 October, before monitoring began.
        office = REGISTRY.office("ar")
        route = office.routes[0]
        self.store.ensure_route(office, route, NOW)
        bare = self.items(office, route, lambda page: re.sub(
            r"<iframe\b.*?</iframe>|<h2>Palabras iniciales del presidente</h2>", "", page, flags=re.S))
        self.read(office, route, bare, NOW)
        self.assertEqual(self.store.route_state(route.id)["open_items"], 1)
        self.read(office, route, self.items(office, route), NOW + timedelta(minutes=5))
        (talk,) = self.store.conn.execute("SELECT * FROM talks WHERE url=?", (self.IPOM,)).fetchall()
        self.assertEqual((talk["historical"], talk["first_seen_at"]), (0, iso(NOW + timedelta(minutes=5))))
        self.assertEqual((talk["published_at"], talk["published_local_date"]), (None, None))


class CatchUp(Readings):
    def fed(self, items, minutes, mode="poll"):
        return self.read(FED, FED_FEED, items, START + timedelta(minutes=minutes), mode=mode)

    def state(self):
        return self.store.route_state(FED_FEED.id)

    def test_first_catch_up_reading_is_its_own_baseline(self):
        self.fed([fed_entry("warsh20261120a", date(2026, 11, 20))], 0)
        self.fed([fed_entry("warsh20261120a", date(2026, 11, 20))], 5)
        # The deeper listing's first reading holds an older entry dated only
        # by when it was given: history, not a miss.
        old = fed_entry("warsh20260611a", date(2026, 6, 11), posted=False)
        self.fed([old], 10, mode="reconcile")
        self.fed([old, fed_entry("warsh20261201a", date(2026, 12, 1))], 15, mode="reconcile")
        rows = {t["url"].rsplit("/", 1)[1]: (t["historical"], t["found_by"]) for t in self.talks()}
        self.assertEqual(rows["warsh20260611a.htm"], (1, "baseline"))
        self.assertEqual(rows["warsh20261201a.htm"], (0, "reconcile"))

    def test_entry_on_the_main_listing_is_never_a_catch_up_find(self):
        self.fed([fed_entry("warsh20261120a", date(2026, 11, 20))], 0)
        self.fed([], 5, mode="reconcile")
        self.fed([fed_entry("warsh20261120a", date(2026, 11, 20)), fed_entry("warsh20261201a", date(2026, 12, 1))],
                 10)
        self.assertEqual(self.talks()[-1]["found_by"], "poll")

    def test_failed_catch_up_leaves_the_main_listing_alone(self):
        self.fed([fed_entry("warsh20261120a", date(2026, 11, 20))], 0)
        before = self.state()
        failed = START + timedelta(minutes=7)
        self.store.record_failure(FED_FEED.id, "reconcile", failed, failed, "network", "timed out",
                                  failed + timedelta(hours=1))
        after = self.state()
        self.assertEqual([after[k] for k in ("last_success_at", "next_due_at", "consecutive_failures", "last_error")],
                         [before[k] for k in ("last_success_at", "next_due_at", "consecutive_failures", "last_error")])
        self.assertEqual((after["reconcile_failures"], after["reconcile_due_at"]),
                         (1, iso(failed + timedelta(hours=1))))

    def test_reading_sharing_nothing_with_the_last_one_starts_a_catch_up(self):
        self.fed([fed_entry("a", date(2026, 11, 20)), fed_entry("b", date(2026, 11, 21))], 0)
        self.fed([fed_entry("c", date(2026, 12, 1)), fed_entry("d", date(2026, 12, 1))], 5)
        state = self.state()
        self.assertEqual((state["gap_kind"], state["reconcile_due_at"], state["gap_closed_at"]),
                         ("no overlap", iso(START + timedelta(minutes=5)), None))
        # A deeper reading that answers but holds only entries newer than the
        # gap cannot show what came and went in it.
        self.fed([fed_entry("c", date(2026, 12, 1)), fed_entry("e", date(2026, 11, 30))], 6, mode="reconcile")
        self.assertIsNone(self.state()["gap_closed_at"])
        self.fed([fed_entry("e", date(2026, 11, 30)), fed_entry("b", date(2026, 11, 21))], 7, mode="reconcile")
        self.assertEqual(self.state()["gap_closed_at"], iso(START + timedelta(minutes=7)))

    def test_gap_on_a_route_with_only_one_listing_stays_reported(self):
        self.ecb([ecb_entry("a")], 0)
        self.ecb([ecb_entry("b")], 5)
        state = self.store.route_state(ECB_FEED.id)
        self.assertEqual((state["gap_kind"], state["gap_closed_at"]), ("first page only", None))

    def test_only_entries_a_later_reading_can_decide_are_counted_open(self):
        # "a" names no speaker; "b" is listed with nothing linked, which only a
        # changed listing can change.
        self.ecb([ecb_entry("a", speaker=""), ecb_entry("b", formats=()), ecb_entry("c")], 0)
        self.assertEqual(self.store.route_state(ECB_FEED.id)["open_items"], 1)

    def test_entry_a_catch_up_listing_repeats_is_not_a_correction(self):
        # Banca d'Italia's yearly listing repeats the main page's entries in a
        # layout of its own, recorded from the live site.
        office = REGISTRY.office("it")
        route = office.routes[0]
        self.store.ensure_route(office, route, NOW)
        for minutes, mode in ((0, "poll"), (5, "reconcile")):
            items = ADAPTERS[route.adapter](Context(office=office, route=route, now=NOW, mode=mode, _get=REC.get))
            self.read(office, route, items, NOW + timedelta(minutes=minutes), mode=mode)
        revisions = {t["url"].split("/")[-2]: t["revision"] for t in self.talks()}
        self.assertEqual(revisions["20261002-panetta"], 1)
        self.assertEqual(set(revisions.values()), {1})


if __name__ == "__main__":
    unittest.main()
