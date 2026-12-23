"""Bill milestone posts: a bill or joint resolution passing a chamber,
passing both, or reaching the President's desk, posted as the chamber's own
floor log records it, and the President signing or vetoing one, posted as
the White House announces it.

What is posted (the owner's choice, 2026-12-21: the main account, the big
milestones only):

- a passage by the chamber the measure did not start in, however it was
  decided: the measure has now passed both chambers;
- a chamber agreeing to the other chamber's amendment without a further
  amendment: the measure has passed both in the same form;
- a passage by the chamber it started in, only on a recorded vote. A
  suspension day passes a score of bills by voice vote (20 in the House on
  2026-09-16), each still on the bill's page, its Atom feed and the day's
  Congress post;
- a signing or a veto, from the White House's statement
  (fetch/white_house_bills.py).

Simple and concurrent resolutions are never posted: they never become law,
and the Senate agrees to commemorative ones a few at a time.

The floor logs are read as a data format: "On passage Passed by the Yeas
and Nays: 352 - 72 (Roll no. 309).", "Passed Senate without amendment by
Unanimous Consent." are each chamber's fixed parliamentary formulas
(services/bill_journey.METHOD_FORMULAS reads the same wording on
Congress.gov). A line in no formula below is not a milestone, never a guess.

Each post is a fixed template around those fields, the bill named by its
number, never its title (an official short title can read as advocacy,
congress_bluesky's rule), linking the bill's page. No word is
model-written. Each milestone is posted once, ever: the post's subject is
the marker, kept through a data reset (broadcast.RESET_KEEPS).

Only the current day's floor log is posted from (and yesterday's until
_LATE_SITTING_UNTIL_HOUR, for a sitting past midnight), so the half-hourly
sync's re-reads of the last week never set off a burst of old news. A White
House statement is posted only within _STATEMENT_MAX_AGE of its publication,
for the same reason.
"""

import logging
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app import broadcast
from app.entity_feeds import bill_path
from app.models import CongressDay, CongressEvent
from app.pipeline.fetch.congress import congress_of_date
from app.services.congress_service import bill_label
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

_EASTERN = ZoneInfo("America/New_York")

# One poster at a time: the half-hourly sync, the floor watch and the White
# House job each post, from their own threads, and each checks a subject was
# never published before publishing it.
_POSTING = threading.Lock()

# Measures that can become law. Simple and concurrent resolutions can't.
POSTED_TYPES = frozenset({"HR", "S", "HJRES", "SJRES"})

# A sitting can run past midnight: until this Eastern hour, yesterday's floor
# log is still today's news.
_LATE_SITTING_UNTIL_HOUR = 4
# How long after the White House publishes a statement it may be posted.
_STATEMENT_MAX_AGE = timedelta(hours=48)

_CHAMBER = {"house": "House", "senate": "Senate"}
_OTHER = {"house": "senate", "senate": "house"}
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]

# ── The House Clerk's formulas ───────────────────────────────────

_HOUSE_PASSED_RE = re.compile(r"^On passage Passed\b")
_HOUSE_SUSPENSION_RE = re.compile(
    r"^On motion to suspend the rules and pass the (?:bill|joint resolution)(?P<amended>, as amended)? Agreed to\b",
)
# "On motion that the House agree to the Senate amendments Agreed to ...",
# "On motion to suspend the rules and agree to the Senate amendment Agreed
# to ...", "On motion that the House concur in the Senate amendment ...".
# A concurrence "with an amendment" sends the measure back: not a milestone.
_HOUSE_CONCUR_RE = re.compile(
    r"^On motion (?:that the House |to suspend the rules and )?(?:agree to|concur in) "
    r"the Senate amendments?\b(?P<rest>.*?) Agreed to\b",
)
_HOUSE_ROLL_RE = re.compile(r"(\d+) - (\d+) \(Roll no\. (\d+)\)")

# ── The Senate floor log's status lines ──────────────────────────

