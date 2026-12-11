"""Rules for donor to company leads. All names are invented."""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from woi.influence.leads import base_company, compare_middle, count_people, person_name, register_company, role_timing  # noqa: E402
from woi.influence.orgs import GAZETTEER, gazetteer_names  # noqa: E402


def test_register_and_return_spellings_compare_equal():
    a, b = person_name("Testina Example-Person"), person_name("Dame Testina Mary EXAMPLE-PERSON")
    assert (a.first, a.last) == (b.first, b.last)
    assert b.middle == ("mary",)


@pytest.mark.parametrize("raw", ["T Example", "Testina", "T & S Example", "Testina and Sam Example", "Example Trustees Limited", ""])
def test_names_too_thin_to_compare(raw):
    assert person_name(raw) is None


@pytest.mark.parametrize("a, b, expected", [
    (("mary",), ("mary", "jane"), "agree"),
    (("m",), ("mary",), "agree"),
    (("mary",), ("ruth",), "conflict"),
    (("mark",), ("mary",), "conflict"),
    ((), ("mary",), "silent"),
])
def test_compare_middle(a, b, expected):
    assert compare_middle(a, b) == expected


def test_count_people():
    assert count_people([("mary",), ("m",), ()]) == 1
    assert count_people([("mary",), ("ruth",)]) == 2


def role(start=None, end=None, title=None):
    return {"appointed_date": start, "ceased_date": end, "role_title": title}


@pytest.mark.parametrize("r, expected", [
    (role(date(2010, 1, 1)), "during"),
    (role(date(2010, 1, 1), date(2015, 1, 1)), "before"),
    (role(date(2025, 1, 1)), "after"),
    (role(), "unknown"),                                       # shareholders carry no dates
    (role(date(2010, 1, 1), None, "Former director"), "unknown"),
])
def test_role_timing(r, expected):
    assert role_timing(r, 2020, 2023) == expected


def test_one_issuer_is_one_company():
    assert register_company("Vector Limited (in trust)") == register_company("Vector Limited")


def test_company_side_only_is_shortened():
    assert base_company("Vector New Zealand Limited") == "vector"
    assert base_company("Steel Limited") == "steel"
    assert "steel" not in {a.lower() for a, _ in gazetteer_names()}


def test_no_alias_is_listed_under_two_organisations():
    seen = {}
    for alias, name in gazetteer_names():
        assert seen.setdefault(alias, name) == name, f"{alias} in {GAZETTEER.name}"
