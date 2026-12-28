"""Tests for run_supplementary_pipeline's admin-visible run tracking.

Extracted from senate_pipeline.py (2026-07): explore-document ingestion,
SCOTUS justice scoring, and president scoring had no data dependency on
Senate's own work — they were only nested inside run_senate_pipeline()
because that pipeline already existed. SupplementaryPipelineRun mirrors
HousePipelineRun/StockTradesPipelineRun so these three genuinely
independent domains get the same admin-dashboard visibility Senate/
House/stock trades already have, instead of piggybacking on Senate's
own PipelineRun row.
"""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.models import Justice, JusticeAppointment, PipelineStatus, SupplementaryPipelineRun
from app.pipeline import supplementary_pipeline
from app.time_utils import utcnow


@asynccontextmanager
async def _granted(_tier, **_kw):
    from app.pipeline.lease import Granted

    yield Granted(None)


@pytest.fixture(autouse=True)
def _job_leases_granted():
    """These tests stub the pipelines' work; the leases each step holds are
    tested in test_database_reset.TestLease."""
    with patch("app.pipeline.lease.job_async", _granted):
        yield


@pytest.fixture(autouse=True)
def _reset_tracker():
    supplementary_pipeline._tracker.clear()
    yield
    supplementary_pipeline._tracker.clear()


_SUPPORT_DEFAULT = {"statements": {"status": "ok", "read": 0}, "senate": {"rollCalls": 0}, "house": {"rollCalls": 0}}


def _run(db_session, explore_result=None, justice_result=None, president_result=None,
         committee_leadership_result=None, district_pvi_result=None, presidential_support_result=None,
         court_changed=False):
    with patch("app.pipeline.supplementary_pipeline.SessionLocal", return_value=db_session), \
         patch("app.pipeline.explore_pipeline.run_explore_pipeline", new_callable=AsyncMock) as mock_explore, \
         patch("app.pipeline.supplementary_pipeline.run_justice_pipeline", new_callable=AsyncMock) as mock_justice, \
         patch("app.pipeline.president_pipeline.run_president_pipeline", new_callable=AsyncMock) as mock_president, \
         patch("app.pipeline.fetch.committee_leadership.refresh_committee_leadership_data",
               new_callable=AsyncMock) as mock_committee_leadership, \
         patch("app.pipeline.fetch.district_pvi.refresh_district_pvi",
               new_callable=AsyncMock) as mock_district_pvi, \
         patch("app.pipeline.supplementary_pipeline.run_presidential_support",
               new_callable=AsyncMock) as mock_presidential_support, \
         patch("app.pipeline.supplementary_pipeline.court_roster_changed",
               new_callable=AsyncMock, return_value=court_changed) as mock_court:
        if isinstance(court_changed, Exception):
            mock_court.side_effect = court_changed
        # No phase reaches the network or loads a model here: the fast suite
        # runs offline with no model (AGENTS.md).
        # An exception or a callable becomes the mock's side effect;
        # anything else its return value (None -> that phase's default).
        for mock, result, default in (
            (mock_explore, explore_result, {"total": 0}),
            (mock_justice, justice_result, {"justices": 0}),
            (mock_president, president_result, {"updated": 0}),
            (mock_committee_leadership, committee_leadership_result, True),
            (mock_district_pvi, district_pvi_result, True),
            (mock_presidential_support, presidential_support_result, _SUPPORT_DEFAULT),
        ):
            if isinstance(result, Exception) or callable(result):
                mock.side_effect = result
            else:
                mock.return_value = result if result is not None else default

        import asyncio
        return asyncio.run(supplementary_pipeline.run_supplementary_pipeline())



def _appointment() -> JusticeAppointment:
    return JusticeAppointment(fjc_nid="1", name="Test Justice", last_key="justice", first_initial="T",
                              seat="Associate Justice", nominated="2001-01-01", served_from="2001-02-01")

