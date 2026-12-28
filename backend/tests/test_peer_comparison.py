"""Where a member stands among peers (app/peer_comparison.py): the
percentile, the word's rule, the sentence, and the peer group."""

from app import peer_comparison as pc
from app.models import Representative, RollCall, RollCallPosition, Senator
from app.ordinals import RIGHTMOST, rank_shown


def _member(mid, caucus="D", party=None, small=0.2, pac=0.1, breaks=0, votes=100, stages=(5, 1, 1, 0, 0),
            thin=()):
    return {
        "id": mid, "name": mid, "party": party or caucus, "caucus": caucus, "state": "OR", "district": None,
        "thin": list(thin),
        "facts": {
            "fundingIndependence": {"contributions": 1000, "smallDonorShare": small, "pacShare": pac,
                                    "smallDonorExpectedShare": 0.25, "smallDonorComparison": "state-size"},
            "constituentAlignment": {"partyVotes": votes, "breaks": breaks, "breakRate": breaks / votes,
                                     "expectedBreakRate": 0.02},
            "legislativeEffectiveness": {"bills": sum(stages), "billsByStage": list(stages)},
        },
    }


def _rows(monkeypatch, rows):
    monkeypatch.setattr(pc, "chamber_rows", lambda db, chamber: rows)
    monkeypatch.setattr(pc, "support_chamber_view", lambda db, chamber: None)


def test_percentile_is_mid_rank():
    assert pc.percentile(5, [1, 5, 9]) == 50
    assert pc.percentile(1, [1, 1, 2, 3]) == 25


def test_a_count_short_of_the_group_says_with_a_figure(monkeypatch):
    """Two rows count different peers when some have no figure for one of
    them (no FEC contributions); the sentence says so."""
    peers = [_member(f"r{i}", caucus="R", pac=0.1 + i / 100) for i in range(25)]
    peers[0]["facts"]["fundingIndependence"]["contributions"] = 0
    me = _member("me", caucus="R", pac=0.5)
    _rows(monkeypatch, peers + [me])
    by = {m["key"]: m for m in pc.peer_comparison(None, "house", "me")["measures"]}
    assert by["pacMoney"]["sentence"].endswith("of the other 24 House Republicans with a figure took a smaller share.")
    assert "with a figure" not in by["breaks"]["sentence"]
    assert by["breaks"]["peerGroup"]["labelOne"] == "House Republican"


def test_word_rule():
    assert pc.peer_word(95, 1.5) == "well above peers"
    assert pc.peer_word(95, 0.5) == "above peers"  # outside the deciles, but close to expected
    assert pc.peer_word(20, None) == "below peers"
    assert pc.peer_word(50, 3) == "near peers"


def test_rows_against_the_caucus_with_template_sentences(monkeypatch):
    peers = [_member(f"d{i}", small=0.2 + i / 100, breaks=i % 4, stages=(5, 1, i % 3, 0, 0)) for i in range(30)]
    me = _member("me", small=0.05, breaks=0, pac=0.5, stages=(70, 4, 7, 2, 0))
    others = [_member(f"r{i}", caucus="R", small=0.9) for i in range(30)]
    independent = _member("ind", caucus="D", party="I")
    _rows(monkeypatch, peers + [me, independent] + others)
    out = pc.peer_comparison(None, "senate", "me")
    by = {m["key"]: m for m in out["measures"]}
    small = by["smallGifts"]
    assert small["peerGroup"] == {"key": "caucus", "label": "Senate Democrats and independents",
                                  "labelOne": "Senate Democrat or independent", "n": 32}
    assert small["expected"] == 0.25 and small["expectedBasis"] == "seat"
    assert small["word"] == "well below peers"
    assert small["sentence"] == ("Donors who gave $200 or less gave 5% of the money. 31 of the other 31 "
                                 "Senate Democrats and independents had a larger share.")
    assert by["pacMoney"]["expectedBasis"] == "peer median"
    assert by["billsMoved"]["shown"] == "9 of 83"
    assert by["breaks"]["shown"] == "0 of 100"
    assert small["distribution"] == sorted(small["distribution"])
    assert len(small["distributionIds"]) == len(small["distributionNames"]) == small["peerGroup"]["n"]
    assert out["standsOut"].startswith(("Money from small donors: ", "Money from PACs: "))
    assert out["standsOutWhy"].startswith(pc.STANDS_OUT_WHY)
    assert out["standsOutWhy"].endswith(small["why"]) or out["standsOutWhy"].endswith(by["pacMoney"]["why"])
    # The profile shows the line only when a measure stands out, by its key.
    assert pc.standout(out["measures"])["key"] in ("smallGifts", "pacMoney")
    assert pc.peer_comparison(None, "senate", "me", "chamber")["measures"][0]["peerGroup"]["n"] == 62


