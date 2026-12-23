"""Keeps the /congress record current: roll calls, floor logs, Daily Digest.

Three sources, three jobs, one run every half hour (scheduler.py):

1. Roll calls. Each chamber numbers its votes in sequence per session, so
   a run fetches from the highest stored number up until the chamber has
   no next vote. Every member's position is stored with the tally.
2. Floor logs, today's and yesterday's (Eastern). This is the live view
   of a day until the Digest arrives. A chamber that did not meet has no
   log (404), which is not an error.
3. The Daily Digest. GPO publishes a day's Record the next day. Each run
   re-reads recent days that are not final yet, and back-fills older days
   a batch at a time from a cursor, starting with the 119th Congress.

A failed fetch never becomes "no activity". Only a 404 means the source
has nothing for that day. Any other failure leaves the day as it was, and
the back-fill cursor stops before the failed day so the next run retries
it. The run's per-source outcome is stored so the API can show a source as
unavailable rather than empty.
"""

import logging
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from lxml import etree
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.http_client import make_async_client
from app.models import CongressDay, CongressEvent, RollCall, RollCallPosition
from app.pipeline.cache import api_cache_get, api_cache_set
from app.pipeline.fetch import daily_digest, floor_logs
from app.pipeline.fetch.congress import (
    congress_first_year,
    expected_current_congress,
    parse_house_vote_xml,
    parse_senate_vote_xml,
)
from app.pipeline.fetch.http_utils import fetch_with_retry
from app.pipeline.rate_limiter import RateLimiter
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

_EASTERN = ZoneInfo("America/New_York")
_rate_limiter = RateLimiter(1.0)

GOVINFO_API_BASE = "https://api.govinfo.gov"
GOVINFO_CONTENT_BASE = "https://www.govinfo.gov/content/pkg"

# The 119th Congress convened 2025-01-03: the back-fill starts there.
_BACKFILL_START = date(2025, 1, 3)
# Recent days are re-read until final. GPO posts a day's Record by the
# next evening (2026-09-24's posted 2026-09-25 18:00 UTC); a week covers a
# late or corrected issue.
_RECENT_DAYS = 7
# Back-fill per run: ~4 requests a day at one per second, so a batch is a
# couple of minutes and the 119th Congress (~630 days) fills in about a
# day of half-hourly runs.
_DIGEST_BACKFILL_BATCH = 20
# Roll calls per chamber per run. A session has several hundred; this
# fills one in two or three runs without a single run taking long.
_ROLL_CALL_BATCH = 250
# How many numbers past a missing roll call to probe before deciding the
# chamber has no more votes (a file can be late while the next is up).
_ROLL_CALL_LOOKAHEAD = 3
# A number passed over that way is asked for again on each run while the
# vote after it is this recent: long enough for a late file to be posted,
# short enough that a number the chamber really skipped stops costing a
# request. At most _GAP_RETRIES of them per chamber per run.
_GAP_RETRY_DAYS = 14
_GAP_RETRIES = 10

_DIGEST_CURSOR_KEY = "congress-digest-backfill-cursor"
# What reading a Digest produces. Raise it when daily_digest.py's parsing
# or sync_digest's reading of a day changes what is stored: every day the
# back-fill already settled is then read again, a batch per run
# (reparse_digests). 2: passages the House indented or the Senate listed
# after amendment sub-headings, concurrences, suspensions that failed,
# rules, confirmations one per entry, a chamber's missing section.
DIGEST_PARSE_VERSION = 2
_REPARSE_KEY = "congress-digest-reparse"
_LAST_RUN_KEY = "congress-sync-last-run"
_CACHE_TIER = "congress"

_ABSENT = object()  # the source answered 404: nothing for that day

_running_since: datetime | None = None


def is_congress_sync_running() -> bool:
    return _running_since is not None


def congress_sync_age() -> timedelta | None:
    return utcnow() - _running_since if _running_since else None


