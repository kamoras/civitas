"""Where a member stands among peers, measure by measure.

The member page's "Where they stand" stack and the measures page read this
instead of the composite Representation Score: for each measure (breaks
with party, PAC money, small donors, bills past committee), the member's plain
figure, the figure expected for the seat (the scorer's own seat-adjusted
reference where it has one, else the peer median, and the row says which),
every peer's figure, the member's percentile among them, and a word from a
fixed rule. Nothing here is fitted or learned: the figures are the facts
the scorer already stored beside each member's scores (score_breakdown), and
the word is a percentile rule whose cut points are conventions, stated in
`RULE` and served with every comparison so the methods text can quote them.

The direction words are neutral ("above", "below"), never "better" or
"worse": each measure says which way is which in `direction`, and the word
is earned by distance from peers, not by a view of what is good.

Outside app/pipeline/ on purpose, like score_display: a display rule must
not move the analysis-code fingerprint. Read path only: stored JSON and ORM
queries, no model.
"""

import json
import logging
import math
import statistics
import time
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.measures import BY_KEY, MEASURES, Measure, alignment_facts, bill_facts, past_committee
from app.models import Representative, RollCall, RollCallPosition, ScoreSnapshot, Senator
from app.ordinals import rank_shown
from app.pipeline.analyze.score_calculator import _seat_pvi, scoring_version
from app.pipeline.fetch.congress import congress_first_year
from app.readout import mark
from app.score_keeping import load_breakdown
from app.score_display import shown_share, thin_dimensions
from app.services.member_positions import roll_call_member_ids
from app.services.presidential_support_service import METHOD as SUPPORT_METHOD
from app.services.presidential_support_service import chamber_view as support_chamber_view
from app.services.record_cards import long_date
from app.services.representative_service import get_representative_score_breakdown
from app.services.senator_service import get_senator_score_breakdown
from app.time_utils import congress_in_session

logger = logging.getLogger(__name__)

# The word's cut points, in percentiles of the peer group, and the distance
# from the expected value (in peer standard deviations) a "well" word also
# needs. Conventions, not fitted values: CEL's "exceeds / meets / below
# expectations" shape with the quartiles and deciles a reader already knows.
# A row whose own record is shorter than `minRecord` (party-line votes, for
# breaks) draws no word, as does one whose dimension the scorer graded "low", and
# the bills count of a member who joined partway through the Congress.
RULE = {"wellOutside": [10, 90], "outside": [25, 75], "wellGapSd": 1.0, "minRecord": 20}

_PARTY_PLURAL = {"D": "Democrats", "R": "Republicans"}

# A comparison stays valid while its chamber's rows and the scoring version
# are unchanged; the hour is a backstop for inputs a row's timestamp
# doesn't see (a reference file the API recomputes against).
_CACHE_TTL_S = 3600
_cache: dict[str, tuple[tuple, float, list[dict]]] = {}


# The measure that is a running count over this Congress: a member who took
# the seat partway through has had less time to add to it, so it isn't set
# against members who served all of it. The others are shares and rates.
_COUNT_OVER_CONGRESS = "billsMoved"
# A member seated up to this many days after the chamber's start is compared
# as usual: an oath taken a few days late costs almost none of a two-year
# Congress. A convention, not a measured cut.
_PARTWAY_GRACE = timedelta(days=30)


def _after_grace(day: str, first: str) -> bool:
    return date.fromisoformat(day[:10]) - date.fromisoformat(first[:10]) > _PARTWAY_GRACE


def joined_partway(db: Session, chamber: str) -> dict[str, str]:
    """{member id: the sentence's opening} for each serving member who took
    the seat more than _PARTWAY_GRACE after this Congress began. The House
    from the Clerk's sworn-in dates, counted from the first of this Congress's. No source gives a
    senator's date, so the Senate from its roll calls, which list every
    sitting senator, voting or not, counted from the Congress's first roll
    call to the first that lists the senator."""
    congress = settings.CURRENT_CONGRESS
    if chamber == "house":
        convened = date(congress_first_year(congress), 1, 3).isoformat()
        sworn = {i: d[:10] for i, d in db.query(Representative.id, Representative.sworn_date).filter(
            Representative.is_current.is_(True), Representative.sworn_date >= convened)}
        first = min(sworn.values(), default=None)
        return {i: f"Joined the House on {long_date(d)}" for i, d in sworn.items()
                if _after_grace(d, first)}
    seen = dict(db.query(RollCallPosition.member_id, func.min(RollCall.date)).join(
        RollCall, RollCall.id == RollCallPosition.roll_call_id).filter(
        RollCall.chamber == chamber, RollCall.congress == congress).group_by(RollCallPosition.member_id))
    first = min(seen.values(), default=None)
    ids = [i for (i,) in db.query(Senator.id).filter(Senator.is_current.is_(True))]
    voters = roll_call_member_ids(db, chamber, congress, {i: i for i in ids}) if seen else {}
    return {i: f"First listed on a Senate roll call on {long_date(seen[lis])}"
            for i, lis in voters.items() if lis in seen and _after_grace(seen[lis], first)}


