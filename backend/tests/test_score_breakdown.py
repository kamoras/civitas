"""The figures behind a senator's, representative's, president's or
justice's page, worked out by the services from what is stored."""

from app.models import (
    Donor,
    Justice,
    KeyVote,
    President,
    RepDonor,
    RepKeyVote,
    Representative,
    Senator,
    SponsoredBill,
)
from app import district_lean
from app.pipeline.analyze import member_figures
from app.services.justice_service import get_justice
from app.services.president_service import get_president_score_breakdown
from app.services.representative_service import get_representative_score_breakdown
from app.services.senator_service import get_senator_score_breakdown


class TestSenatorScoreBreakdownService:
    def _seed_senator(self, db_session) -> None:
        senator = Senator(
            id="test-senator", name="Test Senator", state="CA", party="D",
            total_raised=1_000_000, total_from_pacs=300_000, small_donor_percentage=17,
            years_in_office=6,
        )
        db_session.add(senator)
        db_session.add(Donor(senator_id="test-senator", name="Acme PAC", total=20_000, type="PAC", rank=1))
        for i in range(8):
            db_session.add(KeyVote(
                senator_id="test-senator", bill_name=f"Bill {i}", bill_id=f"S.{i}",
                date="2026-01-01", vote="Yea", voted_with_party=True, vote_category="key",
            ))
        db_session.add(SponsoredBill(
            senator_id="test-senator", bill_id="S.100", title="Test Act",
            bill_type="s", congress=118, is_law=True,
        ))
        db_session.commit()

    def test_returns_none_for_missing_senator(self, db_session):
        assert get_senator_score_breakdown(db_session, "nope") is None

    def test_returns_full_breakdown_for_real_senator(self, db_session):
        self._seed_senator(db_session)
        breakdown = get_senator_score_breakdown(db_session, "test-senator")
        assert breakdown is not None
        assert set(breakdown) == {"fundingIndependence", "constituentAlignment", "legislativeEffectiveness"}
        # Figures, the sentence stating them and where they came from: no score.
        assert all(set(part) == {"basis", "facts", "finding"} for part in breakdown.values())
        money = breakdown["fundingIndependence"]["facts"]
        assert (money["contributions"], money["pacShare"], money["smallDonorShare"]) == (1_000_000, 0.3, 0.17)
        votes = breakdown["constituentAlignment"]["facts"]
        assert (votes["partyVotes"], votes["breaks"]) == (8, 0)
        assert breakdown["legislativeEffectiveness"]["facts"]["billsByStage"] == [0, 0, 0, 0, 1]
        seat = breakdown["constituentAlignment"]["facts"]["seatLean"]
        assert seat["computedLean"] is None and seat["linesCongress"] is None


class TestRepresentativeScoreBreakdownService:
    def test_returns_full_breakdown_for_real_rep(self, db_session):
        rep = Representative(
            id="test-rep", name="Test Rep", state="CA", district=12, party="D",
            total_raised=500_000, total_from_pacs=100_000, small_donor_percentage=25,
            years_in_office=2,
        )
        db_session.add(rep)
        db_session.add(RepDonor(representative_id="test-rep", name="Acme PAC", total=10_000, type="PAC", rank=1))
        for i in range(5):
            db_session.add(RepKeyVote(
                representative_id="test-rep", bill_name=f"Bill {i}", bill_id=f"HR.{i}",
                date="2026-01-01", vote="Yea", voted_with_party=True, vote_category="key",
            ))
        db_session.commit()

        breakdown = get_representative_score_breakdown(db_session, "test-rep")
        assert breakdown is not None
        assert breakdown["fundingIndependence"]["facts"]["pacShare"] == 0.2
        # Cook's seat lean, and Civitas's computed lean beside it on the
        # same lines.
        seat = breakdown["constituentAlignment"]["facts"]["seatLean"]
        assert seat["cookPvi"] == member_figures._seat_pvi("CA", 12)
        assert seat["linesCongress"] in (119, 120)
        assert seat["computedLean"] == district_lean.lean_for("CA", 12, seat["linesCongress"])
        assert seat["computedLean"] is not None

    def test_returns_none_for_missing_rep(self, db_session):
        assert get_representative_score_breakdown(db_session, "nope") is None


class TestPresidentScoreBreakdownService:
    def test_president_with_live_data_gets_a_real_breakdown(self, db_session):
        p = President(
            id="obama-44", name="Barack Obama", party="D", number=44,
            term_start="2009-01-20", term_end="2017-01-20",
            eo_count=276, gdp_growth_avg=2.1, jobs_created_millions=11.6,
        )
        db_session.add(p)
        db_session.commit()

        breakdown = get_president_score_breakdown(db_session, "obama-44")
        assert set(breakdown) == {"publicMandate", "effectiveness", "historicalLegacy"}
        assert breakdown["publicMandate"]["facts"]["approval"] is None
        assert breakdown["effectiveness"]["facts"]["gdpGrowth"] == 2.1
        assert breakdown["effectiveness"]["facts"]["jobsMillions"] == 11.6
        assert breakdown["historicalLegacy"]["facts"]["points"] is None

    def test_president_with_no_stored_data_is_fully_none(self, db_session):
        p = President(
            id="lincoln-16", name="Abraham Lincoln", party="R", number=16,
            term_start="1861-03-04", term_end="1865-04-15",
        )
        db_session.add(p)
        db_session.commit()

        breakdown = get_president_score_breakdown(db_session, "lincoln-16")
        assert breakdown["publicMandate"]["facts"]["approval"] is None
        assert breakdown["effectiveness"]["facts"]["gdpGrowth"] is None
        assert breakdown["effectiveness"]["facts"]["jobsMillions"] is None
        assert breakdown["historicalLegacy"]["facts"]["points"] is None


class TestJusticeDetailServesNoScore:
    """A justice's estimate is on the detail (get_justice), with no score."""

    def test_returns_the_stored_estimate_and_no_score(self, db_session):
        db_session.add(Justice(
            id="j1", name="Justice One", last_name="One", appointing_party="R", is_active=True,
            appointer_effect=0.0412, appointer_effect_se=0.031,
            loyalty_votes_in=210, loyalty_votes_out=380, loyalty_rate_in=0.55, loyalty_rate_out=0.49,
            loyalty_through_term=2025,
        ))
        db_session.commit()
        detail = get_justice(db_session, "j1").model_dump(by_alias=True)
        assert detail["score"] == {"loyalty": None, "overall": None}
        assert detail["loyalty"] == {
            "estimate": 0.0412, "se": 0.031, "ciLow": -0.0196, "ciHigh": 0.1020, "votesIn": 210, "votesOut": 380,
            "rateIn": 0.55, "rateOut": 0.49, "throughTerm": 2025,
        }

    def test_an_unmeasured_justice_has_no_estimate(self, db_session):
        db_session.add(Justice(id="j2", name="Justice Two", last_name="Two", is_active=True))
        db_session.commit()
        assert get_justice(db_session, "j2").loyalty is None
