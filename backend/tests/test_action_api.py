"""Tests for the /action/issues fallback logic in app/api/action.py."""

import json
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import Response

from app.api.action import (
    _build_issue_response,
    _latest_current_issues,
    get_action_issue,
    get_action_issues,
    get_recent_action_issues,
    list_monitors,
)
from app.issue_ids import to_public_id
from app.models import ActionIssue, ActionIssueStatus, ApiCache, MonitorStatus, MonitorUpdate, NationalMonitor


def _make_issue(date: str, rank: int, title: str, is_current: bool) -> ActionIssue:
    return ActionIssue(date=date, rank=rank, title=title, is_current=is_current)


class TestLatestCurrentIssues:
    def test_returns_todays_current_issues(self, db_session):
        db_session.add(_make_issue("2026-07-14", 1, "Today's story", is_current=True))
        db_session.add(_make_issue("2026-07-13", 1, "Yesterday's story", is_current=True))
        db_session.commit()

        issues = _latest_current_issues(db_session, for_date="2026-07-14")

        assert [i.title for i in issues] == ["Today's story"]

    def test_no_date_returns_most_recent_current_day(self, db_session):
        db_session.add(_make_issue("2026-07-13", 1, "Older", is_current=True))
        db_session.add(_make_issue("2026-07-14", 1, "Newer", is_current=True))
        db_session.commit()

        issues = _latest_current_issues(db_session)

        assert [i.title for i in issues] == ["Newer"]

    def test_falls_back_to_stale_data_when_nothing_is_current(self, db_session):
        """Regression for 2026-07-14: a wedged hourly refresh retired every
        row (is_current=False table-wide) without inserting replacements.
        The strict is_current query returns nothing even though the DB
        holds a perfectly good day of data — the fallback must still
        surface it rather than leaving the action center blank."""
        db_session.add(_make_issue("2026-07-14", 1, "Stale but real", is_current=False))
        db_session.add(_make_issue("2026-07-14", 2, "Also stale", is_current=False))
        db_session.commit()

        issues = _latest_current_issues(db_session)

        assert {i.title for i in issues} == {"Stale but real", "Also stale"}

    def test_requested_date_with_no_current_rows_falls_back_to_that_dates_data(self, db_session):
        db_session.add(_make_issue("2026-07-14", 1, "Stale today", is_current=False))
        db_session.add(_make_issue("2026-07-13", 1, "Current yesterday", is_current=True))
        db_session.commit()

        issues = _latest_current_issues(db_session, for_date="2026-07-14")

        assert [i.title for i in issues] == ["Stale today"]

    def test_empty_table_returns_empty_list(self, db_session):
        assert _latest_current_issues(db_session) == []

    def test_prefers_current_issues_over_stale_when_both_exist(self, db_session):
        db_session.add(_make_issue("2026-07-14", 1, "Current", is_current=True))
        db_session.add(_make_issue("2026-07-14", 2, "Stale", is_current=False))
        db_session.commit()

        issues = _latest_current_issues(db_session, for_date="2026-07-14")

        assert [i.title for i in issues] == ["Current"]

    def test_stale_fallback_never_returns_duplicate_ranks(self, db_session):
        """Regression, confirmed live 2026-08-21: rows retired across
        several DIFFERENT hourly runs can share one `date` value (date is
        only touched by a match/create, never by retirement) while each
        held rank 1 from ITS OWN run's independent renumbering pass — the
        stale-data fallback used to hand those raw stored ranks straight
        to the reader, so the Action Center showed four simultaneous
        "#1"s."""
        db_session.add(_make_issue("2026-08-20", 1, "Was #1 this morning", is_current=False))
        db_session.add(_make_issue("2026-08-20", 1, "Was #1 this evening", is_current=False))
        db_session.add(_make_issue("2026-08-20", 2, "Was #2 twice", is_current=False))
        db_session.add(_make_issue("2026-08-20", 2, "Also #2 twice", is_current=False))
        db_session.commit()

        issues = _latest_current_issues(db_session)

        assert sorted(i.rank for i in issues) == [1, 2, 3, 4]

    def test_requested_date_fallback_also_gets_clean_ranks(self, db_session):
        db_session.add(_make_issue("2026-07-14", 1, "First one", is_current=False))
        db_session.add(_make_issue("2026-07-14", 1, "Second one", is_current=False))
        db_session.commit()

        issues = _latest_current_issues(db_session, for_date="2026-07-14")

        assert sorted(i.rank for i in issues) == [1, 2]


    def test_a_developing_draft_from_before_midnight_stays_listed(self, db_session):
        """An election-night flip drafted at 11:50 PM ET must not drop off
        the list when the first confirmed story of the next day lands."""
        db_session.add(_make_issue("2026-11-04", 1, "Morning story", is_current=True))
        draft = _make_issue("2026-11-03", 999, "Leads in a seat", is_current=True)
        draft.status = ActionIssueStatus.DEVELOPING
        db_session.add(draft)
        db_session.commit()

        issues = _latest_current_issues(db_session)

        assert [i.title for i in issues] == ["Morning story", "Leads in a seat"]

    def test_a_developing_draft_dated_ahead_does_not_hide_the_confirmed_day(self, db_session):
        db_session.add(_make_issue("2026-11-03", 1, "Evening story", is_current=True))
        draft = _make_issue("2026-11-04", 999, "Leads in a seat", is_current=True)
        draft.status = ActionIssueStatus.DEVELOPING
        db_session.add(draft)
        db_session.commit()

        issues = _latest_current_issues(db_session)

        assert [i.title for i in issues] == ["Evening story", "Leads in a seat"]

    def test_only_developing_drafts_are_still_listed(self, db_session):
        draft = _make_issue("2026-11-04", 999, "Leads in a seat", is_current=True)
        draft.status = ActionIssueStatus.DEVELOPING
        db_session.add(draft)
        db_session.commit()

        assert [i.title for i in _latest_current_issues(db_session)] == ["Leads in a seat"]

class TestRenumberForDisplay:
    def test_breaks_a_rank_tie_by_most_recently_touched_first(self, db_session):
        from datetime import datetime

        from app.api.action import _renumber_for_display

        older = ActionIssue(
            date="2026-08-20", rank=1, title="Older #1", is_current=False,
            created_at=datetime(2026, 8, 20, 8, 0, 0),
        )
        newer = ActionIssue(
            date="2026-08-20", rank=1, title="Newer #1", is_current=False,
            created_at=datetime(2026, 8, 20, 20, 0, 0),
        )
        db_session.add_all([older, newer])
        db_session.commit()

        result = _renumber_for_display([older, newer])

        assert [i.title for i in result] == ["Newer #1", "Older #1"]
        assert [i.rank for i in result] == [1, 2]

    def test_distinct_ranks_keep_their_order_and_close_gaps(self, db_session):
        from app.api.action import _renumber_for_display

        a = _make_issue("2026-08-20", 3, "A", is_current=False)
        b = _make_issue("2026-08-20", 7, "B", is_current=False)
        db_session.add_all([a, b])
        db_session.commit()

        result = _renumber_for_display([a, b])

        assert [i.title for i in result] == ["A", "B"]
        assert [i.rank for i in result] == [1, 2]

    def test_does_not_persist_the_renumbering(self, db_session):
        """Purely a display fix — these rows are is_current=False, and the
        real stored rank belongs to whichever run last touched the row,
        not to a read request."""
        from app.api.action import _renumber_for_display

        a = _make_issue("2026-08-20", 1, "A", is_current=False)
        b = _make_issue("2026-08-20", 1, "B", is_current=False)
        db_session.add_all([a, b])
        db_session.commit()

        _renumber_for_display([a, b])
        db_session.rollback()

        db_session.refresh(a)
        db_session.refresh(b)
        assert a.rank == 1
        assert b.rank == 1