def _model(chamber: str):
    if chamber == "senate":
        return Senator
    if chamber == "house":
        return Representative
    raise ValueError(f"no peer comparison for {chamber!r}")


def _live_breakdown(db: Session, chamber: str, member_id: str) -> dict | None:
    # A member whose run stored no breakdown (scored before breakdowns were
    # kept) is recomputed once per cache key, as the breakdown page does.
    # ponytail: recompute per missing member; drop once every row is kept.
    breakdown_of = get_senator_score_breakdown if chamber == "senate" else get_representative_score_breakdown
    try:
        return breakdown_of(db, member_id)
    except Exception:
        logger.warning("Peer comparison: no breakdown for %s", member_id, exc_info=True)
        return None


def chamber_rows(db: Session, chamber: str) -> list[dict]:
    """Every serving member of `chamber`: {id, name, party, caucus, state,
    district, thin, facts, partway (joined_partway)}, from the facts the
    scorer stored beside their scores. Cached per process while the
    chamber's rows are unchanged."""
    model = _model(chamber)
    count, newest = db.query(func.count(model.id), func.max(model.updated_at)).filter(
        model.is_current.is_(True)).one()
    key = (count, str(newest), scoring_version(), settings.CURRENT_CONGRESS)
    hit = _cache.get(chamber)
    if hit and hit[0] == key and time.monotonic() - hit[1] < _CACHE_TTL_S:
        return hit[2]
    rows = []
    partway = joined_partway(db, chamber)
    for m in db.query(model).filter(model.is_current.is_(True)).all():
        kept, _ = load_breakdown(m)
        dims = kept or _live_breakdown(db, chamber, m.id) or {}
        facts = {k: (v or {}).get("facts") or {} for k, v in dims.items() if isinstance(v, dict)}
        rows.append({
            "id": m.id,
            "name": m.name,
            "party": m.party,
            "caucus": m.caucus_party or m.party,
            "state": m.state,
            "district": getattr(m, "district", None),
            "thin": thin_dimensions(_confidence(m)),
            "facts": facts,
            "partway": partway.get(m.id),
        })
    _cache[chamber] = (key, time.monotonic(), rows)
    return rows


def seat_label(r: dict, chamber: str) -> str:
    """Party and seat as the site prints them: "D-CA", "R-TX-5", "R-WY-AL"."""
    if chamber != "house":
        return f"{r['party']}-{r['state']}"
    return f"{r['party']}-{r['state']}-{r['district'] or 'AL'}"


def _confidence(member) -> dict:
    try:
        return json.loads(member.score_confidence or "{}") or {}
    except (TypeError, ValueError):
        return {}


def seat_lean(state: str, district: int | None) -> int | None:
    """A House seat's Cook PVI on the sitting lines (positive leans
    Republican), or None where the table has none."""
    try:
        return _seat_pvi(state, district)
    except Exception:
        return None


def percentile(value: float, values: list[float]) -> float:
    """Mid-rank percentile of `value` in `values` (which include it): the
    share below, plus half the ties, 0-100."""
    below = sum(1 for v in values if v < value)
    ties = sum(1 for v in values if v == value)
    return 100 * (below + ties / 2) / len(values)


def peer_word(pct: float, gap_sd: float | None) -> str:
    """The row's word from RULE: "well above/below peers" outside the
    deciles and more than `wellGapSd` from the expected value, "above/below
    peers" outside the quartiles, else "near peers"."""
    lo, hi = RULE["wellOutside"]
    side = "above" if pct > 50 else "below"
    if (pct > hi or pct < lo) and gap_sd is not None and abs(gap_sd) > RULE["wellGapSd"]:
        return f"well {side} peers"
    lo, hi = RULE["outside"]
    if pct > hi or pct < lo:
        return f"{side} peers"
    return "near peers"