_SENATE_PASSED_RE = re.compile(r"^(?:Measure )?[Pp]assed Senate (?P<how>with(?:out)? (?:an )?amendments?)?")
_SENATE_CONCUR_RE = re.compile(
    r"^(?:The )?Senate (?:agreed to|concurred in) the (?:amendments? of the )?House(?: amendments?)?\b",
)
_SENATE_ROLL_RE = re.compile(r"Yea-Nay Vote\.\s*(\d+)\s*-\s*(\d+)\.\s*Record Vote Number:\s*(\d+)")

_FURTHER_AMENDMENT_RE = re.compile(r"\bwith (?:an|a further) amendment|\bwith amendments\b", re.IGNORECASE)


@dataclass(frozen=True)
class Milestone:
    bill_id: str
    chamber: str  # the chamber that acted: "house" | "senate"
    kind: str  # "passed" | "concurred"
    # Whether the chamber amended the measure as it passed it: True, False,
    # or None where its formula doesn't say ("On passage Passed").
    amended: bool | None
    method: str  # "rollCall" | "voiceVote" | "unanimousConsent" | "other"
    yeas: int | None = None
    nays: int | None = None
    roll: int | None = None

    @property
    def origin(self) -> str:
        return "house" if self.bill_id.startswith("H") else "senate"


def _method(text: str) -> str:
    lowered = text.lower()
    if "by unanimous consent" in lowered:
        return "unanimousConsent"
    if "by voice vote" in lowered:
        return "voiceVote"
    return "other"


def _with_roll(m: Milestone, roll: re.Match | None) -> Milestone:
    if roll is None:
        return m
    return Milestone(m.bill_id, m.chamber, m.kind, m.amended, "rollCall",
                     int(roll.group(1)), int(roll.group(2)), int(roll.group(3)))


def house_milestone(bill_id: str | None, text: str) -> Milestone | None:
    """One House Clerk floor-log line -> its milestone, or None."""
    if not bill_id or bill_id.split(".", 1)[0] not in POSTED_TYPES:
        return None
    if _HOUSE_PASSED_RE.match(text):
        m = Milestone(bill_id, "house", "passed", None, _method(text))
    elif suspension := _HOUSE_SUSPENSION_RE.match(text):
        m = Milestone(bill_id, "house", "passed", bool(suspension.group("amended")), _method(text))
    elif (concur := _HOUSE_CONCUR_RE.match(text)) and not _FURTHER_AMENDMENT_RE.search(concur.group("rest")):
        m = Milestone(bill_id, "house", "concurred", False, _method(text))
    else:
        return None
    return _with_roll(m, _HOUSE_ROLL_RE.search(text))


def senate_milestones(bill_id: str | None, text: str) -> list[Milestone]:
    """One Senate floor-log entry ("<title> -- <status> -- <status>") -> the
    milestones its status lines record."""
    if not bill_id or bill_id.split(".", 1)[0] not in POSTED_TYPES:
        return []
    out = []
    for line in text.split(" -- ")[1:]:
        if passed := _SENATE_PASSED_RE.match(line):
            how = passed.group("how")
            m = Milestone(bill_id, "senate", "passed", None if how is None else not how.startswith("without"),
                          _method(line))
        elif _SENATE_CONCUR_RE.match(line) and not _FURTHER_AMENDMENT_RE.search(line):
            m = Milestone(bill_id, "senate", "concurred", False, _method(line))
        else:
            continue
        out.append(_with_roll(m, _SENATE_ROLL_RE.search(line)))
    return out


def is_posted(m: Milestone) -> bool:
    """The owner's rule (module docstring): every second-chamber passage
    and concurrence; a first-chamber passage only on a recorded vote."""
    if m.kind == "concurred" or m.chamber != m.origin:
        return True
    return m.method == "rollCall"


def _how(m: Milestone) -> str:
    if m.method == "rollCall":
        return f", {m.yeas}\u2013{m.nays} (roll call {m.roll})"
    if m.method == "voiceVote":
        return " by voice vote"
    if m.method == "unanimousConsent":
        return " by unanimous consent"
    return ""


