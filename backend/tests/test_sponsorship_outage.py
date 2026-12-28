"""An outage in the sponsorship read is never a record of no bills.

On 2026-10-14 one bill's actions failed three times; the House pipeline's
whole sponsorship step stopped there and 296 of 433 members never had their
bills read.

Covered here: a member whose bills weren't read keeps the bills an earlier
run stored (with their date); one with none stored has no bill figures; the
stored figures and the profile's agree in every case; a bill whose actions
can't be read degrades only itself; the run's alert names what went unread;
drift on an unchanged method alerts.
"""

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.models import ApiCache, Representative, RepSponsoredBill
from app.pipeline import run_checks, senate_pipeline
from app.pipeline.analyze.member_figures import (
    LES_BILLS_STATUS,
    calculate_confidence,
    member_figures,
)
from app.pipeline.cache import api_cache_set
from app.pipeline.fetch import congress, fec, govinfo, house_clerk
from app.pipeline.fetch.congress import CongressUnavailable
from app.pipeline.sponsorship_backfill import carry_forward_sponsored_bills
from app.services._scorecard_common import member_from_rows
from app.services.representative_service import upsert_representative
from app.time_utils import utcnow


def _bill(n, stage="REFERRED", law=False):
    return {
        "billId": f"HR.{n}", "title": f"Act {n}", "introducedDate": "2025-03-01",
        "latestAction": "Referred to committee", "latestActionDate": "2025-03-01",
        "policyArea": "HEALTH", "policyAreas": [], "partyLeaning": None,
        "congress": 119, "billType": "hr", "isLaw": law, "stage": stage, "commemorative": False,
    }


def _rep(rid, bio, **kw):
    return {
        "id": rid, "bioguideId": bio, "name": f"Member {rid}", "state": "TX", "district": 2,
        "party": "R", "yearsInOffice": 5, "leadershipScore": 0.6,
        "funding": {}, "votingRecord": {"keyVotes": [], "recentVotes": []}, **kw,
    }


def _seed_stored(db, rid, bio, bills, status):
    db.add(Representative(
        id=rid, bioguide_id=bio, name=f"Member {rid}", state="TX", district=2, party="R",
        years_in_office=5, score_confidence=json.dumps({LES_BILLS_STATUS: status} if status else {}),
    ))
    for b in bills:
        db.add(RepSponsoredBill(
            representative_id=rid, bill_id=b["billId"], title=b["title"], congress=119,
            bill_type=b["billType"], stage=b["stage"], is_law=b["isLaw"], latest_action=b["latestAction"],
        ))
    db.commit()


class TestCarryForward:
    def test_unread_members_keep_their_stored_bills_and_their_date(self, db_session):
        _seed_stored(db_session, "r-c", "C1", [_bill(1), _bill(2, "PASSED_CHAMBER")], "fetched:2026-10-13")
        _seed_stored(db_session, "r-u", "U1", [_bill(3)], None)
        fetched = _rep("r-f", "F1", sponsoredBills=[_bill(9)])
        failed = _rep("r-c", "C1", sponsoredBills=[], sponsoredBillsUnavailable=True)
        unreached = _rep("r-u", "U1")  # the read stopped before this member
        new = _rep("r-n", "N1", sponsoredBillsUnavailable=True)

        carried = carry_forward_sponsored_bills(db_session, Representative, [fetched, failed, unreached, new])

        assert sorted(carried) == ["C1", "U1"]
        assert [b["billId"] for b in failed["sponsoredBills"]] == ["HR.1", "HR.2"]
        assert failed["sponsoredBillsCarriedFrom"] == "2026-10-13" and not failed["sponsoredBillsUnavailable"]
        assert unreached["sponsoredBillsCarriedFrom"] == ""  # no run recorded a date
        assert new["sponsoredBillsUnavailable"] and new["sponsoredBills"] == []
        assert "sponsoredBillsCarriedFrom" not in fetched

    def test_a_carried_date_is_kept_across_nights(self, db_session):
        _seed_stored(db_session, "r-c", "C1", [_bill(1)], "carried:2026-10-10")
        member = _rep("r-c", "C1", sponsoredBillsUnavailable=True)
        carry_forward_sponsored_bills(db_session, Representative, [member])
        assert member["sponsoredBillsCarriedFrom"] == "2026-10-10"
        assert calculate_confidence(member)[LES_BILLS_STATUS] == "carried:2026-10-10"


