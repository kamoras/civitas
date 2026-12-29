"""A year of US politics in boxes (/year/2026, the Action Center's "The
year"): the news Civitas captured, Congress, the president and the agencies,
the Supreme Court and the year's federal election.

Every figure is counted here from rows the site already holds: the Action
Center's stories, archive and monitors; the Daily Digest and roll calls
(congress_service), Congress.gov's list of laws and the nominations; the
Federal Register's documents and the Court's opinions in Explore; the election
archive. Every line is a fixed template around those counts, or the source's
own words (a headline is its newsroom's); nothing is generated. No person is
ranked or named as a best or a worst (AGENTS.md section 3): a list orders
votes, races, cases or stories, by one figure the box states.

Nothing here names a year, so each year fills its own page in. A part the
site holds nothing for is left out, never shown as zero: an odd year has no
general election, and a year before the record began is a 404. A record that
began during the year says from which day it counts (_since).
"""

import re
from calendar import month_name
from collections import Counter
from datetime import date
from math import ceil, log, sqrt

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.election_archive import archived_record
from app.config import settings
from app.models import (
    CongressDay,
    ExploreDocument,
    MonitorUpdate,
    NationalMonitor,
    Nomination,
    RollCall,
    TimelineEntry,
)
from app.pipeline.congress_activity import eastern_today
from app.pipeline.fetch.congress import congress_of_date
from app.pipeline.fetch.supreme_court import OPINION_NAMESPACE
from app.readout import seat_name
from app.services import congress_service as cs
from app.services import nomination_service
from app.services.bill_journey import long_date
from app.services.explore_keys import public_key
from app.state_names import STATE_NAMES
from app.timeline_entries import without_repeat_leads

_CHAMBER = {"senate": "Senate", "house": "House"}
# How many of an ordered list a box shows.
LISTED = 5
# The news shows a top story for every ten days a month has on record, three at
# most (_month_picks).
PICKS_A_MONTH = 3
DAYS_PER_PICK = 10
# The day from which every long-running story gets a monitor. Before it a fault
# merged each new one into the first (docs/action-center.md, "Why was there
# only one monitor?"), so a list for 2026 held that one and two from the
# autumn, and read as if nothing else had run all year.
MONITORS_WHOLE_SINCE = "2026-10-09"
_CONGRESS_SOURCE = "Congressional Record (Daily Digest), senate.gov, clerk.house.gov, Congress.gov"
_ELECTION_SOURCE = "Each state's election office, as archived by Civitas"
_NEWS_SOURCE = "The newsrooms each story credits, as collected by the Action Center"
_EXECUTIVE_SOURCE = "Federal Register"
_COURT_SOURCE = "Supreme Court of the United States"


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


def _since(first: str | None, year: int) -> str | None:
    """The day a count for `year` starts from, when its record began during
    the year ("since April 27, 2026"); None when it holds the whole year."""
    return f"since {long_date(first)}" if first and first > f"{year}-01-01" else None


# ── The news ──────────────────────────────────────────────────────

# Words that say nothing about what a headline is about. Any other common word
# weighs little by itself: _month_picks weighs a word by how few of the year's
# headlines have it.
_FILLER = frozenset(
    "a an and are as at be but by for from has have he her his how in into is it its more new no not of on or over "
    "says she than that the their they this to up us was what who why will with".split())


def _headline_words(title: str) -> frozenset[str]:
    """A headline's words for comparing it with another: lower case, without
    possessives, a plural's "s" or filler. "U.S." is read as the pronoun it
    looks like and dropped, since every story here is about the country."""
    plain = title.replace("\u2019", "'").replace("U.S.", "US").lower()
    words = (re.sub(r"'s?$", "", w) for w in re.findall(r"[a-z0-9']+", plain))
    return frozenset(
        w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
        for w in words if w and w not in _FILLER)