def compose(m: Milestone, *, constitutional: bool = False) -> str:
    """The post's words. `constitutional`: a joint resolution proposing an
    amendment to the Constitution, which goes to the states, not the
    President."""
    label = bill_label(m.bill_id)
    chamber, origin = _CHAMBER[m.chamber], _CHAMBER[m.origin]
    to_president = "" if constitutional else " and goes to the President"
    if m.kind == "concurred":
        return (f"The {chamber} agreed to the {_CHAMBER[_OTHER[m.chamber]]}'s amendment to {label}{_how(m)}. "
                f"It has passed both chambers in the same form{to_president}.")
    if m.chamber == m.origin:
        return f"The {chamber} passed {label}{_how(m)}. It goes to the {_CHAMBER[_OTHER[m.chamber]]} next."
    if m.amended is False:
        return f"The {chamber} passed {label}{_how(m)}. It has passed both chambers in the same form{to_president}."
    if m.amended is True:
        return (f"The {chamber} passed {label}{_how(m)}, with an amendment. It has passed both chambers "
                f"in different versions and goes back to the {origin}.")
    return f"The {chamber} passed {label}{_how(m)}. It has now passed both chambers."


def _title(m: Milestone) -> str:
    label = bill_label(m.bill_id)
    if m.kind == "concurred":
        return f"{label} passes both chambers in the same form"
    return f"The {_CHAMBER[m.chamber]} passes {label}"


def subject(m: Milestone, congress: int) -> str:
    return f"bill:{congress}:{m.bill_id}:{m.chamber}-{m.kind}"


def _eastern_now() -> datetime:
    return utcnow().replace(tzinfo=timezone.utc).astimezone(_EASTERN)


def _news_days(now: datetime) -> list[str]:
    today = now.date()
    days = [today]
    if now.hour < _LATE_SITTING_UNTIL_HOUR:
        days.append(today - timedelta(days=1))
    return [d.isoformat() for d in days]


def post_floor_milestones(db: Session) -> list[str]:
    """Publish each new milestone on the current day's floor logs. Returns
    the subjects published."""
    with _POSTING:
        return _post_floor_milestones(db)


def _post_floor_milestones(db: Session) -> list[str]:
    now = _eastern_now()
    published = []
    for day in _news_days(now):
        congress = congress_of_date(day)
        if congress is None:
            continue
        for chamber in ("house", "senate"):
            events = (db.query(CongressEvent)
                      .filter(CongressEvent.chamber == chamber, CongressEvent.date == day,
                              CongressEvent.source == "floor_log", CongressEvent.bill_id.isnot(None))
                      .order_by(CongressEvent.seq).all())
            if not events:
                continue
            log = db.query(CongressDay).filter_by(chamber=chamber, date=day).one_or_none()
            for e in events:
                found = ([house_milestone(e.bill_id, e.text)] if chamber == "house"
                         else senate_milestones(e.bill_id, e.text))
                for m in filter(None, found):
                    if not is_posted(m):
                        continue
                    key = subject(m, congress)
                    if broadcast.was_published(db, key):
                        continue
                    text = compose(m, constitutional=_proposes_amendment(db, chamber, day, e))
                    broadcast.publish(
                        db, kind="bill", subject=key, title=_title(m), text=text,
                        url=f"{broadcast.SITE_URL}{bill_path(m.bill_id, congress)}",
                        source_url=(log.source_url if log is not None and log.source_url else None),
                    )
                    # How long after the floor recorded it the post went out:
                    # the House log stamps each action, the Senate's doesn't.
                    logger.info("Published bill milestone %s (floor time %s, now %s Eastern)",
                                key, e.time or "not stated", now.strftime("%H:%M"))
                    published.append(key)
    return published


_CONSTITUTION_RE = re.compile(r"\bamendment to the Constitution\b", re.IGNORECASE)


def _proposes_amendment(db: Session, chamber: str, day: str, event: CongressEvent) -> bool:
    """Whether a joint resolution proposes a constitutional amendment, by
    its title as the day's floor log prints it ("Proposing an amendment to
    the Constitution of the United States ...")."""
    if not event.bill_id.split(".", 1)[0].endswith("JRES"):
        return False
    texts = [event.text, event.name] + [
        t for (t,) in db.query(CongressEvent.text).filter(
            CongressEvent.chamber == chamber, CongressEvent.date == day,
            CongressEvent.source == "floor_log", CongressEvent.bill_id == event.bill_id)
    ]
    return any(_CONSTITUTION_RE.search(t or "") for t in texts)