def eastern_today() -> date:
    # Through time_utils.utcnow, the one clock tests pin (AGENTS.md, Testing).
    return utcnow().replace(tzinfo=ZoneInfo("UTC")).astimezone(_EASTERN).date()


def _suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


async def _get(client: httpx.AsyncClient, url: str, *, label: str, request_url: str | None = None):
    """The body, _ABSENT when the source has no such file, or None when
    the fetch failed. senate.gov answers a missing file with a redirect to
    an HTML page that answers 200 (a floor log for a day the Senate did not
    meet goes to file_not_found.htm, a roll call past the last one to
    roll-call-vote-not-available.htm). A redirect to another file of the
    same kind is the file moved, not missing: clerk.house.gov sends
    /FloorSummary/X.xml to /floor/X.xml."""
    resp = await fetch_with_retry(
        client, _rate_limiter, "GET", url, expected_statuses=(404,), log_label=label,
        request_url=request_url,
    )
    if resp is None:
        return None
    if resp.status_code == 404 or (resp.history and _suffix(resp.url.path) != _suffix(httpx.URL(url).path)):
        return _ABSENT
    return resp.content


def _replace_events(db: Session, chamber: str, day: str, source: str, events: list[dict]) -> None:
    db.query(CongressEvent).filter(
        CongressEvent.chamber == chamber, CongressEvent.date == day, CongressEvent.source == source,
    ).delete()
    for seq, e in enumerate(events):
        db.add(CongressEvent(
            chamber=chamber, date=day, kind=e["kind"], seq=seq, name=(e.get("name") or "")[:500],
            text=e["text"], bill_id=e.get("bill_id"), time=e.get("time"), pages=(e.get("pages") or "")[:60],
            source=source,
        ))


def _day_row(db: Session, chamber: str, day: str) -> CongressDay:
    row = db.query(CongressDay).filter_by(chamber=chamber, date=day).one_or_none()
    if row is None:
        row = CongressDay(chamber=chamber, date=day, in_session=False, source="floor_log")
        db.add(row)
    return row


# ── Floor logs ────────────────────────────────────────────────────

def _floor_log_days(db: Session, today: date) -> list[date]:
    """Today, yesterday, and any day of the last week still on its floor
    log (not made final by a Digest), so a row the log got wrong is read
    again rather than kept."""
    start = (today - timedelta(days=_RECENT_DAYS)).isoformat()
    pending = {
        date.fromisoformat(d) for (d,) in db.query(CongressDay.date).filter(
            CongressDay.date >= start, CongressDay.is_final.is_(False),
        )
    }
    return sorted(pending | {today - timedelta(days=1), today})


def _next_meeting_from_iso(iso: str | None) -> str | None:
    """"20260928T12:00" -> "12 noon, Monday, September 28", the Digest's
    own wording for a next meeting, so the live and final rows read alike."""
    if not iso:
        return None
    try:
        when = datetime.strptime(iso, "%Y%m%dT%H:%M")
    except ValueError:
        return None
    if when.hour == 12 and when.minute == 0:
        clock = "12 noon"
    else:
        clock = when.strftime("%I:%M %p").lstrip("0").replace(":00", "").replace("AM", "a.m.").replace("PM", "p.m.")
    return f"{clock}, {when:%A}, {when:%B} {when.day}"


