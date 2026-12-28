"""Tests for president_pipeline.py's roster sync and what a failed fetch keeps."""

from unittest.mock import AsyncMock, patch

import pytest

from app.models import President
from app.pipeline.fetch.presidential_approval import ApprovalPoll
from app.pipeline.fetch.presidential_roster import RosterEntry
from app.pipeline.president_pipeline import _sync_roster, run_president_pipeline


def _make_president(**overrides) -> President:
    defaults = dict(
        id="test-prez", name="Test President", party="D", number=99,
        term_start="2021-01-20", term_end=None, is_current=True,
    )
    defaults.update(overrides)
    return President(**defaults)


def _entry(**overrides) -> RosterEntry:
    defaults = dict(
        id="test-1", name="Test First",
        term_start="1789-04-30", term_end="1797-03-04", number=1,
    )
    defaults.update(overrides)
    return RosterEntry(**defaults)


class TestSyncRoster:
    """2026-07 incident: a single roster entry with no EO-table party
    match used to raise IntegrityError on the shared session's next
    autoflush, rolling back every president queued in the same batch —
    not just the one that failed — leaving the whole presidents table
    empty. _sync_roster now commits per-entry so one
    bad match can't sink the rest."""

    def test_syncs_new_president_with_matching_party(self, db_session):
        synced = _sync_roster(db_session, [_entry()], {"test-1": {"party": "I"}})
        assert synced == 1
        p = db_session.query(President).filter(President.id == "test-1").one()
        assert p.party == "I"
        assert p.number == 1

    def test_missing_party_skips_only_that_new_entry(self, db_session):
        roster = [
            _entry(id="test-1", name="Test First", number=1),
            _entry(id="test-2", name="Test Second", term_start="2025-01-20", term_end=None, number=2),
        ]
        # test-2 has no EO match this run (simulates a name-match miss
        # or a partial EO-fetch failure) — test-1 must still sync.
        eo_data = {"test-1": {"party": "I"}}

        synced = _sync_roster(db_session, roster, eo_data)

        assert synced == 1
        assert db_session.query(President).filter(President.id == "test-1").count() == 1
        assert db_session.query(President).filter(President.id == "test-2").count() == 0

    def test_all_entries_missing_party_syncs_none_without_crashing(self, db_session):
        roster = [_entry(id="a", name="A", number=1), _entry(id="b", name="B", number=2)]
        synced = _sync_roster(db_session, roster, {})
        assert synced == 0
        assert db_session.query(President).count() == 0

    def test_existing_row_with_missing_party_this_run_keeps_its_stored_party(self, db_session):
        db_session.add(_make_president(id="test-1", party="F", number=1))
        db_session.commit()

        synced = _sync_roster(db_session, [_entry()], {})

        assert synced == 1
        p = db_session.query(President).filter(President.id == "test-1").one()
        assert p.party == "F"

    def test_a_president_added_from_the_register_carries_its_own_party(self, db_session):
        """reconcile_with_register adds a president UCSB's EO table doesn't
        list yet, with Wikidata's party on the entry."""
        synced = _sync_roster(db_session, [_entry(id="new-48", name="New", term_end=None, number=48, party="D")], {})
        assert synced == 1
        assert db_session.query(President).filter(President.id == "new-48").one().party == "D"

    def test_a_cited_correction_overrides_the_source(self, db_session):
        """The American Presidency Project tags George Washington Federalist;
        he joined no party (PARTY_CORRECTIONS)."""
        synced = _sync_roster(
            db_session, [_entry(id="washington-1", name="George Washington")], {"washington-1": {"party": "F"}},
        )
        assert synced == 1
        assert db_session.query(President).filter(President.id == "washington-1").one().party == "U"


