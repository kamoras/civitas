"""A year of Congress and its federal election, in boxes (/year/2026).

Every figure is counted here from rows the site already holds: the Daily
Digest and roll calls (congress_service), Congress.gov's list of laws, the
nominations and the election archive. Every line is a fixed template around
those counts, or the source's own words; nothing is generated. No member is
ranked or named as a best or a worst (AGENTS.md section 3): a "closest" list
orders votes and races, by one figure the box states.

A part the site holds nothing for is left out, never shown as zero: an odd
year has no general election, and a year before the record began is a 404.
"""

from collections import Counter
from datetime import date

from sqlalchemy.orm import Session

from app.api.election_archive import archived_record
from app.config import settings
from app.models import CongressDay, Nomination, RollCall
from app.pipeline.congress_activity import eastern_today
from app.pipeline.fetch.congress import congress_of_date
from app.readout import seat_name
from app.services import congress_service as cs
from app.services import nomination_service
from app.services.bill_journey import long_date
from app.state_names import STATE_NAMES

_CHAMBER = {"senate": "Senate", "house": "House"}
# How many of an ordered list a box shows.
LISTED = 5
_CONGRESS_SOURCE = "Congressional Record (Daily Digest), senate.gov, clerk.house.gov, Congress.gov"
_ELECTION_SOURCE = "Each state's election office, as archived by Civitas"


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _box(box_id: str, kicker: str, title: str, dek: str, *, value: int | None = None, caption: str = "",
         href: str | None = None, link: str = "", rows: list[dict] | None = None, more: str = "") -> dict:
    return {
        "id": box_id, "kicker": kicker, "title": title, "dek": dek,
        "figure": None if value is None else {
            "type": "stat", "value": value, "text": f"{value:,}", "caption": caption},
        "link": {"href": href, "label": link} if href else None,
        "rows": rows or [], "more": more,
    }


def _vote_row(rc: RollCall) -> dict:
    # The House's record often leaves the title to the bill it names.
    about = rc.title or cs.bill_label(rc.bill_id) or ""
    return {
        "href": f"/congress/votes/{rc.chamber}/{rc.congress}/{rc.session}/{rc.number}",
        "label": f"{_CHAMBER[rc.chamber]} vote {rc.number}: {rc.yeas} to {rc.nays}",
        "text": " · ".join(t for t in (rc.question, about) if t),
        "note": " · ".join(t for t in (rc.result, long_date(rc.date)) if t),
    }


def _law_row(law: dict) -> dict:
    return {
        "href": f"/congress/bills/{law['billId']}?congress={law['congress']}",
        "label": law["billLabel"], "text": law["name"], "note": long_date(law["date"]),
    }


def _busiest_box(votes: list[RollCall]) -> dict | None:
    if not votes:
        return None
    # The earliest of days that tie.
    day, n = min(Counter(v.date for v in votes).items(), key=lambda kv: (-kv[1], kv[0]))
    by_chamber = Counter(v.chamber for v in votes if v.date == day)
    parts = [f"{by_chamber[c]} in the {_CHAMBER[c]}" for c in cs.CHAMBERS if by_chamber[c]]
    return _box("busiest", "Busiest day", long_date(day),
                f"The most record votes of any day: {' and '.join(parts)}.",
                value=n, caption="record votes", href=f"/congress/{day}", link="That day in Congress")


def _longest_box(rows: list[CongressDay]) -> dict | None:
    timed = [(m, r) for r in rows if r.in_session
             and (m := cs.minutes_in_session(r.convened_at, r.adjourned_at)) is not None]
    if not timed:
        return None
    minutes, row = min(timed, key=lambda t: (-t[0], t[1].date, t[1].chamber))
    hours, rest = divmod(minutes, 60)
    length = " and ".join(p for p in (_n(hours, "hour") if hours else "", _n(rest, "minute") if rest else "") if p)
    return _box("longest", "Longest sitting", long_date(row.date),
                f"From {row.convened_at} to {row.adjourned_at}, the {_CHAMBER[row.chamber]} sat for {length}. "
                "Sittings that ran past midnight aren't timed.",
                href=f"/congress/{row.date}", link="That day in Congress")