def _shown(measure: Measure, value: float, facts: dict) -> str:
    if measure.unit == "share":
        return shown_share(value)
    if measure.key == "breaks":
        a = alignment_facts(facts)
        return f"{a.get('breaks', 0):,} of {a.get('partyVotes', 0):,}"
    return f"{int(value):,} of {bill_facts(facts).get('bills', 0):,}"


def axis_figure(unit: str, value: float) -> str:
    """A figure as a strip's axis, tick and table print it: a count whole,
    a share as a whole percent, a rate under 10% to one decimal."""
    if unit == "count":
        return f"{round(value):,}"
    pct = value * 100
    return f"{pct:.1f}%" if unit == "rate" and 0 < pct < 10 else f"{round(pct)}%"


def axis_top(unit: str, values: list[float]) -> float:
    """A strip's right end: the largest figure on it, up to a round step, so
    the strip reads on the measure's own scale."""
    top = max(values, default=0)
    if unit == "count":
        return max(5, math.ceil(top / 5) * 5)
    step = 0.02 if top <= 0.1 else 0.1
    return round(max(step, math.ceil(round(top / step, 9)) * step), 4)


def _axis(unit: str, values: list[float]) -> dict:
    top = axis_top(unit, values)
    return {"axisMax": top, "axisStartShown": axis_figure(unit, 0), "axisEndShown": axis_figure(unit, top)}


def _short_day(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d:%b} {d.day}, {d.year}"


def _congress_of(day: str) -> int:
    # A snapshot's day at noon Eastern (17:00 UTC): the Congress in office.
    return congress_in_session(datetime.fromisoformat(f"{day[:10]}T17:00:00"))


def over_time(measure: Measure, snapshots: list[tuple[str, dict]]) -> dict | None:
    """The measure night by night, for a measure that covers this Congress:
    the member's own figure in each snapshot of the latest snapshot's
    Congress, once it has changed at all. Each point placed (0-100 across
    and down) and with its readout; None otherwise (funding covers the last
    completed election and stays flat between elections)."""
    if measure.window != "congress":
        return None
    points = [(day, f[measure.key]) for day, f in snapshots if isinstance(f.get(measure.key), (int, float))]
    if not points:
        return None
    latest = _congress_of(points[-1][0])
    points = [(day, v) for day, v in points if _congress_of(day) == latest]
    values = [v for _, v in points]
    if len(set(values)) < 2:
        return None
    lo, span = min(values), (max(values) - min(values)) or 1
    last = len(points) - 1
    first_day, first_v = points[0]
    last_day, last_v = points[-1]
    return {
        "points": [{"x": round(100 * i / last, 2), "y": round(100 - 100 * (v - lo) / span, 2)}
                   for i, (_, v) in enumerate(points)],
        "marks": [mark(day, _short_day(day), axis_figure(measure.unit, v)) for day, v in points],
        "sentence": (f"Over time: {axis_figure(measure.unit, first_v)} on {_short_day(first_day)}, "
                     f"{axis_figure(measure.unit, last_v)} on {_short_day(last_day)}."),
    }


def _snapshots(db: Session, member_id: str) -> list[tuple[str, dict]]:
    rows = db.query(ScoreSnapshot.date, ScoreSnapshot.facts).filter(
        ScoreSnapshot.entity_id == member_id,
        ScoreSnapshot.entity_type.in_(("senator", "representative")),
    ).order_by(ScoreSnapshot.date).all()
    out = []
    for day, raw in rows:
        try:
            facts = json.loads(raw or "null")
        except ValueError:
            continue
        if isinstance(facts, dict):
            out.append((day, facts))
    return out


def _group_label(chamber: str, group: str, caucus: str, members: list[dict]) -> tuple[str, str]:
    """The group's name, plural ("Senate Republicans") and for one member
    ("Senate Republican"), so a caption can read "every Senate Republican's
    figure" with its capitals kept."""
    house = chamber == "house"
    if group == "chamber":
        return ("representatives", "representative") if house else ("senators", "senator")
    plural = _PARTY_PLURAL.get(caucus, "members")
    independents = any(m["party"] not in ("D", "R") for m in members)
    chamber_word = "House" if house else "Senate"
    return (f"{chamber_word} {plural}{' and independents' if independents else ''}",
            f"{chamber_word} {plural[:-1]}{' or independent' if independents else ''}")