class TestRelatedBillInternalLinks:
    """The issues API points related bills at the site's own bill page
    whenever that page can show them: any current-Congress bill, and an
    earlier one we hold from that Congress. Congress.gov is the fallback."""

    def _make_issue_with_bill(self, db, bill_entry):
        import json

        issue = ActionIssue(
            date="2026-07-22", rank=1, title="Issue", summary="s",
            related_bill_ids=json.dumps([bill_entry]), is_current=True,
        )
        db.add(issue)
        db.commit()
        return issue

    def _host_senate_bill(self, db, bill_id="HR.22", congress=119):
        from app.models import Senator, SponsoredBill

        senator = Senator(id="s1", name="Sen. Alpha", state="CA", party="D", is_current=True)
        db.add(senator)
        db.flush()
        db.add(SponsoredBill(
            senator_id=senator.id, bill_id=bill_id, title="A bill",
            congress=congress,
        ))
        db.commit()

    def test_hosted_bill_gets_internal_url(self, db_session):
        from app.api.action import _build_issue_response

        self._host_senate_bill(db_session, "HR.22", congress=119)
        issue = self._make_issue_with_bill(db_session, {
            "name": "SAVE Act", "id": "HR.22",
            "url": "https://www.congress.gov/bill/119th-congress/house-bill/22",
            "congress": 119,
        })

        resp = _build_issue_response(issue, db_session)

        assert resp["relatedBills"][0]["internalUrl"] == "/congress/bills/HR.22?congress=119"
        # stored congress.gov URL stays available verbatim as the fact-check fallback
        assert resp["relatedBills"][0]["url"] == (
            "https://www.congress.gov/bill/119th-congress/house-bill/22"
        )

    def test_unhosted_bill_has_no_internal_url(self, db_session):
        from app.api.action import _build_issue_response

        issue = self._make_issue_with_bill(db_session, {
            "name": "Some bill", "id": "S.999",
            "url": "https://www.congress.gov/bill/119th-congress/senate-bill/999",
        })

        resp = _build_issue_response(issue, db_session)

        assert resp["relatedBills"][0]["internalUrl"] is None

    def test_an_earlier_congress_links_to_that_congress_bill(self, db_session):
        """A bill number alone is ambiguous across congresses — an issue
        entry that recorded a different congress than our hosted record
        links to that Congress's bill, never to ours."""
        from app.api.action import _build_issue_response

        self._host_senate_bill(db_session, "HR.3055", congress=119)
        issue = self._make_issue_with_bill(db_session, {
            "name": "Old appropriations act", "id": "HR.3055",
            "url": "https://www.congress.gov/bill/101st-congress/house-bill/3055",
            "congress": 101,
        })

        resp = _build_issue_response(issue, db_session)

        assert resp["relatedBills"][0]["internalUrl"] == "/congress/bills/HR.3055?congress=101"

    def test_a_congress_that_has_not_convened_is_not_linked(self, db_session):
        from app.api.action import _build_issue_response
        from app.pipeline.fetch.congress import expected_current_congress

        issue = self._make_issue_with_bill(db_session, {
            "name": "A bill", "id": "S.1", "url": "https://www.congress.gov/", "congress": expected_current_congress() + 1,
        })
        assert _build_issue_response(issue, db_session)["relatedBills"][0]["internalUrl"] is None

    def test_legacy_entry_without_congress_still_links(self, db_session):
        """Rows stored before the congress field existed match by id alone."""
        from app.api.action import _build_issue_response

        self._host_senate_bill(db_session, "HR.22", congress=119)
        issue = self._make_issue_with_bill(db_session, {
            "name": "SAVE Act", "id": "HR.22",
            "url": "https://www.congress.gov/bill/119th-congress/house-bill/22",
        })

        resp = _build_issue_response(issue, db_session)

        assert resp["relatedBills"][0]["internalUrl"] == "/congress/bills/HR.22?congress=119"

    def test_any_current_congress_bill_links_to_the_sites_bill_page(self, db_session):
        """The bill page shows any bill of the current Congress (its record
        comes from Congress.gov on demand), sponsored by a current member or
        not."""
        from app.api.action import _build_issue_response
        from app.pipeline.fetch.congress import expected_current_congress

        current = expected_current_congress()
        issue = self._make_issue_with_bill(db_session, {
            "name": "A bill", "id": "S.55",
            "url": f"https://www.congress.gov/bill/{current}th-congress/senate-bill/55",
            "congress": current,
        })

        resp = _build_issue_response(issue, db_session)

        assert resp["relatedBills"][0]["internalUrl"] == f"/congress/bills/S.55?congress={current}"


class TestTimelineRoutesUseCanonicalClock:
    """get_open_comments/get_timeline both compute
    "today" via app.time_utils.utcnow — must not silently regress to a
    local-timezone-dependent date.today()/datetime.now() call, which
    could compute a different calendar day/year right at a UTC boundary
    depending on the container's local timezone (2026-07-23 timezone-
    consistency pass)."""

    def test_get_open_comments_runs_against_an_empty_db(self, db_session):
        from fastapi import Response

        from app.api.action import get_open_comments

        result = get_open_comments(Response(), db=db_session)
        assert result == []

    def test_get_timeline_defaults_year_from_the_canonical_clock(self, db_session):
        from datetime import datetime
        from unittest.mock import patch

        from fastapi import Response

        from app.api.action import get_timeline

        with patch("app.api.action.utcnow", return_value=datetime(2026, 3, 15)):
            result = get_timeline(Response(), year=None, db=db_session)
        assert result["year"] == 2026

    def test_election_night_keeps_election_day_on_the_calendar(self, db_session):
        """9 PM ET on election day is already the 4th in UTC."""
        from datetime import date, datetime
        from unittest.mock import patch

        from fastapi import Response

        from app.api.action import get_timeline

        with patch("app.api.action.utcnow", return_value=datetime(2026, 11, 4, 2)), \
                patch("app.api.action.election_today", return_value=date(2026, 11, 3)):
            result = get_timeline(Response(), year=2026, db=db_session)
        assert any(e["date"] == "2026-11-03" for e in result["upcomingEvents"])