# ── The White House's statements ─────────────────────────────────

def _labels(bill_ids: list[str]) -> str:
    labels = [bill_label(b) for b in bill_ids]
    if len(labels) <= 2:
        return " and ".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def _day_words(day: date) -> str:
    return f"{_MONTHS[day.month - 1]} {day.day}"


def compose_statement(action: str, bill_ids: list[str], day: date) -> str:
    """"The President signed H.R. 973 and S. 32 into law on December 9.",
    "The President vetoed H.R. 185 on December 16. It goes back to the
    House." (the chamber it started in, which the Constitution returns it to)."""
    if action == "signed":
        return f"The President signed {_labels(bill_ids)} into law on {_day_words(day)}."
    origins = {"house" if b.startswith("H") else "senate" for b in bill_ids}
    back = f" It goes back to the {_CHAMBER[origins.pop()]}." if len(origins) == 1 else ""
    return f"The President vetoed {_labels(bill_ids)} on {_day_words(day)}.{back}"


def post_statement(db: Session, statement: dict) -> str | None:
    """Publish one White House statement ({"url", "action", "bills",
    "published", "date"}, fetch/white_house_bills.py) unless it was posted
    already or is too old. Returns its subject when published."""
    with _POSTING:
        return _post_statement(db, statement)


def _post_statement(db: Session, statement: dict) -> str | None:
    bills = [b for b in statement["bills"] if b.split(".", 1)[0] in POSTED_TYPES]
    if not bills or broadcast.source_was_published(db, statement["url"]):
        return None
    published = statement.get("published")
    if published is None or utcnow() - published > _STATEMENT_MAX_AGE:
        return None
    day = statement["date"]
    congress = congress_of_date(day.isoformat())
    if congress is None:
        return None
    action = statement["action"]
    key = f"bill-{action}:{congress}:{','.join(bills)}"[:80]
    if broadcast.was_published(db, key):
        return None
    url = (f"{broadcast.SITE_URL}{bill_path(bills[0], congress)}" if len(bills) == 1
           else f"{broadcast.SITE_URL}/congress")
    title = (f"{_labels(bills)} signed into law" if action == "signed" else f"{_labels(bills)} vetoed")
    broadcast.publish(
        db, kind="bill", subject=key, title=title, text=compose_statement(action, bills, day), url=url,
        source_url=statement["url"],
    )
    logger.info("Published White House %s statement %s (published %s UTC)",
                action, statement["url"], published.isoformat(timespec="minutes"))
    return key


# Statement pages already read, so a run reads only the new ones on the
# listing. Losing it (a data reset) costs one read of each listed page.
_READ_TIER = "white-house"
_READ_KEY = "statements-read"
_READ_KEPT = 50
_READ_TTL_HOURS = 24 * 30


async def post_white_house_statements(db: Session, client) -> list[str]:
    """Read the White House listing and publish each new signing or veto
    statement. Returns the subjects published; [] when the listing can't
    be read (logged by the reader)."""
    from app.pipeline.cache import api_cache_get, api_cache_set
    from app.pipeline.fetch import white_house_bills

    entries = await white_house_bills.fetch_listing(client)
    if not entries:
        return []
    read = list((api_cache_get(db, _READ_TIER, _READ_KEY, max_age_hours=_READ_TTL_HOURS) or {}).get("urls", []))
    published = []
    for entry in entries:
        if entry["url"] in read or broadcast.source_was_published(db, entry["url"]):
            continue
        statement = await white_house_bills.fetch_statement(client, entry)
        if statement is None:
            continue
        key = post_statement(db, statement)
        if key:
            published.append(key)
        read.append(entry["url"])
    api_cache_set(db, _READ_TIER, _READ_KEY, {"urls": read[-_READ_KEPT:]}, normal_ttl_hours=_READ_TTL_HOURS)
    return published
