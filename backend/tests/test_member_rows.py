"""The rows behind the public API's member lists (services/member_rows.py)."""

import pytest

from app.models import IndustryDonation, Representative, Senator
from app.services.member_rows import member_rows


def _senator(name, state="CA", **kw):
    return Senator(id=name.lower().replace(" ", "-"), name=name, state=state, party="D", **{"is_current": True, **kw})


def _rep(name, state, district, **kw):
    return Representative(id=name.lower().replace(" ", "-"), name=name, state=state, district=district, party="R",
                          **{"is_current": True, **kw})


def test_members_are_in_state_order_never_ranked(db_session):
    db_session.add_all([_senator("Zoe Ash", "AK"), _senator("Ann Bee", "WY"), _senator("Bo Cee", "AK")])
    db_session.add_all([_rep("Lee Roe", "TX", 12), _rep("Pat Poe", "TX", 2), _rep("Kim Moe", "AL", 7)])
    db_session.commit()
    assert [r["name"] for r in member_rows(db_session, "senate")] == ["Bo Cee", "Zoe Ash", "Ann Bee"]
    assert [(r["state"], r["district"]) for r in member_rows(db_session, "house")] == [("AL", 7), ("TX", 2), ("TX", 12)]
    assert not {"rank", "score", "overallScore"} & set(member_rows(db_session, "house")[0])


@pytest.mark.parametrize("chamber", ["senate", "house"])
def test_a_departed_member_is_left_out(db_session, chamber):
    db_session.add_all([_senator("Ann Bee"), _senator("Bo Cee", is_current=False)])
    db_session.add_all([_rep("Ann Bee", "TX", 1), _rep("Bo Cee", "TX", 2, is_current=False)])
    db_session.commit()
    assert [r["name"] for r in member_rows(db_session, chamber)] == ["Ann Bee"]


def test_the_top_industry_skips_money_that_is_no_industry(db_session):
    """An industry only: never small donors, unattributed individuals or
    other non-industry money, which often hold the most dollars."""
    db_session.add(_senator("Jane Doe"))
    db_session.add_all([
        IndustryDonation(senator_id="jane-doe", industry="LARGE_INDIVIDUAL", name="LARGE INDIVIDUAL", total=900_000),
        IndustryDonation(senator_id="jane-doe", industry="SMALL_DONORS", name="SMALL DONORS", total=800_000),
        IndustryDonation(senator_id="jane-doe", industry="LAWYERS", name="LAWYERS", total=50_000),
    ])
    db_session.commit()
    [row] = member_rows(db_session, "senate")
    assert row["topIndustry"] == "LAWYERS"