class TestSingleIssueEnrichment:
    """The single-issue endpoint backs the /issue/{id} full-story page, which
    is a cold entry point from social posts. It has to return the same
    enrichment the list endpoint does, not a stripped-down version."""

    def _make_issue_with_doc(self, db):
        import json
        from app.models import ExploreDocument

        doc = ExploreDocument(
            doc_type="proposed_rule",
            source="federal_register",
            title="Proposed Rule on Something",
            date="2026-07-20",
            url="https://www.federalregister.gov/d/2026-1",
            comment_url="https://www.regulations.gov/comment/1",
            comments_close_on="2026-12-31",
        )
        db.add(doc)
        db.flush()

        issue = ActionIssue(
            date="2026-07-22", rank=1, title="Issue", summary="s",
            related_explore_ids=json.dumps([doc.id]), is_current=True,
        )
        db.add(issue)
        db.commit()
        return issue, doc

    def test_single_issue_returns_related_explore_docs(self, db_session):
        """Regression: the endpoint used to pass an empty prefetch map, which
        resolved every related explore id to a miss and silently returned no
        documents — so the full-story page could never show them."""
        from fastapi import Response

        from app.api.action import get_action_issue

        issue, doc = self._make_issue_with_doc(db_session)

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert [d["id"] for d in resp["relatedExploreDocs"]] == [doc.id]
        assert resp["relatedExploreDocs"][0]["title"] == "Proposed Rule on Something"
        assert resp["relatedExploreDocs"][0]["commentUrl"] == (
            "https://www.regulations.gov/comment/1"
        )
        assert resp["relatedExploreDocs"][0]["commentsCloseOn"] == "2026-12-31"

    def test_single_issue_matches_the_list_endpoint(self, db_session):
        """Whatever the list endpoint exposes for an issue, the detail endpoint
        must expose too — otherwise the full-story page silently degrades."""
        from fastapi import Response

        from app.api.action import get_action_issue, get_action_issues

        issue, _ = self._make_issue_with_doc(db_session)

        listed = get_action_issues(Response(), date=issue.date, db=db_session, db_visits=db_session)
        single = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert single == listed["issues"][0]


