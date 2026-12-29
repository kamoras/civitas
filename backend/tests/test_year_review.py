"""A year of US politics (/year/{year}, services/year_review.py)."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import (
    CongressDay,
    CongressEvent,
    ElectionArchive,
    ExploreDocument,
    MonitorUpdate,
    NationalMonitor,
    Nomination,
    RaceCertification,
    RollCall,
    TimelineEntry,
)
from app.services import congress_service, nomination_service, year_review


def _vote(chamber, number, day, yeas, nays, **kw):
    return RollCall(chamber=chamber, congress=119, session=2, number=number, date=day, question="On Passage",
                    title=f"Measure {number}", result="Passed", yeas=yeas, nays=nays, **kw)


def _day(chamber, day, convened="10 a.m.", adjourned="4 p.m.", final=True):
    return CongressDay(chamber=chamber, date=day, in_session=True, convened_at=convened, adjourned_at=adjourned,
                       source="digest", is_final=final)


def _race(race_id, state, office, district, flip=False, leader="DEM"):
    return {"id": race_id, "state": state, "office": office, "district": district, "isSpecial": False,
            "candidates": [], "result": {"official": True, "flip": flip, "leaderParty": leader}}


def _cert(race_id, state, office, district, votes, basis="certified"):
    return RaceCertification(
        race_id=race_id, cycle=2026, election_date="2026-11-03", state=state, office=office, district=district,
        basis=basis, source_name="State", certified_on="2026-11-25", votes_counted=sum(votes),
        tallies=json.dumps([{"name": n, "party": p, "votes": v} for n, p, v in zip("AB", ("DEM", "REP"), votes)]))


@pytest.fixture
def today(monkeypatch):
    def set_day(day):
        for module in (year_review, congress_service):
            monkeypatch.setattr(module, "eastern_today", lambda: date.fromisoformat(day))
    set_day("2027-01-06")
    return set_day


@pytest.fixture
def year(db_session, today):
    db_session.add_all([
        _day("senate", "2025-12-18"), _day("senate", "2026-01-06"), _day("house", "2026-01-06", "12 noon", "9:30 p.m."),
        _day("senate", "2026-03-02"), _day("senate", "2027-01-05"),
        _vote("senate", 900, "2025-12-18", 50, 50),  # another year's
        _vote("senate", 1, "2026-01-06", 60, 40), _vote("house", 1, "2026-01-06", 400, 20),
        _vote("house", 2, "2026-01-06", 212, 212),
        _vote("senate", 2, "2026-03-02", 50, 50, tie_breaker_by="Vice President of the United States",
              tie_breaker_vote="Yea"),
        _vote("senate", 3, "2026-03-02", 59, 41, majority_requirement="3/5"),
        ElectionArchive(cycle=2026, election_day="2026-11-03", record_json=json.dumps({
            "cycle": 2026, "electionDay": "2026-11-03", "states": [{"state": "GA"}], "measures": [{"state": "GA"}],
            "races": [_race("2026-SEN-GA", "GA", "S", None, flip=True), _race("2026-HOUSE-GA-6", "GA", "H", 6),
                      _race("2026-HOUSE-AK-0", "AK", "H", 0)]})),
        _cert("2026-SEN-GA", "GA", "S", None, (520_000, 480_000)),
        _cert("2026-HOUSE-GA-6", "GA", "H", 6, (300_000, 100_000)),
    ])
    db_session.commit()
    return db_session


def _boxes(review):
    return {b["id"]: b for g in review["groups"] for b in g["boxes"]}


def test_only_the_years_own_days_are_counted(year):
    review = year_review.year_review(year, 2026)
    assert (review["title"], review["finished"], review["status"]) == ("US politics in 2026", True, None)
    boxes = _boxes(review)
    assert boxes["votes"]["figure"]["value"] == 5
    assert boxes["votes"]["dek"] == "The Senate took 3 and the House 2."
    assert boxes["busiest"]["title"] == "January 6, 2026"
    assert boxes["busiest"]["dek"].endswith("1 in the Senate and 2 in the House.")
    assert "the House sat for 9 hours and 30 minutes." in boxes["longest"]["dek"]
    assert [m["month"] for m in review["months"]] == ["2026-01", "2026-03"]
    assert review["months"][1]["senate"] == {"daysInSession": 1, "recordVotes": 2}


def test_a_measure_both_chambers_voted_on_again_counts_once(year):
    """The Senate amends a House bill and the House then concurs: two votes
    that each find it through both chambers, one measure."""
    year.add_all([
        CongressEvent(chamber=chamber, date=day, kind="passed", seq=1, name="An Act", text=text, bill_id=bill,
                      source="digest")
        for chamber, day, bill, text in (
            ("house", "2026-01-06", "HR.1", "The House passed H.R. 1."),
            ("senate", "2026-01-06", "HR.1", "Senate passed H.R. 1, as amended."),
            ("house", "2026-03-02", "HR.1", "The House concurred in the Senate amendment to H.R. 1."),
            ("senate", "2026-03-02", "HR.2", "Senate passed H.R. 2."))])
    year.commit()
    review = year_review.year_review(year, 2026)
    laws = _boxes(review)["laws"]
    assert "2 measures passed both chambers" in json.dumps(laws)
    both, one = congress_service.passed_bills(year, date(2026, 1, 1), date(2026, 12, 31))
    assert [(b["billId"], b["date"]) for b in both] == [("HR.1", "2026-03-02"), ("HR.2", "2026-03-02")]
    assert one == []


def test_closest_votes_and_ties_link_their_roll_calls(year):
    boxes = _boxes(year_review.year_review(year, 2026))
    rows = boxes["closest"]["rows"]
    # A tie is at the line; cloture at 59 of 100 is one vote short of 60.
    assert [r["href"].rsplit("/", 1)[1] for r in rows[:3]] == ["2", "2", "3"]
    assert boxes["ties"]["figure"]["value"] == 1
    assert boxes["ties"]["rows"][0]["href"] == "/congress/votes/senate/119/2/2"


def test_the_election_names_only_certified_winners(year):
    boxes = _boxes(year_review.year_review(year, 2026))
    assert boxes["races"]["figure"]["value"] == 3
    won = [r["label"] for r in boxes["closest-races"]["rows"]]
    # The Alaska race has no certification, so no margin is given for it.
    assert won and all("Alaska" not in label for label in won)
    assert won[0] == "Georgia Senate: 40,000 votes apart"
    assert boxes["closest-races"]["rows"][0]["note"] == "4.00% of 1,000,000 votes"
    assert [r["label"] for r in boxes["changed"]["rows"]] == ["Georgia Senate"]
    assert boxes["measures"]["figure"]["value"] == 1


def test_an_uncertified_change_of_party_is_not_listed(year):
    year.query(RaceCertification).delete()
    year.commit()
    boxes = _boxes(year_review.year_review(year, 2026))
    assert "changed" not in boxes and "closest-races" not in boxes


def test_a_year_with_only_congress_on_record_is_congress_alone(year):
    review = year_review.year_review(year, 2025)
    assert review["title"] == "US politics in 2025"
    assert [g["id"] for g in review["groups"]] == ["congress"]
    assert review["tiles"] == [{"value": "1", "label": "Record votes"}]
    assert review["sentence"] == "Congress took 1 record vote and 0 bills became law."


def test_a_running_year_says_how_far_it_goes(year, today):
    today("2026-12-28")
    review = year_review.year_review(year, 2026)
    assert (review["finished"], review["throughDay"]) == (False, "2026-12-28")
    assert review["status"] == "The year so far, through December 28, 2026."


def test_a_year_waiting_for_its_last_digests_is_not_finished(year):
    year.add(_day("senate", "2026-12-31", final=False))
    year.commit()
    review = year_review.year_review(year, 2026)
    assert not review["finished"]
    assert review["status"].startswith("1 session day still waits for the Daily Digest")


def test_nominations_wait_for_the_whole_record(year, monkeypatch):
    for i, (org, military, day) in enumerate([("The Judiciary", False, "2026-02-01"), ("Department of State", False, "2026-05-01"),
                                              ("Army", True, "2026-05-01"), ("Department of State", False, "2025-05-01")]):
        year.add(Nomination(congress=119, citation=f"PN{i}", number=i, organization=org, is_military=military,
                            status="confirmed", status_date=day, received_date="2025-02-01"))
    year.commit()
    assert "nominations" not in _boxes(year_review.year_review(year, 2026))
    monkeypatch.setattr(nomination_service, "read_marker", lambda db, congress: {"backfillComplete": True})
    box = _boxes(year_review.year_review(year, 2026))["nominations"]
    assert box["figure"]["value"] == 2
    assert box["dek"].startswith("1 was to the judiciary. The Senate also confirmed 1 military nomination")


def _lead(day, title):
    return TimelineEntry(date=day, title=title, source_url=f"https://example.org/{day}", source_name="Roll Call")


def _news(review):
    return {b["id"]: b for g in review["groups"] if g["id"] == "news" for b in g["boxes"]}


def test_every_month_has_its_own_stories_however_the_year_ends(year):
    """Ten days of a story in May and twenty of another in December: each
    month shows its own, and a crowded December takes no place from May."""
    may = [f"Strait talks resume, day {n}" for n in range(1, 10)] + ["A bridge opens in Ohio"]
    december = [f"Shutdown looms over Congress, vote {n}" for n in range(1, 21)] + ["Rates rise again"]
    year.add_all([_lead(f"2026-05-{n:02d}", t) for n, t in enumerate(may, 1)])
    year.add_all([_lead(f"2026-12-{n:02d}", t) for n, t in enumerate(december, 1)])
    year.commit()
    boxes = _news(year_review.year_review(year, 2026))
    assert [(k, b["title"], b["figure"]["value"]) for k, b in boxes.items()] == [
        ("news-2", "April to June", 10), ("news-4", "October to December", 21)]
    (pick,) = boxes["news-2"]["rows"]  # ten days on record: one story
    assert pick["label"].startswith("Strait talks")
    assert (pick["href"], pick["note"]) == ("https://example.org/2026-05-01", "May 1, 2026 · Roll Call")
    labels = [r["label"] for r in boxes["news-4"]["rows"]]
    assert len(labels) == 3 and labels[0].startswith("Shutdown") and "Rates rise again" in labels


def test_the_same_month_gives_the_same_stories_early_and_late_in_the_year():
    titles = ["Tariffs on Canada rise", "Canada answers the tariffs", "Tariffs on Canada stay", "A judge blocks the map",
              "The map goes back to a judge", "Storm hits Florida", "Fed holds rates", "Farm bill stalls",
              "Court hears a case", "Jobs report beats forecast", "Peace talks open"]
    picks = year_review._month_picks(
        [_lead(f"2026-{m}-{d:02d}", t) for m in ("03", "11") for d, t in enumerate(titles, 1)])
    march, november = ([e.title for e in picks if e.date[5:7] == m] for m in ("03", "11"))
    assert march == november and len(march) == 2
    # One from each of the two stories that led more than a day.
    assert "Canada" in march[0] and "map" in march[1]


def test_the_news_says_when_its_record_began(year):
    year.add_all([_lead("2026-04-27", "One"), _lead("2026-08-01", "Two"), _lead("2027-01-02", "Three")])
    year.commit()
    boxes = _news(year_review.year_review(year, 2026))
    assert "The record starts on April 27, 2026." in boxes["news-2"]["dek"]
    assert "starts on" not in boxes["news-3"]["dek"]
    # The next year's record was whole from its first day.
    assert "starts on" not in _news(year_review.year_review(year, 2027))["news-1"]["dek"]


def test_ongoing_stories_wait_for_a_year_they_were_followed_all_through(year):
    monitors = [NationalMonitor(slug=s, title=s.title()) for s in ("quiet", "busy")]
    year.add_all(monitors)
    year.flush()
    for monitor, days in zip(monitors, (["2026-11-01", "2027-01-05"], ["2026-11-01", "2027-01-02", "2027-01-05"])):
        year.add_all([MonitorUpdate(monitor_id=monitor.id, date=d, summary="s", source_url="u") for d in days])
    year.commit()
    assert "followed" not in _boxes(year_review.year_review(year, 2026))
    assert [(r["label"], r["note"]) for r in _boxes(year_review.year_review(year, 2027))["followed"]["rows"]] == [
        ("Busy", "2 developments, January 2, 2027 to January 5, 2027"),
        ("Quiet", "1 development, on January 5, 2027")]


def _document(doc_type, day, title):
    return ExploreDocument(doc_type=doc_type, source="Federal Register", title=title, date=day,
                           external_id=f"fr-{day}-{title[:8]}")


def test_the_president_and_the_agencies_are_counted_from_the_register(year):
    year.add_all([
        _document("Executive Order", "2025-05-01", "EO 14300: Before"),
        _document("Executive Order", "2026-02-03", "EO 14400: Naming a Thing"),
        _document("Final Rule", "2026-04-02", "A rule"), _document("Final Rule", "2026-04-03", "Another"),
    ])
    year.commit()
    review = year_review.year_review(year, 2026)
    boxes = _boxes(review)
    assert boxes["orders"]["figure"]["value"] == 1 and "since" not in boxes["orders"]["dek"]
    assert (boxes["orders"]["rows"][0]["label"], boxes["orders"]["rows"][0]["text"]) == (
        "Executive Order 14400", "Naming a Thing")
    assert boxes["final-rules"]["figure"]["value"] == 2
    assert boxes["final-rules"]["dek"].endswith("counted since April 2, 2026.")
    assert "proclamations" not in boxes  # none held: left out, not a zero
    assert "The president signed 1 executive order." in review["sentence"]


def test_the_court_is_counted_from_its_own_list(year):
    def opinion(docket, day, listed=True):
        return ExploreDocument(doc_type="Supreme Court Opinion", source="s", title=f"Case {docket} (No. {docket})", date=day,
                               summary="The Court holds.", external_id=f"scotus-2025-{docket}",
                               identifiers=json.dumps([f"scotusop:{docket}"] if listed else []))
    year.add_all([opinion("24-1", "2026-06-30"), opinion("24-2", "2026-03-01"), opinion("24-3", "2025-12-10"),
                  opinion("24-4", "2026-03-01", listed=False)])
    year.commit()
    review = year_review.year_review(year, 2026)
    box = _boxes(review)["opinions"]
    assert box["figure"]["value"] == 2
    assert [(r["label"], r["text"], r["note"]) for r in box["rows"]] == [
        ("Case 24-2", "The Court holds.", "March 1, 2026"), ("Case 24-1", "The Court holds.", "June 30, 2026")]
    assert "The Supreme Court issued 2 opinions." in review["sentence"]


@pytest.mark.parametrize("day, opens", [("2026-11-30", 2025), ("2026-12-01", 2026), ("2027-01-06", 2026)])
def test_the_tab_opens_the_year_being_looked_back_on(year, today, day, opens):
    today(day)
    assert year_review.latest_year(year) == opens


def test_the_route(year):
    app.dependency_overrides[get_db] = lambda: year
    try:
        client = TestClient(app)
        body = client.get("/api/year/2026").json()
        assert body["years"] == [2027, 2026, 2025]
        assert client.get("/api/year").json() == {"year": 2026}
        assert client.get("/api/year/2024").status_code == 404
        assert client.get("/api/year/2028").status_code == 404
        assert client.get("/api/year/0").status_code == 422
        assert client.get("/api/sitemap").json()["years"] == [2027, 2026, 2025]
    finally:
        app.dependency_overrides.clear()