def _month_picks(entries: list[TimelineEntry]) -> list[TimelineEntry]:
    """The stories that stand for each month, in date order: one for each
    DAYS_PER_PICK days on record or part of them, at most PICKS_A_MONTH.

    A month gets its places whatever other months held, so no part of the
    year crowds out another. Within it the pick is the headline closest to all
    the month's others (the cosine of their words, weighted by how rare each is
    in the year), then the one that adds most to what is already picked: the
    greedy answer to "which few cover the month best". The story that led many
    days comes first, and a second one about it adds little. Ties go to the
    earlier day. No model, and nothing about how recent a story is."""
    words = [_headline_words(e.title) for e in entries]
    held = Counter(w for ws in words for w in ws)
    weight = {w: log(len(entries) / n) ** 2 for w, n in held.items()}
    size = [sqrt(sum(weight[w] for w in ws)) for ws in words]

    def alike(i: int, j: int) -> float:
        if i == j:
            return 1.0
        both = size[i] * size[j]
        return sum(weight[w] for w in words[i] & words[j]) / both if both else 0.0

    months: dict[str, list[int]] = {}
    for i, e in enumerate(entries):
        months.setdefault(e.date[:7], []).append(i)
    picks: list[int] = []
    for days in months.values():
        covered = dict.fromkeys(days, 0.0)
        left = list(days)
        for _ in range(min(PICKS_A_MONTH, ceil(len(days) / DAYS_PER_PICK))):
            pick = max(left, key=lambda i: round(sum(max(0.0, alike(i, j) - covered[j]) for j in days), 9))
            left.remove(pick)
            picks.append(pick)
            covered = {j: max(c, alike(pick, j)) for j, c in covered.items()}
    return [entries[i] for i in sorted(picks)]


def _quarter_name(quarter: int) -> str:
    """"April to June", for the second quarter."""
    return f"{month_name[3 * quarter - 2]} to {month_name[3 * quarter]}"


def _news_boxes(db: Session, year: int, start: str, end: str) -> list[dict]:
    """A box a quarter, each month in it with its own stories, so the year is
    shown whole. Until 2026-12-29 the news was two rankings, and neither held
    for the whole year: the top stories' subjects, which gave a story about
    three until July 11, 2026 and one or none after it, and the ongoing
    stories (_followed_box)."""
    entries = without_repeat_leads(
        db.query(TimelineEntry).filter(TimelineEntry.date >= start, TimelineEntry.date <= end)
        .order_by(TimelineEntry.date).all())
    since = _since(db.query(func.min(TimelineEntry.date)).scalar(), year)
    picks = _month_picks(entries)
    boxes = []
    for quarter in range(1, 5):
        def within(e: TimelineEntry, quarter: int = quarter) -> bool:
            return (int(e.date[5:7]) + 2) // 3 == quarter
        led = sum(map(within, entries))
        if not led:
            continue
        boxes.append(_box(
            f"news-{quarter}", "Top stories", _quarter_name(quarter),
            "Up to three from each month: the day's top stories whose headlines have the most in common with the rest "
            "of that month's."
            + (f" The record starts on {since.removeprefix('since ')}." if since and not boxes else ""),
            value=led, caption="day with a top story" if led == 1 else "days with a top story",
            href=f"/action?tab=timeline&year={year}", link="Every day's top story",
            rows=[{"href": e.source_url, "label": e.title, "text": "",
                   "note": " · ".join(filter(None, (long_date(e.date), e.source_name)))}
                  for e in picks if within(e)], more="the stories"))
    return boxes + _followed_box(db, year, start, end)


def _followed_box(db: Session, year: int, start: str, end: str) -> list[dict]:
    """The ongoing stories with the most developments, for a year they were
    tracked all through (MONITORS_WHOLE_SINCE)."""
    if start < MONITORS_WHOLE_SINCE:
        return []
    followed = (
        db.query(NationalMonitor.slug, NationalMonitor.title, func.count(MonitorUpdate.id),
                 func.min(MonitorUpdate.date), func.max(MonitorUpdate.date))
        .join(MonitorUpdate, MonitorUpdate.monitor_id == NationalMonitor.id)
        .filter(MonitorUpdate.date >= start, MonitorUpdate.date <= end)
        .group_by(NationalMonitor.id)
        .order_by(func.count(MonitorUpdate.id).desc(), NationalMonitor.title).all())
    if not followed:
        return []
    return [_box(
        "followed", "Ongoing stories", "The stories with the most developments",
        "Stories the Action Center followed over time, by how many developments each had in the year.",
        value=len(followed), caption="story followed" if len(followed) == 1 else "stories followed",
        rows=[{"href": f"/action?tab=monitors&monitor={slug}", "label": title, "text": "",
               "note": f"{_n(n, 'development')}, " + (
                   f"on {long_date(first)}" if first == last else f"{long_date(first)} to {long_date(last)}")}
              for slug, title, n, first, last in followed[:LISTED]])]


