"""A bill counted once in a week's, a month's and Notable's figures
(services/congress_service.py), however many times its text came back."""

from datetime import date

import pytest

from app.models import CongressEvent
from app.services import congress_service


@pytest.fixture
def amended_and_agreed_to(db_session):
    """The House passes H.R. 1, the Senate amends it, the House concurs: two
    of the three votes each find it through both chambers. Beside it, a
    Senate bill that has passed one."""
    db_session.add_all([
        CongressEvent(chamber=chamber, date=day, kind="passed", seq=1, name="An Act", text=text, bill_id=bill,
                      source="digest")
        for chamber, day, bill, text in (
            ("house", "2026-03-02", "HR.1", "The House passed H.R. 1."),
            ("senate", "2026-03-03", "HR.1", "Senate passed H.R. 1, as amended."),
            ("house", "2026-03-05", "HR.1", "The House concurred in the Senate amendment to H.R. 1."),
            ("senate", "2026-03-05", "S.7", "Senate passed S. 7."))])
    db_session.commit()
    return db_session


@pytest.mark.parametrize("report", [
    lambda db: congress_service.week_report(db, date(2026, 3, 2)),
    lambda db: congress_service.month_report(db, 2026, 3),
])
def test_a_bill_agreed_to_again_is_one_bill(amended_and_agreed_to, report):
    out = report(amended_and_agreed_to)
    assert {c: out["totals"][c]["billsPassed"] for c in ("senate", "house")} == {"senate": 2, "house": 1}
    assert [(b["billId"], b["date"], b["chamber"]) for b in out["passedBothChambers"]] == [
        ("HR.1", "2026-03-05", "house")]
    assert [b["billId"] for b in out["passedOneChamber"]] == ["S.7"]


def test_the_same_number_in_two_congresses_is_two_bills(db_session):
    db_session.add_all([
        CongressEvent(chamber="senate", date=day, kind="passed", seq=1, name="An Act", text="Senate passed H.R. 1.",
                      bill_id="HR.1", source="digest") for day in ("2025-01-02", "2025-01-06")])
    db_session.commit()
    both, one = congress_service.passed_bills(db_session, date(2025, 1, 1), date(2025, 1, 31))
    assert ([b["date"] for b in both], one) == (["2025-01-02", "2025-01-06"], [])
