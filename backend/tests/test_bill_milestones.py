"""Bill milestone posts: which floor-log lines are milestones, which are
posted, their words, when they may post, and the White House statements."""

from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.models import BroadcastPost, CongressDay
from app.pipeline.analyze import bill_milestones as bm
from app.pipeline.analyze import bluesky_utils
from app.pipeline.congress_activity import _replace_events, sitting_chambers
from app.pipeline.fetch import floor_logs, white_house_bills

FLOOR = Path(__file__).parent / "fixtures" / "floor_logs"


def _store(db, chamber: str, day: str, fixture: str, **row) -> None:
    parse = floor_logs.parse_house_floor if chamber == "house" else floor_logs.parse_senate_floor
    parsed = parse((FLOOR / fixture).read_bytes())
    db.add(CongressDay(chamber=chamber, date=day, in_session=True, source="floor_log",
                       source_url=f"https://floor.example/{fixture}", **row))
    _replace_events(db, chamber, day, "floor_log", parsed["events"])
    db.commit()


def _posts(db) -> list[BroadcastPost]:
    return db.query(BroadcastPost).order_by(BroadcastPost.id).all()


# ── The formulas ────────────────────────────────────────────────

def test_the_house_formulas():
    m = bm.house_milestone("HR.9576", "On passage Passed by the Yeas and Nays: 352 - 72 (Roll no. 309).")
    assert (m.kind, m.amended, m.method, m.yeas, m.nays, m.roll) == ("passed", None, "rollCall", 352, 72, 309)
    m = bm.house_milestone(
        "S.2403", "On motion to suspend the rules and pass the bill Agreed to by the Yeas and Nays: "
                  "(2/3 required): 401 - 14 (Roll no. 314).")
    assert (m.amended, m.roll) == (False, 314)
    m = bm.house_milestone("HR.9327", "On motion to suspend the rules and pass the bill, as amended "
                                      "Agreed to by voice vote.")
    assert (m.amended, m.method) == (True, "voiceVote")
    m = bm.house_milestone("HR.5334", "On motion that the House agree to the Senate amendments Agreed to "
                                      "by the Yeas and Nays: 262 - 159 (Roll no. 308).")
    assert (m.kind, m.roll) == ("concurred", 308)
    # Agreeing with a further amendment sends the bill back: not a milestone.
    assert bm.house_milestone("HR.5334", "On motion that the House agree to the Senate amendment with an "
                                         "amendment Agreed to by voice vote.") is None
    # The motion, not the vote on it; a failed vote; a resolution.
    assert bm.house_milestone("HR.5334", "Mr. McCaul moved that the House agree to the Senate amendments.") is None
    assert bm.house_milestone("HR.1", "On passage Failed by the Yeas and Nays: 200 - 220 (Roll no. 1).") is None
    assert bm.house_milestone("HRES.1543", "On agreeing to the resolution Agreed to without objection.") is None


def test_the_senate_status_lines():
    [m] = bm.senate_milestones("HR.2388", "A bill to take certain Federal land ... -- Passed Senate without "
                                          "amendment by Unanimous Consent.")
    assert (m.kind, m.amended, m.method) == ("passed", False, "unanimousConsent")
    [m] = bm.senate_milestones("S.3257", "A bill ... -- Measure laid before Senate by unanimous consent. -- "
                                         "Passed Senate with an amendment by Unanimous Consent.")
    assert m.amended is True
    [m] = bm.senate_milestones("S.240", "A bill ... -- Senate agreed to the House amendment to S. 240 by "
                                        "Unanimous Consent.")
    assert m.kind == "concurred"
    [m] = bm.senate_milestones("SJRES.9", "A joint resolution ... -- Passed Senate without amendment by "
                                          "Yea-Nay Vote. 52 - 47. Record Vote Number: 301.")
    assert (m.yeas, m.nays, m.roll) == (52, 47, 301)
    assert bm.senate_milestones("S.4668", "A bill ... -- Cloture on the measure, as amended, invoked in Senate "
                                          "by Yea-Nay Vote. 74 - 25. Record Vote Number: 243") == []
    assert bm.senate_milestones("SRES.905", "A resolution ... -- Submitted in the Senate, considered, and "
                                            "agreed to without amendment and with a preamble by Unanimous "
                                            "Consent.") == []


