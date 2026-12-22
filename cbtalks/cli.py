"""Command line: python -m cbtalks <command>.

Commands
  worker          poll the official channels until stopped (Ctrl+C)
  serve           serve the read-only tracker page
  run             worker and page in one process
  health          print worker and source health; exit 1 when unhealthy
  check-sources   read every office's channel once and report coverage
  freshness       print the freshness report
  replay          replay recorded official listings on a controlled clock
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading

DEFAULT_DATA = os.environ.get("CBTALKS_DATA", os.path.join(os.getcwd(), "data"))


def _db(args) -> str:
    return os.path.join(args.data, "cbtalks.sqlite3")


def cmd_check_sources(args) -> int:
    from .clock import SystemClock
    from .fetch import HttpFetcher
    from .registry import REGISTRY
    from .sourcecheck import check_sources, render, to_json

    clock = SystemClock()
    get = HttpFetcher().get
    if args.record:
        from .recording import Recorder, listing_addresses

        get = Recorder(get, args.record, clock.now, listing_addresses(REGISTRY, clock.now()))
    results = check_sources(REGISTRY, get, clock, only=args.office or None)
    print(to_json(results) if args.json else render(results))
    return 0


def cmd_worker(args, stop: threading.Event | None = None) -> int:
    from .clock import SystemClock
    from .fetch import HttpFetcher
    from .registry import REGISTRY
    from .store import Store, open_store
    from .worker import Worker

    stop = stop or threading.Event()
    store = Store(open_store(_db(args)))
    worker = Worker(REGISTRY, store, HttpFetcher().get, SystemClock())
    logging.getLogger("cbtalks").info("worker started; data in %s", _db(args))
    worker.run_forever(stop)
    return 0


def cmd_serve(args, stop: threading.Event | None = None) -> int:
    from .clock import SystemClock
    from .reader import serve
    from .registry import REGISTRY

    # Read-only: until the worker has created the database, the page says so.
    serve(_db(args), REGISTRY, SystemClock(), host=args.host, port=args.port, stop=stop)
    return 0


def cmd_run(args) -> int:
    from .clock import SystemClock
    from .reader import make_server
    from .registry import REGISTRY

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    # Bind first, here, so a port already in use stops the command before any
    # reading starts instead of leaving a worker running with no page.
    server = make_server(_db(args), REGISTRY, SystemClock(), host=args.host, port=args.port)
    logging.getLogger("cbtalks").warning("tracker page on http://%s:%d/", args.host, server.server_address[1])
    pages = threading.Thread(target=server.serve_forever, name="cbtalks-page", daemon=True)
    pages.start()
    try:
        return cmd_worker(args, stop)
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def cmd_health(args) -> int:
    from .clock import SystemClock
    from .health import health
    from .registry import REGISTRY
    from .store import open_readonly

    if not os.path.exists(_db(args)):
        print(json.dumps({"ok": False, "reason": f"no database at {_db(args)}"}))
        return 1
    report = health(open_readonly(_db(args)), REGISTRY, SystemClock().now())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def cmd_freshness(args) -> int:
    from .clock import SystemClock
    from .freshness import freshness_report
    from .registry import REGISTRY
    from .store import open_readonly

    if not os.path.exists(_db(args)):
        print(json.dumps({"error": f"no database at {_db(args)}"}))
        return 1
    report = freshness_report(open_readonly(_db(args)), REGISTRY, SystemClock().now())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_replay(args) -> int:
    from .replay import main as replay_main

    return replay_main(args)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="cbtalks", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", default=DEFAULT_DATA, help="folder holding cbtalks.sqlite3 (default: ./data or $CBTALKS_DATA)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check-sources")
    p.add_argument("--office", action="append", help="office id, such as us or jp; repeatable")
    p.add_argument("--json", action="store_true")
    p.add_argument("--record", metavar="DIR", help="keep a copy of every page read, for tests and replays")
    p.set_defaults(func=cmd_check_sources)
    sub.add_parser("worker").set_defaults(func=cmd_worker)
    for name, func in (("serve", cmd_serve), ("run", cmd_run)):
        p = sub.add_parser(name)
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8765)
        p.set_defaults(func=func)
    sub.add_parser("health").set_defaults(func=cmd_health)
    sub.add_parser("freshness").set_defaults(func=cmd_freshness)
    p = sub.add_parser("replay")
    p.add_argument("--serve", action="store_true", help="serve the page while the replay runs at real speed")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--step-seconds", type=float, default=0.0, help="real seconds between replay steps")
    p.set_defaults(func=cmd_replay)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose or args.command in ("worker", "run") else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return args.func(args)
