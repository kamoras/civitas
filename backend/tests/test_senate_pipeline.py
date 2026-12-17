"""Tests for senate_pipeline helper functions."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.models import PipelineRun, PipelineStatus, Senator
from app.pipeline import senate_pipeline
from app.pipeline.sponsorship_backfill import backfill_withheld_sponsorship_scores
from app.pipeline.senate_pipeline import (
    PIPELINE_STEPS,
    _build_current_term_sponsored_for_cosponsor,
    _build_donor_entries,
)


def test_fetch_sponsored_cosponsors_is_a_registered_step():
    """ProgressTracker.begin/update/complete silently no-op for any step
    key not in the steps list passed to its constructor (see
    progress_tracker.py — `step = self._steps.get(key); if not step:
    return`). fetch_sponsored_cosponsors calls all three, correctly, but
    was missing from PIPELINE_STEPS — so every one of those calls was a
    silent no-op, and a ~6,000-bill sequential HTTP fetch loop (uncapped
    2026-07) ran fully invisible to the pipeline status API. Live-observed
    2026-07-21: looked indistinguishable from a hang for 25+ minutes
    between prepare_senators and sponsorship_analysis. The exact same
    failure mode already happened once for fetch_official_titles (see its
    own code comment: "in run 69 this loop ran for 80 minutes... with
    nothing in progress_detail to show for it") and was fixed there by
    registering the step — this is the same fix applied to the step that
    was still missing it."""
    step_keys = [key for key, _phase, _label in PIPELINE_STEPS]
    assert "fetch_sponsored_cosponsors" in step_keys
    # Must be registered before sponsorship_analysis begins, matching
    # where it actually runs in the pipeline.
    assert step_keys.index("fetch_sponsored_cosponsors") < step_keys.index("sponsorship_analysis")


class TestBuildDonorEntries:
    """_build_donor_entries flattens FEC receipts for classify_donors_hybrid.

    Tier 1 types every entry: a contributor by its receipt's FEC
    entity_type, an employer by the field it was named in. Without either,
    a bare company name like "Airbnb" falls through to the semantic
    embedding tier, which has no reliable signal for it.
    """

    def test_an_employer_is_typed_by_the_employer_field_not_its_employees_receipt(self):
        senators = [{"id": "sen-1"}]
        fec_data = {
            "sen-1": {
                "receipts": [
                    {
                        "contributor_employer": "Airbnb",
                        "contribution_receipt_amount": 10000,
                        "entity_type": "IND",
                    }
                ],
            }
        }
        entries = _build_donor_entries(senators, fec_data)
        assert len(entries) == 1
        assert entries[0]["name"] == "Airbnb"
        assert entries[0]["employer"] is True
        assert "fec_receipt" not in entries[0]

    def test_the_employer_totals_are_employers_too(self):
        fec_data = {"sen-1": {"detail": {"employers": [
            {"employer": "Airbnb", "total": 9000}, {"employer": "NULL", "total": 100},
        ]}}}
        entries = _build_donor_entries([{"id": "sen-1"}], fec_data)
        assert [(e["name"], e["employer"]) for e in entries] == [("Airbnb", True)]

    def test_pac_receipts_carry_fec_receipt(self):
        senators = [{"id": "sen-1"}]
        fec_data = {
            "sen-1": {
                "pacReceipts": [
                    {
                        "contributor_name": "Test PAC",
                        "contribution_receipt_amount": 5000,
                        "entity_type": "PAC",
                    }
                ],
            }
        }
        entries = _build_donor_entries(senators, fec_data)
        assert len(entries) == 1
        assert entries[0]["fec_receipt"]["entity_type"] == "PAC"

    def test_skips_senators_with_no_fec_data(self):
        senators = [{"id": "sen-1"}, {"id": "sen-2"}]
        fec_data = {"sen-1": {"receipts": [{"contributor_employer": "Acme"}]}}
        entries = _build_donor_entries(senators, fec_data)
        assert len(entries) == 1

    def test_skips_receipts_with_no_employer(self):
        senators = [{"id": "sen-1"}]
        fec_data = {"sen-1": {"receipts": [{"contributor_employer": ""}]}}
        assert _build_donor_entries(senators, fec_data) == []


class TestBuildCurrentTermSponsoredForCosponsor:
    """No per-senator cap — a prior 10-bill cap meant a prolific sponsor's
    ideology/leadership score was computed from under 15% of their actual
    sponsored bills (2026-07 audit, prompted by a real senator with 49
    sponsored bills in the current congress landing near the ideological
    center despite a real-world reputation, corroborated by GovTrack, as
    one of the most ideologically extreme senators)."""

    def _prep(self, bio_id: str, bills: list[dict], party: str = "D") -> dict:
        return {
            "senator": {"bioguideId": bio_id, "party": party},
            "sponsoredBills": bills,
        }

    def test_no_cap_on_bill_count(self):
        many_bills = [
            {"congress": settings.CURRENT_CONGRESS, "billId": f"S.{i}"}
            for i in range(49)
        ]
        prepared = [self._prep("S001", many_bills)]
        entries = _build_current_term_sponsored_for_cosponsor(prepared)
        assert len(entries) == 49

    def test_excludes_bills_from_other_congresses(self):
        bills = [
            {"congress": settings.CURRENT_CONGRESS - 1, "billId": "S.1"},
            {"congress": settings.CURRENT_CONGRESS, "billId": "S.2"},
            {"congress": settings.CURRENT_CONGRESS + 1, "billId": "S.3"},
        ]
        prepared = [self._prep("S001", bills)]
        entries = _build_current_term_sponsored_for_cosponsor(prepared)
        assert len(entries) == 1
        assert entries[0]["billId"] == "S.2"

    def test_skips_senators_with_no_bioguide_id(self):
        prepared = [{
            "senator": {"bioguideId": "", "party": "D"},
            "sponsoredBills": [{"congress": settings.CURRENT_CONGRESS, "billId": "S.1"}],
        }]
        assert _build_current_term_sponsored_for_cosponsor(prepared) == []

    def test_skips_bills_with_no_bill_id(self):
        bills = [{"congress": settings.CURRENT_CONGRESS}]
        prepared = [self._prep("S001", bills)]
        assert _build_current_term_sponsored_for_cosponsor(prepared) == []

    def test_entry_shape(self):
        bills = [{
            "congress": settings.CURRENT_CONGRESS,
            "billId": "S.42",
            "isLaw": True,
            "latestAction": "Signed by President",
        }]
        prepared = [self._prep("S001", bills, party="R")]
        entries = _build_current_term_sponsored_for_cosponsor(prepared)
        assert entries == [{
            "billId": "S.42",
            "congress": settings.CURRENT_CONGRESS,
            "sponsorBioguide": "S001",
            "sponsorParty": "R",
            "isLaw": True,
            "latestAction": "Signed by President",
        }]


class TestBackfillWithheldSponsorshipScores:
    """2026-07-25 regression: compute_ideology_scores (and its sibling
    leadership/bipartisanship functions) withhold as a whole-cohort gate
    (return {}), not per-senator — the run right after O6 shipped saw 59 of
    101 senators collapse onto an identical Independent Voting score
    because every downstream `.get(bio_id)` silently read None for
    everyone at once. This backfill must restore each senator's own last
    value, not some shared default."""

    def _make_senator(self, db_session, bio_id, **scores):
        s = Senator(
            id=bio_id, bioguide_id=bio_id, name=bio_id, state="GA", party="D",
            **scores,
        )
        db_session.add(s)
        db_session.commit()
        return s

    def test_fills_gap_from_last_stored_value_per_senator(self, db_session):
        self._make_senator(db_session, "S001", ideology_score=0.71, leadership_score=0.4)
        self._make_senator(db_session, "S002", ideology_score=0.22, leadership_score=0.6)

        # Whole-cohort withhold: ideology_scores comes back empty, as
        # compute_ideology_scores does when the SVD axis fails its
        # partisan-separation check.
        leadership_scores = {"S001": 0.4, "S002": 0.6}
        ideology_scores: dict = {}
        bipartisanship_scores = {"S001": 0.5, "S002": 0.5}
        attracted_bipartisanship_scores = {"S001": 0.5, "S002": 0.5}

        backfill_withheld_sponsorship_scores(
            db_session, Senator, {"S001", "S002"},
            leadership_scores, ideology_scores,
            bipartisanship_scores, attracted_bipartisanship_scores,
        )

        # Each senator gets their OWN prior value back, not a shared one.
        assert ideology_scores == {"S001": 0.71, "S002": 0.22}

    def test_no_prior_value_leaves_gap_unfilled(self, db_session):
        # A brand-new senator with no stored history and a withheld run:
        # nothing to backfill from, correctly stays missing.
        self._make_senator(db_session, "S001", ideology_score=None)

        ideology_scores: dict = {}
        backfill_withheld_sponsorship_scores(
            db_session, Senator, {"S001"},
            {"S001": 0.4}, ideology_scores, {"S001": 0.5}, {"S001": 0.5},
        )
        assert "S001" not in ideology_scores

    def test_no_missing_keys_is_a_no_op(self, db_session):
        # Every dict already has every bio_id — the stored values (which
        # differ) must not replace this run's; values pass through untouched.
        self._make_senator(db_session, "S001", ideology_score=0.9, leadership_score=0.9)
        dicts = [{"S001": 0.4} for _ in range(4)]
        backfill_withheld_sponsorship_scores(db_session, Senator, {"S001"}, *dicts)
        assert dicts == [{"S001": 0.4}] * 4


def test_upsert_senator_persists_confidence(db_session):
    # Senators' confidence grades (and the Constituent Alignment vote-part
    # status) were never written before v6.15; only the House saved them.
    import json

    from app.pipeline.senate_pipeline import upsert_senator

    confidence = {"constituentAlignment": "medium", "constituentAlignmentVotePart": "shrunk:0.60"}
    upsert_senator(db_session, {
        "id": "s-test", "name": "Senator Test", "state": "SW", "party": "D",
        "representationScore": {"constituentAlignment": 55, "confidence": confidence},
    })
    db_session.commit()
    stored = db_session.query(Senator).filter(Senator.id == "s-test").one()
    assert json.loads(stored.score_confidence) == confidence


def test_upsert_senator_persists_leadership_title_and_committees(db_session):
    # Never written for senators before 2026-09 (only the House path saved
    # them), so the API served every senator leadershipTitle null.
    import json

    from app.pipeline.senate_pipeline import upsert_senator

    committees = [{"committeeName": "Senate Committee on Finance", "chamber": "senate", "title": None}]
    base = {"id": "s-holloway", "name": "Ray Holloway", "state": "SD", "party": "R"}
    upsert_senator(db_session, {
        **base, "leadershipTitle": "Senate Majority Leader", "committees": committees,
    })
    db_session.commit()
    stored = db_session.query(Senator).filter(Senator.id == "s-holloway").one()
    assert stored.leadership_title == "Senate Majority Leader"
    assert json.loads(stored.committees) == committees

    # Updating an existing row writes them too, including clearing a title
    # the member no longer holds.
    upsert_senator(db_session, {**base, "leadershipTitle": None, "committees": []})
    db_session.commit()
    db_session.refresh(stored)
    assert stored.leadership_title is None
    assert json.loads(stored.committees) == []

    # A record that doesn't carry the keys leaves the stored values alone.
    upsert_senator(db_session, {
        **base, "leadershipTitle": "Senate Majority Leader", "committees": committees,
    })
    upsert_senator(db_session, dict(base))
    db_session.commit()
    db_session.refresh(stored)
    assert stored.leadership_title == "Senate Majority Leader"
    assert json.loads(stored.committees) == committees


def test_house_representatives_are_backfilled_too(db_session):
    """The House pipeline used to score every member without their stored
    sponsorship values on a withheld run; the shared helper takes either
    chamber's model."""
    from app.models import Representative

    db_session.add(Representative(
        id="R-X1", bioguide_id="R001", name="Rep X", state="CT", district=1, party="D",
        leadership_score=0.3, ideology_score=-0.4, bipartisanship_score=0.6,
        attracted_bipartisanship_score=0.55,
    ))
    db_session.commit()
    leadership, ideology, bip, attracted = {}, {}, {}, {}
    backfill_withheld_sponsorship_scores(db_session, Representative, {"R001"}, leadership, ideology, bip, attracted)
    assert (leadership, ideology, bip, attracted) == (
        {"R001": 0.3}, {"R001": -0.4}, {"R001": 0.6}, {"R001": 0.55},
    )


def test_party_line_records_read_the_whole_chamber_scored_first():
    """The senators a run scores come first, in order (their records are
    zipped back onto them), then every other roster senator, once: a
    filtered run's unscored ones and any whose prep failed."""
    from app.pipeline.senate_pipeline import party_line_members
    roster = [{"id": f"S{i}"} for i in range(4)]
    scored = [{"id": "S2", "votingRecord": {}}, {"id": "S0", "votingRecord": {}}]
    out = party_line_members(scored, roster)
    assert out[:2] == scored and [m["id"] for m in out[2:]] == ["S1", "S3"]
    assert party_line_members(roster, roster) == roster


def test_vote_dates_are_stored_iso_so_the_record_sorts_by_the_calendar(db_session):
    """Senate.gov's "October 14, 2025, 05:34 PM" stored as text sorted the
    voting record alphabetically: September ahead of October."""
    from app.pipeline.senate_pipeline import upsert_senator
    from app.services.senator_service import get_senator_votes

    votes = [
        {"billName": "A", "billId": "S.1", "date": "September 30, 2025,  02:00 PM", "vote": "Yea"},
        {"billName": "B", "billId": "S.2", "date": "October 14, 2025,  05:34 PM", "vote": "Nay"},
        {"billName": "C", "billId": "S.3", "date": "November 3, 2025,  11:00 AM", "vote": "Yea"},
    ]
    upsert_senator(db_session, {
        "id": "s-test", "name": "Senator Test", "state": "SW", "party": "D",
        "votingRecord": {"recentVotes": votes},
    })
    db_session.commit()
    page = get_senator_votes(db_session, "s-test", category="recent")
    assert [v.date for v in page.votes] == ["2025-11-03", "2025-10-14", "2025-09-30"]


def test_a_failed_run_keeps_its_exception_on_the_run_row(db_session, monkeypatch):
    """Run 183 (2026-10-15) stored only "see server logs", and four deploys
    replaced the log before anyone looked. The step, the exception and a
    bounded traceback stay on the row (admin only); the public
    error_message stays a fixed string."""
    monkeypatch.setattr(senate_pipeline, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(settings, "DATA_GOV_API_KEY", "test-key")
    for name in ("invalidate_stale_analysis", "initialize_platform_embeddings"):
        monkeypatch.setattr(senate_pipeline, name, lambda *a, **k: None)
    monkeypatch.setattr(
        senate_pipeline, "fetch_senators",
        AsyncMock(side_effect=ConnectionError("member list ?api_key=SECRET unreachable")),
    )

    with pytest.raises(ConnectionError):
        asyncio.run(senate_pipeline.run_senate_pipeline())

    run = db_session.query(PipelineRun).one()
    assert run.status == PipelineStatus.FAILED
    assert run.error_detail.startswith("fetch_senators: ConnectionError: member list ?api_key=*** unreachable")
    assert "Traceback (most recent call last)" in run.error_detail and "SECRET" not in run.error_detail
    assert run.error_message == "Senate pipeline failed — see the run's error detail"