class TestThePageAgreesWithTheRun:
    def test_fetched_carried_and_unmeasured_members(self, db_session):
        """The pipeline's sequence (carry forward, work out, store) and the
        figures worked out again from what was stored are the same, for each
        way a member's bills can arrive."""
        _seed_stored(db_session, "r-c", "C1", [_bill(1, "ENACTED", True), _bill(2)], "fetched:2026-10-13")
        members = [
            _rep("r-f", "F1", sponsoredBills=[_bill(5, "PASSED_CHAMBER"), _bill(6)]),
            _rep("r-c", "C1", sponsoredBills=[], sponsoredBillsUnavailable=True),
            _rep("r-n", "N1"),  # never stored, never read
        ]
        carry_forward_sponsored_bills(db_session, Representative, members)
        figures = {}
        for rep in members:
            figures[rep["id"]] = member_figures(rep)
            upsert_representative(db_session, {**rep, "figures": {
                "breakdown": figures[rep["id"]], "confidence": calculate_confidence(rep)}})
        db_session.commit()

        for rid, stored in figures.items():
            assert member_figures(member_from_rows(db_session.get(Representative, rid))) == stored, rid
        assert figures["r-f"]["legislativeEffectiveness"]["facts"]["bills"] == 2
        assert figures["r-c"]["legislativeEffectiveness"]["facts"]["billsByStage"][4] == 1
        assert "bills" not in (figures["r-n"]["legislativeEffectiveness"].get("facts") or {})
        # The carried bills were written back, not dropped.
        assert db_session.query(RepSponsoredBill).filter_by(representative_id="r-c").count() == 2


class TestOneBillDegradesOnlyItself:
    def test_senate_stage_read_names_the_unread_bill_and_classifies_the_rest(self, db_session):
        bills = [
            {"billId": "S.1", "billType": "s", "congress": 119, "latestAction": "Read twice"},
            {"billId": "S.2", "billType": "s", "congress": 119, "latestAction": "Read twice"},
        ]

        async def actions(client, db, sp):
            if sp["billId"] == "S.1":
                raise CongressUnavailable("actions of S.1 (119)")
            return [{"actionCode": "10000", "type": "IntroReferral", "text": "Introduced"}]

        with patch.object(senate_pipeline, "_sponsored_bill_actions", actions):
            unread = asyncio.run(senate_pipeline._classify_sponsored_stages(
                db_session, [{"sponsoredBills": bills}],
            ))
        assert unread == ["S.1 (119) actions"]
        assert "stage" not in bills[0]  # falls back to its latest action (_les_bill_stage)
        assert bills[1]["stage"]


class TestFailedBillRecordsAreNotEmpty:
    """A cosponsor list, summary or title list whose request failed is None
    (unread), or the last read when one is cached, never [] — a bill nobody
    cosponsored and a failed request used to look alike to leadership."""

    def test_unread_without_a_cached_read(self, db_session, monkeypatch):
        async def failed(*args, **kwargs):
            return None

        monkeypatch.setattr(congress, "_fetch_with_retry", failed)
        assert asyncio.run(congress.fetch_bill_cosponsors(None, db_session, 119, "hr", 1)) is None
        assert asyncio.run(congress.fetch_bill_summaries(None, db_session, 119, "hr", 1)) is None

    def test_the_last_read_stands_in(self, db_session, monkeypatch):
        listed = [{"bioguideId": "X1", "party": "D"}]
        api_cache_set(db_session, "congress", "bill-cosponsors-119-hr-2", listed)
        db_session.query(ApiCache).filter_by(cache_key="bill-cosponsors-119-hr-2").update(
            {"cached_at": utcnow() - timedelta(days=60)},
        )
        db_session.commit()

        async def failed(*args, **kwargs):
            return None

        monkeypatch.setattr(congress, "_fetch_with_retry", failed)
        assert asyncio.run(congress.fetch_bill_cosponsors(None, db_session, 119, "hr", 2)) == listed


class TestUnreadSponsorshipAlert:
    def test_names_each_gap_and_closes_when_clean(self):
        with patch.object(run_checks, "send_ops_alert") as alert, \
                patch.object(run_checks, "resolve_ops_alert") as resolve:
            run_checks.alert_unread_sponsorship("house", ["HR.1228 (119) actions"], ["C1"], ["N1"])
            body = alert.call_args.args[1]
            assert "HR.1228 (119)" in body and "C1" in body and "N1" in body
            assert alert.call_args.kwargs["condition"] == "sponsorship-unread-house"
            run_checks.alert_unread_sponsorship("house", [], [], [])
            resolve.assert_called_once_with("sponsorship-unread-house")
            run_checks.alert_unread_sponsorship("senate", [], [], [], close_when_clean=False)
            assert resolve.call_count == 1