def test_the_words():
    first = bm.Milestone("HR.9576", "house", "passed", None, "rollCall", 352, 72, 309)
    assert bm.compose(first) == "The House passed H.R. 9576, 352\u201372 (roll call 309). It goes to the Senate next."
    same = bm.Milestone("HR.2388", "senate", "passed", False, "unanimousConsent")
    assert bm.compose(same) == ("The Senate passed H.R. 2388 by unanimous consent. It has passed both chambers "
                                "in the same form and goes to the President.")
    changed = bm.Milestone("S.766", "house", "passed", True, "voiceVote")
    assert bm.compose(changed) == ("The House passed S. 766 by voice vote, with an amendment. It has passed both "
                                   "chambers in different versions and goes back to the Senate.")
    unknown = bm.Milestone("S.1", "house", "passed", None, "rollCall", 300, 100, 5)
    assert bm.compose(unknown) == "The House passed S. 1, 300\u2013100 (roll call 5). It has now passed both chambers."
    concur = bm.Milestone("S.240", "senate", "concurred", False, "unanimousConsent")
    assert bm.compose(concur) == ("The Senate agreed to the House's amendment to S. 240 by unanimous consent. "
                                  "It has passed both chambers in the same form and goes to the President.")
    amendment = bm.Milestone("HJRES.1", "senate", "passed", False, "rollCall", 70, 30, 9)
    assert bm.compose(amendment, constitutional=True).endswith("It has passed both chambers in the same form.")


def test_only_the_big_milestones_are_posted():
    assert not bm.is_posted(bm.Milestone("HR.1", "house", "passed", False, "voiceVote"))
    assert bm.is_posted(bm.Milestone("HR.1", "house", "passed", False, "rollCall", 1, 0, 1))
    assert bm.is_posted(bm.Milestone("HR.1", "senate", "passed", False, "unanimousConsent"))
    assert bm.is_posted(bm.Milestone("HR.1", "house", "concurred", False, "voiceVote"))


# ── Posting from the stored floor logs ──────────────────────────

def test_a_suspension_day_posts_its_big_milestones_only(db_session, freeze_utcnow, link_cards):
    # 2026-09-16: 23 suspensions passed by voice vote, none posted; five
    # recorded first passages, two Senate bills and a concurrence are.
    freeze_utcnow(datetime(2026, 9, 17, 0, 30))  # 20:30 Eastern
    _store(db_session, "house", "2026-09-16", "house_20260916.xml")
    published = bm.post_floor_milestones(db_session)
    assert sorted(published) == sorted([
        "bill:119:HR.5334:house-concurred",
        "bill:119:HR.9576:house-passed", "bill:119:HR.10326:house-passed", "bill:119:HJRES.213:house-passed",
        "bill:119:HR.9340:house-passed", "bill:119:HR.9497:house-passed",
        "bill:119:S.766:house-passed", "bill:119:S.2403:house-passed",
    ])
    by_subject = {p.subject: p for p in _posts(db_session)}
    post = by_subject["bill:119:S.2403:house-passed"]
    assert post.kind == "bill"
    assert post.text == ("The House passed S. 2403, 401\u201314 (roll call 314). It has passed both chambers in "
                         "the same form and goes to the President.")
    assert post.url.endswith("/congress/bills/S.2403")
    assert post.source_url == "https://floor.example/house_20260916.xml"
    assert by_subject["bill:119:HR.5334:house-concurred"].text == (
        "The House agreed to the Senate's amendment to H.R. 5334, 262\u2013159 (roll call 308). "
        "It has passed both chambers in the same form and goes to the President.")
    # Read again (the next watch tick, the half-hourly sync): nothing twice.
    assert bm.post_floor_milestones(db_session) == []
    assert len(_posts(db_session)) == 8


def test_the_senate_log_posts_what_passed_both(db_session, freeze_utcnow, link_cards):
    freeze_utcnow(datetime(2026, 9, 24, 22, 0))
    _store(db_session, "senate", "2026-09-24", "09_24_2026_Senate_Floor.xml")
    assert sorted(bm.post_floor_milestones(db_session)) == [
        "bill:119:HR.2388:senate-passed", "bill:119:S.240:senate-concurred", "bill:119:S.283:senate-concurred",
    ]


def test_an_earlier_day_is_never_posted(db_session, freeze_utcnow, link_cards):
    # The sync re-reads a week of logs; only today's is news.
    freeze_utcnow(datetime(2026, 9, 17, 16, 0))  # noon Eastern the next day
    _store(db_session, "house", "2026-09-16", "house_20260916.xml")
    assert bm.post_floor_milestones(db_session) == []
    assert _posts(db_session) == []


