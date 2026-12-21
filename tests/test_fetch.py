"""Every request the fetcher makes follows the polite-fetching rules.

Intent: the approved plan's polite fetching - robots.txt is obeyed with no
way around a refusal, and only the bank's own sites are read - applied to
every hop a redirect leads to, with an
unreachable robots.txt treated as an outage to recheck rather than a
refusal, and with answers bounded so one source cannot exhaust the worker.
Two local web servers stand in for two sites; the refusing site serves the
People's Bank of China's robots.txt.
"""
import gzip
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cbtalks import fetch
from cbtalks.adapters import Context
from cbtalks.fetch import FetchError, HttpFetcher
from cbtalks.registry import REGISTRY

PEOPLES_BANK_OF_CHINA = b"User-agent: Baiduspider\nAllow: /\nUser-agent: *\nDisallow: /\n"


class Site:
    """A local web server answering from a table of path -> (status, headers, body)."""

    def __init__(self):
        self.pages = {}
        self.requested = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requested.append(self.path)
                status, headers, body = site.pages.get(self.path, (404, {}, b"not found"))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Fetching(unittest.TestCase):
    def setUp(self):
        self.a, self.b = Site(), Site()
        self.fetcher = HttpFetcher(timeout=5, host_spacing=0)

    def tearDown(self):
        self.a.close()
        self.b.close()

    def failure(self, url):
        with self.assertRaises(FetchError) as caught:
            self.fetcher.get(url)
        return caught.exception

    def test_redirect_to_a_site_whose_robots_refuse_is_not_followed(self):
        self.a.pages["/feed"] = (302, {"Location": self.b.origin + "/feed"}, b"")
        self.b.pages["/robots.txt"] = (200, {}, PEOPLES_BANK_OF_CHINA)
        self.assertEqual(self.failure(self.a.origin + "/feed").kind, "blocked")
        self.assertEqual(self.b.requested, ["/robots.txt"])

    def test_redirect_to_an_address_the_caller_does_not_allow_is_not_requested(self):
        self.a.pages["/feed"] = (302, {"Location": self.b.origin + "/feed"}, b"")
        with self.assertRaises(FetchError) as caught:
            self.fetcher.get(self.a.origin + "/feed", allow=lambda url: url.startswith(self.a.origin))
        self.assertEqual(caught.exception.kind, "blocked")
        self.assertEqual(self.b.requested, [])

    def test_robots_txt_leading_to_an_address_the_caller_does_not_allow_keeps_the_source_closed(self):
        self.a.pages["/robots.txt"] = (301, {"Location": self.b.origin + "/robots.txt"}, b"")
        self.b.pages["/robots.txt"] = (200, {}, b"User-agent: *\nAllow: /\n")
        self.a.pages["/feed"] = (200, {"Content-Type": "text/html"}, b"<html>listing</html>")
        with self.assertRaises(FetchError) as caught:
            self.fetcher.get(self.a.origin + "/feed", allow=lambda url: url.startswith(self.a.origin))
        self.assertEqual(caught.exception.kind, "blocked")
        self.assertEqual((self.a.requested, self.b.requested), (["/robots.txt"], []))

    def test_an_adapter_reads_nothing_off_the_banks_sites(self):
        office = REGISTRY.office("uk")
        ctx = Context(office=office, route=office.routes[0], now=datetime.now(timezone.utc), mode="poll",
                      _get=self.fetcher.get)
        with self.assertRaises(FetchError) as caught:
            ctx.get(self.a.origin + "/feed")
        self.assertEqual(caught.exception.kind, "blocked")
        self.assertEqual(self.a.requested, [])

    def test_redirect_within_a_site_is_followed(self):
        self.a.pages["/old"] = (301, {"Location": "/new"}, b"")
        self.a.pages["/new"] = (200, {"Content-Type": "text/html"}, b"<html>listing</html>")
        doc = self.fetcher.get(self.a.origin + "/old")
        self.assertEqual((doc.url, doc.body), (self.a.origin + "/new", b"<html>listing</html>"))
        self.assertEqual(self.a.requested, ["/robots.txt", "/old", "/new"])

    def test_each_hop_waits_its_turn_on_its_host(self):
        self.fetcher.host_spacing = 0.2
        starts = []
        raw = self.fetcher._raw

        def timed(url, headers):
            starts.append(time.monotonic())
            return raw(url, headers)

        self.a.pages["/old"] = (301, {"Location": "/new"}, b"")
        self.a.pages["/new"] = (200, {}, b"listing")
        with mock.patch.object(self.fetcher, "_raw", timed):
            self.fetcher.get(self.a.origin + "/old")
        gaps = [later - earlier for earlier, later in zip(starts, starts[1:])]
        self.assertEqual(len(gaps), 2)  # robots.txt, /old, /new
        self.assertTrue(all(gap >= 0.2 for gap in gaps), gaps)

    def test_robots_server_error_is_an_outage_not_a_refusal(self):
        self.a.pages["/robots.txt"] = (503, {"Retry-After": "120"}, b"")
        self.a.pages["/feed"] = (200, {}, b"listing")
        failure = self.failure(self.a.origin + "/feed")
        self.assertEqual((failure.kind, failure.status, failure.retry_after), ("http", 503, 120.0))
        self.assertEqual(self.a.requested, ["/robots.txt"])

    def test_robots_outage_is_read_again_once_its_wait_is_over(self):
        self.a.pages["/robots.txt"] = (503, {"Retry-After": "120"}, b"")
        self.a.pages["/feed"] = (200, {}, b"listing")
        clock = mock.Mock(wraps=time)
        clock.time.return_value = 1_000_000.0
        with mock.patch.object(fetch, "time", clock):
            self.failure(self.a.origin + "/feed")
            clock.time.return_value += 100
            self.failure(self.a.origin + "/feed")  # still waiting: robots.txt not asked again
            self.assertEqual(self.a.requested, ["/robots.txt"])
            self.a.pages["/robots.txt"] = (200, {}, b"User-agent: *\nAllow: /\n")
            clock.time.return_value += 21
            self.assertEqual(self.fetcher.get(self.a.origin + "/feed").body, b"listing")
        self.assertEqual(self.a.requested, ["/robots.txt", "/robots.txt", "/feed"])

    def test_answer_larger_than_the_cap_is_refused(self):
        self.a.pages["/feed"] = (200, {}, b"x" * (fetch.MAX_WIRE_BYTES + 1))
        self.assertEqual(self.failure(self.a.origin + "/feed").kind, "shape")

    def test_compressed_answer_expanding_past_the_cap_is_refused(self):
        bomb = gzip.compress(b"\0" * (fetch.MAX_DECODED_BYTES + 1))
        self.a.pages["/feed"] = (200, {"Content-Encoding": "gzip"}, bomb)
        self.assertEqual(self.failure(self.a.origin + "/feed").kind, "shape")

    def test_compressed_answer_within_the_cap_is_read(self):
        self.a.pages["/feed"] = (200, {"Content-Encoding": "gzip"}, gzip.compress(b"<rss>listing</rss>"))
        self.assertEqual(self.fetcher.get(self.a.origin + "/feed").body, b"<rss>listing</rss>")


if __name__ == "__main__":
    unittest.main()