def test_thin_record_draws_no_word(monkeypatch):
    peers = [_member(f"d{i}") for i in range(30)]
    me = _member("me", votes=6, thin=("legislativeEffectiveness",))
    _rows(monkeypatch, peers + [me])
    by = {m["key"]: m for m in pc.peer_comparison(None, "senate", "me")["measures"]}
    assert by["breaks"]["thin"] and by["breaks"]["word"] is None and by["breaks"]["record"] == 6
    assert by["billsMoved"]["word"] is None
    assert by["smallGifts"]["word"] is not None


def test_house_median_comparison_has_no_seat_tick(monkeypatch):
    rows = [_member(f"d{i}", small=i / 50) for i in range(30)]
    for r in rows:
        r["facts"]["fundingIndependence"]["smallDonorComparison"] = "house-median"
    _rows(monkeypatch, rows)
    small = {m["key"]: m for m in pc.peer_comparison(None, "house", "d3")["measures"]}["smallGifts"]
    assert small["expectedBasis"] == "peer median"
    assert small["peerGroup"]["label"] == "House Democrats"


def test_not_serving_is_none(monkeypatch):
    _rows(monkeypatch, [_member("a")])
    assert pc.peer_comparison(None, "senate", "nobody") is None


def test_chamber_measures_lists_everyone_with_no_rank(monkeypatch):
    rows = [_member(f"d{i}", small=i / 40, stages=(3, 1, i % 4, 1, 0)) for i in range(25)]
    rows += [_member(f"r{i}", caucus="R", small=0.5 + i / 100) for i in range(5)]
    _rows(monkeypatch, rows)
    monkeypatch.setattr(pc, "seat_lean", lambda state, district: 7)
    out = pc.chamber_measures(None, "house")
    small = {m["key"]: m for m in out["measures"]}["smallGifts"]
    assert small["n"] == 30 and [p["value"] for p in small["points"]] == sorted(p["value"] for p in small["points"])
    # Furthest from each member's own expected figure (0.25 here), each way.
    assert [e["id"] for e in small["mostAbove"]] == ["d24", "d23", "d22"]
    assert [e["id"] for e in small["mostBelow"]] == ["d0", "d1", "d2"]
    assert [m["id"] for m in out["members"]] == sorted(m["id"] for m in out["members"])
    first = out["members"][0]
    assert first["lean"] == 7 and first["bills"] == 5 and first["passed"] == 1 and first["law"] == 0
    assert "rank" not in first


def test_every_strip_says_what_it_answers_and_why(monkeypatch):
    """Order is votes, money (PACs, then small donors), bills; each row
    carries its question, a neutral why line and the method text, and the
    stands-out line says why it was picked."""
    _rows(monkeypatch, [_member(f"d{i}") for i in range(30)])
    out = pc.peer_comparison(None, "senate", "d0")
    assert [m["key"] for m in out["measures"]] == ["breaks", "pacMoney", "smallGifts", "billsMoved"]
    for m in out["measures"]:
        assert m["question"].endswith("?") and m["why"] and m["measured"]
        # Funding covers the last completed election; votes and bills, this Congress.
        assert m["window"] == ("election" if m["key"] in ("pacMoney", "smallGifts") else "congress")
        assert ("most recent completed election" if m["window"] == "election" else "this Congress") in m["measured"]
        assert "\u2014" not in m["why"] + m["measured"]
        assert not ({"better", "worse", "good", "bad"} & set(m["why"].lower().replace(";", " ").split()))
    assert out["standsOut"] == "Close to peers on every measure."
    assert out["standsOutWhy"] == pc.NONE_STANDS_OUT_WHY
    assert pc.standout(out["measures"]) is None


