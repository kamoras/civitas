"""Tests for the Supreme Court opinion fetcher.

Tests the Oyez API response parsing, date conversion, HTML stripping,
and deduplication logic without making real HTTP requests.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.pipeline.fetch.supreme_court import (
    _strip_html,
    _unix_to_date,
    fetch_scotus_cases,
    justice_for_code,
    parse_slip_opinions,
)


@pytest.mark.parametrize("raw, expected", [
    pytest.param("<p>Hello <b>world</b></p>", "Hello world", id="removes_tags"),
    pytest.param("", "", id="empty"),
    pytest.param(None, "", id="none"),
    pytest.param("No tags here", "No tags here", id="plain_text_unchanged"),
    pytest.param("  <p>text</p>  ", "text", id="strips_whitespace"),
])
def test_strip_html(raw, expected):
    assert _strip_html(raw) == expected


@pytest.mark.parametrize("ts, expected", [
    pytest.param(1740117600, "2025-02-21", id="valid_timestamp"),
    pytest.param(None, "", id="none_returns_empty"),
    pytest.param(0, "1970-01-01", id="zero_returns_date"),
])
def test_unix_to_date(ts, expected):
    assert _unix_to_date(ts) == expected


class TestFetchScotusCases:
    SAMPLE_CASE = {
        "ID": 63649,
        "name": "Williams v. Reed",
        "docket_number": "23-191",
        "timeline": [
            {"event": "Granted", "dates": [1705039200]},
            {"event": "Argued", "dates": [1728277200]},
            {"event": "Decided", "dates": [1740117600]},
        ],
        "question": "<p>Does a Section 1983 claim require exhaustion?</p>",
        "citation": {"volume": "604", "page": "123", "year": "2025"},
        "term": "2024",
        "description": "The Court held that exhaustion is not required.",
        "justia_url": "https://supreme.justia.com/cases/federal/us/604/23-191/",
    }

    def _mock_client(self, cases: list[dict]):
        """Build a mock httpx.AsyncClient that returns the given cases."""
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = cases

        client = AsyncMock()
        client.get = AsyncMock(return_value=response)
        return client

    @pytest.mark.asyncio
    async def test_basic_parse(self):
        client = self._mock_client([self.SAMPLE_CASE])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert len(results) == 1
        r = results[0]
        assert r["title"] == "Williams v. Reed (No. 23-191)"
        assert r["date"] == "2025-02-21"
        assert r["doc_type"] == "Supreme Court Opinion"
        assert r["chamber"] == "Judicial"
        assert "exhaustion" in r["summary"].lower()
        assert "604 U.S. 123" in r["body"]
        assert r["url"] == "https://www.supremecourt.gov/docket/docketfiles/html/public/23-191.html"
        assert r["external_id"] == "scotus-2024-23-191"

    @pytest.mark.asyncio
    async def test_skips_undecided_cases(self):
        undecided = {
            **self.SAMPLE_CASE,
            "timeline": [{"event": "Granted", "dates": [1705039200]}],
        }
        client = self._mock_client([undecided])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_deduplication(self):
        client = self._mock_client([self.SAMPLE_CASE, self.SAMPLE_CASE])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert len(results) == 1

    @pytest.mark.asyncio
    async def test_html_stripped_from_question(self):
        client = self._mock_client([self.SAMPLE_CASE])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert "<p>" not in results[0]["body"]
        assert "</p>" not in results[0]["body"]

    @pytest.mark.asyncio
    async def test_missing_citation_handled(self):
        case = {**self.SAMPLE_CASE, "citation": {}}
        client = self._mock_client([case])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert len(results) == 1
        assert "U.S." not in results[0]["body"]

    @pytest.mark.asyncio
    async def test_api_error_handled(self):
        response = MagicMock()
        response.status_code = 500
        client = AsyncMock()
        client.get = AsyncMock(return_value=response)
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert results == []

    @pytest.mark.asyncio
    async def test_multiple_terms(self):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = [self.SAMPLE_CASE]

        case_2023 = {
            **self.SAMPLE_CASE,
            "docket_number": "22-448",
            "name": "CFPB v. CFSA",
        }
        response_2023 = MagicMock()
        response_2023.status_code = 200
        response_2023.json.return_value = [case_2023]

        missing = MagicMock(status_code=404)

        async def get(url, **kwargs):
            if "slipopinion" in url:
                return missing
            return response if kwargs["params"]["filter"] == "term:2024" else response_2023

        client = AsyncMock()
        client.get = AsyncMock(side_effect=get)
        results = await fetch_scotus_cases(client, terms=["2024", "2023"])
        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_no_description_uses_question_as_summary(self):
        case = {**self.SAMPLE_CASE, "description": None}
        client = self._mock_client([case])
        results = await fetch_scotus_cases(client, terms=["2024"])
        assert "1983" in results[0]["summary"]


SLIP = (Path(__file__).parent / "fixtures" / "scotus_slipopinion_25.html").read_text()
SITTING = [("John G. Roberts, Jr.", "Roberts"), ("Clarence Thomas", "Thomas"), ("Samuel A. Alito, Jr.", "Alito"),
           ("Brett M. Kavanaugh", "Kavanaugh"), ("Amy Coney Barrett", "Barrett"), ("Ketanji Brown Jackson", "Jackson")]


def test_the_courts_slip_opinion_table_gives_pdf_author_and_holding():
    slips = parse_slip_opinions(SLIP)
    assert slips["24-43"]["pdf"] == "https://www.supremecourt.gov/opinions/25pdf/24-43_2b35.pdf"
    assert slips["24-43"]["author"] == "BK"
    assert slips["24-43"]["holding"].startswith("Title IX allows schools")
    assert slips["26A388"]["author"] == "PC"


@pytest.mark.parametrize("code,name", [
    ("BK", "Brett M. Kavanaugh"), ("R", "John G. Roberts, Jr."), ("A", "Samuel A. Alito, Jr."),
    ("AB", "Amy Coney Barrett"), ("KJ", "Ketanji Brown Jackson"), ("PC", None), ("ZZ", None),
])
def test_an_author_code_names_one_sitting_justice(code, name):
    assert justice_for_code(code, SITTING) == name


@pytest.mark.asyncio
async def test_a_decided_case_links_its_opinion_and_names_its_author():
    case = {**TestFetchScotusCases.SAMPLE_CASE, "docket_number": "24-43", "name": "West Virginia v. B.P.J."}

    async def get(url, **kwargs):
        if "slipopinion" in url:
            return MagicMock(status_code=200, text=SLIP)
        return MagicMock(status_code=200, json=MagicMock(return_value=[case]))

    client = AsyncMock()
    client.get = AsyncMock(side_effect=get)
    docs = await fetch_scotus_cases(client, terms=["2025"], justices=SITTING)
    [doc] = [d for d in docs if d["external_id"] == "scotus-2025-24-43"]
    assert doc["url"].endswith("24-43_2b35.pdf") and doc["politician_name"] == "Brett M. Kavanaugh"
    assert doc["summary"].startswith("Title IX allows schools")


@pytest.mark.asyncio
async def test_an_opinion_oyez_has_not_marked_decided_is_kept_from_the_courts_list():
    """The whole list is stored: one opinion through Oyez's case, the rest
    from the Court's own row."""
    decided = {**TestFetchScotusCases.SAMPLE_CASE, "docket_number": "24-43", "name": "Oyez's name"}

    async def get(url, **kwargs):
        if "slipopinion" in url:
            return MagicMock(status_code=200, text=SLIP)
        return MagicMock(status_code=200, json=lambda: [decided, {"docket_number": "26A388", "name": "Pending"}])

    docs = await fetch_scotus_cases(AsyncMock(get=AsyncMock(side_effect=get)), terms=["2025"], justices=SITTING)
    slips = parse_slip_opinions(SLIP)
    assert {d["external_id"] for d in docs} == {f"scotus-2025-{docket}" for docket in slips}
    assert len(docs) == len(slips)
    by_id = {d["external_id"]: d for d in docs}
    assert by_id["scotus-2025-24-43"]["title"] == "Oyez's name (No. 24-43)"
    listed = by_id["scotus-2025-26A388"]
    assert listed["title"] == f"{slips['26A388']['name']} (No. 26A388)" and slips["26A388"]["name"]
    assert listed["url"].endswith(".pdf") and listed["date"] == slips["26A388"]["date"]
    assert all(d["identifiers"] == [f"scotusop:{d['external_id'].removeprefix('scotus-2025-')}"] for d in docs)