class TestIssueLookupByPublicId:
    """A public id (app/issue_ids.py) replaced the raw autoincrement id as
    the identifier shown to readers and published in share links (#issue
    relabeling). Old links pointing at the bare id still have to resolve."""

    def test_looks_up_by_public_id(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(date="2026-08-19", rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert resp["id"] == issue.id
        assert resp["publicId"] == to_public_id(issue.id)

    def test_falls_back_to_legacy_numeric_id(self, db_session):
        """A Bluesky post from before public_id existed links to the bare
        int id — it has to keep resolving, not 404 a link that's already
        out in the world."""
        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(date="2026-08-19", rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issue(str(issue.id), Response(), db=db_session)

        assert resp["id"] == issue.id

    def test_unknown_identifier_404s(self, db_session):
        from fastapi import HTTPException, Response

        from app.api.action import get_action_issue

        try:
            get_action_issue("iNoSuchIssue", Response(), db=db_session)
            assert False, "expected HTTPException"
        except HTTPException as exc:
            assert exc.status_code == 404

    def test_oversized_numeric_id_404s_instead_of_500ing(self, db_session):
        """A digit string past SQLite's 8-byte INTEGER range (a bot, a
        mistyped URL) used to reach the DB driver and raise OverflowError
        instead of just missing."""
        from fastapi import HTTPException, Response

        from app.api.action import get_action_issue

        try:
            get_action_issue("9" * 40, Response(), db=db_session)
            assert False, "expected HTTPException"
        except HTTPException as exc:
            assert exc.status_code == 404


class TestFirstSurfacedDate:
    """`date` is bumped to today on every pipeline run that re-matches a
    story, whether or not anything changed (action_center.py's
    _apply_matched_issue_update) — so a week-old story that's still trending
    displays today's date as if that's when it happened. `first_surfaced`
    (issue.created_at) is set once at insert and never touched again."""

    def test_first_surfaced_stays_fixed_while_date_advances(self, db_session):
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(
            date="2026-08-15", rank=1, title="Issue", summary="s",
            created_at=datetime(2026, 8, 15, 9, 0, 0),
        )
        db_session.add(issue)
        db_session.commit()

        # Simulate _apply_matched_issue_update re-matching this story to
        # fresh coverage five days later without touching created_at.
        issue.date = "2026-08-20"
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert resp["firstSurfaced"] == "2026-08-15"
        assert resp["date"] == "2026-08-20"

    def test_an_evening_issue_first_surfaces_on_its_eastern_day(self, db_session):
        """Filed at 9:30 PM EDT on the 14th (01:30 UTC on the 15th) under the
        refresh's Eastern date: it read "2026-10-15 · updated 2026-10-14"
        (46 of 551 issues on 2026-10-15). Every surface showing the date
        agrees: the issue, a member's issues, a bill's issues."""
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_action_issue
        from app.api.politicians import _get_active_issues
        from app.services.bill_service import _issues_mentioning

        issue = ActionIssue(
            date="2026-10-14", rank=4, title="House vote", summary="s",
            created_at=datetime(2026, 10, 15, 1, 30),
            related_senators='[{"id": "S000001", "name": "A Senator", "state": "VT", "party": "D", "overallScore": 50}]',
            related_bill_ids='[{"id": "S.2403"}]',
        )
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)
        assert resp["firstSurfaced"] == "2026-10-14" == resp["date"]
        assert [i["firstSurfaced"] for i in _get_active_issues("S000001", db_session)] == ["2026-10-14"]
        assert [i.first_surfaced for i in _issues_mentioning(db_session, "S.2403")] == ["2026-10-14"]


class TestTrendingFlag:
    """is_trending (app/trending.py) needs the whole day's view-count
    spread, so it's only computed by the list endpoint — see
    ActionIssueSchema.is_trending's docstring."""

    def test_issue_with_no_recorded_views_is_not_trending(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues

        issue = ActionIssue(date="2026-08-19", rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issues(
            Response(), date=issue.date, db=db_session, db_visits=db_session,
        )

        assert resp["issues"][0]["isTrending"] is False

    def test_issue_clearing_the_traction_bar_is_flagged_trending(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues
        from app.models import IssueView
        from app.time_utils import utcnow

        today = utcnow().date().isoformat()
        hot = ActionIssue(date=today, rank=1, title="Hot issue", summary="s")
        quiet = ActionIssue(date=today, rank=2, title="Quiet issue", summary="s")
        db_session.add_all([hot, quiet])
        db_session.commit()

        db_session.add(IssueView(date=today, issue_public_id=to_public_id(hot.id), count=100))
        db_session.add(IssueView(date=today, issue_public_id=to_public_id(quiet.id), count=1))
        db_session.commit()

        resp = get_action_issues(
            Response(), date=today, db=db_session, db_visits=db_session,
        )

        by_title = {i["title"]: i["isTrending"] for i in resp["issues"]}
        assert by_title == {"Hot issue": True, "Quiet issue": False}

    def test_single_issue_endpoint_never_flags_trending(self, db_session):
        """get_action_issue has no peer issues to judge against — always
        False rather than a misleading answer computed from nothing."""
        from fastapi import Response

        from app.api.action import get_action_issue
        from app.models import IssueView
        from app.time_utils import utcnow

        today = utcnow().date().isoformat()
        issue = ActionIssue(date=today, rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()
        db_session.add(IssueView(date=today, issue_public_id=to_public_id(issue.id), count=1000))
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert resp["isTrending"] is False

    def test_visits_db_failure_degrades_to_no_trending_instead_of_500ing(self, db_session):
        """/action/issues is one of the most-hit routes on the site;
        get_visits_db has no error handling of its own (its docstring says
        it's built for low-stakes admin endpoints) — a locked or briefly
        unavailable visits DB must not take down issue listing over a
        badge (2026-07 incident: exactly this kind of lock contention has
        happened to this same database before, under track_visit's own
        write load)."""
        from unittest.mock import MagicMock

        from fastapi import Response
        from sqlalchemy.exc import OperationalError

        from app.api.action import get_action_issues

        issue = ActionIssue(date="2026-08-19", rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()

        broken_visits_db = MagicMock()
        broken_visits_db.query.side_effect = OperationalError("stmt", {}, Exception("database is locked"))

        resp = get_action_issues(
            Response(), date=issue.date, db=db_session, db_visits=broken_visits_db,
        )

        assert resp["issues"][0]["isTrending"] is False


class TestNewFactsField:
    """new_facts (app/fact_diff.py) through the real endpoint — the model/
    pipeline-level snapshot behavior is covered in test_action_center.py's
    TestApplyMatchedIssueUpdate; this pins the read side."""

    def test_never_updated_issue_has_no_new_facts(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(
            date="2026-08-19", rank=1, title="Issue", summary="s",
            facts=json.dumps(["Only fact."]),
        )
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert resp["newFacts"] == []

    def test_updated_issue_reports_the_stored_new_facts(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(
            date="2026-08-19", rank=1, title="Issue", summary="s",
            facts=json.dumps(["Old fact.", "Brand new fact."]),
            previous_facts=json.dumps(["Old fact."]),
            new_facts=json.dumps(["Brand new fact."]),
        )
        db_session.add(issue)
        db_session.commit()

        resp = get_action_issue(to_public_id(issue.id), Response(), db=db_session)

        assert resp["newFacts"] == ["Brand new fact."]
        assert resp["facts"] == ["Old fact.", "Brand new fact."]

    def test_reading_issues_never_loads_the_embedding_model(self, db_session):
        """A GET must never load a model (AGENTS.md "Read path must stay
        lightweight"). It did: the "new" diff ran the similarity model per
        issue on every /api/action/issues request. Now it is stored when
        the facts are written; a row not yet backfilled reads as nothing
        new rather than being diffed here."""
        from fastapi import Response

        from app.api.action import get_action_issue, get_action_issues, get_recent_action_issues

        for public, new in (("Backfilled", json.dumps(["New."])), ("Not yet backfilled", None)):
            db_session.add(ActionIssue(
                date="2026-08-19", rank=1 if new else 2, title=public, summary="s", is_current=True,
                facts=json.dumps(["Old.", "New."]), previous_facts=json.dumps(["Old."]), new_facts=new,
            ))
        db_session.commit()
        issue_id = db_session.query(ActionIssue).filter_by(title="Not yet backfilled").one().id

        with patch("app.pipeline.vector_store.get_similarity_model",
                   side_effect=AssertionError("model loaded on a read")):
            listed = get_action_issues(Response(), date=None, db=db_session, db_visits=db_session)
            recent = get_recent_action_issues(Response(), limit=10, db=db_session)
            single = get_action_issue(to_public_id(issue_id), Response(), db=db_session)

        by_title = {i["title"]: i["newFacts"] for i in listed["issues"]}
        assert by_title == {"Backfilled": ["New."], "Not yet backfilled": []}
        assert {i["title"]: i["newFacts"] for i in recent["issues"]} == by_title
        assert single["newFacts"] == []


class TestCacheHeaderMatchesNginx:
    """The browser's own HTTP cache honors Cache-Control independently of
    nginx's proxy_cache — a mismatch between the two just relocates the
    staleness window rather than closing it (2026-08 incident: a browser
    holding a response cached before a deploy added a field crashed the
    whole Action Center). This doesn't read nginx/civitas.conf — it just
    pins that this endpoint's own number is the deliberately-short one, so
    a future change to one side without the other is at least a failing
    test, not a silent drift back to five minutes."""

    def test_issues_list_cache_header_is_short(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues

        resp = Response()
        get_action_issues(resp, date=None, db=db_session, db_visits=db_session)

        assert resp.headers["Cache-Control"] == "public, max-age=30"

    def test_single_issue_cache_header_is_short(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issue

        issue = ActionIssue(date="2026-08-21", rank=1, title="Issue", summary="s")
        db_session.add(issue)
        db_session.commit()

        resp = Response()
        get_action_issue(to_public_id(issue.id), resp, db=db_session)

        assert resp.headers["Cache-Control"] == "public, max-age=30"


class TestRecentActionIssues:
    """The homepage's "record index" used to call the same is_current-
    filtered query the Action Center page uses, so an issue vanished from
    the homepage's own "recent record" the instant it retired (2026-08-22
    report: "we're saying we're collecting a record but records seem to
    disappear"). This endpoint deliberately ignores is_current.

    Which rows are near-identical duplicates is decided by the hourly
    refresh (action_center.mark_recent_duplicates, covered in
    test_action_center.py); this read path only filters on it, and must
    never load a model.
    """

    @pytest.fixture(autouse=True)
    def _no_model_on_the_read_path(self):
        def refuse(*a, **k):
            raise AssertionError("the recent-issues GET loaded an embedding model")

        with patch("app.pipeline.vector_store.get_similarity_model", side_effect=refuse), \
                patch("app.pipeline.vector_store.get_embedding_model", side_effect=refuse):
            yield

    def test_leaves_out_rows_marked_duplicates(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        kept = _make_issue("2026-08-21", 1, "Beef import tariffs", is_current=True)
        db_session.add(kept)
        db_session.flush()
        copy = _make_issue("2026-08-21", 2, "Beef import tariff", is_current=False)
        copy.duplicate_of_id = kept.id
        db_session.add(copy)
        db_session.add(_make_issue("2026-08-20", 1, "Something else", is_current=False))
        db_session.commit()

        result = get_recent_action_issues(Response(), limit=10, db=db_session)

        assert [i["title"] for i in result["issues"]] == ["Beef import tariffs", "Something else"]

    def test_shows_one_issue_per_monitor(self, db_session):
        """Two developments of one monitored story (a statement, then a
        letter) are separate events, not duplicates, but the record lists the
        newer only; the monitor is linked by the issue or by an update that
        quotes its title. Issues of no monitor all stay."""
        monitor = NationalMonitor(slug="diesel-deal", title="Russian diesel deal", status=MonitorStatus.ACTIVE)
        db_session.add(monitor)
        db_session.flush()
        letter = _make_issue("2026-10-15", 1, "Senators send letter on diesel deal", is_current=True)
        letter.related_monitor_slugs = json.dumps(["diesel-deal"])
        statement = _make_issue("2026-10-12", 1, "Senators issue statement on diesel deal", is_current=False)
        db_session.add_all([
            letter, statement,
            _make_issue("2026-10-14", 1, "Unrelated story", is_current=False),
            _make_issue("2026-10-11", 1, "Another unrelated story", is_current=False),
            MonitorUpdate(monitor_id=monitor.id, date="2026-10-12", summary="s", source_url="u",
                          article_title="Senators issue statement on diesel deal"),
        ])
        db_session.commit()

        result = get_recent_action_issues(Response(), limit=10, db=db_session)
        assert [i["title"] for i in result["issues"]] == [
            "Senators send letter on diesel deal", "Unrelated story", "Another unrelated story",
        ]

    def test_leaves_out_drafts_retired_unconfirmed(self, db_session):
        """A developing draft taken off the Action Center never had news
        coverage behind it: two month-old vote drafts led the record on
        2026-10-15. A retired confirmed story stays, and so does a live
        draft, which says on its face that it is developing."""
        retired = _make_issue("2026-10-14", 4, "House vote on S 2403: Passed, 401-14", is_current=False)
        retired.status = ActionIssueStatus.DEVELOPING
        retired.retired_reason = "unconfirmed"
        live = _make_issue("2026-10-14", 5, "Senate vote on H.R. 1: Passed, 60-40", is_current=True)
        live.status = ActionIssueStatus.DEVELOPING
        db_session.add_all([
            retired, live, _make_issue("2026-10-13", 1, "Retired confirmed story", is_current=False),
        ])
        db_session.commit()

        result = get_recent_action_issues(Response(), limit=10, db=db_session)
        assert [i["title"] for i in result["issues"]] == ["Senate vote on H.R. 1: Passed, 60-40", "Retired confirmed story"]
        assert result["issues"][0]["isCurrent"] is True and result["issues"][1]["isCurrent"] is False

        # Its own page still opens, and says it is no longer current.
        page = get_action_issue(str(retired.id), Response(), db=db_session)
        assert page["status"] == "developing" and page["isCurrent"] is False and page["coveredBy"] is None
        assert page["retiredReason"] == "unconfirmed"
        assert result["issues"][0]["retiredReason"] is None

    def test_ordered_by_date_then_rank_newest_first(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        # "Older day" is retired (is_current=False): listing it at all is the
        # 2026-08-22 fix — the homepage record keeps retired issues.
        db_session.add(_make_issue("2026-08-20", 1, "Older day", is_current=False))
        db_session.add(_make_issue("2026-08-21", 2, "Newer day, rank 2", is_current=True))
        db_session.add(_make_issue("2026-08-21", 1, "Newer day, rank 1", is_current=True))
        db_session.commit()

        resp = Response()
        result = get_recent_action_issues(resp, limit=10, db=db_session)

        assert [i["title"] for i in result["issues"]] == [
            "Newer day, rank 1", "Newer day, rank 2", "Older day",
        ]

    def test_respects_the_limit(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        for i in range(5):
            db_session.add(_make_issue("2026-08-21", i + 1, f"Issue {i}", is_current=True))
        db_session.commit()

        resp = Response()
        result = get_recent_action_issues(resp, limit=2, db=db_session)

        assert len(result["issues"]) == 2

    def test_cache_header_matches_the_rest_of_the_endpoint_family(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        resp = Response()
        get_recent_action_issues(resp, limit=10, db=db_session)

        assert resp.headers["Cache-Control"] == "public, max-age=30"

    def test_recent_route_is_declared_before_the_catch_all_issue_id_route(self):
        # FastAPI matches path routes in declaration order — /issues/{issue_id}
        # would swallow "recent" as a path parameter if it were declared first.
        from app.api.action import router

        paths = [r.path for r in router.routes if getattr(r, "path", None) in (
            "/action/issues/recent", "/action/issues/{issue_id}",
        )]
        assert paths == ["/action/issues/recent", "/action/issues/{issue_id}"]


def test_a_developing_issue_names_what_it_was_drafted_from(db_session):
    """The page's disclosure words the source ("a Federal Register rule",
    "the state's own election-night count") instead of calling every
    developing issue a vote record."""
    from app.api.action import _build_issue_response
    from app.models import ActionIssue

    issue = ActionIssue(date="2026-11-04", rank=999, title="t", status="developing", source_type="election_results")
    db_session.add(issue)
    db_session.flush()
    resp = _build_issue_response(issue, db_session)
    assert resp["status"] == "developing" and resp["sourceType"] == "election_results"


class TestElectionNightPager:
    """A seat flip is restamped with the Eastern date on every five-minute
    count sync, so past midnight it carries a day no confirmed issue has
    reached yet. The pager must not offer that day as a view of its own."""

    def _seed(self, db_session):
        confirmed = ActionIssue(date="2026-11-03", rank=1, title="Polls close across the East", is_current=True,
                                source_type="rss")
        flip = ActionIssue(date="2026-11-04", rank=999, title="Republican leads Georgia's 2nd", is_current=True,
                           source_type="election_results", status=ActionIssueStatus.DEVELOPING)
        db_session.add_all([confirmed, flip])
        db_session.commit()

    def test_the_landing_day_is_the_newest_day_the_pager_offers(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues

        self._seed(db_session)
        resp = get_action_issues(Response(), date=None, db=db_session, db_visits=db_session)
        assert resp["date"] == "2026-11-03"
        assert resp["availableDates"][0] == "2026-11-03"
        assert {i["title"] for i in resp["issues"]} == {"Polls close across the East", "Republican leads Georgia's 2nd"}

    def test_asking_for_the_newest_day_by_date_shows_the_same_view(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues

        self._seed(db_session)
        by_date = get_action_issues(Response(), date="2026-11-03", db=db_session, db_visits=db_session)
        assert {i["title"] for i in by_date["issues"]} == {"Polls close across the East", "Republican leads Georgia's 2nd"}


class TestPagerAroundAnOlderDay:
    def test_an_older_deep_link_pages_to_its_neighbours(self, db_session):
        """The timeline's year-in-review links open a day older than the 14
        newest: the pager still lists it and the days either side."""
        from datetime import date, timedelta

        from fastapi import Response

        from app.api.action import get_action_issues

        days = [(date(2026, 10, 1) + timedelta(days=i)).isoformat() for i in range(20)]
        for i, d in enumerate(days):
            db_session.add(ActionIssue(date=d, rank=1, title=f"Issue {i}", is_current=(d == days[-1])))
        db_session.commit()

        resp = get_action_issues(Response(), date="2026-10-02", db=db_session, db_visits=db_session)
        dates = resp["availableDates"]
        assert resp["date"] == "2026-10-02"
        i = dates.index("2026-10-02")
        assert dates[i + 1] == "2026-10-01" and dates[i - 1] == "2026-10-03"
        assert dates[0] == days[-1]


class TestEmptyDayPager:
    def test_a_day_with_no_issues_left_still_pages_to_its_neighbours(self, db_session):
        """A re-matched issue is restamped to the day that matched it, so a
        day can end up with no rows; the timeline still links to it."""
        from fastapi import Response

        from app.api.action import get_action_issues

        db_session.add(ActionIssue(date="2026-10-01", rank=1, title="Old", is_current=False))
        db_session.add(ActionIssue(date="2026-10-03", rank=1, title="Moved on", is_current=True))
        db_session.commit()
        resp = get_action_issues(Response(), date="2026-10-02", db=db_session, db_visits=db_session)
        assert resp["issues"] == []
        # Its neighbours, not the empty day itself: the timeline offers
        # every listed day as one to open.
        assert resp["availableDates"] == ["2026-10-03", "2026-10-01"]

    def test_a_malformed_date_is_not_offered_as_a_day(self, db_session):
        from fastapi import Response

        from app.api.action import get_action_issues

        for bad in ("not-a-day", "2026-1-2", "2026-02-30", "2026-09-26\n"):
            resp = get_action_issues(Response(), date=bad, db=db_session, db_visits=db_session)
            assert resp == {"date": bad, "issues": [], "availableDates": [], "generatedAt": None, "checkedAt": None}, bad


class TestRecentFeedAndSeatFlips:
    """The refresh's duplicate pass reads every seat flip in a state as one
    story (their titles differ only by the district, their source is the
    state's results page); the homepage keeps each race's own."""

    def test_a_flip_is_never_hidden_behind_another_races_flip(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        ga2 = ActionIssue(date="2026-11-04", rank=999, title="Republican leads Georgia's 2nd", is_current=True,
                          source_type="election_results")
        db_session.add(ga2)
        db_session.flush()
        ga6 = ActionIssue(date="2026-11-04", rank=999, title="Republican leads Georgia's 6th", is_current=True,
                          source_type="election_results", duplicate_of_id=ga2.id)
        news = ActionIssue(date="2026-11-04", rank=1, title="Republican flips Georgia's 2nd", is_current=True,
                           source_type="rss")
        db_session.add_all([ga6, news])
        db_session.flush()
        copy = ActionIssue(date="2026-11-04", rank=2, title="Copy of the news story", is_current=True,
                           source_type="rss", duplicate_of_id=news.id)
        db_session.add(copy)
        db_session.commit()

        titles = {i["title"] for i in (get_recent_action_issues(Response(), limit=10, db=db_session))["issues"]}
        assert "Republican leads Georgia's 6th" in titles
        assert "Copy of the news story" not in titles

    def test_a_flip_still_gives_way_to_a_news_story_of_the_same_flip(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues

        news = ActionIssue(date="2026-11-04", rank=1, title="Republican flips Georgia's 2nd", is_current=True,
                           source_type="rss")
        db_session.add(news)
        db_session.flush()
        db_session.add(ActionIssue(date="2026-11-04", rank=999, title="Republican leads Georgia's 2nd",
                                   is_current=True, source_type="election_results", duplicate_of_id=news.id))
        db_session.commit()

        titles = {i["title"] for i in (get_recent_action_issues(Response(), limit=10, db=db_session))["issues"]}
        assert titles == {"Republican flips Georgia's 2nd"}


class TestCountIssuePayload:
    def test_a_count_issue_says_when_its_figures_were_read_and_whether_official(self, db_session):
        from datetime import datetime

        from app.api.action import _build_issue_response

        issue = ActionIssue(date="2026-11-04", rank=999, title="Republican leads", is_current=True,
                            source_type="election_results", status=ActionIssueStatus.DEVELOPING,
                            count_as_of=datetime(2026, 11, 4, 2, 44), count_official=True)
        news = ActionIssue(date="2026-11-04", rank=1, title="News", is_current=True)
        db_session.add_all([issue, news])
        db_session.commit()

        data = _build_issue_response(issue, db_session)
        assert data["countAsOf"] == "2026-11-04T02:44:00Z"
        assert data["countOfficial"] is True
        other = _build_issue_response(news, db_session)
        assert other["countAsOf"] is None and other["countOfficial"] is None


def test_timeline_refuses_a_year_it_cannot_build_dates_for(db_session):
    # year=0 reached date(0, 10, 1) and answered 500; out-of-range input is a 422.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import action
    from app.database import get_db

    app = FastAPI()
    app.include_router(action.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)
    assert client.get("/api/action/timeline?year=0").status_code == 422
    assert client.get("/api/action/timeline?year=2026").status_code == 200


class TestIssuesListPagerFields:
    """The day pager and the "Updated" line read these off the list
    endpoint (2026-09 Action Center redesign)."""

    def test_an_empty_day_still_lists_the_days_to_page_back_to(self, db_session):
        # A reader who opens a day whose issues were cleaned up needs the
        # pager's way back, not a dead end.
        from fastapi import Response

        from app.api.action import get_action_issues

        db_session.add(ActionIssue(date="2026-09-28", rank=1, title="Kept", summary="s"))
        db_session.commit()

        resp = get_action_issues(
            Response(), date="2026-06-01", db=db_session, db_visits=db_session,
        )

        assert resp["issues"] == []
        assert resp["availableDates"] == ["2026-09-28"]

    def test_generated_at_is_the_latest_run_that_wrote_issues(self, db_session):
        # An aborted run (feeds down) still writes a metrics row; "Updated"
        # must not read as fresh over issues it didn't touch.
        import json
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_action_issues
        from app.models import ApiCache

        def run(key, at, **counts):
            return ApiCache(tier="action-metrics", cache_key=key,
                            data_json=json.dumps({"counts": counts}), cached_at=at)

        db_session.add(ActionIssue(date="2026-09-29", rank=1, title="Live", summary="s", is_current=True))
        db_session.add_all([
            run("a", datetime(2026, 9, 29, 12, 15), issues_new_topic=2),
            run("b", datetime(2026, 9, 29, 13, 15), issues_matched_existing=3),
            run("c", datetime(2026, 9, 29, 14, 15), articles_fetched=0),  # aborted
            ApiCache(tier="other", cache_key="d", data_json="{}", cached_at=datetime(2026, 9, 29, 15, 0)),
        ])
        db_session.commit()

        live = get_action_issues(Response(), date=None, db=db_session, db_visits=db_session)
        past = get_action_issues(Response(), date="2026-09-29", db=db_session, db_visits=db_session)

        assert live["generatedAt"] == "2026-09-29T13:15:00Z"
        assert past["generatedAt"] is None
        assert past["checkedAt"] is None

    def test_checked_at_is_the_latest_run_that_read_the_news(self, db_session):
        # 2026-10-15: hourly runs that found nothing to publish left the page
        # reading "Updated 4:17 AM" all afternoon. The last check is shown
        # as such; a run with the feeds down (no articles) is not a check.
        def run(key, at, **counts):
            return ApiCache(tier="action-metrics", cache_key=key,
                            data_json=json.dumps({"counts": counts}), cached_at=at)

        db_session.add(ActionIssue(date="2026-09-29", rank=1, title="Live", summary="s", is_current=True))
        db_session.add_all([
            run("a", datetime(2026, 9, 29, 4, 17), articles_fetched=90, issues_new_topic=1),
            run("b", datetime(2026, 9, 29, 15, 17), articles_fetched=95, clusters_without_claims=6),
            run("c", datetime(2026, 9, 29, 16, 17), refresh_aborted_no_articles=1),
        ])
        db_session.commit()

        live = get_action_issues(Response(), date=None, db=db_session, db_visits=db_session)
        assert live["checkedAt"] == "2026-09-29T15:17:00Z"
        assert live["generatedAt"] == "2026-09-29T04:17:00Z"

    def test_no_recent_run_wrote_issues_omits_generated_at(self, db_session):
        import json
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_action_issues
        from app.models import ApiCache

        db_session.add(ActionIssue(date="2026-09-29", rank=1, title="Live", summary="s", is_current=True))
        db_session.add(ApiCache(tier="action-metrics", cache_key="x",
                                data_json=json.dumps({"counts": {"articles_fetched": 0}}),
                                cached_at=datetime(2026, 9, 29, 14, 15)))
        db_session.commit()

        live = get_action_issues(Response(), date=None, db=db_session, db_visits=db_session)
        assert live["generatedAt"] is None


def test_every_kept_day_is_openable_whatever_day_is_shown(db_session):
    """The Archive offers a listed day to open; capped at the newest 14, an
    older day was openable only while Today showed a day beside it."""
    from datetime import date, timedelta

    from fastapi import Response

    from app.api.action import get_action_issues

    days = [(date(2026, 9, 1) + timedelta(days=i)).isoformat() for i in range(20)]
    for d in days:
        db_session.add(ActionIssue(date=d, rank=1, title=f"t{d}", summary="s", is_current=True))
    db_session.commit()
    for shown in (None, days[10], days[0]):
        resp = get_action_issues(Response(), date=shown, db=db_session, db_visits=db_session)
        assert resp["availableDates"] == sorted(days, reverse=True), shown



class TestRelatedMembersAreCurrent:
    """An issue's related_senators blob is written once, when the issue is
    built; issues stay readable for good. Its stored score was served as
    is, so an archived issue showed each member's score from that day,
    beside a link to a scorecard showing another (195 of 203 entries
    differed, 2026-10-09)."""

    def _issue(self, db_session, member_id="sen-a"):
        from app.models import Senator
        db_session.add(Senator(
            id="sen-a", name="Pat Doe", state="IA", party="R", is_current=True,
            score_funding_independence=80.0, score_constituent_alignment=67.0,
            score_legislative_effectiveness=41.0,
        ))
        issue = ActionIssue(
            date="2026-06-29", rank=1, title="Archived story", is_current=False,
            related_senators=json.dumps([{
                "id": member_id, "name": "Pat Doe", "state": "IA", "party": "R",
                "overall_score": 46.2, "chamber": "senate",
            }]),
        )
        db_session.add(issue)
        db_session.commit()
        return issue

    def test_single_issue_reads_the_members_score_now(self, db_session):
        from app.api.action import _build_issue_response
        data = _build_issue_response(self._issue(db_session), db_session)
        assert data["relatedSenators"][0]["overallScore"] == 62.45

    def test_recent_list_reads_it_too(self, db_session):
        from fastapi import Response

        from app.api.action import get_recent_action_issues
        self._issue(db_session)
        result = get_recent_action_issues(Response(), limit=10, db=db_session)
        assert result["issues"][0]["relatedSenators"][0]["overallScore"] == 62.45

    def test_a_member_no_longer_held_keeps_the_stored_entry(self, db_session):
        from app.api.action import _build_issue_response
        data = _build_issue_response(self._issue(db_session, member_id="gone"), db_session)
        assert data["relatedSenators"][0]["overallScore"] == 46.2


class TestTimelineRepeatLeads:
    """A story that led two days running is one entry, on the day it first
    led. The writer applies that to new days only; rows from before it
    listed one story twice in a row (two pairs in 2026-10)."""

    def test_a_repeated_lead_is_listed_once_on_its_first_day(self, db_session):
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_timeline
        from app.models import TimelineEntry
        for day, url in (("2026-10-01", "https://a.example/1"), ("2026-10-02", "https://a.example/1"),
                         ("2026-10-03", "https://b.example/2"), ("2026-10-04", "https://a.example/1")):
            db_session.add(TimelineEntry(date=day, title=url, summary="s", policy_areas="[]", source_url=url))
        db_session.commit()
        with patch("app.api.action.utcnow", return_value=datetime(2026, 10, 9, 15)):
            result = get_timeline(Response(), year=2026, db=db_session)
        days = sorted(e["date"] for m in result["months"] for e in m["entries"])
        # The same source again after another day's lead is a new day's lead.
        assert days == ["2026-10-01", "2026-10-03", "2026-10-04"]
        assert result["totalDays"] == 3


def test_without_repeat_leads_keeps_either_order():
    from types import SimpleNamespace

    from app.timeline_entries import without_repeat_leads
    rows = [SimpleNamespace(date=d, source_url=u) for d, u in
            (("2026-10-01", "x"), ("2026-10-02", "x"), ("2026-10-03", None), ("2026-10-04", None))]
    assert [r.date for r in without_repeat_leads(rows)] == ["2026-10-01", "2026-10-03", "2026-10-04"]
    assert [r.date for r in without_repeat_leads(rows[::-1])] == ["2026-10-04", "2026-10-03", "2026-10-01"]


def test_ongoing_lists_monitors_closed_in_the_last_sixty_days(db_session, freeze_utcnow):
    """The Ongoing tab was often one stale card; it also lists what closed
    recently, with the day each closed."""
    freeze_utcnow(datetime(2026, 10, 10, 12))
    for slug, status, updated in (
        ("watching-one", MonitorStatus.WATCHING, datetime(2026, 10, 8, 16)),
        ("closed-recently", MonitorStatus.CLOSED, datetime(2026, 9, 1, 16)),
        ("closed-long-ago", MonitorStatus.CLOSED, datetime(2026, 7, 1, 16)),
    ):
        db_session.add(NationalMonitor(slug=slug, title=slug, status=status, created_at=datetime(2026, 5, 1),
                                       updated_at=updated, last_article_date="2026-08-01"))
    db_session.commit()

    body = list_monitors(Response(), db_session)

    assert [m["slug"] for m in body["monitors"]] == ["watching-one"]
    assert [(m["slug"], m["closedOn"]) for m in body["recentlyClosed"]] == [("closed-recently", "2026-09-01")]
    assert body["monitors"][0]["closedOn"] is None


def test_a_monitors_box_quotes_its_newest_update_only_with_the_outlet_it_is_from(db_session, freeze_utcnow):
    """The newest update's text is quoted, credited to the outlet the issue
    quoted it from (not the update's first source); an update no claim-layer
    issue wrote names its headline and quotes nothing."""
    freeze_utcnow(datetime(2026, 10, 10, 12))
    quoted = NationalMonitor(slug="quoted", title="Quoted", status=MonitorStatus.ACTIVE,
                             created_at=datetime(2026, 9, 1), updated_at=datetime(2026, 10, 9))
    legacy = NationalMonitor(slug="legacy", title="Legacy", status=MonitorStatus.ACTIVE,
                             created_at=datetime(2026, 9, 1), updated_at=datetime(2026, 10, 8))
    db_session.add_all([quoted, legacy])
    db_session.flush()
    db_session.add_all([
        ActionIssue(date="2026-10-09", rank=1, title="Senate votes on the bill",
                    summary="The Senate voted 51-49 on the bill.", summary_source="Outlet B",
                    summary_source_url="https://b.example/story"),
        MonitorUpdate(monitor_id=quoted.id, date="2026-10-01", summary="Older.", source_url="https://a.example/1",
                      source_name="Outlet A", article_title="Older"),
        MonitorUpdate(monitor_id=quoted.id, date="2026-10-09", summary="The Senate voted 51-49 on the bill.",
                      source_url="https://a.example/2", source_name="Outlet A",
                      article_title="Senate votes on the bill"),
        MonitorUpdate(monitor_id=legacy.id, date="2026-09-20", summary="A model-written summary.",
                      source_url="https://c.example/3", source_name="Outlet C", article_title="A headline"),
    ])
    db_session.commit()

    body = list_monitors(Response(), db_session)
    latest = {m["slug"]: m["latest"] for m in body["monitors"]}

    assert latest["quoted"] == {"date": "2026-10-09", "text": "The Senate voted 51-49 on the bill.",
                                "source": "Outlet B", "sourceUrl": "https://b.example/story",
                                "headline": "Senate votes on the bill"}
    assert latest["legacy"] == {"date": "2026-09-20", "text": None, "source": "Outlet C",
                                "sourceUrl": "https://c.example/3", "headline": "A headline"}


def test_an_issue_names_its_monitors_by_stored_title(db_session):
    """Pages printed the slug back out as a name, losing apostrophes and
    capitals; a slug whose monitor was merged away linked nowhere."""
    db_session.add(NationalMonitor(slug="senator-talks-trumps-deal", title="Senator talks Trump's deal",
                                   description="d", status=MonitorStatus.ACTIVE))
    issue = ActionIssue(date="2026-10-14", rank=1, title="T", summary="S", is_current=True,
                        related_monitor_slugs=json.dumps(["senator-talks-trumps-deal", "merged-away"]))
    db_session.add(issue)
    db_session.commit()

    body = _build_issue_response(issue, db_session)

    assert body["relatedMonitors"] == [{"slug": "senator-talks-trumps-deal", "title": "Senator talks Trump's deal"}]


def test_headline_outlet_is_the_newsroom_whose_headline_titles_the_issue(db_session):
    """The issue page credits the headline to its newsroom: the stored feed
    article carrying it, else a news issue's first outlet; never an outlet
    for a drafted issue's template around a record."""
    from app.api.action import headline_outlets
    from app.models import FeedArticle

    urls = json.dumps(["https://a.example/1", "https://b.example/2"])
    news = ActionIssue(date="2026-10-20", rank=1, title="A headline", source_names=json.dumps(["A", "B"]),
                       source_urls=urls)
    pruned = ActionIssue(date="2026-10-20", rank=2, title="Pruned", source_names=json.dumps(["A", "B"]),
                         source_urls=urls)
    drafted = ActionIssue(date="2026-10-20", rank=3, title="The Senate passed S. 1",
                          source_names=json.dumps(["A"]), source_urls=urls, source_type="senate_roll_call_vote")
    db_session.add_all([news, pruned, drafted])
    db_session.add(FeedArticle(url="https://b.example/2", source_name="B", text="", title="A headline",
                               embedding=b"", model="m"))
    db_session.commit()
    got = headline_outlets(db_session, [news, pruned, drafted])
    assert got == {news.id: "B", pruned.id: "A", drafted.id: None}


class TestTimelineAcrossNewYear:
    """On January 1 the Archive's default year changes; the year just ended
    has to stay whole and reachable."""

    def _timeline(self, db, year):
        from datetime import datetime

        from fastapi import Response

        from app.api.action import get_timeline
        with patch("app.api.action.utcnow", return_value=datetime(2027, 1, 5, 12)):
            return get_timeline(Response(), year=year, db=db)

    def _seed(self, db):
        from datetime import datetime

        from app.models import MonthSummary, NationalMonitor, TimelineEntry, WeekSummary, YearSummary
        for day in ("2026-04-27", "2026-12-29", "2027-01-02", "2027-01-04"):
            db.add(TimelineEntry(date=day, title=day, summary="s", policy_areas="[]", source_url=f"https://a.example/{day}"))
        db.add(MonthSummary(year=2026, month=12, summary="December."))
        db.add(WeekSummary(year=2026, week_num=53, start_date="2026-12-28", end_date="2027-01-03", summary="New Year week."))
        db.add(YearSummary(year=2026, summary="The year."))
        for slug, opened, last in (("ended", datetime(2026, 6, 1), "2026-07-01"),
                                   ("carried-over", datetime(2026, 6, 1), "2027-01-04"),
                                   ("new", datetime(2027, 1, 2), "2027-01-04")):
            db.add(NationalMonitor(slug=slug, title=slug, created_at=opened, last_article_date=last))
        db.commit()

    def test_the_year_just_ended_is_offered_and_finished(self, db_session):
        self._seed(db_session)
        out = self._timeline(db_session, 2026)
        assert out["years"] == [2027, 2026]
        assert out["firstDay"] == "2026-04-27"
        assert out["yearSummary"]["summary"] == "The year."
        december = out["months"][0]
        # A finished December: marked current, the page left its summary out.
        assert (december["month"], december["isCurrent"], december["summary"]) == (12, False, "December.")
        assert {m["slug"] for m in out["monitors"]} == {"ended", "carried-over"}

    def test_the_new_year_keeps_the_week_that_spans_it(self, db_session):
        self._seed(db_session)
        out = self._timeline(db_session, None)
        assert out["year"] == 2027
        weeks = out["months"][0]["weeks"]
        assert [(w["startDate"], w["isCurrent"], w["summary"]) for w in weeks] == [
            ("2027-01-04", True, None), ("2026-12-28", False, "New Year week."),
        ]
        assert {m["slug"] for m in out["monitors"]} == {"carried-over", "new"}

    def test_a_year_whose_summary_was_refused_has_none(self, db_session):
        from app.models import YearSummary
        db_session.add(YearSummary(year=2026, summary=""))
        db_session.commit()
        out = self._timeline(db_session, 2026)
        assert out["yearSummary"] is None
        assert out["years"] == [2027]