async def sync_floor_logs(client: httpx.AsyncClient, db: Session, day: date,
                          chambers: tuple[str, ...] = ("house", "senate")) -> dict[str, str]:
    """The chambers' floor logs for one day -> {"house": outcome,
    "senate": outcome}, outcome "ok" | "absent" | "failed". A day the
    Digest has already made final keeps its final row; its floor-log
    events are still refreshed (the House log carries times the Digest
    does not)."""
    iso = day.isoformat()
    outcome: dict[str, str] = {}
    for chamber, url, parse in (
        ("house", floor_logs.house_floor_url(day), floor_logs.parse_house_floor),
        ("senate", floor_logs.senate_floor_url(day), floor_logs.parse_senate_floor),
    ):
        if chamber not in chambers:
            continue
        body = await _get(client, url, label=f"{chamber} floor log")
        if body is None:
            outcome[chamber] = "failed"
            continue
        if body is _ABSENT:
            outcome[chamber] = "absent"
            continue
        parsed = parse(body)
        if parsed is None:
            outcome[chamber] = "failed"
            continue
        row = _day_row(db, chamber, iso)
        if not row.is_final:
            row.in_session = parsed.get("in_session", True)
            row.source = "floor_log"
            row.source_url = url
            row.convened_at = parsed.get("convened_at")
            row.adjourned_at = parsed.get("adjourned_at")
            row.adjournment_text = parsed.get("adjournment_text") or ""
            if parsed.get("next_meeting_iso"):
                row.next_meeting = _next_meeting_from_iso(parsed["next_meeting_iso"])
            elif parsed.get("next_meeting"):
                row.next_meeting = parsed["next_meeting"][:120]
            row.fetched_at = utcnow()
        _replace_events(db, chamber, iso, "floor_log", parsed["events"])
        db.commit()
        outcome[chamber] = "ok"
    return outcome


def sitting_chambers(db: Session, day: date) -> tuple[str, ...]:
    """The chambers whose floor log for `day` shows them met and not yet
    adjourned: the ones worth reading every few minutes. A chamber that
    hasn't convened has no such row; the half-hourly sync finds it."""
    rows = db.query(CongressDay).filter(
        CongressDay.date == day.isoformat(), CongressDay.source == "floor_log",
        CongressDay.in_session.is_(True), CongressDay.adjourned_at.is_(None),
    ).all()
    return tuple(sorted(r.chamber for r in rows))


async def watch_floor_logs() -> dict[str, str]:
    """Today's floor log of each chamber still sitting (sitting_chambers),
    read between the half-hourly syncs so a bill milestone posts within
    minutes (analyze/bill_milestones.py). {} when none is sitting: no
    request is made."""
    db = SessionLocal()
    try:
        today = eastern_today()
        chambers = sitting_chambers(db, today)
        if not chambers:
            return {}
        async with make_async_client() as client:
            return await sync_floor_logs(client, db, today, chambers)
    finally:
        db.close()


# ── Daily Digest ──────────────────────────────────────────────────

# A long Record issue has more granules than one listing page holds
# (2025-02-20: 1,117), and the Digest's come last. Pages followed per day.
_LISTING_PAGES = 10
# The granule class of each chamber's own pages of the Record.
_CHAMBER_CLASS = {"senate": "SENATE", "house": "HOUSE"}


async def _granules(client: httpx.AsyncClient, package: str):
    """Every granule of a Record issue, following the listing's pages, or
    _ABSENT / None as `_get` returns them. Read only to the first page, the
    2025-02-20 issue had no Digest in it, and the back-fill stopped there
    for good."""
    granules: list[dict] = []
    offset = "*"
    for _ in range(_LISTING_PAGES):
        url = f"{GOVINFO_API_BASE}/packages/{package}/granules?pageSize=1000&offsetMark={offset}"
        body = await _get(
            client, url, label="GovInfo CREC granules",
            request_url=str(httpx.URL(url).copy_merge_params({"api_key": settings.DATA_GOV_API_KEY})),
        )
        if body is None or body is _ABSENT:
            return body if not granules else None
        try:
            page = httpx.Response(200, content=body).json()
        except ValueError:
            return None
        granules += page.get("granules") or []
        nxt = page.get("nextPage")
        if not nxt:
            return granules
        offset = httpx.URL(nxt).params.get("offsetMark")
        if not offset:
            return None
    return None


