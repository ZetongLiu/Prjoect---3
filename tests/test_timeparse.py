"""Publication times keep only the precision the bank stated.

Intent: the approved plan's freshness rules - only exact upstream times (a
known zone, minute precision or better) count, and a date is never turned
into midnight. Values are copied from the recorded official listings.
"""
import unittest
from datetime import date, datetime, timezone

from cbtalks import timeparse


class ExactTimes(unittest.TestCase):
    def test_rss_pubdate_with_offset_is_exact_to_the_minute(self):
        # ECB press feed, President's press conference.
        pub = timeparse.rfc822("Thu, 17 Dec 2026 15:00:00 +0100", "Europe/Berlin", "RSS pubDate")
        self.assertEqual(pub.at, datetime(2026, 12, 17, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(pub.precision, "minute")
        self.assertTrue(pub.exact)

    def test_iso_time_with_seconds_keeps_second_precision(self):
        # Banco Central do Brasil, DataPublicacao of the October press conference.
        pub = timeparse.iso("2026-10-27T14:08:33Z", "America/Sao_Paulo", "DataPublicacao")
        self.assertEqual(pub.at, datetime(2026, 10, 27, 14, 8, 33, tzinfo=timezone.utc))
        self.assertEqual(pub.precision, "second")
        self.assertEqual(pub.local_date, date(2026, 10, 27))

    def test_local_date_is_the_banks_own_calendar_day(self):
        # Reserve Bank of Australia: a talk at 09:30 Sydney time is 22:30 UTC the day before.
        pub = timeparse.iso("2026-12-15T09:30+11:00", "Australia/Sydney", "datePublished")
        self.assertEqual(pub.at, datetime(2026, 12, 14, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(pub.local_date, date(2026, 12, 15))
        self.assertEqual(pub.precision, "minute")


class DatesStayDates(unittest.TestCase):
    def test_local_midnight_is_read_as_a_date_not_a_time(self):
        pub = timeparse.rfc822("Mon, 07 Dec 2026 00:00:00 +0100", "Europe/Berlin", "RSS pubDate")
        self.assertIsNone(pub.at)
        self.assertEqual(pub.precision, "date")
        self.assertEqual(pub.local_date, date(2026, 12, 7))
        self.assertFalse(pub.exact)

    def test_midnight_in_another_zone_is_a_real_time(self):
        # 00:00 UTC is 01:00 in Frankfurt: a stated time, not a placeholder.
        pub = timeparse.rfc822("Mon, 21 Dec 2026 00:00:00 +0000", "Europe/Berlin", "RSS pubDate")
        self.assertEqual(pub.at, datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc))
        self.assertTrue(pub.exact)

    def test_pubdate_marked_unknown_zone_is_a_date_only(self):
        pub = timeparse.rfc822("Fri, 18 Dec 2026 16:00:00 -0000", "America/New_York", "RSS pubDate")
        self.assertIsNone(pub.at)
        self.assertEqual(pub.local_date, date(2026, 12, 18))
        self.assertFalse(pub.exact)

    def test_iso_without_offset_is_a_date_only(self):
        pub = timeparse.iso("2026-11-12T23:31:00", "Africa/Johannesburg", "publishDate")
        self.assertIsNone(pub.at)
        self.assertEqual(pub.local_date, date(2026, 11, 12))
        self.assertEqual(pub.precision, "date")


if __name__ == "__main__":
    unittest.main()
