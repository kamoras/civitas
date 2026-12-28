"""Time in a chamber from Congress.gov's terms (app/tenure.py): a gap is
never time served, and the profile's line says which years."""

import json
from datetime import datetime

import pytest

from app.models import ApiCache, Senator
from app.services.member_boxes import tenure_line
from app.tenure import HOUSE, SENATE, chamber_terms, service_line, service_spans, years_served


def _terms(chamber, *years):
    return [{"chamber": chamber, "startYear": a, **({"endYear": b} if b else {})} for a, b in years]


RETURNED = _terms(SENATE, *((y, y + 2) for y in range(2007, 2025, 2)), (2026, None))


@pytest.mark.parametrize("terms, year, spans, served, line", [
    pytest.param(RETURNED, 2026, [(2007, 2025), (2026, None)], 18,
                 "in the Senate since 2026, and 2007 to 2025", id="left_and_came_back"),
    pytest.param(RETURNED, 2027, [(2007, 2025), (2026, None)], 19,
                 "in the Senate since 2026, and 2007 to 2025", id="the_gap_stays_out_later"),
    pytest.param(_terms(SENATE, (2021, 2023), (2023, 2025), (2025, 2027)), 2026, [(2021, None)], 5,
                 "in the Senate since 2021", id="a_dated_term_still_under_way"),
    pytest.param(_terms(SENATE, (2021, None), (2009, None)), 2026, [(2009, None)], 17,
                 "in the Senate since 2009", id="no_end_years_is_unbroken"),
    pytest.param(_terms(SENATE, (2007, 2025)), 2026, [(2007, 2025)], 18, None,
                 id="a_record_older_than_the_return_names_no_start"),
    pytest.param([], 2026, [], 0, None, id="no_terms"),
])
def test_service(terms, year, spans, served, line):
    got = service_spans(chamber_terms(SENATE, {"terms": terms}), year)
    assert got == spans
    assert years_served(got, year) == served
    assert service_line(got, SENATE) == line


def test_the_member_list_adds_a_newer_term_and_never_hides_a_gap():
    folded = {"terms": {"item": _terms(SENATE, (2007, None))}}
    assert service_spans(chamber_terms(SENATE, {"terms": RETURNED}, folded), 2026)[0] == (2007, 2025)
    newer = {"terms": {"item": _terms(SENATE, (2026, None))}}
    assert service_spans(chamber_terms(SENATE, {"terms": RETURNED[:-1]}, newer), 2026)[-1] == (2026, None)


def test_only_the_asked_chamber_counts():
    terms = _terms(HOUSE, (2015, 2017), (2017, 2019)) + _terms(SENATE, (2019, None))
    assert service_spans(chamber_terms(SENATE, {"terms": terms}), 2026) == [(2019, None)]


def test_the_profile_line_reads_the_stored_record(db_session, freeze_utcnow):
    freeze_utcnow(datetime(2026, 12, 27, 12))
    member = Senator(id="back", name="Back Again", state="OH", party="D", initials="BA", bioguide_id="B1",
                     is_current=True)
    db_session.add(member)
    db_session.commit()
    assert tenure_line(db_session, "senate", member) is None  # no record stored
    db_session.add(ApiCache(tier="congress", cache_key="member-detail-B1", data_json=json.dumps({"terms": RETURNED})))
    db_session.commit()
    assert tenure_line(db_session, "senate", member) == "in the Senate since 2026, and 2007 to 2025"
    member.is_current = False
    assert tenure_line(db_session, "senate", member) is None