async def sync_digest(client: httpx.AsyncClient, db: Session, day: date) -> str:
    """One day's Daily Digest -> "ok" | "absent" (no Record that day) |
    "failed". Writes nothing unless every granule it needs was read, so a
    day is never marked final from half a Digest."""
    package = f"CREC-{day.isoformat()}"
    granules = await _granules(client, package)
    if granules is None:
        return "failed"
    if granules is _ABSENT:
        return "absent"
    if not granules:
        # GovInfo answers a day with no Record issue (a weekend, a recess)
        # with 200 and an empty listing, not a 404: it is absent, and the
        # back-fill moves past it.
        return "absent"

    texts: dict[tuple[str, str], str] = {}
    for g in granules:
        if (g.get("granuleClass") or "").upper() != "DAILYDIGEST":
            continue
        role = daily_digest.granule_role(g.get("title") or "")
        if role is None:
            continue
        url = f"{GOVINFO_CONTENT_BASE}/{package}/html/{g['granuleId']}.htm"
        body = await _get(client, url, label="Daily Digest granule")
        if body is None or body is _ABSENT:
            return "failed"
        texts[role] = daily_digest.digest_text(body.decode("utf-8", errors="replace"))
    if not any(kind == "floor" for _, kind in texts):
        # A Record issue with no Digest floor section yet (still posting).
        return "failed"

    nxt = daily_digest.parse_next_meetings(texts.get(("both", "next"), ""))
    iso = day.isoformat()
    for chamber in ("senate", "house"):
        floor_text = texts.get((chamber, "floor"))
        if floor_text is None:
            continue
        action = daily_digest.parse_chamber_action(floor_text)
        committees = daily_digest.parse_committee_meetings(texts.get((chamber, "committees"), ""))
        row = _day_row(db, chamber, iso)
        row.in_session = action["in_session"]
        row.adjournment_text = action["adjournment_text"]
        row.convened_at = action["convened_at"]
        row.adjourned_at = action["adjourned_at"]
        row.bills_introduced = action["bills_introduced"]
        row.resolutions_introduced = action["resolutions_introduced"]
        row.introduced_text = action["introduced_text"]
        if chamber in nxt:
            row.next_meeting = nxt[chamber]["when"][:120]
            row.next_program = nxt[chamber]["program"]
        row.source = "digest"
        row.source_url = f"https://www.govinfo.gov/app/details/{package}"
        row.is_final = True
        row.fetched_at = utcnow()
        _replace_events(db, chamber, iso, "digest", action["events"] + committees)
    for chamber in ("senate", "house"):
        if (chamber, "floor") in texts:
            continue
        # A Record issue has a floor section for each chamber that met,
        # pro forma sessions included, so a chamber with none did not meet
        # (2026-09-21: the Senate's section only). Recorded as final, or the
        # day would read "no record yet" and be fetched again every run
        # for a week. A floor log that says the chamber met is left alone.
        #
        # Unless the chamber's own pages are in the issue, or it held a roll
        # call that day: then it met, and GovInfo's split of the Digest into
        # granules dropped its section. The printed Digest of 2025-02-07 has
        # the House's (H.R. 26 passed, Roll Nos. 34 and 35), the granules
        # don't, and the day read "The House did not meet". Over 43 issues
        # checked, a chamber recorded as not meeting never had pages of its
        # own; the two that did (2025-01-28, 2025-02-07) had met.
        row = _day_row(db, chamber, iso)
        printed = any((g.get("granuleClass") or "").upper() == _CHAMBER_CLASS[chamber] for g in granules)
        voted = db.query(RollCall.id).filter_by(chamber=chamber, date=iso).first() is not None
        if printed or voted:
            row.in_session = True
        elif row.in_session:
            continue
        row.source = "digest"
        row.source_url = f"https://www.govinfo.gov/app/details/{package}"
        row.is_final = True
        row.fetched_at = utcnow()
    db.commit()
    return "ok"


def digest_cursor(db: Session) -> date:
    """The last day the Digest back-fill has settled: every earlier day
    either has its Record read or had none published (a failed day stops
    the cursor before it)."""
    stored = api_cache_get(db, _CACHE_TIER, _DIGEST_CURSOR_KEY, max_age_hours=24 * 365 * 10)
    if stored and stored.get("date"):
        return date.fromisoformat(stored["date"])
    return _BACKFILL_START - timedelta(days=1)


