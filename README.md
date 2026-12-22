# Current web and limitations
bis.org/cbspeeches, not comprehensive, selected by topic relavance
RoboMacro, updated not fast enough
others, either only archive no updating or only cover feds or certain central banks

# Central bank talks tracker

`cbtalks` watches the official channels of 20 central bank heads - the
governors of the 19 G20 national central banks and the President of the
European Central Bank - and lists each new talk (speech, testimony,
interview, press conference, panel, remarks or lecture) once the bank's own
channel shows its first official text or playable recording.

It is a single Python program with no third-party dependencies apart from
time zone data on Windows. A worker reads every channel every five minutes
and keeps what it finds in a SQLite file; a read-only web page shows the
newest talks first and refreshes itself.

## Coverage

An office counts as **live-verified** only when one reading of its channel
showed both a talk credited to the head in office and an entry credibly left
out (a deputy's talk, a notice, a press release). On 21 December 2026 the live
channel check (`python -m cbtalks check-sources`) verified **14 of 20**
offices. Four channels showed the head's talks but nothing left out (head
only), and two are not read.

| Office | Bank | Channel read | Live check | Publication time the channel states |
| --- | --- | --- | --- | --- |
| United States | Federal Reserve Board | speeches and testimony feed (Board members only) | verified | exact, to the minute |
| United Kingdom | Bank of England | speeches feed | verified | exact, to the minute |
| Euro area | European Central Bank | press feed | verified | exact, to the minute |
| Canada | Bank of Canada | speeches feeds in English and French | head only | date only: the feed labels Eastern clock times as UTC; webcasts are not listed |
| Germany | Deutsche Bundesbank | speeches page | verified | none: day of the speech only |
| France | Banque de France | Governor's interventions page | verified | date only |
| Italy | Banca d'Italia | Governor's speeches index | head only | none: day of the speech only |
| India | Reserve Bank of India | speeches page | verified | date only; the title gives the day of the speech |
| Japan | Bank of Japan | speeches and press conferences page | verified | date, or day of the speech only |
| Mexico | Banco de México | speeches page | verified | none: day of the speech only |
| China | People's Bank of China | - | **not read** | its robots.txt admits one search engine only |
| Argentina | Banco Central de la República Argentina | news page | verified | date only |
| Australia | Reserve Bank of Australia | speeches page | verified | none: the list gives when the talk began, not when it was posted |
| Brazil | Banco Central do Brasil | the speeches page's own data service | verified | exact, to the second |
| Russia | Bank of Russia | events feed | verified | exact, to the minute |
| Saudi Arabia | Saudi Central Bank | - | **not read** | its page draws the list by script; no public listing found |
| South Africa | South African Reserve Bank | the speeches page's search service | verified | date only |
| South Korea | Bank of Korea | the speeches page's list | verified | date only |
| Türkiye | Central Bank of the Republic of Türkiye | Governor's speeches feed | head only | date only (the feed states no zone) |
| Indonesia | Bank Indonesia | Board of Governors' speeches page | head only | date only |

Only talks whose channel states an exact publication time with a known zone
can be measured against the freshness target: today those of the Federal
Reserve, the Bank of England, the ECB, Banco Central do Brasil and the Bank of
Russia. The rest are listed with the date the bank gave and
counted separately (see Freshness). The time a talk began or a webcast was
announced for is never used as a publication time.

The Federal Reserve Chair's press conferences after policy meetings are
published on the monetary policy pages, not in the speeches feed, and are not
read.

## Requirements

- Python 3.11 or later.
- `pip install -r requirements.txt` - installs `tzdata`, which Windows needs
  for the banks' time zones. Linux and macOS already have the zone data.

## Start and stop

Run these from the project folder:

```
python -m cbtalks run                  # worker and page together; page on http://127.0.0.1:8765/
python -m cbtalks worker               # worker only
python -m cbtalks serve --port 8765    # page only; it never writes
```

Stop any of them with Ctrl+C, or by ending the process. Every reading is
stored in one transaction, so stopping at any moment leaves the data whole,
and a restart carries on without duplicating talks.

`serve` opens the data file read-only and never creates it: until the worker
has created it, the page and `/healthz` answer 503. `run` starts the page
first and stops before the worker starts if the port is taken.

`serve` and `run` listen on 127.0.0.1 only. Pass `--host 0.0.0.0` to let other
machines on your network open the page; it has no sign-in.

## Where the data lives

`data/cbtalks.sqlite3` under the folder you start in. Choose another folder
with `--data <folder>` before the command, or the `CBTALKS_DATA` environment
variable:

```
python -m cbtalks --data /var/lib/cbtalks run
```

Copy the file while the worker is stopped to back it up. Deleting the folder
starts over: the next first reading of each channel becomes the new baseline.

## Keeping it running

The worker is meant to run all the time. Start it with your system's
scheduler so it comes back after a restart or a crash.

**Windows (Task Scheduler).** Create a task with:
- Trigger: At startup (or At log on).
- Action: Start a program - `python`, arguments `-m cbtalks --data <data folder> run`,
  Start in: the project folder.
- Settings: If the task fails, restart every 1 minute; If the task is already
  running, do not start a new instance.

**Linux (systemd).** `/etc/systemd/system/cbtalks.service`:

```
[Unit]
Description=Central bank talks tracker
After=network-online.target

[Service]
WorkingDirectory=/opt/cbtalks
ExecStart=/usr/bin/python3 -m cbtalks --data /var/lib/cbtalks run
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

Then `systemctl enable --now cbtalks`; stop it with `systemctl stop cbtalks`.

## Health check

```
python -m cbtalks health
```

prints the worker's heartbeat and each office's state as JSON, and exits 0
when the worker wrote a heartbeat in the last 90 seconds and no office is
stale, 1 otherwise. The page serves the same check at `GET /healthz`
(200 or 503) for a monitoring tool, and the full report at `/api/coverage`.

| State | Meaning |
| --- | --- |
| healthy | the channel was read successfully within the last three check intervals (15 minutes) |
| quiet | healthy, but the head's newest talk is more than 14 days old, by the date the bank gives it |
| stale | no successful reading for more than three check intervals |
| blocked | the bank refuses the tracker (HTTP 401, 403 or 451, or robots.txt) |
| unverified | the office has no channel, its channel has never been read successfully, or no reading has yet shown both a talk by the head and an entry credibly left out |

Each channel also reports its daily catch-up: whether the deeper listings were
read, and **incomplete** when a reading shared no entry with the one before
and the catch-up has not yet reached back to it, or when the channel has only
one page to read.

## Freshness

The target is that a talk can be read in the tracker within 15 minutes of the
bank's own publication time, for 95% of measured talks. `python -m cbtalks
freshness`, the page's freshness panel and `/api/freshness` report, for talks
published in the last 30 days, overall and for every office, including those
with no talks yet:

- measured and eligible talks, the share shown within 15 minutes against the
  95% goal and whether the goal is met, and the 50th and 95th percentile delay
  (nearest rank); the delay runs from publication to the moment the page
  could show the talk, and the moment the worker first saw it is reported
  beside it;
- **insufficient evidence** while fewer than 20 talks are measured;
- only talks whose first material states an exact time with a known zone are
  measured; a later translation or recording never supplies the clock, a
  date is never read as midnight, and an entry listed before its material
  appeared has no clock, since the date its listing gives is the notice's;
- a talk the daily catch-up found after a five-minute check had read the
  same listing since its publication was missed, and counts as a failure;
  one published after the last five-minute check counts by its delay, and a
  talk found late after an outage by its real delay;
- talks without an exact clock (counted by when the tracker first saw them),
  and talks whose stated time comes more than two minutes after the tracker
  first saw them, are counted separately;
- where the tracker read a listing just before and just after an entry
  appeared, the width of that window is reported on its own;
- the offices live-verified so far, and talks from channels not yet verified,
  are counted.

## Who counts as the head

Each office lists its heads with the dates they took and left office, and
documented acting heads (`cbtalks/registry.py`). An entry counts only when
its credit names a head who served on the talk's date, or gives the head's
title alone on a day exactly one head served. Deputies, other officials,
notices, scheduled events without material and former heads outside their
term are excluded. An entry listed before its material appeared, even before
monitoring began, becomes a new talk when the material appears. An entry
whose deciding page could not be read waits, and a talk already shown stays
shown. A joint event is credited to the head and keeps the other
speakers. When a name the registry does not know appears with the head's
title, or a page names no speaker, the entry is withheld rather than
guessed. Translations, transcripts, summaries, slides and recordings join
the talk they belong to and do not count as new talks. The version a bank
marks as its original is shown once it appears, and a bank's summary only
while nothing else of the talk is live; neither moves the moment the talk was
first seen. When a later page links two talks already stored, they become one
that keeps the earlier first detection. A scheduled stream is not material:
the Bank of Canada's webcast pages and feed never say whether a stream has
played, so its webcasts are not listed. When a bank corrects an entry,
the shown talk follows; an entry corrected to someone other than the head is
withdrawn.

When a bank's head changes, add the new head with their start date and the
end date of the previous one in `cbtalks/registry.py`.

## How it reads the banks' sites

- It identifies itself as `cbtalks/0.1 (central bank talks tracker; reads
  official listings every few minutes)`. Set `CBTALKS_CONTACT` to add a
  contact address to that line.
- It obeys each site's robots.txt (RFC 9309) and never works around a
  refusal; a refused channel is shown as blocked and checked again hourly.
  When robots.txt cannot be read for a while (a timeout, 429 or 5xx), nothing
  else is read from that site until it can, following `Retry-After`.
- It follows a redirect only to the bank's own sites, one hop at a time, and
  checks robots.txt and the pause between requests for every hop. robots.txt
  itself is read only on the bank's own sites; one that redirects elsewhere
  keeps the channel closed.
- It waits at least 5 seconds between requests to the same site, sends
  conditional requests where the site supports them, follows `Retry-After`,
  and backs off after failures, up to one hour between attempts.
- It reads at most 8 MiB of any answer, and at most 16 MiB once
  decompressed.
- Once a day it also reads deeper lists where a bank has them, to find
  talks the five-minute check missed; the first such reading is kept as
  history, like the first reading of every channel.

## Checks and tests

```
python -m cbtalks check-sources            # read every channel once; prints "Live-verified offices: N of 20"
python -m unittest discover -s tests       # offline tests on recorded official pages
python -m cbtalks replay                   # replay a day of events on a controlled clock
python -m cbtalks replay --serve --step-seconds 1   # watch the replay on http://127.0.0.1:8766/
```

`check-sources` reads each main and deeper listing on its own and lists, per
office, the listings it read, those that failed and any it never reached; an
office's example entries come only from listings it read.
`check-sources --record <folder>` keeps a trimmed copy of every page it
reads; the tests use such a recording in `tests/fixtures/sources`. A listing
keeps the lines its entries are read from, and an entry's own page (a speech,
an article, a news item) keeps only its first 300 characters of paragraph
text, the lead that may name who spoke, so the recording does not republish
the banks' texts.

## Not included

No accounts, paid services, notifications, machine translation or
transcription. Talks published before the tracker first read a channel are
kept as history and hidden unless you tick "Include talks published before
monitoring began"; there is no
historical archive. Nothing is deployed: the tracker runs where you start
it.