# ── The president and the agencies ────────────────────────────────

def _document_row(doc: ExploreDocument) -> dict:
    number, _, name = doc.title.partition(": ") if doc.title.startswith("EO ") else ("", "", doc.title)
    return {
        "href": f"/explore/{public_key(doc.external_id, doc.id)}",
        "label": number.replace("EO", "Executive Order", 1) if number else name,
        "text": name if number else "", "note": long_date(doc.date),
    }


def _documents(db: Session, doc_type: str, year: int, start: str, end: str) -> tuple[int, str | None]:
    """How many documents of a type are dated in the year, and the day the
    count starts from when Explore's record of the type began during it."""
    q = db.query(ExploreDocument).filter(ExploreDocument.doc_type == doc_type)
    count = q.filter(ExploreDocument.date >= start, ExploreDocument.date <= end).count()
    return count, _since(q.with_entities(func.min(ExploreDocument.date)).scalar(), year)


def _executive_boxes(db: Session, year: int, start: str, end: str) -> list[dict]:
    held = {t: _documents(db, t, year, start, end)
            for t in ("Executive Order", "Proclamation", "Presidential Memorandum", "Final Rule", "Proposed Rule")}

    def simple(box_id: str, doc_type: str, kicker: str, title: str, line: str, caption: str) -> dict | None:
        n, since = held[doc_type]
        return _box(box_id, kicker, title, f"{line}{f', counted {since}' if since else ''}.",
                    value=n, caption=caption if n == 1 else caption + "s") if n else None

    orders, since = held["Executive Order"]
    signed = db.query(ExploreDocument).filter(
        ExploreDocument.doc_type == "Executive Order", ExploreDocument.date >= start, ExploreDocument.date <= end,
    ).order_by(ExploreDocument.date, ExploreDocument.title).all() if orders else []
    boxes = [
        _box("orders", "Executive orders", "Orders the president signed",
             f"Each as the Federal Register printed it, by the day it was signed{f', {since}' if since else ''}.",
             value=orders, caption="executive order" if orders == 1 else "executive orders",
             rows=[_document_row(d) for d in signed], more="every executive order") if orders else None,
        simple("proclamations", "Proclamation", "Proclamations", "Proclamations the president signed",
               "Observances, tariffs, public lands and other declarations", "proclamation"),
        simple("memoranda", "Presidential Memorandum", "Memoranda", "Directions to the agencies",
               "Presidential memoranda printed in the Federal Register", "memorandum"),
        simple("final-rules", "Final Rule", "Final rules", "Rules the agencies finished",
               "Final rules printed in the Federal Register", "final rule"),
        simple("proposed-rules", "Proposed Rule", "Proposed rules", "Rules the agencies proposed",
               "Proposed rules printed in the Federal Register", "proposed rule"),
    ]
    out = [b for b in boxes if b]
    for b in out:
        if b["id"] == "memoranda" and b["figure"]["value"] != 1:
            b["figure"]["caption"] = "memoranda"
    return out


# ── The Supreme Court ─────────────────────────────────────────────

def _opinions(db: Session, start: str, end: str) -> list[ExploreDocument]:
    """The opinions on the Court's own list issued from start through end.
    Not the cases with stored votes (services/court_service.py): those come from Oyez,
    which posts some decisions' votes months late and some never."""
    return db.query(ExploreDocument).filter(
        ExploreDocument.doc_type == "Supreme Court Opinion",
        ExploreDocument.identifiers.contains(f'"{OPINION_NAMESPACE}:'),
        ExploreDocument.date >= start, ExploreDocument.date <= end,
    ).order_by(ExploreDocument.date, ExploreDocument.title).all()


def _opinion_row(doc: ExploreDocument) -> dict:
    return {
        "href": f"/explore/{public_key(doc.external_id, doc.id)}",
        "label": doc.title.rpartition(" (No. ")[0] or doc.title, "text": doc.summary or "", "note": long_date(doc.date),
    }