async def sync_digests(client: httpx.AsyncClient, db: Session, today: date) -> dict:
    """Recent days that are not final, then the back-fill batch."""
    outcomes: dict[str, str] = {}
    recent_start = today - timedelta(days=_RECENT_DAYS)
    for offset in range(1, _RECENT_DAYS + 1):
        day = today - timedelta(days=offset)
        # A day in session whose adjournment the parser didn't find was
        # read before the parser understood its wording (the Senate's
        # one-sentence pro forma days, 2026-10): not settled, read again.
        final = db.query(func.count(CongressDay.id)).filter(
            CongressDay.date == day.isoformat(), CongressDay.is_final.is_(True),
            ~(CongressDay.in_session.is_(True) & (func.coalesce(CongressDay.adjournment_text, "") == "")),
        ).scalar()
        if final >= 2:
            continue
        outcomes[day.isoformat()] = await sync_digest(client, db, day)

    cursor = digest_cursor(db)
    for _ in range(_DIGEST_BACKFILL_BATCH):
        day = cursor + timedelta(days=1)
        if day >= recent_start:
            break
        result = await sync_digest(client, db, day)
        outcomes[day.isoformat()] = result
        if result == "failed":
            break  # the cursor stays before the failed day; the next run retries it
        cursor = day
        api_cache_set(db, _CACHE_TIER, _DIGEST_CURSOR_KEY, {"date": cursor.isoformat()},
                      normal_ttl_hours=24 * 365 * 10)
    outcomes.update(await reparse_digests(client, db, min(cursor, recent_start - timedelta(days=1))))
    return outcomes


def _reparse_cursor(db: Session) -> date:
    """The last day re-read under DIGEST_PARSE_VERSION: before the first
    day when the stored days were read by an earlier version."""
    stored = api_cache_get(db, _CACHE_TIER, _REPARSE_KEY, max_age_hours=24 * 365 * 10) or {}
    if stored.get("version") == DIGEST_PARSE_VERSION and stored.get("date"):
        return date.fromisoformat(stored["date"])
    return _BACKFILL_START - timedelta(days=1)


async def reparse_digests(client: httpx.AsyncClient, db: Session, through: date) -> dict:
    """Read again, a batch per run, the days the back-fill settled under an
    earlier DIGEST_PARSE_VERSION, through `through` (the back-fill cursor;
    days after it are read by the current version anyway). Only days with a
    stored row: a day with none had no Record."""
    start = _reparse_cursor(db)
    days = [
        date.fromisoformat(d) for (d,) in db.query(CongressDay.date).filter(
            CongressDay.date > start.isoformat(), CongressDay.date <= through.isoformat(),
        ).distinct().order_by(CongressDay.date).limit(_DIGEST_BACKFILL_BATCH)
    ]
    outcomes: dict[str, str] = {}
    for day in days:
        result = await sync_digest(client, db, day)
        outcomes[day.isoformat()] = result
        if result == "failed":
            return outcomes
        start = day
        api_cache_set(db, _CACHE_TIER, _REPARSE_KEY, {"version": DIGEST_PARSE_VERSION, "date": start.isoformat()},
                      normal_ttl_hours=24 * 365 * 10)
    return outcomes


# ── Roll calls ────────────────────────────────────────────────────

def _senate_vote_date(text: str) -> str | None:
    """"September 24, 2026,  11:46 AM" -> "2026-09-24"."""
    m = re.match(r"\s*([A-Za-z]+ \d{1,2}, \d{4})", text or "")
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def _senate_amended_bill(xml_text: str) -> str | None:
    """The bill a Senate vote on an amendment concerns. Such a vote's
    <document> is the amendment with no number ("S.Amdt."), and the bill is
    in <amendment_to_document_number> ("S. 4668")."""
    try:
        root = etree.fromstring(xml_text.encode("utf-8"))
    except etree.XMLSyntaxError:
        return None
    return floor_logs.bill_id_from_number(root.findtext(".//amendment/amendment_to_document_number"))


