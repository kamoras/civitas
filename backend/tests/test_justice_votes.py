"""Tests for justice_votes.py's Oyez case-vote fetcher.

Real shape verified live against api.oyez.org (2026-08 audit): a case's
`decisions` array can hold more than one entry — Moyle v. United States
(2023-23-726) has both a "dismissal - improvidently granted" decision (5-4)
and a separate "per curiam" decision (6-3) for the same docket, with some
justices voting differently between the two. Flattening every decision's
votes wrote 2 rows per justice for cases like this — see JusticeVote's and
fetch_case_votes' docstrings.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.pipeline.fetch import justice_votes
from app.pipeline.fetch.justice_votes import decided_on, fetch_case_votes


def _json_response(payload):
    resp = MagicMock()
    resp.status_code = 200
    resp.json = MagicMock(return_value=payload)
    return resp


async def _crawl(case_replies, docket, term="2023", slips=None):
    """fetch_case_votes over a term whose case list holds just this case,
    which answers with `case_replies` in turn; `slips` is the Court's own
    list (None when it can't be read)."""
    client = MagicMock()
    client.get = AsyncMock(side_effect=[
        _json_response([{"docket_number": docket, "href": "http://x/case"}]), *case_replies,
    ])
    with patch.object(justice_votes, "fetch_slip_opinions", AsyncMock(return_value=slips)), \
         patch.object(justice_votes.asyncio, "sleep", AsyncMock()):
        return await fetch_case_votes(client, terms=[term])


async def _fetch_one_case(case_data, docket, term="2023", slips=None):
    return (await _crawl([_json_response(case_data)], docket, term, slips or {})).votes


def _decided_timeline(date_ms):
    return [{"event": "Decided", "dates": [date_ms]}]


def _vote(name, identifier, vote, opinion="none"):
    return {"member": {"name": name, "identifier": identifier}, "vote": vote, "opinion_type": opinion}


class TestFetchCaseVotes:
    @pytest.mark.asyncio
    async def test_a_case_with_two_decisions_yields_one_row_per_justice(self):
        """Moyle's real shape: dismissal-DIG (5-4) then per curiam (6-3),
        Jackson voting majority in one and minority in the other. Only
        one row per justice should come out, from the LAST decision."""
        case_data = {
            "name": "Moyle v. United States",
            "timeline": _decided_timeline(1700000000),
            "decisions": [
                {
                    "decision_type": "dismissal - improvidently granted",
                    "majority_vote": 5, "minority_vote": 4,
                    "votes": [
                        _vote("John Roberts", "roberts", "majority"),
                        _vote("Ketanji Brown Jackson", "jackson", "majority"),
                    ],
                },
                {
                    "decision_type": "per curiam",
                    "majority_vote": 6, "minority_vote": 3,
                    "votes": [
                        _vote("John Roberts", "roberts", "majority"),
                        _vote("Ketanji Brown Jackson", "jackson", "minority", "dissent"),
                    ],
                },
            ],
        }
        votes = await _fetch_one_case(case_data, "23-726")

        jackson_votes = [v for v in votes if v["justice_id"] == "jackson"]
        assert len(jackson_votes) == 1
        # The last decision (per curiam) is the one kept.
        assert jackson_votes[0]["vote"] == "minority"
        assert jackson_votes[0]["opinion_type"] == "dissent"
        assert jackson_votes[0]["majority_votes"] == 6
        assert jackson_votes[0]["minority_votes"] == 3

        roberts_votes = [v for v in votes if v["justice_id"] == "roberts"]
        assert len(roberts_votes) == 1

    @pytest.mark.asyncio
    async def test_a_normal_single_decision_case_is_unaffected(self):
        case_data = {
            "name": "A Normal Case",
            "timeline": _decided_timeline(1700000000),
            "decisions": [
                {
                    "decision_type": "majority opinion",
                    "majority_vote": 9, "minority_vote": 0,
                    "votes": [_vote("John Roberts", "roberts", "majority")],
                },
            ],
        }
        votes = await _fetch_one_case(case_data, "23-1")

        assert len(votes) == 1
        assert votes[0]["justice_id"] == "roberts"
        assert votes[0]["case_id"] == "scotus-2023-23-1"

    @pytest.mark.asyncio
    async def test_a_case_with_no_decisions_yields_nothing(self):
        case_data = {"name": "Undecided", "timeline": _decided_timeline(1700000000), "decisions": []}
        votes = await _fetch_one_case(case_data, "23-2")
        assert votes == []

    @pytest.mark.asyncio
    async def test_a_case_with_no_decided_date_yields_nothing(self):
        case_data = {
            "name": "Not Yet Decided",
            "timeline": [],
            "decisions": [{"votes": [_vote("John Roberts", "roberts", "majority")]}],
        }
        votes = await _fetch_one_case(case_data, "23-3")
        assert votes == []


class TestDuplicateJusticeInOneDecision:
    """Live, 2025 term: Oyez lists Ketanji Brown Jackson twice in Enbridge
    Energy v. Nessel (24-783) and Hencely v. Fluor (24-924), with Barrett
    and Gorsuch missing. The second row broke JusticeVote's key and rolled
    back every Sunday's justice refresh."""

    async def _votes(self, decision_votes):
        case_data = {
            "name": "Enbridge Energy, LP v. Nessel",
            "timeline": _decided_timeline(1700000000),
            "decisions": [{"majority_vote": 9, "minority_vote": 0, "votes": decision_votes}],
        }
        return await _fetch_one_case(case_data, "24-783", term="2025")

    @pytest.mark.asyncio
    async def test_identical_duplicate_rows_are_one_vote(self):
        votes = await self._votes([
            _vote("Sonia Sotomayor", "sonia_sotomayor", "majority", "majority"),
            _vote("Ketanji Brown Jackson", "ketanji_brown_jackson", "majority"),
            _vote("Ketanji Brown Jackson", "ketanji_brown_jackson", "majority"),
        ])
        assert sorted(v["justice_id"] for v in votes) == ["ketanji_brown_jackson", "sonia_sotomayor"]

    @pytest.mark.asyncio
    async def test_conflicting_duplicate_rows_leave_that_vote_out(self):
        votes = await self._votes([
            _vote("Sonia Sotomayor", "sonia_sotomayor", "majority"),
            _vote("Ketanji Brown Jackson", "ketanji_brown_jackson", "majority"),
            _vote("Ketanji Brown Jackson", "ketanji_brown_jackson", "minority"),
        ])
        assert [v["justice_id"] for v in votes] == ["sonia_sotomayor"]


class TestCasesTheCrawlUsedToDrop:
    """Live, 2026-12-28: 14 argued cases the Court had decided were missing."""

    CASE = {
        "name": "Havana Docks Corp. v. Royal Caribbean Cruises, Ltd.",
        "timeline": [{"event": "Argued", "dates": [1771826400]}],
        "decisions": [{"majority_vote": 8, "minority_vote": 1,
                       "votes": [_vote("Clarence Thomas", "clarence_thomas", "majority", "majority")]}],
    }

    @pytest.mark.asyncio
    async def test_a_case_oyez_never_marked_decided_takes_the_courts_date(self):
        [vote] = await _fetch_one_case(self.CASE, "24-983", "2025", {"24-983": {"date": "2026-05-21"}})
        assert vote["decided_date"] == "2026-05-21" and vote["majority_votes"] == 8

    @pytest.mark.asyncio
    async def test_the_courts_date_wins_over_oyezs(self):
        case = {**self.CASE, "timeline": _decided_timeline(1785301200)}  # Slaughter, a month late at Oyez
        [vote] = await _fetch_one_case(case, "25-332", "2025", {"25-332": {"date": "2026-06-29"}})
        assert vote["decided_date"] == "2026-06-29"

    @pytest.mark.asyncio
    async def test_a_read_that_fails_once_is_asked_again(self):
        got = await _crawl([MagicMock(status_code=503), _json_response(self.CASE)], "24-983", "2025",
                           {"24-983": {"date": "2026-05-21"}})
        assert len(got.votes) == 1 and not got.unread_cases

    @pytest.mark.asyncio
    async def test_a_case_that_cant_be_read_is_named_not_passed_over(self):
        got = await _crawl([MagicMock(status_code=503), httpx.ReadTimeout("slow")], "24-568", "2025", {})
        assert got.votes == [] and got.unread_cases == {"scotus-2025-24-568"}

    @pytest.mark.asyncio
    async def test_votes_with_no_date_are_unread_while_the_courts_list_is(self):
        got = await _crawl([_json_response(self.CASE)], "24-983", "2025", None)
        assert got.unread_cases == {"scotus-2025-24-983"}

    @pytest.mark.asyncio
    async def test_a_term_that_cant_be_listed_is_named(self):
        client = MagicMock(get=AsyncMock(return_value=MagicMock(status_code=500)))
        with patch.object(justice_votes.asyncio, "sleep", AsyncMock()):
            got = await fetch_case_votes(client, terms=["2025"])
        assert got.unread_terms == {"2025"}

    @pytest.mark.parametrize("events,slip,expected", [
        pytest.param(["Argued", "Decided"], {"date": "2026-06-29"}, "2026-06-29", id="the_courts_date_first"),
        pytest.param(["Argued", "Decided"], None, "2025-02-21", id="oyezs_until_posted"),
        pytest.param(["Argued"], {"date": "2026-05-21"}, "2026-05-21", id="oyez_never_marked_it_decided"),
        pytest.param(["Argued"], None, None, id="pending"),
        pytest.param([], {"date": "2026-01-26"}, None, id="unargued_per_curiam"),
    ])
    def test_when_a_case_was_decided(self, events, slip, expected):
        assert decided_on({"timeline": [{"event": e, "dates": [1740117600]} for e in events]}, slip) == expected