# Template sentences, about grade 8 and subjectless (never a pronoun):
# the fact, then how many of the other peers sit on the far side of it.
_FACT = {
    "smallGifts": "Donors who gave $200 or less gave {shown} of the money.",
    "pacMoney": "PACs gave {shown} of the money.",
    # The rate beside the count: the strip's tick is the seat's average
    # rate, so the member's own rate is stated in the same unit.
    "breaks": "Broke with the party on {shown} party-line votes ({rate}).",
    "billsMoved": "{shown} bills got past committee.",
}
_MORE = {"smallGifts": "had a larger share", "pacMoney": "took a larger share",
         "breaks": "broke more often", "billsMoved": "moved more"}
_LESS = {"smallGifts": "had a smaller share", "pacMoney": "took a smaller share",
         "breaks": "broke less often", "billsMoved": "moved fewer"}


def _short_record(measure: Measure, r: dict) -> bool:
    """Whether a member's own record is too short to set the measure's
    figure against others': a dimension graded "low", under `minRecord`
    party-line votes, or a count over a Congress joined partway."""
    return (measure.dimension in r["thin"]
            or (measure.key == "breaks" and (measure.record(r["facts"]) or 0) < RULE["minRecord"])
            or (measure.key == _COUNT_OVER_CONGRESS and bool(r.get("partway"))))


def _furthest(ranked: list[dict], n: int = 3) -> list[dict]:
    """The first `n` of `ranked`, never part of a tie: with dozens of
    members on the same figure, naming three of them would be arbitrary."""
    if len(ranked) <= n:
        return ranked
    return [e for e in ranked[:n] if e["gap"] != ranked[n]["gap"]]


def _row(measure: Measure, me: dict, peers: list[dict], chamber: str, group: str) -> dict:
    facts = me["facts"]
    value = measure.value(facts)
    by_id = {p["id"]: p for p in peers}
    pairs = [(p["id"], measure.value(p["facts"])) for p in peers]
    pairs = sorted([(i, v) for i, v in pairs if v is not None], key=lambda x: x[1])
    label, label_one = _group_label(chamber, group, me["caucus"], peers)
    values = [v for _, v in pairs]
    record = measure.record(facts)
    median = statistics.median(values) if values else None
    seat = measure.seat_expected(facts)
    expected, basis = (seat, "seat") if seat is not None else (median, "peer median")
    row = {
        "key": measure.key,
        "label": measure.label,
        "question": measure.question,
        "why": measure.why,
        "measured": measure.measured,
        "window": measure.window,
        "direction": measure.direction,
        "unit": measure.unit,
        "value": value,
        "shown": None if value is None else _shown(measure, value, facts),
        "expected": expected,
        "expectedBasis": basis,

        "median": median,
        "peerGroup": {"key": group, "label": label, "labelOne": label_one, "n": len(values)},
        "distribution": values,
        "distributionIds": [i for i, _ in pairs],
        "distributionNames": [by_id[i]["name"] for i, _ in pairs],
        # For the strip's hover label: each figure as printed ("2 of 480"),
        # party and seat ("D-CA", "R-TX-5"), and the place among these peers
        # ("3rd highest of 47").
        "distributionShown": [_shown(measure, v, by_id[i]["facts"]) for i, v in pairs],
        "distributionSeats": [seat_label(by_id[i], chamber) for i, _ in pairs],
        "distributionRanks": [rank_shown(v, values) for _, v in pairs],
        "record": record,
        "source": measure.source,
        "percentile": None,
        "word": None,
        "sentence": None,
        "thin": True,
        # Why the figure isn't compared, where that isn't a short record.
        "notCompared": None,
    }
    thin = value is None or len(values) < RULE["minRecord"] or _short_record(measure, me)
    if value is None:
        return row
    others = [v for i, v in pairs if i != me["id"]]
    more, less = sum(1 for v in others if v > value), sum(1 for v in others if v < value)
    pct = percentile(value, values)
    spread = statistics.pstdev(values) if len(values) > 1 else 0
    gap = (value - expected) / spread if spread and expected is not None else None
    fact = _FACT[measure.key].format(shown=row["shown"], rate=axis_figure(measure.unit, value))
    if measure.key == "billsMoved":
        fact = fact[0].upper() + fact[1:]
    if measure.key == _COUNT_OVER_CONGRESS and me.get("partway"):
        # The figure alone: no place among members who had the whole Congress.
        row["sentence"] = (f"{fact} {me['partway']}, partway through this Congress, so the count isn't "
                           "compared with members who served all of it.")
        row["notCompared"] = row["sentence"]
        return row
    n_side, verb = (more, _MORE[measure.key]) if pct <= 50 else (less, _LESS[measure.key])
    row.update({
        "percentile": round(pct, 1),
        "word": None if thin else peer_word(pct, gap),
        # "with a figure" when some peers have none for this measure (no FEC
        # contributions, say), so two rows' different counts read as what
        # they are, not as two different groups.
        "sentence": (f"{fact} {n_side:,} of the other {len(others):,} {label}"
                     f"{' with a figure' if len(values) < len(peers) else ''} {verb}."),
        "thin": thin,
        "gapSd": None if gap is None else round(gap, 2),
    })
    return row