def _court_boxes(opinions: list[ExploreDocument]) -> list[dict]:
    if not opinions:
        return []
    return [_box(
        "opinions", "Opinions", "What the Court decided",
        "Every opinion on the Court's own list, signed or not, with its holding as the Court states it. Terms run "
        "from October into the next summer, so a year holds parts of two.",
        value=len(opinions), caption="opinion" if len(opinions) == 1 else "opinions",
        href="/court", link="The Court's record",
        rows=[_opinion_row(d) for d in opinions], more="every opinion and its holding",
    )]


# ── Congress ──────────────────────────────────────────────────────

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


def _sentence(year_votes: int, laws: int, orders: dict | None, opinions: int) -> str:
    """The year in one line a branch, for the masthead and the shared card."""
    parts = [f"Congress took {_n(year_votes, 'record vote')} and {_n(laws, 'bill')} became law."]
    if orders:
        parts.append(f"The president signed {_n(orders['figure']['value'], 'executive order')}.")
    if opinions:
        parts.append(f"The Supreme Court issued {_n(opinions, 'opinion')}.")
    return " ".join(parts)


def year_review(db: Session, year: int) -> dict | None:
    """The year's page, or None for a year with no day of Congress on record."""
    span = cs.record_span(db)
    start, year_end = date(year, 1, 1), date(year, 12, 31)
    today = eastern_today()
    end = min(year_end, today)
    if span is None or year_end < span[0] or start > span[1]:
        return None
    first, last = start.isoformat(), end.isoformat()
    facts = cs.year_facts(db, start, end, LISTED)
    pending = sum(facts["totals"][c]["daysPending"] for c in cs.CHAMBERS)
    record = archived_record(db, year)
    executive = _executive_boxes(db, year, first, last)
    opinions = _opinions(db, first, last)
    votes, laws = len(facts["votes"]), len(facts["becameLaw"])
    orders = next((b for b in executive if b["id"] == "orders"), None)
    groups = [
        {"id": "news", "label": "In the news", "source": _NEWS_SOURCE, "boxes": _news_boxes(db, year, first, last)},
        {"id": "congress", "label": "Congress", "source": _CONGRESS_SOURCE,
         "boxes": _congress_boxes(db, year, end, facts)},
        {"id": "executive", "label": "The president and the agencies", "source": _EXECUTIVE_SOURCE,
         "boxes": executive},
        {"id": "court", "label": "The Supreme Court", "source": _COURT_SOURCE, "boxes": _court_boxes(opinions)},
        {"id": "elections", "label": "The election", "source": _ELECTION_SOURCE,
         "boxes": _election_boxes(record) if record is not None else []},
    ]
    return {
        "year": year,
        "title": f"US politics in {year}",
        # Over once the calendar is and the last sitting's Digest is in:
        # until then its passed and confirmed measures are missing.
        "finished": today > year_end and not pending,
        "throughDay": last,
        "status": None if today > year_end and not pending else (
            f"The year so far, through {long_date(last)}." if today <= year_end else
            f"{_n(pending, 'session day')} still {'waits' if pending == 1 else 'wait'} for the Daily Digest, "
            "so these counts can still grow."),
        "sentence": _sentence(votes, laws, orders, len(opinions)),
        "groups": [g for g in groups if g["boxes"]],
        "months": facts["months"],
        # The shared card's: one a branch, then more of Congress's while a
        # branch has nothing on record.
        "tiles": [
            {"value": f"{n:,}", "label": label} for n, label in (
                (laws, "New laws"),
                (orders["figure"]["value"] if orders else 0, "Executive orders"),
                (len(opinions), "Supreme Court opinions"),
                (votes, "Record votes"),
            ) if n
        ][:3],
    }


def latest_year(db: Session) -> int | None:
    """The year /year opens: the one just over, until its successor's last
    month. In January "the year" is the one everybody is looking back on."""
    years = review_years(db)
    today = eastern_today()
    wanted = today.year if today.month == 12 else today.year - 1
    return wanted if wanted in years else (years[0] if years else None)


def review_years(db: Session) -> list[int]:
    """The years with a page, newest first."""
    span = cs.record_span(db)
    return list(range(span[1].year, span[0].year - 1, -1)) if span else []