def _vote_title(parsed: dict) -> str:
    """What the vote was on: a House amendment vote by the amendment the
    Clerk names, else the measure's title. The Clerk gives an amendment vote
    no description, and 90 of them read only as the bill's number in its
    raw form ("H R 4776"), with nothing to tell one amendment from the next
    (2026-10-11)."""
    return parsed.get("amendment") or parsed.get("documentTitle") or parsed.get("voteTitle") or ""


def _tie_breaker_columns(chamber: str, parsed: dict) -> dict:
    """RollCall's tie-breaker columns from a parse: "" when a Senate record
    names none, NULL for the House (which has no tie-breaking vote)."""
    if chamber != "senate":
        return {"tie_breaker_by": None, "tie_breaker_vote": None}
    tie = parsed.get("tieBreaker") or {}
    return {"tie_breaker_by": (tie.get("byWhom") or "")[:60], "tie_breaker_vote": (tie.get("vote") or "")[:12]}


def _store_roll_call(db: Session, chamber: str, congress: int, session: int, number: int,
                     parsed: dict, url: str, bill_id: str | None = None) -> None:
    counts = floor_logs.tally(parsed["members"])
    vote_date = parsed.get("voteDate") or ""
    if chamber == "senate":
        vote_date = _senate_vote_date(vote_date) or ""
    row = RollCall(
        **_tie_breaker_columns(chamber, parsed),
        chamber=chamber, congress=congress, session=session, number=number, date=vote_date,
        question=parsed.get("question") or "", title=_vote_title(parsed),
        result=(parsed.get("result") or "")[:120], rejected=parsed.get("rejected"),
        majority_requirement=(parsed.get("majorityRequirement") or "")[:10],
        bill_id=floor_logs.bill_id_from_number(parsed.get("documentName")) or bill_id,
        source_url=url, **counts,
    )
    db.add(row)
    db.flush()
    for m in parsed["members"]:
        db.add(RollCallPosition(
            roll_call_id=row.id, member_id=(m.get("bioguideId") or m.get("lisId") or "")[:12],
            last_name=(m.get("lastName") or "")[:80], first_name=(m.get("firstName") or "")[:80],
            party=(m.get("party") or "")[:2], state=(m.get("state") or "")[:2],
            position=(m.get("voteCast") or "")[:12],
        ))
    db.commit()


def _gaps_to_retry(db: Session, chamber: str, congress: int, session: int, today: date) -> list[int]:
    """Numbers below the highest stored that have no row, while the vote
    after each is recent (_GAP_RETRY_DAYS), newest first."""
    rows = db.query(RollCall.number, RollCall.date).filter_by(
        chamber=chamber, congress=congress, session=session,
    ).order_by(RollCall.number.desc()).all()
    cutoff = (today - timedelta(days=_GAP_RETRY_DAYS)).isoformat()
    gaps: list[int] = []
    for (above, above_date), (below, _) in zip(rows, rows[1:] + [(0, "")]):
        if (above_date or "") < cutoff:
            break
        gaps += range(above - 1, below, -1)
        if len(gaps) >= _GAP_RETRIES:
            break
    return gaps[:_GAP_RETRIES]


def _roll_call_url(chamber: str, congress: int, session: int, number: int) -> str:
    if chamber == "senate":
        return floor_logs.senate_roll_call_url(congress, session, number)
    return floor_logs.house_roll_call_url(congress_first_year(congress) + session - 1, number)


async def _roll_call_body(client: httpx.AsyncClient, chamber: str, congress: int,
                          session: int, number: int):
    """`_get` for one roll call. clerk.house.gov answers a roll that does
    not exist yet with 200 and `<xml>Error sanitizing file ...</xml>`, so a
    House body that is not a vote document is the roll being absent, not
    a parse failure (every run past the last roll was logged failed)."""
    body = await _get(client, _roll_call_url(chamber, congress, session, number),
                      label=f"{chamber} roll call")
    if chamber == "house" and isinstance(body, bytes) and b"<rollcall-vote" not in body:
        return _ABSENT
    return body


