"""Recorded official pages keep only the fragments the adapters read.

Intent: the approved plan's minimal fixtures. The recording is committed and
public, so an entry's own page (a speech, an article, a news item) keeps its
lead, which may name who spoke, and none of the bank's further text; a
listing keeps the lines its entries are read from. Readings are the recorded
pages in tests/fixtures/sources.
"""
import os
import tempfile
import unittest
from html.parser import HTMLParser

from cbtalks.recording import ENTRY_LEAD_CHARS, Recorded, Recorder, listing_addresses
from cbtalks.registry import REGISTRY

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)
SPEECH = "https://www.bankofcanada.ca/2026/12/financial-stability-in-the-age-of-ai/"
BCRA_NEWS = "https://www.bcra.gob.ar/noticias/"


class _BlockText(HTMLParser):
    """Characters of visible text inside paragraphs and list items, one count per block."""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.blocks: list[int] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "li"):
            self.depth += 1
            self.blocks.append(0)

    def handle_endtag(self, tag):
        if tag in ("p", "li") and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.blocks[-1] += len(data.strip())


def block_text(body: bytes) -> list[int]:
    parser = _BlockText()
    parser.feed(body.decode("utf-8", "replace"))
    return parser.blocks


class RecordedPages(unittest.TestCase):
    def test_every_recorded_entry_page_keeps_only_its_lead(self):
        listings = listing_addresses(REGISTRY, NOW)
        entries = [url for url, entry in REC.manifest.items()
                   if url not in listings and "html" in entry["headers"].get("content-type", "")]
        self.assertIn(SPEECH, entries)
        for url in entries:
            with self.subTest(url=url):
                self.assertLessEqual(sum(block_text(REC.body(url))), ENTRY_LEAD_CHARS)

    def test_a_page_is_recorded_as_an_entry_unless_it_is_a_listing(self):
        page = REC.get(BCRA_NEWS)
        # The listing shows ten news items, each a date line and a summary;
        # its date lines and filter labels are under 100 characters.
        summaries = [n for n in block_text(page.body) if n > 100]
        self.assertEqual(len(summaries), 10)
        with tempfile.TemporaryDirectory() as folder:
            as_listing = Recorder(lambda url, **kw: page, os.path.join(folder, "a"), lambda: NOW,
                                  listings=frozenset([BCRA_NEWS]))
            as_listing(BCRA_NEWS)
            as_entry = Recorder(lambda url, **kw: page, os.path.join(folder, "b"), lambda: NOW,
                                listings=frozenset())
            as_entry(BCRA_NEWS)
            kept = Recorded(as_listing.directory).body(BCRA_NEWS)
            lead = Recorded(as_entry.directory).body(BCRA_NEWS)
        self.assertEqual([n for n in block_text(kept) if n > 100], summaries)
        self.assertLessEqual(sum(block_text(lead)), ENTRY_LEAD_CHARS)


if __name__ == "__main__":
    unittest.main()
