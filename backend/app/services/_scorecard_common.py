"""What the Senate and House services share: a member's figures as the page
and the public API serve them, and the votes lists' search and date range.
"""

import json
import string
from datetime import date, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, String, cast, func, or_
from sqlalchemy.orm import Query, Session

from app.config import settings
from app.district_lean import lean_for as computed_lean_for
from app.models import RollCall, ScoreSnapshot
from app.pipeline.analyze.party_line_record import load_record
from app.pipeline.analyze.member_figures import (
    _seat_pvi,
    funding_share_base,
    member_figures,
    party_line_tally,
    stored_bills_status,
)
from app.pipeline.fetch.district_pvi import lines_congress, lines_of
from app.pipeline.transform.normalize_votes import stored_vote
from app.score_display import thin_dimensions
from app.score_keeping import held, load_breakdown
from app.services.bill_record import bill_label, canonical_bill_id, roll_call_summaries, typed_bill_number
from app.services.score_findings import add_findings
from app.services.word_search import matching_keys
from app.time_utils import CONGRESS_TZ, utcnow

# The votes list's date ranges (`period` on the votes endpoints).
VOTE_PERIOD_PATTERN = "^(all|congress|month)$"
# "month" is the last 30 days, not the calendar month: a calendar month is
# empty for its first days, and for every day of a recess month, when a
# reader asking what a member voted on lately still wants the answer.
VOTE_PERIOD_MONTH_DAYS = 30



def pac_share_pct(entity: Any) -> float:
    """PAC money as a percentage of contributions (0-100, unrounded), over
    the same base every funding share uses (member_figures.
    funding_share_base); 0 when nothing was raised. The one place this is
    worked out for display: the site shows it and sorts by it, rather than
    each page dividing for itself."""
    base = funding_share_base({"totalContributions": entity.total_contributions, "totalRaised": entity.total_raised})
    return (entity.total_from_pacs or 0) / base * 100 if base > 0 else 0.0

def vote_period_start(period: str) -> str | None:
    """The first date (YYYY-MM-DD, the stored votes' format) a votes list
    over `period` includes, or None for every vote: "month" the last
    VOTE_PERIOD_MONTH_DAYS days, counted on the Capitol's calendar;
    "congress" from January 3 of the Congress in office (the 20th
    Amendment; settings.CURRENT_CONGRESS)."""
    if period == "month":
        today = utcnow().replace(tzinfo=timezone.utc).astimezone(CONGRESS_TZ).date()
        return (today - timedelta(days=VOTE_PERIOD_MONTH_DAYS)).isoformat()
    if period == "congress":
        return date(1789 + (settings.CURRENT_CONGRESS - 1) * 2, 1, 3).isoformat()
    return None


def vote_search(base_q: Query, model: Any, q: str) -> ColumnElement[bool]:
    """The condition for a member's stored votes (KeyVote / RepKeyVote)
    matching a reader's search: the bill number as typed in any spelling
    ("HR 123", "h.r.123", "hr12" while typing — matched as a prefix with
    the dots and spaces left out, so "S 1" doesn't find "S. Res. 15", and
    only when it has a digit), or every word of it in the bill's title, the
    vote's description or its roll call's question and title, matched as
    the bill list matches titles (word_search: stemmed, as word starts, in
    any order), so "flag burning" finds a vote on the "Flag Burners Act".

    `base_q` is the member's own (indexed) query: the words are matched
    over its few hundred rows, and their roll calls once, in Python."""
    text = q.strip()
    votes = base_q.with_entities(model.id, model.bill_name, model.description, model.roll_call).all()
    ref = (RollCall.chamber + "-" + cast(RollCall.congress, String) + "-" + cast(RollCall.session, String)
           + "-" + cast(RollCall.number, String))
    refs = {v.roll_call for v in votes if v.roll_call}
    asked = {
        r: f"{question or ''} {title or ''}"
        for r, question, title in (
            base_q.session.query(ref, RollCall.question, RollCall.title).filter(ref.in_(refs)).all()
            if refs else []
        )
    }
    found = matching_keys(
        ((str(v.id), v.bill_name or "", v.description or "", asked.get(v.roll_call, "")) for v in votes),
        n_texts=3,
        q=text,
    )
    conditions = [model.id.in_([int(k) for k in found])]
    number = typed_bill_number(text)
    if number:
        bare = func.replace(func.replace(func.upper(model.bill_id), ".", ""), " ", "")
        if number.isdigit():  # "123" alone: the number, of any bill type
            bare = func.ltrim(bare, string.ascii_uppercase)
        conditions.append(bare.startswith(number, autoescape=True))
    return or_(*conditions)