class TestSupplementaryPipelineRunTracking:
    def test_creates_a_run_row_and_marks_it_completed(self, db_session):
        # Empty Justice table -> justices_missing=True -> always runs,
        # regardless of which day of the week the test happens to run on.
        # Mirrors run_explore_pipeline's real return shape. total_embedded
        # is deliberately huge: the ingested count must come from
        # new_documents only, not from summing every int in the dict (the
        # old behavior reported the entire embedded corpus as "ingested").
        result = _run(
            db_session,
            explore_result={
                "status": "completed",
                "new_documents": {"senate_floor": 5, "fr_rulemaking": 7},
                "total_embedded": 9999,
                "elapsed_seconds": 1.0,
            },
            justice_result={"justices": 9},
            president_result={"updated": 1},
        )

        assert result["status"] == "completed"
        assert result["explore_docs_ingested"] == 12
        assert result["justices_scored"] == 9
        assert result["presidents_updated"] == 1

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.status == "completed"
        assert run.explore_docs_ingested == 12
        assert run.justices_scored == 9
        assert run.justices_skipped is False
        assert run.presidents_updated == 1
        assert run.current_phase == "finalize"
        assert run.completed_at is not None
        assert run.elapsed_seconds is not None

    def test_in_memory_flag_is_set_during_and_cleared_after(self, db_session):
        seen_during = []

        def explore(*_args, **_kwargs):
            seen_during.append(supplementary_pipeline.is_supplementary_pipeline_running())
            return {"total": 0}

        _run(db_session, explore_result=explore)
        assert seen_during == [True]
        # Cleared by the finally block once the (synchronous, in this
        # test) run completes.
        assert supplementary_pipeline.is_supplementary_pipeline_running() is False

    def test_justices_skipped_outside_weekly_cadence_when_not_missing(self, db_session):
        db_session.add(Justice(id="j1", name="Test Justice", last_name="Justice", loyalty_through_term=2025))
        db_session.add(_appointment())
        db_session.commit()

        # Pin "now" to a Wednesday (weekday() == 2), not Sunday (6).
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)):  # a Wednesday
            result = _run(db_session, justice_result={"justices": 9})

        assert result["justices_scored"] == 0
        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.justices_skipped is True
        assert run.justices_scored == 0

    def test_justices_run_off_cadence_until_appointments_are_stored(self, db_session):
        # The presidents' pages read the stored appointments: the night
        # after the table is added, not the next Sunday.
        db_session.add(Justice(id="j1", name="Test Justice", last_name="Justice", loyalty_through_term=2025))
        db_session.commit()
        with patch("app.pipeline.supplementary_pipeline.utcnow", return_value=datetime(2026, 7, 15)):
            assert _run(db_session, justice_result={"justices": 9})["justices_scored"] == 9

    def test_justices_run_off_cadence_the_night_the_court_changes(self, db_session):
        # A confirmation or a departure: the Court's list differs from the
        # stored sitting justices, so the refresh runs that night rather
        # than on the weekly day.
        db_session.add(Justice(id="j1", name="Test Justice", last_name="Justice", loyalty_through_term=2025))
        db_session.commit()
        with patch("app.pipeline.supplementary_pipeline.utcnow", return_value=datetime(2026, 7, 15)):
            result = _run(db_session, justice_result={"justices": 9}, court_changed=True)
        assert result["justices_scored"] == 9

    def test_justices_run_off_cadence_until_loyalty_is_first_measured(self, db_session):
        # A sitting justice whose loyalty was never measured (the release
        # that adds it, or a source down on the last run) must not wait for
        # Sunday to be scored.
        db_session.add(Justice(id="j1", name="Test Justice", last_name="Justice"))
        db_session.commit()
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)):  # a Wednesday
            result = _run(db_session, justice_result={"justices": 9})
        assert result["justices_scored"] == 9

    def test_justices_run_off_cadence_once_after_the_v3_change(self, db_session):
        # Measured before justice v3 (votes counted) but its own estimate
        # never stored: refresh now rather than show nothing until Sunday.
        # A justice the Database doesn't cover (no votes counted) doesn't
        # keep re-running it.
        db_session.add_all([
            Justice(id="j1", name="Old Row", last_name="Row", loyalty_through_term=2025, loyalty_votes_in=50),
            Justice(id="j2", name="New Justice", last_name="Justice", loyalty_through_term=2025),
            _appointment(),
        ])
        db_session.commit()
        with patch("app.pipeline.supplementary_pipeline.utcnow", return_value=datetime(2026, 7, 15)):
            assert _run(db_session, justice_result={"justices": 9})["justices_scored"] == 9
        db_session.query(Justice).filter(Justice.id == "j1").update({"appointer_effect": 0.1, "appointer_effect_se": 0.05})
        db_session.query(SupplementaryPipelineRun).delete()
        db_session.commit()
        with patch("app.pipeline.supplementary_pipeline.utcnow", return_value=datetime(2026, 7, 15)):
            assert _run(db_session, justice_result={"justices": 9})["justices_scored"] == 0

    def test_justice_step_says_when_loyalty_was_not_measured(self, db_session):
        # The voting record refreshing is not the score being measured: a
        # bare "9 scored" hid the SCDB 403 of 2026-09-29.
        why = "the Supreme Court Database could not be read"
        with patch("app.pipeline.supplementary_pipeline.send_ops_alert") as alert:
            _run(db_session, justice_result={"justices": 9, "loyalty_unmeasured": why})
        steps = json.loads(db_session.query(SupplementaryPipelineRun).one().progress_detail)
        step = next(s for s in steps if s["key"] == "justice_scorecards")
        assert step["detail"] == f"9 refreshed, appointer estimate not measured: {why}"
        # The alert carries the reason: the logs that named it rotated away.
        alert.assert_called_once()
        assert why in alert.call_args.args[1]

    def test_a_measured_run_sends_no_alert_and_resolves_an_open_one(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.send_ops_alert") as alert, \
             patch("app.pipeline.supplementary_pipeline.resolve_ops_alert") as resolve:
            _run(db_session, justice_result={"justices": 9, "loyalty_unmeasured": None})
        alert.assert_not_called()
        assert [c.args for c in resolve.call_args_list] == [
            ("justice-loyalty-unmeasured",), ("justice-positions-unread",), ("justice-votes-unread",)]

    def test_unread_martin_quinn_positions_send_an_alert(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.send_ops_alert") as alert, \
             patch("app.pipeline.supplementary_pipeline.resolve_ops_alert") as resolve:
            _run(db_session, justice_result={"justices": 9, "loyalty_unmeasured": None, "positions_unread": True})
        [call] = alert.call_args_list
        assert call.args[0] == "Martin-Quinn positions not read"
        assert call.kwargs["condition"] == "justice-positions-unread"
        assert [c.args for c in resolve.call_args_list] == [("justice-loyalty-unmeasured",), ("justice-votes-unread",)]

    def test_unread_votes_send_an_alert(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.send_ops_alert") as alert, \
             patch("app.pipeline.supplementary_pipeline.resolve_ops_alert"):
            _run(db_session, justice_result={"justices": 9, "loyalty_unmeasured": None, "votes_unread": 2})
        [call] = alert.call_args_list
        assert call.kwargs["condition"] == "justice-votes-unread" and "2 cases or terms" in call.args[1]

    def test_committee_leadership_skipped_outside_weekly_cadence_when_not_missing(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)), \
             patch("app.pipeline.transform.committee_data.load_leadership_roles",
                   return_value={"T000250": "Senate Majority Leader"}), \
             patch("app.pipeline.transform.committee_data.leadership_tenures_on_volume",
                   return_value=True):
            _run(db_session)

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.committee_leadership_skipped is True
        assert run.committee_leadership_refreshed is False

    def test_committee_leadership_runs_when_tenures_file_missing(self, db_session):
        """A volume that predates leadership_tenures.json has titles but no
        tenure dates — refresh at once rather than wait for Sunday."""
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)), \
             patch("app.pipeline.transform.committee_data.load_leadership_roles",
                   return_value={"T000250": "Senate Majority Leader"}), \
             patch("app.pipeline.transform.committee_data.leadership_tenures_on_volume",
                   return_value=False):
            _run(db_session, committee_leadership_result=True)

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.committee_leadership_skipped is False
        assert run.committee_leadership_refreshed is True

    def test_committee_leadership_runs_when_missing_regardless_of_day(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)), \
             patch("app.pipeline.transform.committee_data.load_leadership_roles",
                   return_value={}):
            _run(db_session, committee_leadership_result=True)

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.committee_leadership_skipped is False
        assert run.committee_leadership_refreshed is True

    def test_committee_leadership_failure_does_not_block_other_phases(self, db_session):
        with patch("app.pipeline.transform.committee_data.load_leadership_roles",
                   return_value={}):
            result = _run(
                db_session,
                justice_result={"justices": 3},
                president_result={"updated": 1},
                committee_leadership_result=RuntimeError("fetch failed"),
            )

        assert result["status"] == "completed"
        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.committee_leadership_refreshed is False

    def test_district_pvi_skipped_outside_weekly_cadence_when_not_missing(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)), \
             patch("app.pipeline.analyze.score_calculator._district_pvi",
                   return_value={"CA-12": -20}):
            _run(db_session)

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.district_pvi_skipped is True
        assert run.district_pvi_refreshed is False

    def test_district_pvi_runs_when_missing_regardless_of_day(self, db_session):
        with patch("app.pipeline.supplementary_pipeline.utcnow",
                   return_value=datetime(2026, 7, 15)), \
             patch("app.pipeline.analyze.score_calculator._district_pvi",
                   return_value={}):
            _run(db_session, district_pvi_result=True)

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.district_pvi_skipped is False
        assert run.district_pvi_refreshed is True

    def test_district_pvi_failure_does_not_block_other_phases(self, db_session):
        with patch("app.pipeline.analyze.score_calculator._district_pvi",
                   return_value={}):
            result = _run(
                db_session,
                justice_result={"justices": 3},
                president_result={"updated": 1},
                district_pvi_result=RuntimeError("fetch failed"),
            )

        assert result["status"] == "completed"
        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.district_pvi_refreshed is False

    def test_one_phase_failing_does_not_block_the_others(self, db_session):
        """Best-effort per phase, matching stock_pipeline's per-chamber pattern."""
        result = _run(
            db_session,
            explore_result=RuntimeError("Explore fetch down"),
            justice_result={"justices": 5},
            president_result={"updated": 2},
        )

        assert result["status"] == "completed"
        assert result["justices_scored"] == 5
        assert result["presidents_updated"] == 2

        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.status == "completed"
        assert run.explore_docs_ingested == 0
        assert run.justices_scored == 5
        assert run.presidents_updated == 2