def peer_comparison(db: Session, chamber: str, member_id: str, group: str = "caucus") -> dict | None:
    """The member's rows, one per measure, against `group` ("caucus": the
    chamber's members who caucus with the member's party, independents
    with theirs; "chamber": every serving member), and the one line that
    stands out. None for a member who isn't serving in `chamber`."""
    rows = chamber_rows(db, chamber)
    me = next((r for r in rows if r["id"] == member_id), None)
    if me is None:
        return None
    peers = rows if group == "chamber" else [r for r in rows if r["caucus"] == me["caucus"]]
    measures = [_row(m, me, peers, chamber, group) for m in MEASURES]
    line, reason = stands_out(measures)
    return {"group": group, "rule": RULE, "measures": measures, "standsOut": line, "standsOutWhy": reason}


def with_drawing(db: Session, member_id: str, result: dict) -> dict:
    """The profile's strips drawn from the API (the internal /peers route;
    the public API's peerComparison keeps its documented shape): each row's
    axis ends, the tick's label, and the measure over time with a readout
    per night."""
    history = _snapshots(db, member_id)
    # Which row stands out, or None: the profile shows the "stands out"
    # line only for a measure that is genuinely unusual.
    top = standout(result["measures"])
    result["standsOutKey"] = top["key"] if top else None
    for m, row in zip(MEASURES, result["measures"]):
        expected, unit = row["expected"], m.unit
        row["expectedShown"] = None if expected is None else (
            f"{axis_figure(unit, expected)} seat average" if row["expectedBasis"] == "seat"
            else f"median {axis_figure(unit, expected)}")
        row.update(_axis(unit, row["distribution"] + [v for v in (row["value"], expected) if v is not None]))
        row["overTime"] = over_time(m, history)
    return result


