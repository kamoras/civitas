"""The figures behind a member's page, as the public API publishes them.

/api/public/v1/{senators|representatives}/{id}/breakdown serves the figures
the member's last run stored, with the reference values they are shown
beside. These tests store figures the way the pipeline does
(member_figures.member_figures over the member's stored inputs) and read
them back from the API response.
"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import api_router
from app.database import get_db
from app.models import (
    Donor,
    IndustryDonation,
    KeyVote,
    RepDonor,
    RepIndustryDonation,
    RepKeyVote,
    Representative,
    RepSponsoredBill,
    ScoreSnapshot,
    Senator,
    SponsoredBill,
)
from app.pipeline.analyze import member_figures
from app.pipeline.analyze.member_figures import (
    ALGORITHM_VERSION,
    LES_BILLS_STATUS,
    calculate_confidence,
)
from app.pipeline.sponsorship_backfill import carry_forward_sponsored_bills
from app.schemas import PublicBreakdownSchema
from app.score_keeping import stored_breakdown
from app.services._scorecard_common import member_from_rows
from app.services.representative_service import _rep_eager_options, upsert_representative
from app.services.senator_service import _senator_eager_options

# A survey reading for the fixture senator, so Constituent Approval (the one
# "points" component) is measured: no fixture name is in the real survey.
_APPROVAL = {"index": 0.1, "z": 0.8, "groups": [("R", 0.2, 0.15), ("I", 0.5, 0.45)],
             "survey": "Placeholder survey", "fielded": 2024}

_RECORD = {"congress": 119, "votes": 60, "breaks": [{"rollCall": "senate-119-1-1", "vote": "Nay"}] * 4,
           "flankBreaks": []}


def _funding_rows(donor_model, industry_model, fk: str) -> list:
    rows = [donor_model(**{fk: "x"}, name=f"Donor {i} PAC", total=40_000 - i * 3_000, type="PAC", rank=i + 1)
            for i in range(12)]
    rows += [industry_model(**{fk: "x"}, industry=code, name=code.title(), total=total, percentage=0)
             for code, total in (("TECH", 300_000), ("PHARMA", 120_000), ("ENERGY", 60_000))]
    return rows


def _bills(model, fk: str, n: int) -> list:
    return [model(**{fk: "x"}, bill_id=f"HR.{100 + i}", title=f"Placeholder Act {i}", bill_type="hr" if fk ==
                  "representative_id" else "s", congress=119, is_law=i == 0,
                  stage="ENACTED" if i == 0 else ("PASSED_CHAMBER" if i < 3 else "INTRODUCED"))
            for i in range(n)]


def _store_like_the_pipeline(db, member, eager, entity_type: str, keep: bool = True) -> None:
    """Work the member's figures out from the stored inputs with the
    pipeline's own function and store them as a run would, with the day's
    history snapshot; unless `keep` is False (a row stored before figures
    were kept)."""
    db.flush()
    loaded = db.query(type(member)).options(*eager()).filter_by(id=member.id).one()
    if keep:
        loaded.score_breakdown = stored_breakdown(member_figures.member_figures(member_from_rows(loaded)))
    db.add(ScoreSnapshot(entity_type=entity_type, entity_id=member.id, date="2026-10-14",
                         algorithm_version=ALGORITHM_VERSION))
    db.commit()


def _senator(db, member_id="s-full", bills=6, keep=True):
    member = Senator(id=member_id, bioguide_id="Z000001", name="Pat Placeholder", state="OH", party="D",
                   years_in_office=8, total_raised=4_000_000, total_contributions=4_000_000,
                   total_from_pacs=600_000, small_donor_percentage=31, leadership_score=0.6,
                   party_line_record=json.dumps(_RECORD))
    db.add(member)
    for row in _funding_rows(Donor, IndustryDonation, "senator_id") + _bills(SponsoredBill, "senator_id", bills):
        row.senator_id = member_id
        db.add(row)
    db.add(KeyVote(senator_id=member_id, bill_name="Placeholder Act", bill_id="S.1", date="2026-02-01",
                   vote="Yea", voted_with_party=True, vote_category="key"))
    _store_like_the_pipeline(db, member, _senator_eager_options, "senator", keep)


def _representative(db, member_id="r-full", bills=8):
    member = Representative(id=member_id, bioguide_id="Z000002", name="Lee Placeholder", state="OH", district=3,
                          party="R", years_in_office=4, total_raised=1_500_000, total_contributions=1_500_000,
                          total_from_pacs=700_000, small_donor_percentage=9, leadership_score=0.3,
                   party_line_record=json.dumps(
                              {**_RECORD, "breaks": [{"rollCall": "house-119-1-1", "vote": "Yea"}]}))
    db.add(member)
    for row in _funding_rows(RepDonor, RepIndustryDonation, "representative_id") + _bills(
            RepSponsoredBill, "representative_id", bills):
        row.representative_id = member_id
        db.add(row)
    db.add(RepKeyVote(representative_id=member_id, bill_name="Placeholder Act", bill_id="HR.1", date="2026-02-01",
                      vote="Yea", voted_with_party=True, vote_category="key"))
    _store_like_the_pipeline(db, member, _rep_eager_options, "representative")


@pytest.fixture
def client(db_session, monkeypatch):
    monkeypatch.setattr(member_figures, "senate_approval", lambda *a, **k: _APPROVAL)
    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _breakdown(client, chamber: str, member_id: str) -> dict:
    resp = client.get(f"/api/public/v1/{chamber}/{member_id}/breakdown")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    PublicBreakdownSchema.model_validate(body)
    return body


@pytest.mark.parametrize("chamber,build,member_id", [("senators", _senator, "s-full"),
                                                     ("representatives", _representative, "r-full")])
def test_the_stored_figures_are_served_with_their_references(client, db_session, chamber, build, member_id):
    build(db_session)
    body = _breakdown(client, chamber, member_id)
    house = chamber == "representatives"
    dims = body["dimensions"]
    for key in ("fundingIndependence", "constituentAlignment", "legislativeEffectiveness"):
        assert dims[key]["basis"] == "scored" and dims[key]["facts"] and dims[key]["finding"], key
    assert dims["fundingIndependence"]["facts"]["pacShare"] == (0.4667 if house else 0.15)
    assert dims["constituentAlignment"]["facts"]["breaks"] == (1 if house else 4)
    assert dims["legislativeEffectiveness"]["facts"]["bills"] == (8 if house else 6)
    assert dims["legislativeEffectiveness"]["facts"]["billsByStage"][4] == 1
    assert (body["algorithmVersion"], body["scoredOn"], body["recomputedWith"]) == (
        ALGORITHM_VERSION, "2026-10-14", ALGORITHM_VERSION)
    refs = body["references"]
    assert refs["funding"] and refs["constituent"] and refs["legislative"] is None
    assert refs["seat"]["state"] == "OH"


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


@pytest.mark.parametrize("chamber,build,member_id", [("senators", _senator, "s-full"),
                                                     ("representatives", _representative, "r-full")])
def test_no_score_weight_or_rank_is_published(client, db_session, chamber, build, member_id):
    """The fields the 0-100 scores were published in are gone from the
    breakdown, the profile, the list and the history."""
    build(db_session)
    bodies = [_breakdown(client, chamber, member_id)] + [
        client.get(f"/api/public/v1/{chamber}{path}").json() for path in ("", f"/{member_id}", f"/{member_id}/history")]
    for body in bodies:
        assert not _keys(body) & {"score", "storedScore", "overall", "rank", "weights", "weight", "components",
                                  "sinceScored", "trend"}


def test_a_bill_that_moves_after_the_run_leaves_the_runs_figures(client, db_session):
    """2026-10-16: two senators' bills became law after the night's run and
    the hourly refresh stored it. The run's own figures are served until the
    next run, so the page and that day's snapshot agree."""
    _senator(db_session)
    bill = db_session.query(SponsoredBill).filter_by(senator_id="s-full", stage="INTRODUCED").first()
    bill.stage, bill.is_law = "ENACTED", True
    db_session.commit()
    les = _breakdown(client, "senators", "s-full")["dimensions"]["legislativeEffectiveness"]
    assert les["basis"] == "scored" and les["facts"]["billsByStage"][4] == 1
    # The profile's own breakdown route serves the same figures.
    internal = client.get("/api/senators/s-full/score-breakdown").json()["legislativeEffectiveness"]
    assert internal["facts"]["billsByStage"] == les["facts"]["billsByStage"]


