"""When each House member was sworn in, from the Clerk's member list."""

from app.models import Representative
from app.pipeline.fetch.house_clerk import parse_sworn_dates
from app.services.representative_service import upsert_representative

_MEMBER_DATA = b"""<?xml version="1.0"?>
<MemberData><members>
 <member><statedistrict>AK00</statedistrict><member-info><bioguideID>B001323</bioguideID>
  <sworn-date date="20250103">January  3, 2025</sworn-date></member-info></member>
 <member><statedistrict>CA01</statedistrict><member-info><bioguideID>G000607</bioguideID>
  <sworn-date date="20260610">June 10, 2026</sworn-date></member-info></member>
 <member><statedistrict>FL20</statedistrict><member-info><bioguideID></bioguideID>
  <sworn-date date=""/></member-info></member>
</members></MemberData>"""


def test_the_clerk_list_gives_each_members_sworn_in_date():
    assert parse_sworn_dates(_MEMBER_DATA) == {"B001323": "2025-01-03", "G000607": "2026-06-10"}
    assert parse_sworn_dates(b"<not xml") == {}


def test_a_run_that_could_not_read_the_list_keeps_the_stored_date(db_session):
    base = {"id": "ca-1", "name": "Rep", "state": "CA", "district": 1, "party": "R"}
    upsert_representative(db_session, {**base, "swornDate": "2026-06-10"})
    upsert_representative(db_session, base)
    assert db_session.get(Representative, "ca-1").sworn_date == "2026-06-10"