def _parse_roll_call(chamber: str, text: str, congress: int, session: int, number: int) -> dict | None:
    if chamber == "senate":
        return parse_senate_vote_xml(text, congress, session, number)
    return parse_house_vote_xml(text, congress_first_year(congress) + session - 1, number)


async def _retry_gaps(client: httpx.AsyncClient, db: Session, chamber: str,
                      congress: int, session: int) -> tuple[int, str]:
    """Ask again for the numbers the forward scan passed over."""
    stored = 0
    for number in _gaps_to_retry(db, chamber, congress, session, eastern_today()):
        url = _roll_call_url(chamber, congress, session, number)
        body = await _roll_call_body(client, chamber, congress, session, number)
        if body is None:
            return stored, "failed"
        if body is _ABSENT:
            continue
        text = body.decode("utf-8", errors="replace")
        parsed = _parse_roll_call(chamber, text, congress, session, number)
        if parsed is None:
            return stored, "failed"
        amended = _senate_amended_bill(text) if chamber == "senate" else None
        _store_roll_call(db, chamber, congress, session, number, parsed, url, bill_id=amended)
        stored += 1
    return stored, "ok"


async def sync_roll_calls(client: httpx.AsyncClient, db: Session, chamber: str,
                          congress: int, session: int, limit: int = _ROLL_CALL_BATCH) -> tuple[int, str]:
    """New roll calls for one chamber's session -> (stored, outcome):
    first the numbers an earlier scan passed over, then onward from the
    highest stored."""
    stored, outcome = await _retry_gaps(client, db, chamber, congress, session)
    if outcome != "ok":
        return stored, outcome
    highest = db.query(func.max(RollCall.number)).filter_by(
        chamber=chamber, congress=congress, session=session,
    ).scalar() or 0
    number = highest + 1
    misses = 0
    while stored < limit:
        url = _roll_call_url(chamber, congress, session, number)
        body = await _roll_call_body(client, chamber, congress, session, number)
        if body is None:
            return stored, "failed"
        if body is _ABSENT:
            misses += 1
            if misses > _ROLL_CALL_LOOKAHEAD:
                return stored, "ok"
            number += 1
            continue
        text = body.decode("utf-8", errors="replace")
        parsed = _parse_roll_call(chamber, text, congress, session, number)
        if parsed is None:
            return stored, "failed"
        if misses:
            # A number with no file between two that have one: late, or
            # skipped by the chamber. Passed over so it cannot stall the
            # run; the next runs ask for it again (_retry_gaps).
            logger.warning("%s roll call(s) %d-%d missing before %d (%d-%d)", chamber,
                           number - misses, number - 1, number, congress, session)
            misses = 0
        amended = _senate_amended_bill(text) if chamber == "senate" else None
        _store_roll_call(db, chamber, congress, session, number, parsed, url, bill_id=amended)
        stored += 1
        number += 1
    return stored, "ok"


# House roll calls stored before the House parser read <vote-type> have no
# majority requirement ("2/3" on a suspension). Re-read this many per run
# until none is left; each costs one request, once.
_REQUIREMENT_REPAIR_BATCH = 60
_AMENDMENT_QUESTION = "On Agreeing to the Amendment%"


async def repair_house_requirements(client: httpx.AsyncClient, db: Session,
                                    limit: int = _REQUIREMENT_REPAIR_BATCH) -> tuple[int, str]:
    """-> (repaired, outcome). Re-reads House votes stored before the parser
    read <vote-type> (no majority requirement) or <amendment-author> (an
    amendment vote titled only by its bill: _vote_title), and sets those two
    fields; the stored tally and positions are left as they are."""
    rows = db.query(RollCall).filter(
        RollCall.chamber == "house",
        (RollCall.majority_requirement == "")
        | (RollCall.question.like(_AMENDMENT_QUESTION) & RollCall.title.notlike("%Amendment%")),
    ).order_by(RollCall.id.desc()).limit(limit).all()
    repaired = 0
    for rc in rows:
        body = await _get(client, rc.source_url, label="house roll call")
        if body is None:
            return repaired, "failed"
        if body is _ABSENT:
            continue
        parsed = parse_house_vote_xml(body.decode("utf-8", errors="replace"), 0, rc.number)
        if parsed is None:
            continue
        rc.majority_requirement = parsed["majorityRequirement"][:10]
        if rc.question.startswith(_AMENDMENT_QUESTION.rstrip("%")):
            # Every title names an amendment after this, so none is re-read.
            rc.title = parsed["amendment"] or f"An amendment to {rc.title}"
        db.commit()
        repaired += 1
    return repaired, "ok"