def test_figures_never_kept_are_worked_out_now(client, db_session):
    _senator(db_session, keep=False)
    dims = _breakdown(client, "senators", "s-full")["dimensions"]
    assert {d["basis"] for d in dims.values()} == {"recomputed"}
    assert dims["legislativeEffectiveness"]["facts"]["bills"] == 6


@pytest.mark.parametrize("chamber", ["senators", "representatives"])
def test_unknown_member_is_404(client, chamber):
    assert client.get(f"/api/public/v1/{chamber}/nobody/breakdown").status_code == 404


def _bill(n, stage="REFERRED", law=False):
    return {
        "billId": f"HR.{n}", "title": f"Act {n}", "introducedDate": "2025-03-01",
        "latestAction": "Referred to committee", "latestActionDate": "2025-03-01",
        "policyArea": "HEALTH", "policyAreas": [], "partyLeaning": None,
        "congress": 119, "billType": "hr", "isLaw": law, "stage": stage, "commemorative": False,
    }


def _member(rid, bio, **kw):
    return {
        "id": rid, "bioguideId": bio, "name": f"Member {rid}", "state": "TX", "district": 2,
        "party": "R", "yearsInOffice": 5, "leadershipScore": 0.6,
        "funding": {}, "votingRecord": {"keyVotes": [], "recentVotes": []}, **kw,
    }