class TestFetchersTellAFailureFromNothing:
    """The rest of the class: each fetcher the member pipelines read either
    stands the last read in for a failed request or says it failed — never
    an empty answer a caller would take for the source's."""

    def test_a_failed_roster_page_is_not_a_short_roster(self, db_session, monkeypatch):
        pages = [{"members": [{"bioguideId": f"M{i}"} for i in range(250)]}, None]

        async def paged(*args, **kwargs):
            return pages.pop(0)

        monkeypatch.setattr(congress, "_fetch_with_retry", paged)
        with pytest.raises(CongressUnavailable):
            asyncio.run(congress.fetch_representatives(None, db_session))
        assert db_session.query(ApiCache).filter_by(cache_key="representatives-list").count() == 0

    def test_a_failed_significant_bill_listing_uses_the_last_or_stops(self, db_session, monkeypatch):
        async def failed(*args, **kwargs):
            return None

        monkeypatch.setattr(congress, "_fetch_with_retry", failed)
        with pytest.raises(CongressUnavailable):
            asyncio.run(congress.fetch_significant_bills(None, db_session, [119], max_bills=5))
        listed = [{"congress": 119, "type": "hr", "number": 1, "name": "Act"}]
        api_cache_set(db_session, "congress", "significant-bills-119-5", listed)
        db_session.query(ApiCache).filter_by(cache_key="significant-bills-119-5").update(
            {"cached_at": utcnow() - timedelta(days=30)},
        )
        db_session.commit()
        assert asyncio.run(congress.fetch_significant_bills(None, db_session, [119], max_bills=5)) == listed

    def test_the_clerk_caucus_list_falls_back_to_the_last_read_or_none(self, db_session, monkeypatch):
        class Down:
            async def get(self, *args, **kwargs):
                raise httpx.ConnectError("down")

        assert asyncio.run(house_clerk.fetch_house_caucuses(Down(), db_session)) is None
        api_cache_set(db_session, "congress", house_clerk._CAUCUS_CACHE_KEY, {"Z000001": "R"})
        db_session.query(ApiCache).filter_by(cache_key=house_clerk._CAUCUS_CACHE_KEY).update(
            {"cached_at": utcnow() - timedelta(days=60)},
        )
        db_session.commit()
        assert asyncio.run(house_clerk.fetch_house_caucuses(Down(), db_session)) == {"Z000001": "R"}

    def test_an_fec_profile_that_fails_is_not_an_id_that_doesnt_resolve(self, db_session):
        with patch.object(fec, "_fetch_with_retry", AsyncMock(return_value=None)):
            with pytest.raises(fec.FecUnavailable):
                asyncio.run(fec._candidate_latest_election(None, db_session, "H0XX00001"))
        # The FEC's own "no such id": an empty result.
        with patch.object(fec, "_fetch_with_retry", AsyncMock(return_value={"results": []})):
            assert asyncio.run(fec._candidate_latest_election(None, db_session, "H0XX00001")) is None

    def test_an_unread_committee_registration_is_reported_not_unknown(self, db_session):
        with patch.object(fec, "_fetch_with_retry", AsyncMock(return_value=None)):
            unread: set[str] = set()
            metas = asyncio.run(fec.resolve_committee_meta(None, db_session, {"C09999999"}, {}, unread))
            assert metas == {} and unread == {"C09999999"}
            with pytest.raises(fec.FecUnavailable):
                asyncio.run(fec.resolve_committee_meta(None, db_session, {"C09999999"}, {}))

    def test_a_govinfo_failure_is_not_a_bill_with_no_text(self, db_session):
        with patch.object(govinfo, "fetch_with_retry", AsyncMock(return_value=None)):
            with pytest.raises(govinfo.GovinfoUnavailable):
                asyncio.run(govinfo.fetch_bill_text(None, db_session, 119, "hr", 1))
        # Nothing was cached as "no package".
        assert db_session.query(ApiCache).filter_by(cache_key="bill-package-119-hr-1").count() == 0
        with patch.object(govinfo, "fetch_with_retry", AsyncMock(return_value=MagicMock(status_code=404))):
            assert asyncio.run(govinfo.fetch_bill_text(None, db_session, 119, "hr", 1)) is None