def test_rank_words_share_a_place_on_ties():
    v = [1, 2, 2, 3, 5]
    assert [rank_shown(x, v) for x in v] == ["Lowest of 5", "Tied for 3rd highest of 5",
                                             "Tied for 3rd highest of 5", "2nd highest of 5", "Highest of 5"]
    assert rank_shown(4, [4, 4]) == "Tied for highest of 2"
    assert rank_shown(0.3, [-1, 0.3, 2], RIGHTMOST) == "2nd from the right of 3"


def test_every_dot_carries_its_seat_and_place(monkeypatch):
    """The strips' hover labels: each peer's party and seat and place on the
    row, computed here so the page only prints them."""
    rows = [_member(f"d{i}", small=i / 40) for i in range(5)]
    rows[4]["district"] = 5
    rows[3]["district"] = 0
    _rows(monkeypatch, rows)
    small = {m["key"]: m for m in pc.peer_comparison(None, "house", "d0")["measures"]}["smallGifts"]
    assert small["distributionSeats"][-2:] == ["D-OR-AL", "D-OR-5"]
    assert small["distributionShown"][-1] == "10%"
    breaks = {m["key"]: m for m in pc.peer_comparison(None, "house", "d0")["measures"]}["breaks"]
    assert breaks["distributionShown"][0] == "0 of 100"
    assert small["distributionRanks"] == ["Lowest of 5", "4th highest of 5", "3rd highest of 5",
                                          "2nd highest of 5", "Highest of 5"]
    assert pc.peer_comparison(None, "senate", "d0")["measures"][0]["distributionSeats"][0] == "D-OR"
    points = {m["key"]: m for m in pc.chamber_measures(None, "senate")["measures"]}["smallGifts"]["points"]
    assert points[-1]["rank"] == "Highest of 5" and points[0]["rank"] == "Lowest of 5"


def test_a_strip_is_drawn_from_the_api():
    # The axis and table print a figure as the strip does; the right end
    # rounds the largest figure up to a step (frontend draws nothing itself).
    assert [pc.axis_figure("share", 0.134), pc.axis_figure("rate", 0.034), pc.axis_figure("count", 7.4)] == [
        "13%", "3.4%", "7"]
    assert (pc.axis_top("share", [0.07]), pc.axis_top("share", [0.33]), pc.axis_top("count", [12])) == (
        0.08, 0.4, 15)
    assert pc.axis_top("count", []) == 5


def test_a_measure_over_time_reads_night_by_night_in_one_congress():
    m = pc.BY_KEY["breaks"]
    snaps = [("2024-12-01", {"breaks": 0.9}),  # the 118th Congress: left out
             ("2026-03-01", {"breaks": 0.02}), ("2026-04-01", {"breaks": 0.04}), ("2026-05-01", {"breaks": 0.03})]
    out = pc.over_time(m, snaps)
    assert out["points"] == [{"x": 0.0, "y": 100.0}, {"x": 50.0, "y": 0.0}, {"x": 100.0, "y": 50.0}]
    assert out["marks"][1] == {"id": "2026-04-01", "label": "Apr 1, 2026", "detail": None, "shown": "4.0%",
                               "context": None, "href": None}
    assert out["sentence"] == "Over time: 2.0% on Mar 1, 2026, 3.0% on May 1, 2026."
    # Unchanged, or a measure of the last election: nothing drawn.
    assert pc.over_time(m, snaps[1:2] * 3) is None
    # Funding is per election, never nightly: no line for either funding
    # measure, whatever the snapshots hold.
    funding = [("2026-03-01", {"pacMoney": 0.1, "smallGifts": 0.2}),
               ("2026-04-01", {"pacMoney": 0.3, "smallGifts": 0.4})]
    assert pc.over_time(pc.BY_KEY["pacMoney"], funding) is None
    assert pc.over_time(pc.BY_KEY["smallGifts"], funding) is None
    assert pc.over_time(m, []) is None


