"""Replay recorded official listings on a controlled clock.

The replay drives the real worker, store and reader through a day of
scripted events, built from pages the banks really published (recorded in
tests/fixtures/sources); only the times at which entries appear, their
stated times, one corrected title and one webcast page's player are set by
the script:

  +0 min   every listing is read once                             -> a baseline: nothing shown as new;
                                                                     the Fed's deeper listings get their own baseline
  +20 min  Bank of England: a Governor's speech appears           -> detected within 15 minutes
  +25 min  ECB: a press conference by the President appears       -> detected within 15 minutes
  +30 min  Bank of England stops answering for 20 minutes         -> its office alone turns stale
  +35 min  Bank of England: a second speech, during the outage    -> found after recovery, counted late
  +40 min  Bundesbank: a President's speech, listed by date only  -> no exact clock; listing bracket only
  +45 min  Bank of Canada: a webcast of a Governor's speech is announced for +60 -> not shown yet
  +55 min  Bank of England corrects the first speech's title      -> the shown talk follows; first detection kept
  +60 min  Bank of Canada: the stream's start time passes, its page has no player yet -> still not shown
  +65 min  Bank of Canada: the page carries the player            -> shown as the talk, recording only
  +75 min  Bank of Canada: the speech text is published           -> joins the talk and is shown as its original
  +77 min  Bank of Canada: the speech summary, on the same video  -> joins the same talk
  +80 min  Bank of Canada: the French text, summary and webcast   -> versions of the same talk
  +85 min  Bank of Canada: the media availability after the speech, in both languages -> a talk of its own
  +90 min  the worker restarts on the same database               -> no duplicate talks
  +100 min Federal Reserve: a Chair's speech on the speeches feed only -> found by the next daily catch-up, a miss

Every step is checked through the reader's own HTTP endpoints. The replay
exits 1 when any expectation fails.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from .clock import FakeClock
from .fetch import Document, FetchError
from .reader import make_server
from .recording import Recorded
from .registry import REGISTRY
from .registry_types import Registry
from .store import Store, open_store
from .worker import Worker

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures", "sources")
T0 = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)

FED = "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml"
FED_SPEECHES = "https://www.federalreserve.gov/feeds/speeches.xml"
FED_TESTIMONY = "https://www.federalreserve.gov/feeds/testimony.xml"
BOE = "https://www.bankofengland.co.uk/rss/speeches"
ECB = "https://www.ecb.europa.eu/rss/press.html"
BUBA = "https://www.bundesbank.de/de/presse/reden"
BOC = "https://www.bankofcanada.ca/content_type/speeches/feed/"
BOC_FR = "https://www.banqueducanada.ca/content_type/discours/feed/"
LISTINGS = (FED, FED_SPEECHES, FED_TESTIMONY, BOE, ECB, BUBA, BOC, BOC_FR)

BOE_FIRST = "andrew-bailey-speech-at-joint-fca-and-boe-event-at-bloomberg"
BOE_SECOND = "andrew-bailey-speech-at-the-annual-institute-of-economic-development-conference-london"
BOE_TITLE = "Modernising UK financial markets"
BOE_CORRECTED = "Modernising the UK’s financial markets"
ECB_TALK = "ecb.is261217~6ec8abb070"
FED_TALK = "warsh20261116a"
BUBA_TALK = "aktuelle-wirtschafts-und-finanzthemen-1017890"
BOC_WEBCAST = "speech-greater-vancouver-board-of-trade-2026-12-15"
BOC_WEBCAST_PAGE = f"https://www.bankofcanada.ca/multimedia/{BOC_WEBCAST}/"
BOC_TEXT = "/2026/12/financial-stability-in-the-age-of-ai/"
BOC_SUMMARY = "/2026/12/ai-brings-new-risks-to-financial-stability/"
BOC_AVAILABILITY = "media-availability-greater-vancouver-board-trade-2026-12-15"
BOC_FR_WEBCAST = "discours-chambre-commerce-grand-vancouver-2026-12-15"
BOC_FR_TEXT = "/2026/12/la-stabilite-financiere-a-lere-de-lia/"
BOC_FR_SUMMARY = "/2026/12/lia-pose-nouveaux-risques-stabilite-financiere/"
BOC_FR_AVAILABILITY = "point-de-presse-chambre-de-commerce-grand-vancouver-2026-12-15"


# ------------------------------------------------------------------ listing edits
def _items(text: str, pattern: str) -> list[re.Match]:
    return list(re.finditer(pattern, text, re.S))


def _cut(text: str, pattern: str, marker: str) -> tuple[str, str]:
    """The listing without the entry containing marker, and that entry."""
    for m in _items(text, pattern):
        if marker in m.group(0):
            return text[:m.start()] + text[m.end():], m.group(0)
    raise KeyError(marker)


def _first(text: str, opening: str, *blocks: str) -> str:
    """The listing with blocks placed before its first entry."""
    at = text.index(opening)
    return text[:at] + "".join(blocks) + text[at:]


def _rss_dated(block: str, when: datetime) -> str:
    return re.sub(r"<pubDate>.*?</pubDate>", f"<pubDate>{format_datetime(when)}</pubDate>", block, flags=re.S)


def _boc_dated(block: str, when: datetime) -> str:
    """Move a Bank of Canada entry to `when`, as that feed writes it.

    The feed stamps dc:date with Eastern wall time behind a +00:00 label and
    repeats a webcast's time in words in the description, in English or in
    French; all of them move together.
    """
    wall = when.astimezone(ZoneInfo("America/Toronto"))
    block = re.sub(r"<dc:date>.*?</dc:date>", f"<dc:date>{wall:%Y-%m-%dT%H:%M:%S}+00:00</dc:date>", block)
    block = re.sub(r"\(\d{1,2}:\d{2} \(ET\)", f"({wall.hour}:{wall.minute:02d} (ET)", block)
    block = re.sub(r"\(vers \d{1,2} h \d{2}, heure de l[’']Est\)",
                   f"(vers {wall.hour} h {wall.minute:02d}, heure de l’Est)", block)
    return re.sub(r"<cb:occurrenceDate>.*?</cb:occurrenceDate>",
                  f"<cb:occurrenceDate>{wall:%Y-%m-%d}</cb:occurrenceDate>", block)


def _without_player(page: str) -> str:
    """A webcast page as it stands before its stream starts: no embedded player."""
    return re.sub(r"<iframe\b[^>]*youtube[^>]*>.*?</iframe>", "", page, flags=re.S)


RSS_ITEM = r"<item>.*?</item>\s*"
BOC_ITEM = r'<item rdf:about=".*?</item>\s*'
BOC_OPENING = "<item rdf:about="
BUBA_ITEM = r'<li class="resultlist__item[^"]*">.*?</li>\s*'


def _at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


class Scenario:
    """What each official URL returns at a given moment of the replay."""

    def __init__(self, recorded: Recorded, clock: FakeClock):
        self.clock = clock
        self.recorded = recorded
        text = lambda url: recorded.body(url).decode("utf-8")  # noqa: E731

        # The combined feed never shows the Chair's speech; the speeches feed,
        # read by the daily catch-up, shows it from +100.
        self.fed, _ = _cut(text(FED), RSS_ITEM, FED_TALK)
        speeches, fed_talk = _cut(text(FED_SPEECHES), RSS_ITEM, FED_TALK)
        self.fed_speeches = speeches
        self.fed_speeches_new = _first(speeches, "<item>", _rss_dated(fed_talk, _at(100)))

        boe, first = _cut(text(BOE), RSS_ITEM, BOE_FIRST)
        boe, second = _cut(boe, RSS_ITEM, BOE_SECOND)
        self.boe_base = boe
        self.boe_first = _first(boe, "<item>", _rss_dated(first, _at(20)))
        self.boe_both = _first(self.boe_first, "<item>", _rss_dated(second, _at(35)))

        ecb, talk = _cut(text(ECB), RSS_ITEM, ECB_TALK)
        self.ecb_base = ecb
        self.ecb_talk = _first(ecb, "<item>", _rss_dated(talk, _at(25)))

        buba, speech = _cut(text(BUBA), BUBA_ITEM, BUBA_TALK)
        speech = re.sub(r'metadata__date">[\d.]+<', f'metadata__date">{T0:%d.%m.%Y}<', speech)
        self.buba_base = buba
        self.buba_new = _first(buba, '<li class="resultlist__item', speech)

        boc = text(BOC)
        boc, availability = _cut(boc, BOC_ITEM, BOC_AVAILABILITY)
        boc, webcast = _cut(boc, BOC_ITEM, BOC_WEBCAST)
        boc, summary = _cut(boc, BOC_ITEM, BOC_SUMMARY)
        boc, speech_text = _cut(boc, BOC_ITEM, BOC_TEXT)
        webcast = _boc_dated(webcast, _at(60))
        speech_text = _boc_dated(speech_text, _at(75))
        summary = _boc_dated(summary, _at(77))
        availability = _boc_dated(availability, _at(85))
        self.boc = [  # (from minute, listing)
            (0, boc),
            (45, _first(boc, BOC_OPENING, webcast)),
            (75, _first(boc, BOC_OPENING, speech_text, webcast)),
            (77, _first(boc, BOC_OPENING, summary, speech_text, webcast)),
            (85, _first(boc, BOC_OPENING, availability, summary, speech_text, webcast)),
        ]

        fr = text(BOC_FR)
        fr, fr_availability = _cut(fr, BOC_ITEM, BOC_FR_AVAILABILITY)
        fr, fr_webcast = _cut(fr, BOC_ITEM, BOC_FR_WEBCAST)
        fr, fr_summary = _cut(fr, BOC_ITEM, BOC_FR_SUMMARY)
        fr, fr_text = _cut(fr, BOC_ITEM, BOC_FR_TEXT)
        versions = (_boc_dated(fr_summary, _at(77)), _boc_dated(fr_text, _at(75)), _boc_dated(fr_webcast, _at(60)))
        self.boc_fr = [
            (0, fr),
            (80, _first(fr, BOC_OPENING, *versions)),
            (85, _first(fr, BOC_OPENING, _boc_dated(fr_availability, _at(85)), *versions)),
        ]

    def body(self, url: str) -> str:
        minutes = (self.clock.now() - T0).total_seconds() / 60
        if url == FED:
            return self.fed
        if url == FED_SPEECHES:
            return self.fed_speeches_new if minutes >= 100 else self.fed_speeches
        if url == BOE:
            if 30 <= minutes < 50:
                raise FetchError("network", "ConnectionResetError: replayed outage")
            listing = self.boe_both if minutes >= 35 else self.boe_first if minutes >= 20 else self.boe_base
            return listing.replace(BOE_TITLE, BOE_CORRECTED) if minutes >= 55 else listing
        if url == ECB:
            return self.ecb_talk if minutes >= 25 else self.ecb_base
        if url == BUBA:
            return self.buba_new if minutes >= 40 else self.buba_base
        if url in (BOC, BOC_FR):
            return [listing for start, listing in (self.boc if url == BOC else self.boc_fr) if minutes >= start][-1]
        if url in self.recorded.manifest:
            page = self.recorded.body(url).decode("utf-8")
            return _without_player(page) if url == BOC_WEBCAST_PAGE and minutes < 65 else page
        raise FetchError("network", f"not part of the replay: {url}")

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None,
            allow: Optional[Callable[[str], bool]] = None) -> Document:
        if allow is not None and not allow(url):
            raise FetchError("blocked", f"not an address this source may read: {url}")
        body = self.body(url)
        recorded = self.recorded.manifest.get(url)
        content_type = recorded["headers"].get("content-type") if recorded else None
        return Document(url=url, status=200, body=body.encode("utf-8"),
                        headers={"content-type": content_type or "text/html; charset=utf-8"})


def replay_registry() -> Registry:
    return Registry([REGISTRY.office(o) for o in ("us", "uk", "ea", "de", "ca")])


# ------------------------------------------------------------------ run
class Replay:
    def __init__(self, data_dir: str, step_seconds: float = 0.0, port: int = 0,
                 log: Callable[[str], None] = print):
        self.clock = FakeClock(T0)
        self.registry = replay_registry()
        self.scenario = Scenario(Recorded(FIXTURES), self.clock)
        self.db = os.path.join(data_dir, "cbtalks.sqlite3")
        self.step_seconds = step_seconds
        self.log = log
        self.failures: list[str] = []
        self.server = make_server(self.db, self.registry, self.clock, port=port)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._start_worker()

    def _start_worker(self) -> None:
        self.store = Store(open_store(self.db))
        self.worker = Worker(self.registry, self.store, self.scenario.get, self.clock, parallel=1)

    def api(self, path: str):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def expect(self, ok: bool, what: str) -> None:
        self.log(("  ok    " if ok else "  FAIL  ") + what)
        if not ok:
            self.failures.append(what)

    def advance_to(self, minutes: float, step: float = 60) -> None:
        target = _at(minutes)
        while self.clock.now() < target:
            created = self.worker.run_once()
            self.worker.beat()
            for talk_id in created:
                row = self.store.conn.execute("SELECT * FROM talks WHERE id=?", (talk_id,)).fetchone()
                if not row["historical"]:
                    self.log(f"  {self.clock.now():%H:%M} new talk #{talk_id}: {row['office_id']} "
                             f"{row['speaker']} - {row['title'][:60]}")
            if self.step_seconds:
                time.sleep(self.step_seconds)
            self.clock.advance(step)

    def all_talks(self) -> list[dict]:
        return self.api("/api/talks?history=1")["talks"]

    def talk(self, marker: str) -> Optional[dict]:
        return next((t for t in self.all_talks()
                     if marker in t["url"] or any(marker in v["url"] for v in t["variants"])), None)

    def office_status(self) -> dict:
        return {o["office"]: o["status"] for o in self.api("/api/coverage")["offices"]}

    def run(self) -> int:
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        try:
            self._script()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.store.conn.close()
        self.log("")
        self.log("replay passed" if not self.failures else f"replay FAILED: {len(self.failures)} expectation(s)")
        return 0 if not self.failures else 1

    def _lag(self, talk: dict, minutes: float) -> float:
        return (datetime.fromisoformat(talk["first_seen_at"]) - _at(minutes)).total_seconds()

    def _script(self) -> None:
        self.log(f"replay starts at {T0.isoformat()} with {len(self.registry.offices)} offices")
        self.advance_to(5)
        live = self.api("/api/talks")["talks"]
        history = self.all_talks()
        self.expect(live == [] and len(history) > 0,
                    f"first readings are a baseline: {len(history)} talks stored as history, none shown as new")

        self.advance_to(30)
        first = self.talk(BOE_FIRST)
        self.expect(first is not None and not first["historical"], "Bank of England speech shown as a new talk")
        if first:
            lag = self._lag(first, 20)
            self.expect(0 <= lag <= 900, f"detected {lag:.0f} s after its stated publication (target 900 s)")
            self.expect(first["speaker"] == "Andrew Bailey" and first["role"] == "Governor",
                        f"credited to {first['speaker']}, {first['role']}")
            self.expect(first["published"]["precision"] == "minute" and first["available_at"] is not None,
                        "row carries an exact publication time and the moment it became readable")
        first_seen = first["first_seen_at"] if first else None
        ecb = self.talk(ECB_TALK)
        self.expect(ecb is not None and ecb["speaker"] == "Christine Lagarde" and "Boris Vujčić" in ecb["co_speakers"],
                    "joint ECB press conference credited to the President, co-speaker kept")

        self.advance_to(55)
        status = self.office_status()
        others = {k: v for k, v in status.items() if k != "uk"}
        self.expect(status.get("uk") == "stale" and not {"stale", "blocked"} & set(others.values()),
                    f"during the Bank of England outage it alone turns stale: {status}")
        self.expect(self.talk(BOC_WEBCAST) is None, "announced webcast not shown before its stream starts")

        self.advance_to(64)
        self.expect(self.talk(BOC_WEBCAST) is None,
                    "webcast not shown after its announced start while its page has no player")

        self.advance_to(70)
        webcast = self.talk(BOC_WEBCAST)
        self.expect(webcast is not None and webcast["formats"] == ["video"] and webcast["revision"] == 1
                    and 0 <= self._lag(webcast, 65) <= 300,
                    "webcast shown at the first reading after its page carried the player, as a recording-only talk")
        webcast_seen = webcast["first_seen_at"] if webcast else None
        corrected = self.talk(BOE_FIRST)
        self.expect(corrected is not None and corrected["title"].startswith(BOE_CORRECTED)
                    and corrected["revision"] == 2 and corrected["first_seen_at"] == first_seen,
                    "Bank of England title correction shown on the talk, first detection unchanged")
        second = self.talk(BOE_SECOND)
        self.expect(second is not None, "speech published during the outage found after recovery")
        if second:
            lag = self._lag(second, 35)
            self.expect(lag > 900, f"found {lag:.0f} s after publication, so it counts as late")
        buba = self.talk(BUBA_TALK)
        self.expect(buba is not None and buba["published"]["precision"] is None and buba["event_date"] == f"{T0:%Y-%m-%d}",
                    "Bundesbank speech shown with its date only and no invented time")

        self.advance_to(79)
        talk = self.talk(BOC_WEBCAST)
        self.expect(talk is not None and BOC_TEXT in talk["url"] and talk["formats"] == ["text", "video"]
                    and talk["first_seen_at"] == webcast_seen,
                    "speech text joined the webcast's talk and is shown as its original; first detection unchanged")

        self.advance_to(90)
        talk = self.talk(BOC_WEBCAST)
        self.expect(talk is not None and any(BOC_SUMMARY in v["url"] for v in talk["variants"]),
                    "speech summary on the same video joined the same talk")
        french = {v["url"].split(".ca", 1)[1] for v in talk["variants"] if v["language"] == "fr"} if talk else set()
        self.expect(french == {BOC_FR_TEXT, BOC_FR_SUMMARY, f"/multimedia/{BOC_FR_WEBCAST}/"}
                    and talk["first_seen_at"] == webcast_seen,
                    "French text, summary and webcast joined the same talk as versions")
        availability = self.talk(BOC_AVAILABILITY)
        self.expect(availability is not None and availability["id"] != talk["id"]
                    and any(BOC_FR_AVAILABILITY in v["url"] for v in availability["variants"]),
                    "media availability after the speech shown as a talk of its own, with its French version")
        shown = self.api("/api/talks?bank=ca")["talks"]
        self.expect(len(shown) == 2, f"Bank of Canada shows 2 new talks, not one per page: {len(shown)}")

        before = len(self.all_talks())
        self.log(f"  {self.clock.now():%H:%M} restarting the worker on the same database")
        self.store.conn.close()
        self._start_worker()
        self.advance_to(110)
        after = self.all_talks()
        self.expect(len(after) == before, f"after the restart: {len(after)} talks, {before} before")
        talk = self.talk(BOC_WEBCAST)
        self.expect(talk is not None and talk["first_seen_at"] == webcast_seen,
                    "first detection unchanged by the restart and the later versions")
        self.expect(self.talk(FED_TALK) is None, "Federal Reserve speech not yet seen by the frequent check")

        self.log("  jumping to the daily catch-up")
        self.clock.set(T0 + timedelta(hours=24))
        self.advance_to(24 * 60 + 10)
        fed = self.talk(FED_TALK)
        self.expect(fed is not None and fed["found_by"] == "reconcile" and fed["speaker"] == "Kevin M. Warsh"
                    and not fed["historical"],
                    "Federal Reserve speech found by the daily catch-up of the speeches feed")
        fed_new = self.api("/api/talks?bank=us")["talks"]
        self.expect(len(fed_new) == 1,
                    f"older entries on the speeches feed stayed history: {len(fed_new)} new Federal Reserve talk(s)")

        fresh = self.api("/api/freshness?detail=1")
        overall = fresh["overall"]
        self.log("  freshness: " + json.dumps({k: overall[k] for k in (
            "talks", "measured", "within_target", "late", "missed_by_frequent_check", "share_within_target",
            "p50_seconds", "p95_seconds", "unknown_clock", "evidence")}))
        self.expect(overall["measured"] == 4 and overall["within_target"] == 2 and overall["late"] == 2,
                    "4 talks measured: 2 within target, the outage catch-up and the catch-up miss count as failures")
        self.expect(overall["missed_by_frequent_check"] == 1 and overall["unknown_clock"] == 3,
                    "1 catch-up miss and 3 talks without an exact clock (Bundesbank, both Bank of Canada) reported")
        self.expect(overall["evidence"] == "insufficient", "fewer than 20 measured talks marked insufficient evidence")
        health = self.api("/api/coverage")
        self.expect(health["worker"]["alive"] and health["ok"], "worker alive and no stale office at the end")


def main(args) -> int:
    keep = getattr(args, "serve", False)
    data_dir = tempfile.mkdtemp(prefix="cbtalks-replay-")
    step = getattr(args, "step_seconds", 0.0) or (1.0 if keep else 0.0)
    replay = Replay(data_dir, step_seconds=step, port=getattr(args, "port", 0) if keep else 0)
    if keep:
        print(f"replay page on {replay.base}/ (data in {data_dir})", flush=True)
    try:
        return replay.run()
    finally:
        if not keep:
            shutil.rmtree(data_dir, ignore_errors=True)