def _nominations_box(db: Session, year: int, congress: int) -> dict | None:
    held = db.query(Nomination).filter(Nomination.congress == congress).count()
    if not held or not nomination_service.backfill(db, congress, held)["complete"]:
        return None  # still being read: a count would be short
    confirmed = db.query(Nomination).filter(
        Nomination.congress == congress, Nomination.status == "confirmed",
        Nomination.status_date >= f"{year}-01-01", Nomination.status_date <= f"{year}-12-31",
    ).all()
    kinds = Counter(nomination_service.kind_of(r) for r in confirmed)
    civilian = kinds["civilian"] + kinds["judicial"]
    if not civilian:
        return None
    return _box("nominations", "Nominations", "Confirmed by the Senate",
                f"{_n(kinds['judicial'], 'was', 'were')} to the judiciary. The Senate also confirmed "
                f"{_n(kinds['military'], 'military nomination')}, many of them lists of officers.",
                value=civilian, caption="civilian nominations",
                # The page lists the sitting Congress's, no other's.
                href="/congress/nominations" if congress == settings.CURRENT_CONGRESS else None,
                link="Every nomination")


def _congress_boxes(db: Session, year: int, end: date, facts: dict) -> list[dict]:
    senate, house = facts["totals"]["senate"], facts["totals"]["house"]
    votes, laws, both = facts["votes"], facts["becameLaw"], facts["passedBothChambers"]
    ties = [v for v in votes if v.tie_breaker_vote]
    boxes = [
        _box("votes", "Record votes", "Votes with every member's name on them",
             f"The Senate took {senate['recordVotes']:,} and the House {house['recordVotes']:,}.",
             value=len(votes), caption="record votes") if votes else None,
        _box("laws", "New laws", "Bills that became law",
             f"In the same year, {_n(len(both), 'measure')} passed both chambers.",
             value=len(laws), caption="became law", rows=[_law_row(b) for b in laws], more="every new law"),
        _box("days", "Days in session", "How often each chamber met",
             f"The Senate met on {_n(senate['daysInSession'], 'day')} and the House on "
             f"{_n(house['daysInSession'], 'day')}, short pro forma sessions included."),
        _busiest_box(votes),
        _longest_box(facts["rows"]),
        _nominations_box(db, year, congress_of_date(end.isoformat())),
        # The boxes that list rows, side by side: a list beside a one-line box
        # leaves half the row empty.
        _box("closest", "Closest votes", "Decided by the fewest votes",
             "Measured from the number each vote needed, which for some is three-fifths or two-thirds. "
             "Equally close votes are listed earliest first.",
             rows=[_vote_row(v) for v in facts["closest"]], more="the closest votes") if facts["closest"] else None,
        _box("ties", "Tied votes", "Broken by the Vice President",
             "The Senate split evenly and the Vice President cast the deciding vote.",
             value=len(ties), caption="tie broken" if len(ties) == 1 else "ties broken",
             rows=[_vote_row(v) for v in ties], more="each tie") if ties else None,
    ]
    return [b for b in boxes if b]


def _race_name(race: dict) -> str:
    """ "Georgia Senate", "Ohio Senate (special)", "Ohio's 9th district"."""
    state = STATE_NAMES.get(race["state"], race["state"])
    if race["office"] == "S":
        return f"{state} Senate" + (" (special)" if race["isSpecial"] else "")
    return seat_name(state, race["district"] or 0, False)


def _race_row(race: dict, margin: int, counted: int) -> dict:
    first, second = race["certification"]["candidates"][:2]
    return {
        "href": f"/elections/{race['cycle']}#race-{race['id']}",
        "label": f"{_race_name(race)}: {_n(margin, 'vote')} apart",
        "text": f"{first['name']} {first['votes']:,}, {second['name']} {second['votes']:,}",
        "note": f"{100 * margin / counted:.2f}% of {counted:,} votes",
    }


def _closest_races(races: list[dict]) -> list[dict]:
    """The certified races with the smallest share of the vote between the
    first two. Only a race with a certified winner: a count that can still
    move, or that sent the race to a runoff, decides nothing."""
    found = []
    for race in races:
        cert = race.get("certification") or {}
        top = (cert.get("candidates") or [])[:2]
        counted = cert.get("votesCounted")
        if not cert.get("winner") or len(top) < 2 or not counted or any(c["votes"] is None for c in top):
            continue
        margin = top[0]["votes"] - top[1]["votes"]
        found.append((margin / counted, race["id"], race, margin, counted))
    return [_race_row(race, margin, counted) for _, _, race, margin, counted in sorted(found, key=lambda f: f[:2])]