def _vote_dict(v: Any) -> dict:
    return stored_vote(v.id, v.bill_id, v.voted_with_party)


def _stored_voting_record(entity: Any) -> dict:
    """The member's votes as member_figures reads them: the stored key and
    recent votes and the whole-Congress party-line record."""
    return {
        "keyVotes": [_vote_dict(v) for v in entity.key_votes if v.vote_category == "key"],
        "recentVotes": [_vote_dict(v) for v in entity.key_votes if v.vote_category == "recent"],
        "partyLineRecord": load_record(entity.party_line_record),
    }


def party_line_counts(entity: Any) -> tuple[int, int, float]:
    """(votes with the party, breaks, with-party share 0-100) on party-line
    votes (member_figures.party_line_tally): the profile's voting record and
    its party-line figures state the same counts."""
    breaks, n = party_line_tally(_stored_voting_record(entity))
    return n - breaks, breaks, (round((n - breaks) / n * 100, 1) if n else 0.0)


def record_quality(entity: Any) -> dict:
    """How much record backs the member's figures, and which run's they are
    when the latest couldn't read them (schemas.RecordQualitySchema)."""
    confidence = json.loads(entity.score_confidence or "{}")
    return {
        "promisePersistence": None,
        "confidence": confidence or None,
        "held": held(entity),
        "thinData": thin_dimensions(confidence),
    }


def member_from_rows(entity: Any) -> dict:
    """A loaded Senator's or Representative's stored rows as
    member_figures reads a member."""
    return {
        "name": entity.name,
        "state": entity.state,
        "party": entity.party,
        "district": getattr(entity, "district", None),  # a Senator has none
        "yearsInOffice": entity.years_in_office,
        "funding": {
            "totalRaised": entity.total_raised,
            "totalContributions": entity.total_contributions,
            "totalFromPACs": entity.total_from_pacs,
            "smallDonorPercentage": entity.small_donor_percentage,
        },
        "votingRecord": {
            # Only differs from party for an Independent (the party they caucus with).
            "effectiveParty": getattr(entity, "caucus_party", None),
            **_stored_voting_record(entity),
        },
        "sponsoredBills": [
            {
                "billType": sb.bill_type,
                "isLaw": sb.is_law,
                "latestAction": sb.latest_action,
                "stage": sb.stage,
            }
            for sb in entity.sponsored_bills
        ],
        "sponsoredBillsUnavailable": stored_bills_status(entity) == "unavailable",
    }


def related_votes(db: Session, bill_ids: list[str], key_votes: list) -> list[dict]:
    """A donor-vote match's related bills with the member's own vote on
    each: the member's Yea or Nay, read from their stored vote rows, and the
    roll call it was cast in as the chamber recorded it (its question, so a
    cloture vote never reads as passage). One entry per roll call, in the
    match's bill order. The panel had only the bill ids and a cut sentence
    ("Voted Yea on A joint resolution providing for … chapter 8 of…") for
    all 129 matches on 2026-10-15.

    `billId` is the bill in the site's spelling (a House roll call's
    synthetic "HouseRC-…" id is replaced by the roll call's bill, else
    null); `rollCall` is null for a row stored before its roll call was
    recorded."""
    order = {b: i for i, b in enumerate(bill_ids)}
    rows = sorted(
        (v for v in key_votes if v.bill_id in order and v.vote in ("Yea", "Nay")),
        key=lambda v: (order[v.bill_id], v.date or "", v.roll_call or ""),
    )
    summaries = roll_call_summaries(db, [v.roll_call for v in rows])
    out: list[dict] = []
    seen: set[tuple] = set()
    for v in rows:
        # A vote is stored once per category it is listed in ("key" and
        # "recent"): the same roll call counts once.
        key = (v.bill_id, v.roll_call or v.date, v.vote)
        if key in seen:
            continue
        seen.add(key)
        rc = summaries.get(v.roll_call)
        # The site's spelling ("SJRES.196"), whichever one the vote row or
        # the roll call stored; a House roll call's synthetic id is none.
        bill_id = canonical_bill_id((rc or {}).get("billId") or v.bill_id)
        out.append({
            "billId": bill_id,
            "label": bill_label(bill_id) if bill_id else None,
            "title": (rc or {}).get("title") or v.bill_name or "",
            "vote": v.vote,
            "date": v.date,
            "rollCall": rc,
        })
    return out


