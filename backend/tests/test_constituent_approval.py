"""Senators' approval among the state's other-party voters and independents (v6.29)."""

from datetime import datetime

import pytest

from app.pipeline.analyze import constituent_approval, member_figures
from app.services import constituent_survey

PVI = {"AA": 10, "BB": -10, "CC": 0, "DD": 5, "EE": -5, "FF": 15}
PRIORS = {
    "senate/D/R": {"mu": 0.15, "k": 50}, "senate/D/I": {"mu": 0.45, "k": 50},
    "senate/R/D": {"mu": 0.12, "k": 50}, "senate/R/I": {"mu": 0.50, "k": 50},
}


def member(state, name, party, opp, ind, chamber="senate"):
    other = "R" if party == "D" else "D"
    return {"chamber": chamber, "state": state, "name": name, "member_party": party, "district": None,
            "by_party": {other: {"shrunk": opp, "n": 200, "own_weight": 0.7},
                         "I": {"shrunk": ind, "n": 150, "own_weight": 0.5}}}


@pytest.fixture
def survey(monkeypatch):
    members = [
        member("AA", "Avery Able", "D", 0.30, 0.60), member("BB", "Blair Best", "D", 0.15, 0.45),
        member("CC", "Casey Cole", "D", 0.10, 0.40), member("DD", "Drew Dunn", "D", 0.16, 0.44),
        member("AA", "Ellis Erb", "R", 0.12, 0.50), member("BB", "Finley Ford", "R", 0.05, 0.40),
        member("CC", "Gray Gould", "R", 0.20, 0.55), member("EE", "Harper Hale", "R", 0.12, 0.52),
        member("FF", "Indigo Ives", "R", 0.11, 0.49),
    ]
    data = {"survey": "Test survey", "fielded": "2024-10/2024-11", "fielded_year": 2024,
            "priors": PRIORS, "members": members}
    monkeypatch.setattr(constituent_survey, "_survey_cache", data)
    monkeypatch.setattr(constituent_approval, "_cache", {})
    return data


def test_a_senator_rated_better_by_the_other_side_reads_higher(survey):
    able = constituent_approval.senate_approval("AA", "Avery Able", "D", 6, PVI)
    cole = constituent_approval.senate_approval("CC", "Casey Cole", "D", 6, PVI)
    assert able["z"] > 0 > cole["z"]
    assert [g for g, _, _ in able["groups"]] == ["R", "I"]  # never the senator's own party


def test_no_reading_for_a_senator_seated_after_the_survey_or_unrated(survey, freeze_utcnow):
    freeze_utcnow(datetime(2026, 10, 7, 12))
    assert constituent_approval.senate_approval("AA", "Avery Able", "D", 1, PVI) is None
    assert constituent_approval.senate_approval("AA", "Someone Else", "D", 6, PVI) is None
    assert constituent_approval.senate_approval("AA", "Avery Able", "I", 6, PVI) is None


def _facts(**member):
    return member_figures.member_figures({"state": "AA", "party": "D", "name": "Avery Able", "yearsInOffice": 6,
                                          **member})["constituentAlignment"]["facts"]


def test_a_senators_approval_is_beside_the_typical_senators(survey, monkeypatch):
    monkeypatch.setattr(member_figures, "_state_pvi", lambda: PVI)
    groups = {g["group"]: g for g in _facts()["approval"]["groups"]}
    assert groups["R"]["approve"] > groups["R"]["typical"]
    assert _facts(name="Someone Else")["approval"] is None  # unrated


def test_a_house_member_has_no_such_comparison(monkeypatch):
    calls = []
    monkeypatch.setattr(member_figures, "senate_approval", lambda *a, **k: calls.append(a))
    assert _facts(district=3)["approval"] is None and calls == []


def test_the_scorecard_and_the_breakdown_state_one_approval_figure(survey, monkeypatch):
    """The profile's approval (constituent_survey) and the breakdown's
    (member_figures's facts) read one reading at one precision, so a
    share never reads 11% on one and 12% on the other."""
    survey["members"][0]["by_party"]["R"]["shrunk"] = 0.1148
    survey["members"][0]["by_party"]["I"]["shrunk"] = 0.4808
    shown = constituent_survey.constituent_approval("senate", "AA", "Avery Able", "D", 6)
    monkeypatch.setattr(member_figures, "_state_pvi", lambda: PVI)
    facts = {g["group"]: g["approve"] for g in _facts()["approval"]["groups"]}
    assert {g["party"]: g["approve"] for g in shown["by_party"]} == facts == {"R": 0.1148, "I": 0.4808}