# Senate ties stored before roll_calls read <tie_breaker> (NULL columns):
# re-read until none is left, each one request, once. A tie is rare (under
# 2% of a Congress's Senate roll calls), so one batch covers them.
_TIE_REREAD_BATCH = 20


async def reread_senate_ties(client: httpx.AsyncClient, db: Session,
                             limit: int = _TIE_REREAD_BATCH) -> tuple[int, str]:
    """-> (read, outcome). Re-reads the Senate roll calls with equal yeas
    and nays whose tie-breaker was never read, and sets it ("" when the
    record names none); the stored tally and positions are left as they
    are. A failed fetch leaves the row unread for the next run."""
    rows = db.query(RollCall).filter(
        RollCall.chamber == "senate", RollCall.tie_breaker_vote.is_(None),
        RollCall.yeas == RollCall.nays, RollCall.yeas > 0,
    ).order_by(RollCall.id.desc()).limit(limit).all()
    read = 0
    for rc in rows:
        body = await _get(client, rc.source_url, label="senate roll call")
        if body is None:
            return read, "failed"
        if body is _ABSENT:
            continue
        parsed = parse_senate_vote_xml(body.decode("utf-8", errors="replace"), rc.congress, rc.session, rc.number)
        if parsed is None:
            continue
        for column, value in _tie_breaker_columns("senate", parsed).items():
            setattr(rc, column, value)
        db.commit()
        read += 1
    return read, "ok"


# ── The run ───────────────────────────────────────────────────────

async def run_congress_sync() -> dict:
    """One pass of all three jobs. Returns and stores its outcome."""
    global _running_since
    _running_since = utcnow()
    db = SessionLocal()
    result: dict = {"startedAt": _running_since.isoformat()}
    try:
        today = eastern_today()
        congress = expected_current_congress()
        # Newest first: a fresh database (first deploy, a data reset) shows
        # this week before the back-fill of the Congress's first months.
        # The first run on 2026-09-27 fetched 1,000 roll calls from January
        # 2025 before any recent day, and /congress read February 2025 as
        # the latest day for twenty minutes.
        async with make_async_client() as client:
            result["floorLogs"] = {
                d.isoformat(): await sync_floor_logs(client, db, d)
                for d in _floor_log_days(db, today)
            }
            result["digests"] = await sync_digests(client, db, today)
            votes: dict[str, dict] = {}
            for session in (2, 1):
                for chamber in ("senate", "house"):
                    n, status = await sync_roll_calls(client, db, chamber, congress, session)
                    votes[f"{chamber}-{session}"] = {"stored": n, "status": status}
            result["rollCalls"] = votes
            fixed, status = await repair_house_requirements(client, db)
            result["requirementsRepaired"] = {"repaired": fixed, "status": status}
            ties, status = await reread_senate_ties(client, db)
            result["tiesRead"] = {"read": ties, "status": status}
        result["finishedAt"] = utcnow().isoformat()
        api_cache_set(db, _CACHE_TIER, _LAST_RUN_KEY, result, normal_ttl_hours=24 * 30)
        return result
    except Exception:
        logger.exception("Congress sync failed")
        db.rollback()
        raise
    finally:
        db.close()
        _running_since = None


def last_run(db: Session) -> dict | None:
    return api_cache_get(db, _CACHE_TIER, _LAST_RUN_KEY, max_age_hours=24 * 30)
