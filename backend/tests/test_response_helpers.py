"""Tests for response_helpers.py: cached_json and score_history_json, shared by
the API's routers."""

import json

from app.api.response_helpers import cached_json, score_history_json
from app.models import ScoreSnapshot


def test_cached_json_sets_cache_control_header():
    resp = cached_json({"ok": True}, max_age=60)
    assert resp.headers["cache-control"] == "public, max-age=60, stale-while-revalidate=60"
    assert json.loads(resp.body) == {"ok": True}


def test_score_history_json_filters_by_entity_and_serves_only_the_figures(db_session):
    """The scores a snapshot once held stay in the database and out of the
    response."""
    db_session.add(ScoreSnapshot(
        entity_type="senator", entity_id="S001", date="2026-07-01", overall_score=71.234, score_1=60,
        algorithm_version="v5.12", facts=json.dumps({"breakRate": 0.1}),
    ))
    db_session.add(ScoreSnapshot(entity_type="representative", entity_id="S001", date="2026-07-01"))
    db_session.commit()

    [snap] = json.loads(score_history_json(db_session, "senator", "S001").body)["snapshots"]

    assert snap == {"date": "2026-07-01", "algorithmVersion": "v5.12", "facts": {"breakRate": 0.1}}