def test_fetched_carried_and_never_stored_bills_are_told_apart(client, db_session):
    """The pipeline's sequence (carry bills forward, work out the figures,
    store) and the public breakdown agree for each way a member's bills can
    arrive: read this run, carried from an earlier run
    that read them, or never read at all."""
    db_session.add(Representative(
        id="r-c", bioguide_id="C1", name="Member r-c", state="TX", district=2, party="R", years_in_office=5,
        score_confidence=json.dumps({LES_BILLS_STATUS: "fetched:2026-10-13"}),
    ))
    for b in (_bill(1, "ENACTED", True), _bill(2)):
        db_session.add(RepSponsoredBill(
            representative_id="r-c", bill_id=b["billId"], title=b["title"], congress=119, bill_type="hr",
            stage=b["stage"], is_law=b["isLaw"], latest_action=b["latestAction"],
        ))
    db_session.commit()
    members = [
        _member("r-f", "F1", sponsoredBills=[_bill(5, "PASSED_CHAMBER"), _bill(6)]),
        _member("r-c", "C1", sponsoredBills=[], sponsoredBillsUnavailable=True),
        _member("r-n", "N1"),  # never stored, never read
    ]
    carry_forward_sponsored_bills(db_session, Representative, members)
    for rep in members:
        upsert_representative(db_session, {**rep, "figures": {
            "breakdown": member_figures.member_figures(rep), "confidence": calculate_confidence(rep)}})
    db_session.commit()

    sources, counts = {}, {}
    for rid in ("r-f", "r-c", "r-n"):
        body = _breakdown(client, "representatives", rid)
        counts[rid] = (body["dimensions"]["legislativeEffectiveness"]["facts"] or {}).get("bills")
        sources[rid] = body["references"]["legislativeBills"].split(":")[0]
    assert sources == {"r-f": "fetched", "r-c": "carried", "r-n": "unavailable"}
    # Never read is no count, not a count of none.
    assert counts == {"r-f": 2, "r-c": 2, "r-n": None}
