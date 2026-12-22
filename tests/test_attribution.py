"""Speaker attribution rules.

Intent: speaker attribution is one of the two areas the approved plan
singles out for careful review. The plan counts only the head in office or a
documented acting head, excludes deputies and former heads outside their
tenure, credits joint events to the head while keeping co-speakers, and
withholds an entry rather than misattribute it. Names, titles and dates are the banks' own.
"""
import dataclasses
import unittest
from datetime import date
from urllib.parse import urljoin

from cbtalks.attribution import decide
from cbtalks.models import Item, Published
from cbtalks.registry import REGISTRY


def entry(office_id, speakers, day, kind="speech", title="talk", delivered=True):
    """A listing entry on the office's own site; delivered=False when the source gives only a posting date."""
    office = REGISTRY.office(office_id)
    return Item(route_id=f"{office_id}-test", key=title, url=urljoin(office.routes[0].url, "/talk"), title=title,
                language="en", kind=kind, credit=", ".join(n for n, _ in speakers),
                published=Published(local_date=day, precision="date"), event_date=day if delivered else None,
                extra={"speakers": list(speakers)})


class Tenure(unittest.TestCase):
    us = REGISTRY.office("us")

    def test_former_chair_counts_during_his_term(self):
        decision = decide(self.us, entry("us", [("Powell", "")], date(2026, 3, 10)))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Jerome H. Powell"))

    def test_former_chair_after_his_term_is_outside_tenure(self):
        decision = decide(self.us, entry("us", [("Powell", "")], date(2026, 6, 15)))
        self.assertEqual(decision.outcome, "outside-tenure")
        self.assertFalse(decision.accepted)

    def test_successor_counts_from_his_first_day(self):
        decision = decide(self.us, entry("us", [("Warsh", "")], date(2026, 5, 22)))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Kevin M. Warsh"))


class ActingHead(unittest.TestCase):
    """Bank Indonesia: Destry Damayanti acted as Governor from 2026-07-25 and was appointed on 2026-09-02."""

    office = REGISTRY.office("id")

    def test_documented_acting_head_counts_and_is_labelled_acting(self):
        decision = decide(self.office, entry("id", [("Destry Damayanti", "")], date(2026, 8, 10)))
        self.assertEqual((decision.outcome, decision.speaker, decision.role),
                         ("head", "Destry Damayanti", "Acting Governor"))

    def test_same_person_as_senior_deputy_governor_is_not_the_head(self):
        decision = decide(self.office, entry("id", [("Destry Damayanti", "Deputi Gubernur Senior")], date(2026, 3, 2)))
        self.assertEqual(decision.outcome, "non-head")

    def test_same_person_before_any_term_as_head_is_outside_tenure(self):
        decision = decide(self.office, entry("id", [("Destry Damayanti", "")], date(2026, 3, 2)))
        self.assertEqual(decision.outcome, "outside-tenure")


class Titles(unittest.TestCase):
    def test_title_alone_credits_the_single_serving_head(self):
        # Bank of Japan press conference transcripts are credited to 総裁 (Governor) without a name.
        decision = decide(REGISTRY.office("jp"), entry("jp", [("", "総裁")], date(2026, 12, 18), kind="press-conference"))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Kazuo Ueda"))

    def test_head_title_beside_an_unregistered_name_is_withheld(self):
        # The Bank of Korea before its registry knew the Governor who took office on 2026-04-21:
        # it still lists his predecessor as serving, whom the title alone would credit.
        kr = REGISTRY.office("kr")
        outdated = dataclasses.replace(kr, heads=(dataclasses.replace(kr.heads[0], until=None),))
        decision = decide(outdated, entry("kr", [("신현송", "총재")], date(2026, 12, 15)))
        self.assertEqual(decision.outcome, "ambiguous")
        self.assertFalse(decision.accepted)

    def test_deputy_title_is_not_the_head_title(self):
        # "Deputy Governor" contains "Governor": the deputy pattern must win.
        decision = decide(REGISTRY.office("uk"), entry("uk", [("Sarah Breeden", "Deputy Governor")], date(2026, 12, 1)))
        self.assertEqual(decision.outcome, "non-head")


