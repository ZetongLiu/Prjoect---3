"""The live check of an office's main and deeper listings.

Intent: the approved plan's live check per office - a real entry by the head
and a credible exclusion - reports which listings it actually read, which
failed and which it never reached, and keeps what the listings it read
showed when another one fails. Readings are the Federal Reserve Board's
recorded speeches-and-testimony, speeches and testimony feeds.
"""
import unittest
from unittest import mock

from cbtalks.adapters import ADAPTERS
from cbtalks.clock import FakeClock
from cbtalks.fetch import FetchError
from cbtalks.registry import REGISTRY
from cbtalks.registry_types import Registry
from cbtalks.sourcecheck import check_sources, render

from support import recorded, recorded_at

REC = recorded()
NOW = recorded_at(REC)
COMBINED = "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml"
SPEECHES = "https://www.federalreserve.gov/feeds/speeches.xml"
TESTIMONY = "https://www.federalreserve.gov/feeds/testimony.xml"
WARSH = "https://www.federalreserve.gov/newsevents/speech/warsh20261116a.htm"


def check(failing):
    def get(url, **kwargs):
        if url == failing:
            raise FetchError("network", "ConnectionResetError: connection reset")
        return REC.get(url, **kwargs)

    (result,) = check_sources(Registry([REGISTRY.office("us")]), get, FakeClock(NOW))
    return result


class Listings(unittest.TestCase):
    def test_a_later_listing_failing_keeps_what_the_earlier_ones_showed(self):
        result = check(TESTIMONY)
        self.assertEqual((result.read, result.unattempted), ([COMBINED, SPEECHES], []))
        self.assertEqual(result.failed, [f"{TESTIMONY}: ConnectionResetError: connection reset"])
        self.assertEqual((result.status, result.head_example["url"]), ("covered", WARSH))
        lines = render([result]).splitlines()
        self.assertIn("[covered] (listings read: 2 of 3) United States - Federal Reserve Board: "
                      f"{result.entries} entries {result.outcomes}", lines)
        self.assertIn(f"    failed: {TESTIMONY}: ConnectionResetError: connection reset", lines)
        self.assertNotIn(f"    read: {TESTIMONY}", lines)

    def test_the_first_listing_failing_lists_only_the_later_ones_as_read(self):
        result = check(COMBINED)
        self.assertEqual((result.read, result.failed),
                         ([SPEECHES, TESTIMONY], [f"{COMBINED}: ConnectionResetError: connection reset"]))
        self.assertEqual((result.status, result.head_example["url"]), ("covered", WARSH))

    def test_a_listing_never_requested_is_reported_as_not_read(self):
        def broken(ctx):
            raise KeyError("adapter failed before reading")

        with mock.patch.dict(ADAPTERS, {"fed": broken}):
            result = check(None)
        self.assertEqual((result.read, result.failed, result.unattempted), ([], [], [COMBINED, SPEECHES, TESTIMONY]))
        self.assertEqual(result.status, "failed")
        self.assertIn(f"    not read: {SPEECHES}", render([result]).splitlines())


if __name__ == "__main__":
    unittest.main()
