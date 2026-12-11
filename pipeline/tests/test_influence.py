"""Rules that decide who is in the influence register. Run: python -m pytest pipeline/tests"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from woi.influence.orgs import classify_donor, clean_donor, contact_kind, find_orgs, name_key  # noqa: E402
from woi.influence.parties import canonical  # noqa: E402


def names(title, with_text=""):
    return [o.name for o in find_orgs(title, with_text)]


@pytest.mark.parametrize("title, with_text, expected", [
    ("Federated Farmers", "Richard McIntyre, Paul Melville", ["Federated Farmers"]),
    ("Alan McDonald, EMA", "", ["Employers and Manufacturers Association"]),
    ("SPEAK: Business NZ Lunch", "", ["BusinessNZ"]),
    ("Meeting", "Fonterra; officials", ["Fonterra"]),
    ("Vector Limited", "", ["Vector"]),
    ("Queenstown Chamber of Commerce", "", ["Queenstown Chamber of Commerce"]),
    ("SPEAK: Hutt Valley Chamber of Commerce Business Breakfast", "", ["Hutt Valley Chamber of Commerce"]),
    ("CEO Apatu Farms Limited", "", ["Apatu Farms Limited"]),
    ("New Zealand Telecommunication Forum members", "", ["NZ Telecommunications Forum"]),
    ("Merck, Sharpe & Dohme", "", ["Merck Sharp & Dohme"]),
])
def test_finds_the_organisation(title, with_text, expected):
    assert names(title, with_text) == expected


@pytest.mark.parametrize("title, with_text", [
    ("Officials meeting", "MBIE officials"),
    ("Cabinet Committee", "Ministerial Colleagues"),
    ("Innovation and Technology", ""),            # a topic
    ("Ministry of Education", "Acting CE"),
    ("ASB Tennis Classic", "Invited guests"),     # a sponsor's name on an event
    ("IV: The Country", "Jamie Mackay"),
    ("Simon Moutter and Matt Crockett", ""),      # people
    ("Microsoft Teams Meeting", ""),
    ("Lakeview School", "Principal"),
    ("NZ - United Arab Emirates Comprehensive Economic Partnership Agreement", ""),  # a country, not the airline
    ("Crusaders vs Reds", "Invited guests"),       # a match, not a meeting with the club
    ("discussion on the vector of disease", ""),  # case matters for one-word names
])
def test_leaves_out_what_is_not_an_outside_organisation(title, with_text):
    assert names(title, with_text) == []


def test_contact_kind():
    assert contact_kind("MEET", "Federated Farmers") == "meeting"
    assert contact_kind("ATTEND", "Fieldays") == "event"
    assert contact_kind(None, "SPEAK: EMA Forum") == "event"
    assert contact_kind("MEDIA", "Newstalk ZB") is None
    assert contact_kind(None, "IV: Newsroom") is None


@pytest.mark.parametrize("raw, cleaned", [
    ("Jane Example25 Sample AveSuburbEast Auckland", "Jane Example"),
    ("John Sample, PO Box 12 Wellington", "John Sample"),
    ("Rank Group Limited", "Rank Group Limited"),
    ("2TK Solutions", "2TK Solutions"),
])
def test_address_is_removed_from_donor_name(raw, cleaned):
    assert clean_donor(raw) == cleaned


@pytest.mark.parametrize("name, kind, category", [
    ("Rank Group Limited", "organisation", "business"),
    ("Jane Example", "individual", "individual"),
    ("Mt Roskill Labour LEC", "organisation", "party_unit"),
    ("NZ National Party Taupō", "organisation", "party_unit"),
    ("NZ Meatworkers Union", "organisation", "union"),
    ("EXAMPLE FAMILY TRUST", "organisation", "trust"),
    ("Estate of Jane Example", "individual", "estate"),
])
def test_classify_donor(name, kind, category):
    assert classify_donor(name)[:2] == (kind, category)


def test_name_key_joins_spellings_but_not_different_bodies():
    assert name_key("Rank Group Ltd") == name_key("RANK GROUP LIMITED")
    assert name_key("Stats NZ") != name_key("Stats Limited")


def test_party_spellings_share_one_party():
    assert canonical("ACT") == canonical("ACT New Zealand") == "ACT New Zealand"
    assert canonical("Greens") == "Green Party"
    assert canonical("Labour Party") == "Labour Party"