class Names(unittest.TestCase):
    """Withhold rather than misattribute: a head's name must appear as a whole name in the credit."""

    def test_a_longer_name_that_starts_with_the_heads_name_is_not_the_head(self):
        # Arnaud Lagardère folds to "arnaud lagardere", which contains "lagarde".
        decision = decide(REGISTRY.office("ea"), entry("ea", [("Arnaud Lagardère", "")], date(2026, 12, 3)))
        self.assertEqual(decision.outcome, "non-head")

    def test_a_marked_stem_takes_the_endings_of_every_case(self):
        # Bank of Russia credits use the genitive: "Интервью Эльвиры Набиуллиной".
        decision = decide(REGISTRY.office("ru"), entry("ru", [("Эльвиры Набиуллиной", "")], date(2026, 12, 3)))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Elvira Nabiullina"))

    def test_a_name_followed_directly_by_its_title_in_japanese_matches(self):
        decision = decide(REGISTRY.office("jp"), entry("jp", [("植田総裁", "")], date(2026, 12, 3)))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Kazuo Ueda"))

    def test_an_entry_that_names_no_speaker_is_withheld_not_excluded(self):
        decision = decide(REGISTRY.office("za"), entry("za", [("", "")], date(2026, 12, 3)))
        self.assertEqual((decision.outcome, decision.reason), ("ambiguous", "no speaker named"))

    def test_material_linked_outside_the_banks_sites_is_withheld(self):
        item = dataclasses.replace(entry("us", [("Warsh", "")], date(2026, 12, 3)),
                                   url="https://example.org/warsh20261203a.htm")
        self.assertEqual(decide(REGISTRY.office("us"), item).outcome, "ambiguous")

    def test_a_link_that_is_not_a_web_address_is_withheld(self):
        item = dataclasses.replace(entry("us", [("Warsh", "")], date(2026, 12, 3)),
                                   url="javascript://www.federalreserve.gov/%0Aalert(document.domain)")
        self.assertEqual(decide(REGISTRY.office("us"), item).outcome, "ambiguous")


class PostingDates(unittest.TestCase):
    """The Bank of Korea lists only the day it posted a speech; its Governor changed on 2026-04-21."""

    kr = REGISTRY.office("kr")

    def test_a_posting_date_shortly_after_a_change_of_head_cannot_prove_the_term(self):
        decision = decide(self.kr, entry("kr", [("신현송", "총재")], date(2026, 5, 4), delivered=False))
        self.assertEqual(decision.outcome, "ambiguous")

    def test_the_title_alone_near_a_change_of_head_is_withheld(self):
        decision = decide(self.kr, entry("kr", [("", "총재")], date(2026, 5, 4), delivered=False))
        self.assertEqual(decision.outcome, "ambiguous")

    def test_a_stated_delivery_day_decides_the_term(self):
        # Given by the outgoing Governor on 15 April, posted on 25 April under his successor.
        item = dataclasses.replace(entry("kr", [("이창용", "총재")], date(2026, 4, 25)), event_date=date(2026, 4, 15))
        decision = decide(self.kr, item)
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Rhee Chang-yong"))

    def test_a_posting_date_more_than_30_days_into_a_term_credits_the_head(self):
        decision = decide(self.kr, entry("kr", [("신현송", "총재")], date(2026, 5, 22), delivered=False))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Hyun Song Shin"))


class JointEvents(unittest.TestCase):
    def test_joint_event_is_credited_to_the_head_and_keeps_the_others(self):
        # Banco Central do Brasil, Financial Stability Report press conference, 2026-10-27.
        decision = decide(REGISTRY.office("br"), entry("br", [
            ("Gabriel Galípolo", "Presidente"), ("Ailton Aquino", "Diretor de Fiscalização"),
            ("Paulo Picchetti", "Diretor de Assuntos Internacionais"),
        ], date(2026, 10, 27), kind="press-conference"))
        self.assertEqual((decision.outcome, decision.speaker), ("head", "Gabriel Galípolo"))
        self.assertEqual(decision.co_speakers, ("Ailton Aquino", "Paulo Picchetti"))

    def test_deputies_without_the_head_are_excluded(self):
        decision = decide(REGISTRY.office("br"), entry("br", [
            ("Paulo Picchetti", "Diretor de Política Econômica")], date(2026, 12, 17)))
        self.assertEqual(decision.outcome, "non-head")


class NotTalks(unittest.TestCase):
    def test_announcement_of_a_coming_press_conference_is_a_notice(self):
        decision = decide(REGISTRY.office("ru"), entry("ru", [("Эльвира Набиуллина", "Председатель")],
                                                      date(2026, 12, 15), kind="notice"))
        self.assertEqual(decision.outcome, "notice")

    def test_scheduled_event_without_material_is_upcoming(self):
        item = entry("jp", [("", "総裁")], date(2026, 12, 24))
        item.upcoming = True
        self.assertEqual(decide(REGISTRY.office("jp"), item).outcome, "upcoming")


if __name__ == "__main__":
    unittest.main()
