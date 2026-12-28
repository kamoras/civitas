"""Each member run checks that its inputs arrived (analyze/input_integrity.py):
a feed that silently comes back empty leaves figures that look measured."""

import pytest

from app.models import KeyVote, RepKeyVote, Representative, RepSponsoredBill, Senator, SponsoredBill
from app.pipeline.analyze.input_integrity import check_inputs

CHAMBERS = {
    Senator: ("senator_id", KeyVote, SponsoredBill),
    Representative: ("representative_id", RepKeyVote, RepSponsoredBill),
}


def _chamber(db, model, n=12, *, raised=500_000, pac=50_000, small=10, votes=True, bills=True):
    owner, Vote, Bill = CHAMBERS[model]
    for i in range(n):
        seat = {"district": i + 1} if model is Representative else {}
        db.add(model(id=f"m{i}", name=f"Member {i}", state="NY", party="D", is_current=True, total_raised=raised,
                     total_from_pacs=pac * i, small_donor_percentage=small * i / n, **seat))
        if votes:
            db.add(Vote(**{owner: f"m{i}"}, bill_name="Bill", bill_id="hr1-119", date="2026-01-01", vote="Yea",
                        voted_with_party=True))
        if bills:
            db.add(Bill(**{owner: f"m{i}"}, bill_id=f"HR.{i}", title="A bill", bill_type="hr", congress=119))
    db.commit()


@pytest.mark.parametrize("model", CHAMBERS)
def test_a_chamber_whose_inputs_arrived_passes(db_session, model):
    _chamber(db_session, model)
    assert check_inputs(db_session, model) == []


@pytest.mark.parametrize("model", CHAMBERS)
@pytest.mark.parametrize("blank, names", [
    ({"raised": 0}, ["receipts"]),
    ({"pac": 0}, ["PAC money"]),
    ({"small": 0}, ["small gifts"]),
    ({"votes": False}, ["party-line votes"]),
    ({"bills": False}, ["sponsored bills"]),
], ids=lambda v: next(iter(v)) if isinstance(v, dict) else "")
def test_a_feed_that_is_blank_for_everyone_is_named(db_session, model, blank, names):
    _chamber(db_session, model, **blank)
    assert [f["input"] for f in check_inputs(db_session, model)] == names


def test_a_few_members_say_nothing_about_a_feed(db_session):
    _chamber(db_session, Senator, n=5, raised=0, votes=False, bills=False)
    assert check_inputs(db_session, Senator) == []


def test_a_departed_members_record_does_not_stand_in_for_the_chamber(db_session):
    _chamber(db_session, Senator, pac=0)
    db_session.add(Senator(id="gone", name="Gone", state="NY", party="D", is_current=False,
                           total_raised=1, total_from_pacs=1))
    db_session.commit()
    assert [f["input"] for f in check_inputs(db_session, Senator)] == ["PAC money"]
