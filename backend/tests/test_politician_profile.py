"""Pieces of the politician profile response (api/politicians.py)."""

from datetime import datetime

import pytest

from app.api.politicians import _get_active_issues, _scored_on
from app.models import President, ScoreSnapshot


class TestMalformedRelatedOfficials:
    """`ActionIssue.related_senators` / `related_officials` are JSON TEXT
    columns with nothing enforcing the shape of their elements, and
    `_get_active_issues` indexes those elements as dicts.

    Unguarded, a bare string in one row raised AttributeError inside the
    profile query — a 500 on `/api/politicians/{id}`, which is the whole
    profile page for that member, not a missing "active issues" section.
    The sibling readers in bill_service.py had the same shape; this file
    covers the third one (see TestMalformedRelatedBillIds there).
    """

    def _issue(self, db, *, senators=None, officials=None):
        from app.models import ActionIssue
        issue = ActionIssue(
            date="2026-07-01", rank=1, title="Trending", is_current=True,
            related_senators=senators, related_officials=officials,
        )
        db.add(issue)
        db.flush()
        return issue

    @pytest.mark.parametrize(
        "raw",
        # A mixed list holding one WELL-formed matching entry is the next
        # test, not this one — there the issue should still be found.
        ['["sen-warren-ma"]', "[null]", "[123]"],
        ids=["bare-strings", "nulls", "numbers"],
    )
    def test_a_malformed_element_does_not_break_the_lookup(self, db_session, raw):
        self._issue(db_session, senators=raw)

        assert _get_active_issues("sen-warren-ma", db_session) == []

    def test_a_well_formed_entry_beside_a_malformed_one_still_matches(self, db_session):
        self._issue(db_session, senators='["junk", {"id": "sen-warren-ma"}]')

        result = _get_active_issues("sen-warren-ma", db_session)

        assert [r["title"] for r in result] == ["Trending"]

    def test_malformed_related_officials_is_guarded_too(self, db_session):
        self._issue(db_session, senators="[]", officials='["potus"]')

        assert _get_active_issues("potus", db_session) == []


def test_updated_is_the_latest_run(db_session):
    for date, version in (("2026-09-01", "v6.1"), ("2026-10-01", "v6.2")):
        db_session.add(ScoreSnapshot(entity_type="representative", entity_id="a", date=date, algorithm_version=version))
    db_session.add(President(id="p-1", name="P", party="D", number=1, term_start="1900-01-01",
                             updated_at=datetime(2026, 10, 3, 8)))
    db_session.commit()
    assert _scored_on("house", "a", db_session) == {"date": "2026-10-01", "algorithmVersion": "v6.2"}
    assert _scored_on("house", "nobody", db_session) is None
    assert _scored_on("scotus", "a", db_session) is None
    # A president has no snapshots: the date their row was last refreshed.
    assert _scored_on("president", "p-1", db_session) == {"date": "2026-10-03", "algorithmVersion": None}