class TestSupplementaryPipelineLock:
    """run_supplementary_pipeline gained a real lock 2026-07-23 — before
    this it unconditionally created a new run row every call, so a row
    orphaned by a killed process (a deploy restarting the container
    mid-run) never blocked a later attempt from double-running, but ALSO
    never got cleared — it just sat there. Confirmed live as (part of)
    why supplementary data went stale for 1+ day after a since-fixed
    deploy-race incident: this pipeline itself didn't cause the skip
    (only Senate's own lock did, taking the whole chain with it), but had
    this pipeline been retried directly, a stale row would have had no
    auto-clear.
    """

    def test_skips_when_a_recent_run_is_already_marked_running(self, db_session):
        db_session.add(SupplementaryPipelineRun(started_at=utcnow() - timedelta(minutes=5), status=PipelineStatus.RUNNING))
        db_session.commit()

        with patch("app.pipeline.supplementary_pipeline.SessionLocal", return_value=db_session):
            import asyncio
            result = asyncio.run(supplementary_pipeline.run_supplementary_pipeline())

        assert result == {"status": "skipped", "reason": "already_running"}
        assert db_session.query(SupplementaryPipelineRun).count() == 1

    def test_stale_running_row_is_cleared_and_a_fresh_run_proceeds(self, db_session):
        stale = SupplementaryPipelineRun(started_at=utcnow() - timedelta(hours=13), status=PipelineStatus.RUNNING)
        db_session.add(stale)
        db_session.commit()
        stale_id = stale.id

        result = _run(db_session, explore_result={"total": 0}, justice_result={"justices": 0}, president_result={"updated": 0})

        assert result["status"] == "completed"
        cleared = db_session.query(SupplementaryPipelineRun).filter(SupplementaryPipelineRun.id == stale_id).one()
        assert cleared.status == PipelineStatus.STALE