def test_a_sitting_past_midnight_is_still_news(db_session, freeze_utcnow, link_cards):
    freeze_utcnow(datetime(2026, 9, 17, 5, 30))  # 01:30 Eastern
    _store(db_session, "house", "2026-09-16", "house_20260916.xml")
    assert len(bm.post_floor_milestones(db_session)) == 8


def test_the_watch_reads_only_a_chamber_still_sitting(db_session):
    db_session.add_all([
        CongressDay(chamber="house", date="2026-09-16", in_session=True, source="floor_log", adjourned_at=None),
        CongressDay(chamber="senate", date="2026-09-16", in_session=True, source="floor_log",
                    adjourned_at="6:12 p.m."),
    ])
    db_session.commit()
    assert sitting_chambers(db_session, date(2026, 9, 16)) == ("house",)
    assert sitting_chambers(db_session, date(2026, 9, 17)) == ()


# ── The White House ─────────────────────────────────────────────

# The listing's shape as read 2026-12-21: each statement a link to its own
# /briefings-statements/<year>/<month>/<slug>/ page, under its title.
_LISTING = """<html><body><ul>
<li><a href="https://www.whitehouse.gov/briefings-statements/2026/12/presidential-message-on-wright-brothers-day-cae2/">Presidential Message on Wright Brothers Day</a></li>
<li><a href="https://www.whitehouse.gov/briefings-statements/2026/12/congressional-bill-h-r-185-vetoed/">Congressional Bill H.R. 185 Vetoed</a></li>
<li><a href="https://www.whitehouse.gov/briefings-statements/2026/12/first-lady-act-becomes-federal-law/">Fostering the Future Act Becomes Federal Law</a></li>
<li><a href="/briefings-statements/2026/11/congressional-bills-h-r-1550-h-r-4930-and-h-r-8552-signed-into-law/">Congressional Bills H.R. 1550, H.R. 4930, and H.R. 8552 Signed into Law</a></li>
<li><a href="https://www.whitehouse.gov/briefings-statements/2026/09/congressional-bills-s-32-and-s-307-signed-into-law">Congressional Bills S.32 and S. 307 Signed into Law</a></li>
<li><a href="https://www.whitehouse.gov/briefings-statements/page/2/">Next</a></li>
</ul></body></html>"""


def test_the_listing_gives_each_signing_and_veto():
    entries = white_house_bills.parse_listing(_LISTING)
    assert [(e["action"], e["bills"]) for e in entries] == [
        ("vetoed", ["HR.185"]),
        ("signed", ["HR.1550", "HR.4930", "HR.8552"]),
        ("signed", ["S.32", "S.307"]),
    ]
    assert entries[1]["url"] == ("https://www.whitehouse.gov/briefings-statements/2026/11/"
                                 "congressional-bills-h-r-1550-h-r-4930-and-h-r-8552-signed-into-law/")
    # A page that links no statement at all is a layout change, not a quiet week.
    assert white_house_bills.parse_listing("<html><body><a href='/news/'>News</a></body></html>") is None
    assert white_house_bills.parse_listing(_LISTING.replace("Signed into Law", "").replace("Vetoed", "")) == []


def _statement(published: str, body: str) -> str:
    return (f'<html><head><meta property="article:published_time" content="{published}" /></head>'
            f"<body><h1>Title</h1><p>{body}</p></body></html>")


def test_a_statement_gives_its_date():
    signed = white_house_bills.parse_statement(_statement(
        "2026-11-23T23:39:52+00:00", "On Monday, November 23, 2026, the President signed into law: H.R. 1550"))
    assert signed == {"published": datetime(2026, 11, 23, 23, 39, 52, tzinfo=signed["published"].tzinfo),
                      "date": date(2026, 11, 23)}
    # A veto message states no date up front: the day it was published, Eastern.
    veto = white_house_bills.parse_statement(_statement(
        "2026-12-17T04:58:36+00:00", "TO THE HOUSE OF REPRESENTATIVES: I am returning herewith without my "
                                     "approval H.R. 185."), "vetoed")
    assert veto["date"] == date(2026, 12, 16)
    # A veto page's Related links can quote a signing's opening formula;
    # that date is another statement's, never the veto's.
    related = white_house_bills.parse_statement(_statement(
        "2026-12-17T04:58:36+00:00", "I am returning herewith without my approval H.R. 185. Related: "
                                     "On Saturday, December 12, 2026, the President signed into law: H.R. 1520"),
        "vetoed")
    assert related["date"] == date(2026, 12, 16)
    assert white_house_bills.parse_statement("<html><body>No time</body></html>") is None