def _support(mid, party, with_president, votes, expected, compared, low, high):
    return {"id": mid, "name": mid, "party": party, "state": "OR", "district": None, "seatLean": 3,
            "withPresident": with_president, "votes": votes, "rate": with_president / votes,
            "rateLow": low, "rateHigh": high, "expected": expected, "difference": with_president / votes - expected,
            "differenceLow": low - expected, "differenceHigh": high - expected, "comparedWithExpected": compared}


def test_votes_with_the_president_is_the_fifth_row_with_its_own_rule(monkeypatch):
    """Its own words (the interval against the seat's expected rate, never
    a percentile word), the rule served beside every row, a thin record
    with no word, and every readout written here."""
    _rows(monkeypatch, [_member(f"d{i}") for i in range(25)] + [_member("thin")])
    support = [_support(f"d{i}", "D", 5, 27, 0.2, "within", 0.08, 0.37) for i in range(23)]
    support += [_support("d23", "D", 20, 27, 0.2, "more", 0.55, 0.87),
                _support("d24", "D", 0, 27, 0.4, "less", 0.0, 0.12),
                _support("thin", "D", 0, 4, 0.9, "less", 0.0, 0.49)]
    monkeypatch.setattr(pc, "support_chamber_view", lambda db, chamber: {"members": support})
    out = pc.chamber_measures(None, "senate")
    assert [m["key"] for m in out["measures"]] == ["breaks", "pacMoney", "smallGifts", "billsMoved",
                                                    "presidentSupport"]
    assert all(m["rule"]["kind"] == "percentile" and m["ruleText"] for m in out["measures"][:4])
    row = out["measures"][-1]
    assert row["rule"] == {"kind": "interval", "interval": 95, "minRecord": 20}
    # Each party's median, never a chamber median in the gap between them.
    assert row["median"] is None and row["medianShown"] is None
    assert row["partyMedians"] == [{"party": "D", "value": 5 / 27, "n": 26, "shown": "Democrats' median 19%"}]
    assert "the median senator has 27 counted votes against 100 party-line votes" in row["ruleText"]
    points = {p["id"]: p for p in row["points"]}
    assert points["d23"]["shown"] == "74%, 20 of 27 votes"
    assert points["d23"]["context"] == ("Range 55% to 87% · seat's expected rate 20% · "
                                        "more than the seat's expected rate")
    assert points["thin"]["word"] is None and points["thin"]["thin"]
    assert points["thin"]["context"].endswith("too few counted votes to compare (under 20)")
    assert [p["id"] for p in row["mostAbove"]] == ["d23"] and [p["id"] for p in row["mostBelow"]] == ["d24"]
    assert not any("peers" in (p["word"] or "") for p in row["points"])
    assert "—" not in row["why"] + row["ruleText"]
    member = {m["id"]: m for m in out["members"]}
    assert (member["d23"]["withPresident"], member["d23"]["presidentVotes"]) == (20, 27)
    # Before the first run: the four rows only, and no figure in the table.
    monkeypatch.setattr(pc, "support_chamber_view", lambda db, chamber: None)
    out = pc.chamber_measures(None, "senate")
    assert len(out["measures"]) == 4 and out["members"][0]["presidentVotes"] is None


def test_the_breaks_sentence_states_the_rate_in_the_ticks_unit(monkeypatch):
    """The strip's tick is the seat's average rate, so the sentence gives
    the member's own rate beside the count (16 of 499 is 3.2%)."""
    peers = [_member(f"d{i}", breaks=i, votes=499) for i in range(25)]
    me = _member("me", breaks=16, votes=499)
    _rows(monkeypatch, peers + [me])
    breaks = {m["key"]: m for m in pc.peer_comparison(None, "senate", "me")["measures"]}["breaks"]
    assert breaks["sentence"].startswith("Broke with the party on 16 of 499 party-line votes (3.2%). ")