def chamber_measures(db: Session, chamber: str) -> dict:
    """The whole chamber, measure by measure, for the measures page (no
    rank: a sort is a fact, a rank a verdict). Per measure: every member's
    figure, the median, and up to three members furthest above and below the
    figure expected for them (their seat's where the scorer has one, else
    the chamber median), as names with figures: only members with enough
    record to compare, and never part of a tie. Each point carries its place
    on that one measure's strip ("3rd highest of 100") for the hover label:
    a position on one figure, never an order of members by a judgment, and
    nothing on the page is sorted by it. Per member: the plain
    facts for the table, and, in the House, the seat's Cook PVI (positive
    leans Republican) for the seat-lean filter."""
    rows = chamber_rows(db, chamber)
    out = []
    for m in MEASURES:
        points = [(r, m.value(r["facts"])) for r in rows]
        points = [(r, v) for r, v in points if v is not None]
        values = sorted(v for _, v in points)
        median = statistics.median(values) if values else None

        def entry(r: dict, v: float) -> dict:
            seat = m.seat_expected(r["facts"])
            expected = seat if seat is not None else median
            return {"id": r["id"], "name": r["name"], "party": r["party"], "state": r["state"],
                    "district": r["district"], "value": v, "shown": _shown(m, v, r["facts"]),
                    "expected": expected, "gap": None if expected is None else v - expected,
                    "rank": rank_shown(v, values)}

        entries = [entry(r, v) for r, v in points]
        # Named as furthest only on a record long enough to compare.
        short = {r["id"] for r, _ in points if _short_record(m, r)}
        ranked = sorted((e for e in entries if e["gap"] is not None and e["id"] not in short),
                        key=lambda e: e["gap"])
        out.append({
            "key": m.key, "label": m.label, "question": m.question, "why": m.why,
            "direction": m.direction, "unit": m.unit,
            "median": median, "n": len(entries), "source": m.source,
            "medianShown": None if median is None else axis_figure(m.unit, median),
            **_axis(m.unit, values + ([median] if median is not None else [])),
            "points": sorted(entries, key=lambda e: e["value"]),
            "mostAbove": [e for e in _furthest(ranked[::-1]) if e["gap"] > 0],
            "mostBelow": [e for e in _furthest(ranked) if e["gap"] < 0],
        })
    members = []
    for r in rows:
        f = r["facts"]
        stages = bill_facts(f).get("billsByStage")
        five = isinstance(stages, list) and len(stages) == 5
        members.append({
            "id": r["id"], "name": r["name"], "party": r["party"], "caucus": r["caucus"],
            "state": r["state"], "district": r["district"],
            "lean": seat_lean(r["state"], r["district"]) if chamber == "house" else None,
            "smallGifts": BY_KEY["smallGifts"].value(f),
            "pacMoney": BY_KEY["pacMoney"].value(f),
            "breaks": alignment_facts(f).get("breaks"),
            "partyVotes": alignment_facts(f).get("partyVotes"),
            "billsPastCommittee": past_committee(f),
            "bills": bill_facts(f).get("bills"),
            "passed": sum(stages[3:]) if five else None,
            "law": stages[4] if five else None,
        })
    support = support_chamber_view(db, chamber)
    by_member = {m["id"]: m for m in (support or {}).get("members", [])}
    for row in members:
        s = by_member.get(row["id"])
        row["withPresident"] = s["withPresident"] if s else None
        row["presidentVotes"] = s["votes"] if s else None
    for row in out:
        row["rule"], row["ruleText"] = PERCENTILE_RULE, percentile_rule_text()
    if support and any(m["rate"] is not None for m in support["members"]):
        out.append(president_row(chamber, support, rows))
    members.sort(key=lambda x: x["name"])
    return {"chamber": chamber, "measures": out, "members": members}


# The four peer measures' rule as the measures page states it beside each
# row (member pages draw the words; the chamber page shows the rule).
PERCENTILE_RULE = {"kind": "percentile", **RULE}


def percentile_rule_text() -> str:
    lo, hi = RULE["outside"]
    well_lo, well_hi = RULE["wellOutside"]
    return (f"Word rule on member pages: a figure is above or below peers outside the {lo}th to {hi}th "
            f"percentile of the member's own party, and well above or below outside the {well_lo}th to "
            f"{well_hi}th and more than {RULE['wellGapSd']:g} standard deviation from expected.")


# Votes with the president's stated position, the measures page's fifth
# row. Its own rule, not the percentile words: a senator has a few dozen
# such votes against hundreds of party-line votes, too few to place a
# member among peers, so each member's 95% range (Wilson) is set against
# the seat's expected rate (presidential_support_service.summary). Fewer
# counted votes than RULE's minimum record draws no word, as on the other
# rows; member_boxes.president_box follows the same rule.
SUPPORT_RULE = {"kind": "interval", "interval": 95, "minRecord": RULE["minRecord"]}
SUPPORT_WORD = {
    "more": "more than the seat's expected rate",
    "within": "within the seat's expected rate",
    "less": "less than the seat's expected rate",
}


def support_word(summary: dict) -> str | None:
    """The comparison's words for one member's summary, None for a record
    under the minimum or with no expected rate."""
    if (summary.get("votes") or 0) < SUPPORT_RULE["minRecord"]:
        return None
    return SUPPORT_WORD.get(summary.get("comparedWithExpected") or "")


