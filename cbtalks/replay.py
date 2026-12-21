"""Replay recorded official listings on a controlled clock.

The replay drives the real worker, store and reader through a day of
scripted events, built from pages the banks really published (recorded in
tests/fixtures/sources); only the times at which entries appear, and their
stated publication times, are set by the script:

  +20 min  Bank of England: a Governor's speech appears          -> detected within 15 minutes
  +25 min  ECB: a press conference by the President appears      -> detected within 15 minutes
  +30 min  Bank of England stops answering for 20 minutes        -> its office turns stale, others stay healthy
  +35 min  Bank of England: a second speech, during the outage   -> found after recovery, counted late
  +40 min  Bundesbank: a President's speech, listed by date only -> no exact clock; listing bracket only
  +45 min  Bank of Canada: a webcast of a Governor's speech is announced for +60 -> not shown yet
  +50 min  ECB: the German version of the same press conference  -> a second version, not a new talk
  +60 min  Bank of Canada: the webcast starts                    -> shown as the talk, recording only
  +75 min  Bank of Canada: the speech text is published          -> joins the talk; first detection unchanged
  +90 min  the worker restarts on the same database              -> no duplicate talks
  +100 min Federal Reserve: a Chair's speech on the longer list only -> found by the daily reconciliation, a miss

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

BOE_FIRST = "andrew-bailey-speech-at-joint-fca-and-boe-event-at-bloomberg"
BOE_SECOND = "andrew-bailey-speech-at-the-annual-institute-of-economic-development-conference-london"
ECB_TALK = "ecb.is261217~6ec8abb070"
FED_TALK = "warsh20261116a"
BUBA_TALK = "aktuelle-wirtschafts-und-finanzthemen-1017890"
BOC_WEBCAST = "speech-greater-vancouver-board-of-trade-2026-12-15"
BOC_TEXT = "/2026/12/financial-stability-in-the-age-of-ai/"


# ------------------------------------------------------------------ listing edits
def _items(text: str, pattern: str) -> list[re.Match]:
    return list(re.finditer(pattern, text, re.S))


def _cut(text: str, pattern: str, marker: str) -> tuple[str, str]:
    """The listing without the entry containing marker, and that entry."""
    for m in _items(text, pattern):
        if marker in m.group(0):
            return text[:m.start()] + text[m.end():], m.group(0)
    raise KeyError(marker)


def _rss_first(text: str, block: str) -> str:
    at = text.index("<item>")
    return text[:at] + block + text[at:]


def _rss_dated(block: str, when: datetime) -> str:
    return re.sub(r"<pubDate>.*?</pubDate>", f"<pubDate>{format_datetime(when)}</pubDate>", block, flags=re.S)


def _boc_dated(block: str, when: datetime) -> str:
    """Move a Bank of Canada entry to `when`, as that feed writes it.

    The feed stamps dc:date with Eastern wall time behind a +00:00 label and
    repeats the time in words in the description; both move together.
    """
    wall = when.astimezone(ZoneInfo("America/Toronto"))
    block = re.sub(r"<dc:date>.*?</dc:date>", f"<dc:date>{wall:%Y-%m-%dT%H:%M:%S}+00:00</dc:date>", block)
    block = re.sub(r"\(\d{1,2}:\d{2} \(ET\)", f"({wall.hour}:{wall.minute:02d} (ET)", block)
    return re.sub(r"<cb:occurrenceDate>.*?</cb:occurrenceDate>",
                  f"<cb:occurrenceDate>{wall:%Y-%m-%d}</cb:occurrenceDate>", block)


RSS_ITEM = r"<item>.*?</item>\s*"
BOC_ITEM = r'<item rdf:about=".*?</item>\s*'
BUBA_ITEM = r'<li class="resultlist__item[^"]*">.*?</li>\s*'


class Scenario:
    """What each official URL returns at a given moment of the replay."""

    def __init__(self, recorded: Recorded, clock: FakeClock):
        self.clock = clock
        text = lambda url: recorded.body(url).decode("utf-8")  # noqa: E731
        self.headers = {url: recorded.manifest[url]["headers"] for url in (FED, BOE, ECB, BUBA, BOC)}

        fed_base, fed_talk = _cut(text(FED), RSS_ITEM, FED_TALK)
        self.fed_base = fed_base
        self.fed_long = _rss_first(fed_base, _rss_dated(fed_talk, T0 + timedelta(minutes=100)))

        boe = text(BOE)
        boe, first = _cut(boe, RSS_ITEM, BOE_FIRST)
        boe, second = _cut(boe, RSS_ITEM, BOE_SECOND)
        self.boe_base = boe
        self.boe_first = _rss_first(boe, _rss_dated(first, T0 + timedelta(minutes=20)))
        self.boe_both = _rss_first(self.boe_first, _rss_dated(second, T0 + timedelta(minutes=35)))

        ecb, talk = _cut(text(ECB), RSS_ITEM, ECB_TALK)
        talk = _rss_dated(talk, T0 + timedelta(minutes=25))
        german = _rss_dated(talk.replace(".en.html", ".de.html"), T0 + timedelta(minutes=50))
        self.ecb_base = ecb
        self.ecb_talk = _rss_first(ecb, talk)
        self.ecb_both = _rss_first(self.ecb_talk, german)

        buba, speech = _cut(text(BUBA), BUBA_ITEM, BUBA_TALK)
        speech = re.sub(r'metadata__date">[\d.]+<', f'metadata__date">{T0:%d.%m.%Y}<', speech)
        self.buba_base = buba
        at = buba.index('<li class="resultlist__item')
        self.buba_new = buba[:at] + speech + buba[at:]

        boc, webcast = _cut(text(BOC), BOC_ITEM, BOC_WEBCAST)
        boc, speech_text = _cut(boc, BOC_ITEM, BOC_TEXT)
        at = boc.index("<item rdf:about=")
        webcast = _boc_dated(webcast, T0 + timedelta(minutes=60))
        speech_text = _boc_dated(speech_text, T0 + timedelta(minutes=75))
        self.boc_base = boc
        self.boc_webcast = boc[:at] + webcast + boc[at:]
        self.boc_both = boc[:at] + speech_text + webcast + boc[at:]

    def body(self, url: str) -> str:
        minutes = (self.clock.now() - T0).total_seconds() / 60
        if url == FED:
            return self.fed_base
        if url in (FED_SPEECHES, FED_TESTIMONY):
            # The longer lists hold a speech the combined feed never showed.
            return self.fed_long if url == FED_SPEECHES and minutes >= 100 else self.fed_base
        if url == BOE:
            if 30 <= minutes < 50:
                raise FetchError("network", "ConnectionResetError: replayed outage")
            return self.boe_both if minutes >= 35 else self.boe_first if minutes >= 20 else self.boe_base
        if url == ECB:
            return self.ecb_both if minutes >= 50 else self.ecb_talk if minutes >= 25 else self.ecb_base
        if url == BUBA:
            return self.buba_new if minutes >= 40 else self.buba_base
        if url == BOC:
            return self.boc_both if minutes >= 75 else self.boc_webcast if minutes >= 45 else self.boc_base
        raise FetchError("network", f"not part of the replay: {url}")

    def get(self, url: str, etag: Optional[str] = None, last_modified: Optional[str] = None) -> Document:
        body = self.body(url)
        headers = {"content-type": self.headers.get(url, {}).get("content-type", "text/html; charset=utf-8")}
        return Document(url=url, status=200, body=body.encode("utf-8"), headers=headers)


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
        target = T0 + timedelta(minutes=minutes)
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

    def talk(self, marker: str) -> Optional[dict]:
        rows = self.api("/api/talks?history=1")["talks"]
        return next((t for t in rows if marker in t["url"] or any(marker in v["url"] for v in t["variants"])), None)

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

    def _script(self) -> None:
        self.log(f"replay starts at {T0.isoformat()} with {len(self.registry.offices)} offices")
        self.advance_to(5)
        live = self.api("/api/talks")["talks"]
        history = self.api("/api/talks?history=1")["talks"]
        self.expect(live == [] and len(history) > 0,
                    f"first readings are a baseline: {len(history)} talks stored as history, none shown as new")

        self.advance_to(30)
        first = self.talk(BOE_FIRST)
        self.expect(first is not None and not first["historical"], "Bank of England speech shown as a new talk")
        if first:
            lag = (datetime.fromisoformat(first["first_seen_at"]) - (T0 + timedelta(minutes=20))).total_seconds()
            self.expect(0 <= lag <= 900, f"detected {lag:.0f} s after its stated publication (target 900 s)")
            self.expect(first["speaker"] == "Andrew Bailey" and first["role"] == "Governor",
                        f"credited to {first['speaker']}, {first['role']}")
            self.expect(first["published"]["precision"] == "minute" and first["available_at"] is not None,
                        "row carries an exact publication time and the moment it became readable")
        ecb = self.talk(ECB_TALK)
        self.expect(ecb is not None and ecb["speaker"] == "Christine Lagarde" and "Boris Vujčić" in ecb["co_speakers"],
                    "joint ECB press conference credited to the President, co-speaker kept")

        self.advance_to(55)
        status = self.office_status()
        # The Federal Reserve reads as quiet, not healthy: its head's only recent talk is held back for later.
        others_read = all(v in ("healthy", "quiet") for k, v in status.items() if k != "uk")
        self.expect(status.get("uk") == "stale" and others_read,
                    f"during the Bank of England outage it alone turns stale: {status}")

        self.expect(self.talk(BOC_WEBCAST) is None, "announced webcast not shown before its stream starts")

        self.advance_to(70)
        webcast = self.talk(BOC_WEBCAST)
        self.expect(webcast is not None and webcast["formats"] == ["video"] and webcast["revision"] == 1,
                    "webcast shown once its stream started, as a recording-only talk")
        webcast_seen = webcast["first_seen_at"] if webcast else None

        self.advance_to(80)
        webcast = self.talk(BOC_WEBCAST)
        self.expect(webcast is not None and webcast["revision"] == 2 and webcast["formats"] == ["text", "video"]
                    and webcast["first_seen_at"] == webcast_seen,
                    "speech text joined the webcast's talk without moving its first detection")
        second = self.talk(BOE_SECOND)
        self.expect(second is not None, "speech published during the outage found after recovery")
        if second:
            lag = (datetime.fromisoformat(second["first_seen_at"]) - (T0 + timedelta(minutes=35))).total_seconds()
            self.expect(lag > 900, f"found {lag:.0f} s after publication, so it counts as late")
        buba = self.talk(BUBA_TALK)
        self.expect(buba is not None and buba["published"]["precision"] is None and buba["event_date"] == f"{T0:%Y-%m-%d}",
                    "Bundesbank speech shown with its date only and no invented time")
        ecb = self.talk(ECB_TALK)
        versions = {(v["language"], v["variant"]) for v in ecb["variants"]} if ecb else set()
        self.expect(ecb is not None and ecb["revision"] == 2 and versions == {("en", "original"), ("de", "translation")},
                    "German version joined the same talk as its translation")
        ecb_first_seen = ecb["first_seen_at"] if ecb else None

        self.advance_to(90)
        before = len(self.api("/api/talks?history=1")["talks"])
        self.log(f"  {self.clock.now():%H:%M} restarting the worker on the same database")
        self.store.conn.close()
        self._start_worker()
        self.advance_to(110)
        after = self.api("/api/talks?history=1")["talks"]
        self.expect(len(after) == before, f"after the restart: {len(after)} talks, {before} before")
        ecb = self.talk(ECB_TALK)
        self.expect(ecb is not None and ecb["first_seen_at"] == ecb_first_seen,
                    "first detection unchanged by the restart and the later version")
        self.expect(self.talk(FED_TALK) is None, "Federal Reserve speech not yet seen by the frequent check")

        self.log("  jumping to the daily reconciliation")
        self.clock.set(T0 + timedelta(hours=24))
        self.advance_to(24 * 60 + 10)
        fed = self.talk(FED_TALK)
        self.expect(fed is not None and fed["found_by"] == "reconcile" and fed["speaker"] == "Kevin M. Warsh",
                    "Federal Reserve speech found by the daily reconciliation")

        fresh = self.api("/api/freshness?detail=1")
        overall = fresh["overall"]
        self.log("  freshness: " + json.dumps({k: overall[k] for k in (
            "talks", "measured", "within_target", "late", "missed_by_frequent_check", "share_within_target",
            "p50_seconds", "p95_seconds", "unknown_clock", "evidence")}))
        self.expect(overall["measured"] == 5 and overall["within_target"] == 3 and overall["late"] == 2,
                    "5 talks measured: 3 within target, the outage catch-up and the reconciliation miss count as failures")
        self.expect(overall["missed_by_frequent_check"] == 1 and overall["unknown_clock"] == 1,
                    "1 reconciliation miss and 1 talk without an exact clock reported separately")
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