def score_breakdown(db: Session, entity: Any) -> dict:
    """A loaded Senator's or Representative's figures per dimension, with
    the party-line breaks counted (and the flank breaks that aren't) as the
    chamber recorded each roll call: the member's vote and how each party
    split. Each dimension also carries its one-sentence finding
    (score_findings).

    The figures are the ones the member's last run worked out and stored
    (`basis` "scored", the run's own), so the page and that day's snapshot agree even when a
    record has moved since: the hourly bill refresh can record a bill
    becoming law after the night's run. A dimension the stored row lacks is
    worked out now (`basis` "recomputed")."""
    member = member_from_rows(entity)
    district = member["district"]
    # A House member's seat is read on the district lines the stored figures
    # were, which differ from the sitting ones between a change of Congress
    # and the next House run (or for good, for a member who left then): see
    # district_pvi.lines_of. A senator's (None) reads the sitting lines,
    # which no state lean depends on.
    with lines_of(getattr(entity, "district_lines_congress", None) if district is not None else None):
        live = member_figures(member)
        # The seat's lean as the expected break rate reads it (Cook's), and
        # beside it the one Civitas computes from precinct returns.
        seat_lean = {
            "cookPvi": _seat_pvi(member["state"], district),
            "computedLean": (
                computed_lean_for(member["state"], district, lines_congress()) if district is not None else None
            ),
            "linesCongress": lines_congress() if district is not None else None,
        }
    kept, _ = load_breakdown(entity)
    kept = kept or {}
    breakdown = {
        key: {
            "basis": "scored" if key in kept else "recomputed",
            "facts": (kept[key] if key in kept else part).get("facts"),
        }
        for key, part in live.items()
    }
    record = member["votingRecord"]["partyLineRecord"]
    facts = breakdown["constituentAlignment"]["facts"]
    if record and facts is not None:
        listed = (record.get("breaks") or []) + (record.get("flankBreaks") or [])
        summaries = roll_call_summaries(db, [b.get("rollCall") for b in listed])
        for key, served_as in (("breaks", "breakVotes"), ("flankBreaks", "flankBreakVotes")):
            facts[served_as] = [
                {"vote": b.get("vote"), "rollCall": summaries.get(b.get("rollCall"))}
                for b in record.get(key) or []
            ]
    if facts is not None:
        facts["seatLean"] = seat_lean
    return add_findings(breakdown, "senate" if district is None else "house")


def latest_snapshot(db: Session, entity_type: str, member_id: str) -> ScoreSnapshot | None:
    """The member's newest snapshot: the run that stored the figures a
    profile, a breakdown and the public API publish."""
    return (
        db.query(ScoreSnapshot)
        .filter(ScoreSnapshot.entity_type == entity_type, ScoreSnapshot.entity_id == member_id)
        .order_by(ScoreSnapshot.date.desc())
        .first()
    )


def score_method(snapshot: ScoreSnapshot | None) -> dict:
    """Which method version stored the figures, and when: what a citation of
    one needs."""
    return {
        "algorithm_version": snapshot.algorithm_version if snapshot else None,
        "scored_on": snapshot.date if snapshot else None,
    }