def test_a_step_whose_lease_is_held_elsewhere_is_skipped(db_session):
    """A manual re-embed (or a reset) holding the explore lease: the nightly
    explore step doesn't run beside it, and the other steps still do."""
    import json

    from app.pipeline import lease

    @asynccontextmanager
    async def explore_held(tier, **_kw):
        yield lease.Granted("it is running elsewhere" if tier == lease.EXPLORE else None)

    # Recorded through _run's own explore mock: a mock patched outside
    # _run would be shadowed by it and could never see a call.
    explore_calls = []
    with patch("app.pipeline.lease.job_async", explore_held):
        _run(db_session, explore_result=lambda *a, **k: explore_calls.append(a) or {"total": 0})
    assert explore_calls == []
    run = db_session.query(SupplementaryPipelineRun).one()
    steps = {step["key"]: step["status"] for step in json.loads(run.progress_detail)}
    assert steps["explore_documents"] == "skipped" and steps["president_scorecards"] == "done"
    detail = {step["key"]: step.get("detail") for step in json.loads(run.progress_detail)}
    assert detail["explore_documents"] == "skipped: it is running elsewhere"


class TestPresidentialSupportStep:
    """The last step is best-effort like every other phase: a failure, a
    timeout or an unreadable OMB index never fails the run or blocks the
    steps before it."""

    def _steps(self, db_session):
        import json
        run = db_session.query(SupplementaryPipelineRun).one()
        return {s["key"]: (s["status"], s.get("detail")) for s in json.loads(run.progress_detail)}

    def test_a_failing_step_is_carried_past(self, db_session):
        result = _run(db_session, presidential_support_result=RuntimeError("boom"))
        assert result["status"] == "completed"
        steps = self._steps(db_session)
        assert steps["presidential_support"][0] == "failed"
        run = db_session.query(SupplementaryPipelineRun).one()
        assert run.error_detail.startswith("presidential_support: RuntimeError: boom")
        assert steps["president_scorecards"][0] == "done" and steps["explore_documents"][0] == "done"

    def test_a_step_past_its_ceiling_is_cut_off(self, db_session, monkeypatch):
        import asyncio

        async def slow(*_a, **_k):
            await asyncio.sleep(5)

        monkeypatch.setattr(supplementary_pipeline, "PRESIDENTIAL_SUPPORT_TIMEOUT_S", 0.05)
        result = _run(db_session, presidential_support_result=slow)
        assert result["status"] == "completed"
        assert self._steps(db_session)["presidential_support"][0] == "failed"

    def test_an_unreadable_index_fails_the_step_and_keeps_the_rates(self, db_session):
        _run(db_session, presidential_support_result={
            **_SUPPORT_DEFAULT, "statements": {"status": "index unavailable", "read": 0}})
        status, detail = self._steps(db_session)["presidential_support"]
        assert status == "failed" and "index unavailable" in detail


