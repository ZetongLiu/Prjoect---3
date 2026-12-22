"""The read-only tracker page and its JSON endpoints.

The server opens the database read-only for each request, so it never
blocks or changes the worker's writes. The page refreshes itself.

  /                 the page
  /api/talks        talks, newest detection first; ?bank=<office id>&speaker=<name>&history=1
  /api/coverage     office states and worker liveness (see health.py)
  /api/freshness    the freshness report (see freshness.py)
  /healthz          200 when the worker is alive and no source is stale, else 503

Every endpoint but the page answers 503 until the worker has created the
database; the reader never creates or changes it.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from .freshness import freshness_report
from .health import health
from .registry_types import Registry
from .store import open_readonly

log = logging.getLogger("cbtalks.reader")

PAGE_LIMIT = 300


def talks(conn, registry: Registry, bank: str = "", speaker: str = "", history: bool = False,
          limit: int = PAGE_LIMIT) -> list[dict]:
    where, params = ["t.withdrawn_at IS NULL"], []
    if not history:
        where.append("t.historical=0")
    if bank:
        where.append("t.office_id=?")
        params.append(bank)
    if speaker:
        where.append("t.speaker=?")
        params.append(speaker)
    sql = "SELECT t.* FROM talks t WHERE " + " AND ".join(where) + " ORDER BY t.first_seen_at DESC, t.id DESC LIMIT ?"
    params.append(limit)
    offices = {o.id: o for o in registry.offices}
    out = []
    for t in conn.execute(sql, params).fetchall():
        variants = conn.execute(
            "SELECT * FROM variants WHERE talk_id=? AND withdrawn_at IS NULL ORDER BY first_seen_at, id",
            (t["id"],)).fetchall()
        office = offices.get(t["office_id"])
        formats = sorted({f for v in variants for f in v["formats"].split(",") if f})
        out.append({
            "id": t["id"],
            "office": t["office_id"],
            "bank": office.bank if office else t["office_id"],
            "jurisdiction": office.jurisdiction if office else "",
            "speaker": t["speaker"],
            "role": t["role"],
            "co_speakers": json.loads(t["co_speakers"] or "[]"),
            "title": t["title"],
            "language": t["language"],
            "kind": t["kind"],
            "formats": formats,
            "url": web_link(t["url"]),
            "event_date": t["event_date"],
            "published": {
                "at": t["published_at"], "local_date": t["published_local_date"],
                "precision": t["published_precision"], "provenance": t["published_provenance"],
            },
            "first_seen_at": t["first_seen_at"],
            "available_at": t["available_at"],
            "updated_at": t["updated_at"],
            "revision": t["revision"],
            "historical": bool(t["historical"]),
            "found_by": t["found_by"],
            "variants": [{
                "url": web_link(v["url"]), "title": v["title"], "language": v["language"], "variant": v["variant"],
                "formats": v["formats"].split(","), "first_seen_at": v["first_seen_at"],
                "published_at": v["published_at"], "published_local_date": v["published_local_date"],
                "published_precision": v["published_precision"],
            } for v in variants],
        })
    return out


def web_link(url: str) -> str:
    """The address if it is an http(s) link, else nothing: the page links nothing else."""
    return url if urlsplit(url or "").scheme in ("http", "https") else ""


def speakers(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT office_id, speaker, COUNT(*) AS n FROM talks WHERE withdrawn_at IS NULL "
        "GROUP BY office_id, speaker ORDER BY office_id, speaker"
    ).fetchall()
    return [{"office": r["office_id"], "speaker": r["speaker"], "talks": r["n"]} for r in rows]


class _Handler(BaseHTTPRequestHandler):
    server_version = "cbtalks"
    db_path = ""
    registry: Registry
    clock = None

    def log_message(self, fmt, *args):  # route the server's own log lines through logging
        log.debug("%s " + fmt, self.address_string(), *args)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802 - http.server's name
        parts = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        try:
            if parts.path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if not os.path.exists(self.db_path):
                self._json({"error": "waiting for the worker to create the database"}, 503)
                return
            try:
                conn = open_readonly(self.db_path)
                conn.execute("SELECT 1 FROM route_state LIMIT 1")
            except sqlite3.OperationalError as err:
                self._json({"error": f"database not ready: {err}"}, 503)
                return
            try:
                now = self.clock.now()
                if parts.path == "/api/talks":
                    self._json({
                        "generated_at": now.isoformat(timespec="seconds"),
                        "talks": talks(conn, self.registry, query.get("bank", ""), query.get("speaker", ""),
                                       query.get("history") == "1"),
                        "speakers": speakers(conn),
                        "offices": [{"id": o.id, "bank": o.bank, "jurisdiction": o.jurisdiction}
                                    for o in self.registry.offices],
                    })
                elif parts.path == "/api/coverage":
                    self._json(health(conn, self.registry, now))
                elif parts.path == "/api/freshness":
                    report = freshness_report(conn, self.registry, now)
                    if query.get("detail") != "1":
                        del report["talks"]
                    self._json(report)
                elif parts.path == "/healthz":
                    report = health(conn, self.registry, now)
                    self._json({"ok": report["ok"], "worker": report["worker"], "counts": report["counts"]},
                               200 if report["ok"] else 503)
                else:
                    self._json({"error": "not found"}, 404)
            finally:
                conn.close()
        except Exception as err:  # one bad request must not stop the server
            log.exception("request %s failed", self.path)
            self._json({"error": f"{type(err).__name__}: {err}"}, 500)


def make_server(db_path: str, registry: Registry, clock, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"db_path": db_path, "registry": registry, "clock": clock})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve(db_path: str, registry: Registry, clock, host: str = "127.0.0.1", port: int = 8765,
          stop: Optional[threading.Event] = None) -> None:
    server = make_server(db_path, registry, clock, host, port)
    log.warning("tracker page on http://%s:%d/", host, server.server_address[1])
    if stop is None:
        try:
            server.serve_forever()
        finally:
            server.server_close()
        return
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stop.wait()
    server.shutdown()
    server.server_close()


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Central bank heads' talks</title>
<style>
  :root { color-scheme: light dark; --fg:#1d1f23; --muted:#5b6270; --line:#d9dce1; --bg:#fff; --panel:#f5f6f8;
          --ok:#1f7a3a; --warn:#9a6200; --bad:#b3261e; --idle:#6b7280; --accent:#2457c5; }
  @media (prefers-color-scheme: dark) { :root { --fg:#e7e9ee; --muted:#a3aab8; --line:#343844; --bg:#16181d;
          --panel:#1e2128; --ok:#5cc27e; --warn:#e0a640; --bad:#f07167; --idle:#8b93a3; --accent:#7aa2ff; } }
  body { font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; margin: 0; color: var(--fg); background: var(--bg); }
  header { padding: 14px 20px; border-bottom: 1px solid var(--line); display: flex; flex-wrap: wrap; gap: 12px 24px; align-items: center; }
  h1 { font-size: 18px; margin: 0; }
  h2 { font-size: 15px; margin: 18px 0 8px; }
  main { padding: 0 20px 40px; max-width: 1200px; }
  .muted { color: var(--muted); }
  .pill { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; border: 1px solid var(--line); }
  .healthy { color: var(--ok); } .quiet { color: var(--idle); } .stale { color: var(--warn); }
  .blocked { color: var(--bad); } .unverified { color: var(--idle); }
  .filters { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin: 14px 0; }
  select, input { font: inherit; padding: 4px 6px; background: var(--bg); color: var(--fg); border: 1px solid var(--line); border-radius: 4px; }
  .talk { border-bottom: 1px solid var(--line); padding: 10px 0; }
  .talk .title { font-size: 15px; font-weight: 600; }
  .talk .title a { color: var(--fg); }
  .meta { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 2px 18px; margin-top: 4px; font-size: 13px; }
  .meta b { font-weight: 500; color: var(--muted); }
  .new { border-left: 3px solid var(--accent); padding-left: 8px; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
  th { color: var(--muted); font-weight: 500; }
  td.date { white-space: nowrap; }
  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 10px 14px; margin: 10px 0; }
  details summary { cursor: pointer; }
</style>
</head>
<body>
<header>
  <h1>Central bank heads' talks</h1>
  <span id="worker" class="pill">worker: …</span>
  <span id="updated" class="muted">loading…</span>
</header>
<main>
  <div class="panel" id="freshness">Freshness: loading…</div>
  <div class="filters">
    <label>Bank <select id="bank"><option value="">All banks</option></select></label>
    <label>Speaker <select id="speaker"><option value="">All speakers</option></select></label>
    <label><input type="checkbox" id="history"> Include talks published before monitoring began</label>
  </div>
  <h2>Newest detections first</h2>
  <div id="talks"><p class="muted">Loading…</p></div>
  <h2>Coverage</h2>
  <p class="muted">Healthy: read within three check intervals. Quiet: healthy, no talk for 14 days. Stale: no good reading for
  more than three intervals. Blocked: the bank refuses this tracker. Unverified: no channel, never read successfully, or no
  reading has yet shown both a talk by the head and an entry correctly left out.</p>
  <div id="coverage"></div>
</main>
<script>
const REFRESH_MS = 15000;
const seen = new Set();
let firstLoad = true;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const when = (iso) => iso ? new Date(iso).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";
// Relative to the server's clock, which a replay runs at a recorded time.
const ago = (iso, ref) => { if (!iso) return ""; const s = (new Date(ref) - new Date(iso)) / 1000;
  if (s < 90) return Math.round(s) + " s ago"; if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 172800) return Math.round(s / 3600) + " h ago"; return Math.round(s / 86400) + " days ago"; };

// Only web addresses become links; the server already drops anything else.
const link = (url, text) => /^https?:\/\//i.test(url || "") ?
  `<a href="${esc(url)}" rel="noopener noreferrer" target="_blank">${esc(text)}</a>` : esc(text);

// Panels are rebuilt on every refresh; a list the reader opened stays open, found again by its key.
const openKeys = (panel) => new Set([...panel.querySelectorAll("details[open]")].map(d => d.dataset.key));
const keyed = (opened, key) => `data-key="${esc(key)}"${opened.has(key) ? " open" : ""}`;

function publication(p) {
  if (p.at) return `${esc(when(p.at))} <span class="muted">(to the ${esc(p.precision)})</span>`;
  if (p.local_date) return `${esc(p.local_date)} <span class="muted">(date only)</span>`;
  return `<span class="muted">not stated</span>`;
}

function talkHtml(t, opened) {
  const fresh = !firstLoad && !seen.has(t.id);
  seen.add(t.id);
  const co = t.co_speakers.length ? `, with ${esc(t.co_speakers.join(", "))}` : "";
  const variants = t.variants.length > 1 ? `<details ${keyed(opened, "versions-" + t.id)}><summary class="muted">${t.variants.length} versions</summary><ul>` +
    t.variants.map(v => `<li>${link(v.url, v.title)}
      <span class="muted">${esc(v.language)} · ${esc(v.variant)} · ${esc(v.formats.join(", "))} · first seen ${esc(when(v.first_seen_at))}</span></li>`).join("") +
    `</ul></details>` : "";
  return `<div class="talk${fresh ? " new" : ""}" data-id="${t.id}">
    <div class="title">${link(t.url, t.title)}</div>
    <div class="meta">
      <span><b>Bank</b> ${esc(t.bank)}</span>
      <span><b>Speaker</b> ${esc(t.speaker)}, ${esc(t.role)}${co}</span>
      <span><b>Language · format</b> ${esc(t.language)} · ${esc(t.kind)} · ${esc(t.formats.join(", "))}</span>
      <span><b>Event date</b> ${esc(t.event_date || "not stated")}</span>
      <span><b>Published</b> ${publication(t.published)}</span>
      <span><b>First detected</b> ${esc(when(t.first_seen_at))}${t.historical ? ' <span class="muted">(before monitoring)</span>' : ""}</span>
      <span><b>Revision</b> ${t.revision}${t.updated_at ? " · updated " + esc(when(t.updated_at)) : ""}</span>
      <span><b>Official link</b> ${link(t.url, t.url ? new URL(t.url).hostname : "none")}</span>
    </div>${variants}</div>`;
}

function fillSelect(sel, options, keep) {
  const current = sel.value;
  sel.length = 1;
  for (const [value, label] of options) { const o = document.createElement("option"); o.value = value; o.textContent = label; sel.append(o); }
  sel.value = keep && options.some(([v]) => v === current) ? current : "";
}

let knownSpeakers = [];
let latestRequest = 0;

async function loadTalks() {
  // A speaker who never spoke for the chosen bank would filter everything out.
  const bank = $("bank").value;
  if ($("speaker").value && !knownSpeakers.some(s => s.speaker === $("speaker").value && (!bank || s.office === bank)))
    $("speaker").value = "";
  const q = new URLSearchParams();
  if (bank) q.set("bank", bank);
  if ($("speaker").value) q.set("speaker", $("speaker").value);
  if ($("history").checked) q.set("history", "1");
  const request = ++latestRequest;
  const res = await fetch("/api/talks?" + q);
  const data = await res.json();
  // Answers can arrive out of order; only the newest request's answer is shown.
  if (request !== latestRequest) return;
  knownSpeakers = data.speakers;
  if ($("bank").length === 1) fillSelect($("bank"), data.offices.map(o => [o.id, `${o.bank} (${o.jurisdiction})`]), true);
  fillSelect($("speaker"), data.speakers.filter(s => !bank || s.office === bank).map(s => [s.speaker, s.speaker]), true);
  const opened = openKeys($("talks"));
  $("talks").innerHTML = data.talks.length ? data.talks.map(t => talkHtml(t, opened)).join("") :
    `<p class="muted">No talks yet. A talk published before monitoring began only shows with the box above ticked.</p>`;
  firstLoad = false;
}

async function loadCoverage() {
  const data = await (await fetch("/api/coverage")).json();
  const w = data.worker;
  $("worker").textContent = w.alive ? `worker running · last pass ${ago(w.last_beat_at, data.generated_at)}` :
    (w.last_beat_at ? `worker stopped · last pass ${ago(w.last_beat_at, data.generated_at)}` : "worker has not run");
  $("worker").className = "pill " + (w.alive ? "healthy" : "blocked");
  const counts = Object.entries(data.counts).map(([k, v]) => `<span class="${k}">${v} ${k}</span>`).join(" · ");
  $("coverage").innerHTML = `<p>${counts}</p><table><thead><tr><th>Office</th><th>State</th><th>Last good reading</th>
    <th>Latest talk</th><th>Why</th></tr></thead><tbody>` +
    data.offices.map(o => `<tr><td>${esc(o.bank)}<br><span class="muted">${esc(o.jurisdiction)} · ${esc(o.title)}</span></td>
      <td class="${o.status}">${esc(o.status)}</td>
      <td>${esc(when(o.routes.map(r => r.last_success_at).filter(Boolean).sort().pop()))}</td>
      <td class="date">${esc(o.latest_talk ? o.latest_talk.slice(0, 10) : "")}</td>
      <td class="muted">${esc(o.reason)}${o.unread ? `<br>Not read: ${esc(o.unread)}` : ""}${
        o.routes.map(r => r.catch_up.status.startsWith("incomplete") ? `<br>Catch-up ${esc(r.catch_up.status)}` : "").join("")}</td></tr>`).join("") +
    `</tbody></table>`;
}

async function loadFreshness() {
  const f = await (await fetch("/api/freshness")).json();
  const p = (s) => s === null ? "–" : (s < 120 ? `${Math.round(s)} s` : `${(s / 60).toFixed(1)} min`);
  const pct = (x) => x === null ? "–" : `${(x * 100).toFixed(1)}%`;
  const resultCls = (r) => r === "meets goal" ? "healthy" : r === "below goal" ? "blocked" : "stale";
  const row = (name, o) => `<tr><td>${esc(name)}</td><td>${o.measured} of ${o.eligible}</td>
    <td>${pct(o.share_within_target)}</td><td>${p(o.p50_seconds)} / ${p(o.p95_seconds)}</td>
    <td class="${resultCls(o.result)}">${esc(o.result)}</td><td>${o.unknown_clock}</td><td>${o.missed_by_frequent_check}</td></tr>`;
  const o = f.overall;
  const opened = openKeys($("freshness"));
  $("freshness").innerHTML = `<b>Freshness, last ${f.window_days} days.</b> Target: readable within ${f.target_seconds / 60} min
    of the bank's stated publication time for ${f.goal_share * 100}% of measured talks; fewer than ${f.minimum_evidence}
    measured is insufficient evidence. Overall: <span class="${resultCls(o.result)}">${esc(o.result)}</span>,
    ${pct(o.share_within_target)} (${o.within_target} of ${o.measured} measured; ${o.eligible} eligible).
    ${o.unknown_clock} without an exact publication time · ${f.talks_from_unverified_sources} from offices not yet verified ·
    ${f.incomplete_catch_up.length} routes with an incomplete catch-up.
    <details ${keyed(opened, "by-bank")}><summary>By bank</summary><table><thead><tr><th>Bank</th><th>Measured of eligible</th><th>Within target</th>
    <th>p50 / p95</th><th>Result</th><th>No exact time</th><th>Missed by the frequent check</th></tr></thead><tbody>` +
    row("All banks", o) + Object.values(f.by_office).map(b => row(b.bank, b)).join("") +
    `</tbody></table></details>`;
}

async function refresh() {
  try {
    await Promise.all([loadTalks(), loadCoverage(), loadFreshness()]);
    $("updated").textContent = "updated " + new Date().toLocaleTimeString();
  } catch (err) {
    $("updated").textContent = "could not refresh: " + err;
  }
}
for (const id of ["bank", "speaker", "history"]) $(id).addEventListener("change", () => { firstLoad = true; seen.clear(); refresh(); });
refresh();
setInterval(refresh, REFRESH_MS);
</script>
</body>
</html>
"""