def _patch_fetchers(
    eo_data=None, gdp_by_year=None, jobs=None,
    approval_polls=None, election_margin_data=None, historical_legacy_data=None,
    polarization=None,
):
    """Patches every live-data fetch president_pipeline.run_president_
    pipeline calls, so a test controls exactly what "this run" returned
    without touching a real network."""
    return [
        patch("app.pipeline.president_pipeline.fetch_historical_eo_counts", new=AsyncMock(return_value=eo_data or {})),
        patch("app.pipeline.president_pipeline.fetch_presidential_roster", new=AsyncMock(return_value=[])),
        patch("app.pipeline.president_pipeline.fetch_historical_real_gdp", new=AsyncMock(return_value=gdp_by_year or {})),
        patch("app.pipeline.president_pipeline.fetch_jobs_for_president", new=AsyncMock(return_value=jobs)),
        patch("app.pipeline.president_pipeline.fetch_president_approval_history", new=AsyncMock(return_value=approval_polls or [])),
        patch("app.pipeline.president_pipeline.fetch_election_margins", new=AsyncMock(return_value=election_margin_data or {})),
        patch("app.pipeline.president_pipeline.fetch_cspan_historians_survey", new=AsyncMock(return_value=historical_legacy_data or {})),
        # The World Bank unreachable: peer figures keep what is stored.
        patch("app.pipeline.president_pipeline.fetch_world_bank_per_capita", new=AsyncMock(return_value=None)),
        patch("app.pipeline.president_pipeline.fetch_house_party_distance", new=AsyncMock(return_value=polarization or {})),
        # FRED unreachable: unemployment and inflation keep what is stored.
        patch("app.pipeline.president_pipeline.fetch_annual_series", new=AsyncMock(return_value=None)),
    ]


class TestRunPresidentPipelineFetchFailureFallback:
    """2026-07 (#218 review B2): a fetcher returning nothing THIS RUN for a
    president who previously had real data used to get written straight
    into the DB as an absence, wiping a real figure to None (or silently
    switching a modern president's page to the election margin). Both must
    instead fall back to whatever's already stored."""

    @pytest.mark.asyncio
    async def test_approval_fetch_failure_keeps_stored_value_not_election_margin(self, db_session):
        # obama-44 has an approval-polling source (PRESIDENT_APPROVAL_
        # SLUGS) and already has real stored approval data from a prior
        # run. This run's approval fetch returns nothing (simulated UCSB
        # outage) — election_margin_data still returns a value for
        # obama-44 too, since the real mandates table covers every
        # president 1824-present, not just the pre-polling-era ones.
        db_session.add(President(
            id="obama-44", name="Barack Obama", party="D", number=44,
            term_start="2009-01-20", term_end="2017-01-20",
            avg_approval=55.0, approval_trend=3.0,
        ))
        db_session.commit()

        patches = _patch_fetchers(
            approval_polls=[],  # this run's fetch: total failure for every president
            election_margin_data={"obama-44": 7.2},
        )
        for p in patches:
            p.start()
        try:
            await run_president_pipeline(db_session)
        finally:
            for p in patches:
                p.stop()

        updated = db_session.query(President).filter(President.id == "obama-44").first()
        assert updated.election_margin is None
        assert updated.avg_approval == 55.0
        assert updated.approval_trend == 3.0

    @pytest.mark.asyncio
    async def test_approval_by_party_and_polarization_are_stored_and_kept(self, db_session):
        db_session.add(President(
            id="obama-44", name="Barack Obama", party="D", number=44,
            term_start="2009-01-20", term_end="2017-01-20",
        ))
        db_session.commit()
        polls = [
            ApprovalPoll("01/26/2009", "02/01/2009", 65, 25, 10, "gallup", dem=90, ind=62, rep=40),
            ApprovalPoll("01/09/2017", "01/15/2017", 57, 39, 4, "gallup", dem=92, ind=56, rep=14),
        ]
        distance = {111: 0.80, 112: 0.84, 113: 0.86, 114: 0.88}
        for kwargs in ({"approval_polls": polls, "polarization": distance}, {}):
            patches = _patch_fetchers(**kwargs)
            for p in patches:
                p.start()
            try:
                await run_president_pipeline(db_session)
            finally:
                for p in patches:
                    p.stop()
            # The second run reads nothing: the stored figures stay.
            obama = db_session.query(President).filter(President.id == "obama-44").first()
            assert (obama.approval_own_party, obama.approval_other_party, obama.approval_independents) == (91, 27, 59)
            assert abs(obama.term_polarization - 0.845) < 1e-9
