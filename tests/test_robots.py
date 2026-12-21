"""robots.txt is obeyed as RFC 9309 reads it.

Intent: the approved plan's polite fetching - robots.txt and site terms are
respected, with no way around a refusal. The files are the banks' own, as
served when the sources were checked.
"""
import unittest

from cbtalks.fetch import FetchError, HttpFetcher
from cbtalks.robots import RobotsTxt

BANK_OF_KOREA = """User-agent : *
Disallow: /
Allow: /portal/
Allow: /history70/
Allow: /imer/
Allow: /imerEng/
Allow: /museum/
Allow: /eng/
#DaumWebMasterTool:f3340e0017c8c4f0bf41601c7d59dd6ce8044367689b7df55bdc74be8fc453d2:pQ9KBhWBmIn1w/pRgGGMLw==
"""

SOUTH_AFRICAN_RESERVE_BANK = """# Group 1
User-agent: *
Disallow: /content/dam/
Allow: /content/dam/sarb/*.pdf
Allow: /content/dam/sarb/*.doc*
Allow: /content/dam/sarb/*.xls*
Allow: /content/dam/sarb/*.csv
Allow: /content/dam/sarb/*.txt
Allow: /content/dam/sarb/*.zip
Sitemap: https://www.resbank.co.za/en.sitemap.xml
"""

PEOPLES_BANK_OF_CHINA = """User-agent: Baiduspider
Allow: /
User-agent: *
Disallow: /
"""


class BankOfKorea(unittest.TestCase):
    """Its file says Disallow: / before Allow: /portal/; the longer rule wins, not the first."""

    robots = RobotsTxt(BANK_OF_KOREA, "cbtalks")

    def test_speech_list_under_portal_is_allowed(self):
        self.assertTrue(self.robots.allows(
            "https://www.bok.or.kr/portal/singl/newsData/listCont.do?pageIndex=1&menuNo=201155"))

    def test_paths_outside_the_allowed_sections_are_refused(self):
        self.assertFalse(self.robots.allows("https://www.bok.or.kr/fileSrc/portal/speech.pdf"))
        self.assertFalse(self.robots.allows("https://www.bok.or.kr/"))


class SouthAfricanReserveBank(unittest.TestCase):
    robots = RobotsTxt(SOUTH_AFRICAN_RESERVE_BANK, "cbtalks")

    def test_wildcard_allow_reopens_pdfs_inside_a_disallowed_folder(self):
        self.assertTrue(self.robots.allows("https://www.resbank.co.za/content/dam/sarb/publications/speeches/x.pdf"))
        self.assertFalse(self.robots.allows("https://www.resbank.co.za/content/dam/sarb/publications/speeches/x.png"))

    def test_search_listing_is_allowed(self):
        self.assertTrue(self.robots.allows(
            "https://www.resbank.co.za/bin/sarb/solr/searchForPublication?rows=25&start=0"))


class PeoplesBankOfChina(unittest.TestCase):
    def test_a_file_that_welcomes_only_one_named_crawler_refuses_this_one(self):
        robots = RobotsTxt(PEOPLES_BANK_OF_CHINA, "cbtalks")
        self.assertFalse(robots.allows("https://www.pbc.gov.cn/goutongjiaoliu/113456/index.html"))

    def test_a_refusal_stops_the_fetch_before_the_page_is_requested(self):
        requested = []

        class Site(HttpFetcher):
            def _raw(self, url, headers):
                requested.append(url)
                return 200, PEOPLES_BANK_OF_CHINA.encode(), {"content-type": "text/plain"}, url

        with self.assertRaises(FetchError) as caught:
            Site(host_spacing=0).get("https://www.pbc.gov.cn/goutongjiaoliu/113456/index.html")
        self.assertEqual(caught.exception.kind, "blocked")
        self.assertEqual(requested, ["https://www.pbc.gov.cn/robots.txt"])


if __name__ == "__main__":
    unittest.main()
