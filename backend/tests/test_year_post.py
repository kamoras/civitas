"""The year's post (app/year_post.py): once, before the year ends, in the year
page's own words, and only when the page shows them."""

from datetime import datetime, timedelta

import pytest

from app import broadcast, year_post
from app.models import BroadcastPost
from app.pipeline.analyze.bluesky_utils import BSKY_MAX_CHARS

_URL = "https://civitas-research.org/year/{}"


def _review(year):
    return {"title": f"US politics in {year}", "status": f"The year so far, through December 15, {year}.",
            "sentence": "Congress took 1,723 record votes and 1,100 bills became law. The president signed 173 "
                        "executive orders. The Supreme Court issued 174 opinions."}


@pytest.fixture
def setup(monkeypatch, bluesky_configured, link_cards):
    monkeypatch.setattr(broadcast, "_windows_cache", [(10, 21)])
    monkeypatch.setattr(year_post, "year_review", lambda db, year: _review(year))
    shown = {"page": True, "reads": 0, "slept": []}

    def page_shows(url, sentence):
        shown["reads"] += 1
        return shown["page"] if isinstance(shown["page"], bool) else shown["reads"] >= shown["page"]
    monkeypatch.setattr(year_post, "page_shows", page_shows)
    monkeypatch.setattr(year_post.time, "sleep", shown["slept"].append)
    alerts: list[str] = []
    monkeypatch.setattr(year_post, "send_ops_alert", lambda subject, body, **kw: alerts.append(kw["dedupe_key"]))
    return shown, alerts, bluesky_configured


@pytest.fixture
def at(monkeypatch, freeze_utcnow):
    """Sets the clock, in UTC (Eastern is five hours behind in December)."""
    def set_clock(*when):
        moment = datetime(*when)
        freeze_utcnow(moment)
        monkeypatch.setattr(year_post, "eastern_today", lambda: (moment - timedelta(hours=5)).date())
    return set_clock


@pytest.mark.parametrize("year", [2026, 2031])
def test_posts_once_a_year_in_mid_december(db_session, setup, at, year):
    _, _, sent = setup
    at(year, 12, 14, 23, 30)
    assert year_post.post_year(db_session) == "not due"
    at(year, 12, 15, 15, 12)
    assert year_post.post_year(db_session) == f"posted {year}"
    assert year_post.post_year(db_session) == "already posted"
    text = year_post.post_text(_review(year))
    assert sent == [(text, _URL.format(year))]
    assert len(text) + 1 + len(_URL.format(year)) <= BSKY_MAX_CHARS
    post = db_session.query(BroadcastPost).one()
    assert (post.kind, post.subject) == ("year", f"year:{year}")


def test_waits_for_the_window_and_stops_with_the_year(db_session, setup, at):
    at(2026, 12, 31, 8)  # 3 AM Eastern
    assert year_post.post_year(db_session) == "outside the posting window"
    at(2027, 1, 1, 1)  # still December 31 Eastern
    assert year_post.post_year(db_session) == "posted 2026"
    at(2027, 1, 1, 16)
    assert year_post.post_year(db_session) == "not due"


def test_waits_for_the_page_and_says_so_from_the_second_day(db_session, setup, at):
    shown, alerts, sent = setup
    shown["page"] = False
    at(2026, 12, 15, 16)
    assert year_post.post_year(db_session).startswith("held:")
    assert (alerts, shown["slept"]) == ([], [5, 20])
    at(2026, 12, 16, 16)
    assert year_post.post_year(db_session).startswith("held:")
    assert (alerts, sent) == (["year-post:2026"], [])
    shown["page"] = True
    assert year_post.post_year(db_session) == "posted 2026"


def test_reads_a_page_that_is_behind_again_in_the_same_run(db_session, setup, at):
    """The first read gets the site's last copy and starts the new one."""
    shown, _, sent = setup
    shown["page"] = 2  # right from the second read
    at(2026, 12, 15, 16)
    assert year_post.post_year(db_session) == "posted 2026"
    assert (len(sent), shown["slept"]) == (1, [5])


def test_an_earlier_post_of_the_page_counts(db_session, setup, at):
    db_session.add(BroadcastPost(kind="feature", subject="feature:year-pages", title="t", text="t.",
                                 url=_URL.format(2026), published_at=datetime(2026, 12, 31, 0, 5), bsky_status="sent"))
    db_session.commit()
    at(2027, 1, 1, 1)
    assert year_post.post_year(db_session) == "already posted"
