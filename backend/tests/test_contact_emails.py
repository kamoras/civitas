"""Email addresses in served document text (app/contact_emails.py)."""

import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.api import explore
from app.api.action import get_open_comments
from app.api.agencies import _doc
from app.contact_emails import spell_out, spell_out_streamed
from app.entity_feeds import agency_feed
from app.models import Agency, ExploreDocument
from app.pipeline.lexical_index import ensure_lexical_index
from app.services import explore_search, explore_summary
from app.site_search import Fusion, fuse

ADDRESS = "jane.doe@agency.example.gov"
SPELLED = "jane.doe [at] agency.example.gov"
TEXT = f"For further information on the widget forms contact Jane Doe at {ADDRESS}."


@pytest.mark.parametrize("text, served", [
    (TEXT, TEXT.replace(ADDRESS, SPELLED)),
    ("a@x.gov;b_c@y.org", "a [at] x.gov;b_c [at] y.org"),
    # A search snippet with matched terms marked inside the address.
    ("\x02jane\x03@\x02agency\x03.\x02gov\x03", "\x02jane\x03 [at] \x02agency\x03.\x02gov\x03"),
    ("Follow @USTreasury, 5 @ $3.50, https://x.example/@name/p.html", None),
])
def test_only_addresses_are_spelled_out(text, served):
    assert spell_out(text) == (served or text)
    assert spell_out(spell_out(text)) == (served or text)


def test_streamed_text_never_shows_an_address_and_only_grows():
    text = f"Write to {ADDRESS} or b@x.gov by May."
    seen = ""
    for end in range(len(text) + 1):
        now = spell_out_streamed(text[:end])
        assert now.startswith(seen) and "@" not in now
        seen = now
    assert seen == spell_out(text)


@pytest.fixture()
def notice(db_session, freeze_utcnow, monkeypatch):
    freeze_utcnow(datetime(2026, 11, 10, 15))
    monkeypatch.setattr(explore_search, "search_explore_documents", lambda *a, **k: None)
    assert ensure_lexical_index(db_session.get_bind())
    db_session.add(Agency(slug="widgets", fr_id=1, name="Widget Agency", synced_at=datetime(2026, 11, 1)))
    doc = ExploreDocument(
        external_id="fr-reg-2026-10001", doc_type="Notice", source="Federal Register", chamber="Regulatory",
        title="Proposed Collection; Comment Request", summary=TEXT, body=TEXT, date="2026-11-04",
        agency_name="Widget Agency", agency_slug="widgets",
        comment_url="https://www.regulations.gov/commenton/X-1", comments_close_on="2027-01-04",
    )
    db_session.add(doc)
    db_session.commit()
    return doc


async def test_every_route_that_serves_a_notices_text_spells_its_contact_out(
        db_session, notice, fixed_ranking, monkeypatch):
    from fastapi import Response

    monkeypatch.setattr("app.pipeline.fetch.regulations_gov.fetch_comments", AsyncMock(return_value={
        "comments": [{"id": "1", "title": TEXT, "body": TEXT}], "totalElements": 1}))
    found = explore_search.hybrid_search(db_session, "widget forms")
    served = {
        "document": json.loads((await explore.get_explore_document(str(notice.id), db=db_session)).body),
        "comments": json.loads((await explore.get_document_comments(
            None, notice.id, page=1, page_size=25, db=db_session)).body),
        "search": found["results"],
        "site search": fuse([], found["results"], Fusion(k=60, document_weight=1, weak_weight=1, strong_match=1)),
        "open comments": explore_search.browse_documents(db_session, None, commentable=True),
        "action center": get_open_comments(Response(), db=db_session),
        "agency page": _doc(notice, "2026-11-10"),
        "agency feed": repr(agency_feed(db_session, "widgets", ["widgets"])),
    }
    for name, content in served.items():
        text = json.dumps(content)
        assert SPELLED in text, name
        assert ADDRESS not in text, name
    db_session.refresh(notice)
    assert notice.body == notice.summary == TEXT


def test_a_summary_is_served_spelled_out():
    made = {"summary": TEXT, "keyPoints": [TEXT], "impact": TEXT, "truncated": True}
    served = explore_summary._served(made)
    assert ADDRESS not in json.dumps(served) and served["truncated"]
    assert made["summary"] == TEXT