def _signed(**kw):
    return {"url": "https://www.whitehouse.gov/briefings-statements/2026/11/x/", "action": "signed",
            "bills": ["HR.1550", "HR.4930", "HR.8552"], "published": datetime(2026, 11, 23, 23, 39),
            "date": date(2026, 11, 23), **kw}


def test_a_signing_is_posted_once(db_session, freeze_utcnow, link_cards):
    freeze_utcnow(datetime(2026, 11, 24, 0, 0))
    assert bm.post_statement(db_session, _signed()) == "bill-signed:119:HR.1550,HR.4930,HR.8552"
    [post] = _posts(db_session)
    assert post.text == "The President signed H.R. 1550, H.R. 4930 and H.R. 8552 into law on November 23."
    assert post.url.endswith("/congress")
    assert post.source_url == _signed()["url"]
    assert bm.post_statement(db_session, _signed()) is None


def test_a_veto_names_the_chamber_it_goes_back_to(db_session, freeze_utcnow, link_cards):
    freeze_utcnow(datetime(2026, 12, 17, 5, 0))
    bm.post_statement(db_session, _signed(url="https://www.whitehouse.gov/briefings-statements/2026/12/v/",
                                          action="vetoed", bills=["HR.185"],
                                          published=datetime(2026, 12, 17, 4, 58), date=date(2026, 12, 16)))
    [post] = _posts(db_session)
    assert post.text == "The President vetoed H.R. 185 on December 16. It goes back to the House."
    assert post.url.endswith("/congress/bills/HR.185")


def test_an_old_statement_is_never_posted(db_session, freeze_utcnow, link_cards):
    # The first read of the listing holds weeks of statements: none is news.
    freeze_utcnow(datetime(2026, 11, 26, 0, 0))
    assert bm.post_statement(db_session, _signed()) is None
    assert _posts(db_session) == []


async def test_a_listed_statement_is_read_once(db_session, freeze_utcnow, link_cards, monkeypatch):
    freeze_utcnow(datetime(2026, 11, 24, 0, 0))
    entries = white_house_bills.parse_listing(_LISTING)
    read = []

    async def listing(client):
        return entries

    async def statement(client, entry):
        read.append(entry["url"])
        return {**entry, "published": datetime(2026, 11, 23, 23, 39), "date": date(2026, 11, 23)}

    monkeypatch.setattr(white_house_bills, "fetch_listing", listing)
    monkeypatch.setattr(white_house_bills, "fetch_statement", statement)
    assert len(await bm.post_white_house_statements(db_session, None)) == 3
    assert len(read) == 3
    assert await bm.post_white_house_statements(db_session, None) == []
    assert len(read) == 3


# ── One Bluesky session ─────────────────────────────────────────

@pytest.fixture
def fresh_session():
    bluesky_utils.forget_session()
    yield
    bluesky_utils.forget_session()


def test_posts_share_one_login(fresh_session):
    with patch("app.pipeline.analyze.bluesky_utils.settings") as settings, \
         patch("app.pipeline.analyze.bluesky_utils.build_link_card", return_value=None), \
         patch("atproto.Client") as client_cls:
        settings.BSKY_HANDLE, settings.BSKY_APP_PASSWORD = "civitas-research.org", "x"
        client = MagicMock()
        client_cls.return_value = client
        for n in range(3):
            assert bluesky_utils.publish_post(f"Post {n}.", "https://civitas-research.org/congress",
                                              success_msg="ok", error_context="test") is not None
        assert client.login.call_count == 1
        # A failed send drops the session: the next send signs in again.
        client.send_post.side_effect = RuntimeError("expired")
        assert bluesky_utils.publish_post("Post.", "https://civitas-research.org/congress",
                                          success_msg="ok", error_context="test") is None
        client.send_post.side_effect = None
        bluesky_utils.publish_post("Post.", "https://civitas-research.org/congress",
                                   success_msg="ok", error_context="test")
        assert client.login.call_count == 2