class TestTheWholeNight:
    """Every step's record on the run row, and the paths only a whole run
    reaches: a court-roster check that fails, every lease held elsewhere, a
    president step that raises, and a failure outside any step."""

    @staticmethod
    def _steps(db_session):
        run = db_session.query(SupplementaryPipelineRun).one()
        return [(s["key"], s["status"], s.get("detail")) for s in json.loads(run.progress_detail)]

    def test_a_sunday_runs_every_step_and_records_each(self, db_session, freeze_utcnow):
        freeze_utcnow(datetime(2026, 11, 15, 4, 0))  # a Sunday: the weekly steps run
        result = _run(
            db_session,
            explore_result={"new_documents": {"fr_rulemaking": 3, "senate_floor": 2}},
            justice_result={"justices": 9},
            president_result={"updated": 46},
            committee_leadership_result=True,
            district_pvi_result=False,
        )
        assert result["status"] == "completed"
        assert self._steps(db_session) == [
            ("explore_documents", "done", "5 ingested"),
            ("justice_scorecards", "done", "9 refreshed"),
            ("committee_leadership", "done", "refreshed"),
            ("district_pvi", "done", "kept previous data"),
            ("president_scorecards", "done", "46 updated"),
            ("presidential_support", "done",
             "0 statements read (ok); 0 Senate and 0 House roll calls counted"),
        ]

    def test_a_court_roster_check_that_fails_leaves_the_weekly_cadence(self, db_session, freeze_utcnow):
        freeze_utcnow(datetime(2026, 11, 18, 4, 0))  # a Wednesday
        db_session.add_all([
            Justice(id="j1", name="Test Justice", last_name="Justice", loyalty_through_term=2025),
            _appointment(),
        ])
        db_session.commit()
        assert _run(db_session, court_changed=RuntimeError("Oyez down"))["status"] == "completed"
        assert ("justice_scorecards", "skipped", "weekly cadence") in self._steps(db_session)

    def test_every_leased_step_steps_aside_for_a_holder_elsewhere(self, db_session):
        from app.pipeline import lease

        @asynccontextmanager
        async def all_held(tier, **_kw):
            yield lease.Granted(f"{tier} is held elsewhere")

        with patch("app.pipeline.lease.job_async", all_held):
            assert _run(db_session)["status"] == "completed"
        steps = {key: (status, detail) for key, status, detail in self._steps(db_session)}
        for key, tier in (("explore_documents", lease.EXPLORE), ("justice_scorecards", lease.JUSTICE_PIPELINE),
                          ("president_scorecards", lease.PRESIDENT_PIPELINE)):
            assert steps[key] == ("skipped", f"skipped: {tier} is held elsewhere")
        assert steps["presidential_support"][0] == "done"

    @pytest.mark.parametrize("failing", ["justice_result", "president_result"])
    def test_a_scoring_step_that_raises_is_failed_and_the_rest_run(self, db_session, failing):
        assert _run(db_session, **{failing: RuntimeError("source down")})["status"] == "completed"
        steps = {key: status for key, status, _ in self._steps(db_session)}
        step = {"justice_result": "justice_scorecards", "president_result": "president_scorecards"}[failing]
        assert steps.pop(step) == "failed"
        assert "failed" not in steps.values() and steps["presidential_support"] == "done"

    def test_a_failure_outside_every_step_fails_the_run_and_records_it(self, db_session):
        with patch("app.pipeline.analyze.score_calculator._district_pvi", side_effect=RuntimeError("file unreadable")):
            result = _run(db_session)
        run = db_session.query(SupplementaryPipelineRun).one()
        assert result["status"] == run.status == "failed"
        assert run.error_message == "supplementary pipeline failed — see the run's error detail"
        assert "RuntimeError: file unreadable" in run.error_detail
        assert not supplementary_pipeline.is_supplementary_pipeline_running()