def test_a_count_isnt_compared_for_a_member_who_joined_partway(monkeypatch):
    """Weeks in the seat against a whole Congress read "well below peers"."""
    peers = [_member(f"d{i}", stages=(9, 1, 1 + i % 4, 0, 0)) for i in range(30)]
    me = {**_member("me", stages=(3, 0, 0, 0, 0)), "partway": "Joined the House on November 12, 2026"}
    _rows(monkeypatch, peers + [me])
    out = pc.peer_comparison(None, "house", "me")
    bills = {m["key"]: m for m in out["measures"]}["billsMoved"]
    assert bills["thin"] and bills["word"] is None and bills["percentile"] is None
    assert bills["shown"] == "0 of 3"
    assert bills["notCompared"] == bills["sentence"] == (
        "0 of 3 bills got past committee. Joined the House on November 12, 2026, partway through this Congress, "
        "so the count isn't compared with members who served all of it.")
    # Shares and rates are not counts over time: still compared.
    assert {m["key"]: m for m in out["measures"]}["pacMoney"]["word"] is not None
    assert out["standsOut"] == pc.SOME_NOT_COMPARED
    whole = {m["key"]: m for m in pc.peer_comparison(None, "house", "d0")["measures"]}["billsMoved"]
    assert whole["notCompared"] is None and whole["word"] is not None


def test_furthest_from_expected_needs_a_record_and_splits_no_tie(monkeypatch):
    rows = [_member(f"d{i}", breaks=i, stages=(5, 1, i % 5, 0, 0)) for i in range(25)]
    # One break in three votes is not the chamber's most frequent breaker.
    rows.append(_member("new", breaks=1, votes=3, stages=(4, 1, 9, 0, 0)))
    rows[-1]["partway"] = "Joined the House on November 12, 2026"
    _rows(monkeypatch, rows)
    by = {m["key"]: m for m in pc.chamber_measures(None, "house")["measures"]}
    assert [e["id"] for e in by["breaks"]["mostAbove"]] == ["d24", "d23", "d22"]
    assert "new" in [p["id"] for p in by["breaks"]["points"]]
    # Five members share each count: no three of them are "furthest".
    assert by["billsMoved"]["mostBelow"] == [] and by["billsMoved"]["mostAbove"] == []


def _seat(db, model, mid, **kw):
    db.add(model(id=mid, name=kw.pop("name", mid), state="OH", party="D", initials="XX", is_current=True, **kw))


def test_who_joined_partway_in_the_house(db_session, monkeypatch):
    monkeypatch.setattr(pc.settings, "CURRENT_CONGRESS", 119)
    for mid, sworn in (("a", "2025-01-03"), ("b", "2025-01-03"), ("c", "2026-11-12"), ("d", None),
                       ("days_late", "2025-01-14"), ("day_30", "2025-02-02"), ("day_31", "2025-02-03")):
        _seat(db_session, Representative, mid, district=1, sworn_date=sworn)
    db_session.commit()
    assert pc.joined_partway(db_session, "house") == {
        "c": "Joined the House on November 12, 2026", "day_31": "Joined the House on February 3, 2025"}
    # The next Congress: last Congress's dates say nothing about it.
    monkeypatch.setattr(pc.settings, "CURRENT_CONGRESS", 120)
    assert pc.joined_partway(db_session, "house") == {}


def test_who_joined_partway_in_the_senate(db_session, monkeypatch):
    monkeypatch.setattr(pc.settings, "CURRENT_CONGRESS", 119)
    _seat(db_session, Senator, "whole", name="Ann Whole")
    _seat(db_session, Senator, "late", name="Bo Late")
    _seat(db_session, Senator, "days_late", name="Cy Soon")
    assert pc.joined_partway(db_session, "senate") == {}
    for n, (day, people) in enumerate((("2025-01-09", ("Whole",)), ("2025-01-15", ("Whole", "Soon")),
                                     ("2026-12-16", ("Whole", "Soon", "Late"))), 1):
        rc = RollCall(chamber="senate", congress=119, session=1, number=n, date=day)
        db_session.add(rc)
        db_session.flush()
        for last in people:
            db_session.add(RollCallPosition(roll_call_id=rc.id, member_id=f"S-{last}", last_name=last, state="OH",
                                            party="D", position="Not Voting"))
    db_session.commit()
    assert pc.joined_partway(db_session, "senate") == {
        "late": "First listed on a Senate roll call on December 16, 2026"}