def president_row(chamber: str, support: dict, rows: list[dict]) -> dict:
    """The measures page's row for votes with the president: the chamber's
    members at their rate, each point's readout with the range, the
    counted votes, the seat's expected rate and the comparison's words."""
    house = chamber == "house"
    seats = {r["id"]: r for r in rows}
    members = [m for m in support["members"] if m["rate"] is not None]
    values = sorted(m["rate"] for m in members)
    # One tick per party, not a chamber median: the parties sit far apart
    # here, and a chamber median falls in the gap between them, a rate
    # almost no member has.
    party_medians = []
    for party, plural in _PARTY_PLURAL.items():
        rates = [m["rate"] for m in members if m["party"] == party]
        if rates:
            mid = statistics.median(rates)
            party_medians.append({"party": party, "value": mid, "n": len(rates),
                                  "shown": f"{plural}' median {axis_figure('share', mid)}"})

    def entry(m: dict) -> dict:
        word = support_word(m)
        votes = f"{m['withPresident']:,} of {m['votes']:,} vote{'' if m['votes'] == 1 else 's'}"
        parts = [f"Range {shown_share(m['rateLow'])} to {shown_share(m['rateHigh'])}"]
        if m["expected"] is not None:
            parts.append(f"seat's expected rate {shown_share(m['expected'])}")
        parts.append(word or f"too few counted votes to compare (under {SUPPORT_RULE['minRecord']})")
        caucus = (seats.get(m["id"]) or {}).get("caucus", m["party"])
        return {"id": m["id"], "name": m["name"], "party": m["party"], "caucus": caucus,
                "state": m["state"], "district": m["district"], "value": m["rate"],
                "shown": f"{shown_share(m['rate'])}, {votes}", "expected": m["expected"],
                "gap": m["difference"], "rank": rank_shown(m["rate"], values),
                "context": " · ".join(parts), "word": word, "thin": word is None,
                "compared": m["comparedWithExpected"] if word else None,
                "rateLow": m["rateLow"], "rateHigh": m["rateHigh"], "votes": m["votes"]}

    entries = [entry(m) for m in members]
    more = sorted((e for e in entries if e["compared"] == "more"), key=lambda e: -e["gap"])
    less = sorted((e for e in entries if e["compared"] == "less"), key=lambda e: e["gap"])
    counted = [m["votes"] for m in members]
    party_votes = [v for r in rows if (v := alignment_facts(r["facts"]).get("partyVotes"))]
    who = "representative" if house else "senator"
    contrast = (f" against {round(statistics.median(party_votes)):,} party-line votes" if party_votes else "")
    rule_text = (f"Word rule for this row: not the percentile one, since the median {who} has "
                 f"{round(statistics.median(counted)):,} counted votes{contrast}, too few to place among peers. "
                 f"Each member's 95% range is set against the seat's expected rate: more than it when the "
                 f"whole range is above, less when below, within when the range includes it. Fewer than "
                 f"{SUPPORT_RULE['minRecord']} counted votes draws no word.")
    return {
        "key": "presidentSupport", "label": "Votes with the president",
        "question": "How often does this member vote the way the president asked?",
        "why": ("Share of counted votes where this member voted the way a White House Statement of "
                "Administration Policy asked. Members of the president's party, and from seats that lean "
                "the president's way, tend to vote that way more. Neither more nor less is better."),
        "direction": "higher means more votes on the president's stated side", "unit": "share",
        "median": None, "partyMedians": party_medians, "n": len(entries),
        "source": {"name": SUPPORT_METHOD["source"], "url": SUPPORT_METHOD["sourceUrl"]},
        "medianShown": None,
        **_axis("share", values),
        "points": sorted(entries, key=lambda e: e["value"]),
        # Only members whose whole range is clear of the seat's rate.
        "mostAbove": more[:3],
        "mostBelow": less[:3],
        "rule": SUPPORT_RULE, "ruleText": rule_text,
    }


# Why the line above the stack says what it says: the rule, in a sentence.
STANDS_OUT_WHY = "Picked by rule: of the four figures, this one is furthest from the middle of the group."
NONE_STANDS_OUT_WHY = ("A figure is picked only when it is in the top or bottom tenth of the group "
                       "and far from what is expected. None is.")


SOME_NOT_COMPARED = "No measure with enough record to compare stands out."


def standout(measures: list[dict]) -> dict | None:
    """The measure that stands out: the one furthest from the middle of its
    peers, in percentile terms, among those whose word is a "well" word;
    None when no word is."""
    strong = [m for m in measures if (m.get("word") or "").startswith("well")]
    return max(strong, key=lambda m: abs(m["percentile"] - 50)) if strong else None


def stands_out(measures: list[dict]) -> tuple[str, str]:
    """The one line above the stack and why it was picked: the standout
    measure with its own reason to care; else that the member is close to
    peers on every measure (or, where one couldn't be compared, that none
    of the rest stands out), and the rule."""
    top = standout(measures)
    if top is None:
        compared = all(m.get("word") for m in measures)
        return "Close to peers on every measure." if compared else SOME_NOT_COMPARED, NONE_STANDS_OUT_WHY
    return f"{top['label']}: {top['sentence']}", f"{STANDS_OUT_WHY} {top['why']}"