def _election_boxes(record: dict) -> list[dict]:
    cycle, totals = record["cycle"], record["totals"]
    page = f"/elections/{cycle}"
    races = [dict(r, cycle=cycle) for r in record["races"]]
    won = [r for r in races if (r.get("certification") or {}).get("winner")]
    # The change of party the results pages announced, once its winner is
    # certified and is of the party that led.
    changed = [r for r in won if r["result"] and r["result"]["flip"]
               and r["certification"]["winner"]["party"] == r["result"]["leaderParty"]]
    closest = _closest_races(races)
    measure_states = len({m["state"] for m in record["measures"]})
    boxes = [
        _box("races", "The general election", long_date(record["electionDay"]),
             f"Of the {_n(totals['races'], 'Senate and House race')} on the ballot, "
             f"{totals['certifiedWinners']:,} {'has' if totals['certifiedWinners'] == 1 else 'have'} a winner "
             "certified, or a member sworn in, in the records Civitas reads.",
             value=totals["races"], caption="Senate and House races", href=page, link="Every race"),
        _box("measures", "Ballot measures", "Questions put to a whole state",
             f"On the ballot in {_n(measure_states, 'state')}, each kept in its official wording.",
             value=len(record["measures"]), caption="statewide measures", href=page, link="Read them")
        if record["measures"] else None,
        _box("closest-races", "Closest races", "The smallest certified margins",
             f"Among the {_n(len(closest), 'race')} with a certified winner and a certified count here.",
             rows=closest[:LISTED], more="the closest races") if closest else None,
        _box("changed", "Seats that changed party", "Won by the other party",
             "Certified winners of a different party than the one that held the seat.",
             value=len(changed), caption="seat" if len(changed) == 1 else "seats",
             rows=[{"href": f"{page}#race-{r['id']}", "label": _race_name(r),
                    "text": r["certification"]["winner"]["name"], "note": ""} for r in changed],
             more="each seat") if changed else None,
    ]
    return [b for b in boxes if b]


def year_review(db: Session, year: int) -> dict | None:
    """The year's page, or None for a year with no day of Congress on record."""
    span = cs.record_span(db)
    start, year_end = date(year, 1, 1), date(year, 12, 31)
    today = eastern_today()
    end = min(year_end, today)
    if span is None or year_end < span[0] or start > span[1]:
        return None
    facts = cs.year_facts(db, start, end, LISTED)
    pending = sum(facts["totals"][c]["daysPending"] for c in cs.CHAMBERS)
    record = archived_record(db, year)
    groups = [{"id": "congress", "label": "Congress", "source": _CONGRESS_SOURCE,
               "boxes": _congress_boxes(db, year, end, facts)}]
    if record is not None:
        groups.append({"id": "elections", "label": "The election", "source": _ELECTION_SOURCE,
                       "boxes": _election_boxes(record)})
    subject = "Congress and elections" if record is not None else "Congress"
    return {
        "year": year,
        "title": f"{subject} in {year}",
        # Over once the calendar is and the last sitting's Digest is in:
        # until then its passed and confirmed measures are missing.
        "finished": today > year_end and not pending,
        "throughDay": end.isoformat(),
        "status": None if today > year_end and not pending else (
            f"The year so far, through {long_date(end.isoformat())}." if today <= year_end else
            f"{_n(pending, 'session day')} still {'waits' if pending == 1 else 'wait'} for the Daily Digest, "
            "so these counts can still grow."),
        "sentence": facts["sentence"],
        "groups": groups,
        "months": facts["months"],
        "tiles": [
            {"value": f"{len(facts['votes']):,}", "label": "Record votes"},
            {"value": f"{len(facts['becameLaw']):,}", "label": "Became law"},
            *([{"value": f"{record['totals']['races']:,}", "label": "Federal races"}] if record is not None else []),
        ],
    }


def review_years(db: Session) -> list[int]:
    """The years with a page, newest first."""
    span = cs.record_span(db)
    return list(range(span[1].year, span[0].year - 1, -1)) if span else []

