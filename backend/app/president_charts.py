"""The president page's charts: the term against the other presidencies.

Three, each built only from series the president pipeline already stores:

- Approval through the term: every approval poll (American Presidency
  Project) averaged by month of the term, this president's line over every
  other polling-era presidency's, with the middle half of the others at
  each month.
- Jobs since the inauguration: total nonfarm payrolls (BLS via FRED,
  annual averages, from 1939), jobs added since the inauguration year, by
  year of the term, against the other presidencies since 1939.
- Growth in each year of the term: real GDP (MeasuringWorth), each
  calendar year's growth, against the middle half of every other
  presidency's years in the same era (before or since 1947).

Every number, label, caption and table row is built here; the page draws
them. The wording says what happened during the term, never why.

Outside app/pipeline/ like president_peers: display only, no fingerprint.
Read path only: stored series (the cache the pipeline fills, read whatever
its age) and ORM rows; nothing is fetched here.
"""

import statistics
from datetime import date

from sqlalchemy.orm import Session

from app.models import President
from app.pipeline.analyze.president_figures import peer_comparable
from app.pipeline.fetch.electoral_college import stored_elections
from app.pipeline.fetch.historical_gdp import stored_real_gdp
from app.pipeline.fetch.macro_series import PAYROLLS, stored_annual_series
from app.pipeline.fetch.presidential_approval import dated_approvals, stored_approval_history
from app.readout import mark
from app.time_utils import utcnow

# Fewest other presidencies at a point before the middle half is drawn
# there: below it, a quartile is one or two presidencies' own figures. A
# convention, stated on the page; late in a second term few have served.
MIN_BAND = 5
_MONTH_DAYS = 30.4375


def _quartiles(values: list[float]) -> tuple[float, float, float]:
    q = statistics.quantiles(values, n=4, method="inclusive")
    return q[0], q[1], q[2]


def _end(p: President) -> date:
    return date.fromisoformat(p.term_end) if p.term_end else utcnow().date()


def _line_chart(me: President, mine: list[tuple[int, float]], others: dict[President, list[tuple[int, float]]],
                fmt, x_min_span: int, x_label: str) -> dict:
    """The shared line-and-band shape: this term's points, every other
    term's points over the same span, and the others' middle half at each
    point where at least MIN_BAND of them reach it."""
    x_max = max([x for x, _ in mine] + [x_min_span])
    others = {o: [(x, y) for x, y in pts if x <= x_max] for o, pts in others.items()}
    others = {o: pts for o, pts in others.items() if pts}
    band = []
    for x in range(x_max + 1):
        at = [y for pts in others.values() for px, y in pts if px == x]
        if len(at) >= MIN_BAND:
            lo, mid, hi = _quartiles(at)
            band.append({"x": x, "low": lo, "median": mid, "high": hi, "n": len(at)})
    ys = [y for _, y in mine] + [y for pts in others.values() for _, y in pts]
    return {
        "series": {"id": me.id, "name": me.name, "points": [[x, y] for x, y in mine]},
        "others": [{"id": o.id, "name": o.name, "points": [[x, y] for x, y in pts]}
                   for o, pts in sorted(others.items(), key=lambda kv: kv[0].number)],
        "band": band,
        "xMax": x_max,
        "yMin": min(ys),
        "yMax": max(ys),
        # The axis ends as printed: the page formats nothing.
        "yTop": fmt(max(ys)),
        "yBottom": fmt(min(ys)),
        "n": len(others),
        "table": [{"x": x, "value": fmt(y),
                   "band": next((f"{fmt(b['low'])} to {fmt(b['high'])} (n={b['n']})" for b in band if b["x"] == x),
                                None)}
                  for x, y in mine],
        # The line's readouts, one per point of this term: its value, and
        # the other presidencies' middle half at the same point.
        "marks": [mark(str(x), f"{x_label} {x + 1}", fmt(y), detail=me.name,
                       context=next((f"other presidencies' middle half {fmt(b['low'])} to {fmt(b['high'])}"
                                     f" (n={b['n']})" for b in band if b["x"] == x), None))
                  for x, y in mine],
    }


def _monthly_approval(p: President, db: Session) -> list[tuple[int, float]]:
    polls = stored_approval_history(db, p.id)
    if not polls:
        return []
    start, end = date.fromisoformat(p.term_start), _end(p)
    # A poll in the term's last days stays in its last month.
    last = int(max((end - start).days - 1, 0) // _MONTH_DAYS)
    months: dict[int, list[float]] = {}
    for day, value in dated_approvals(polls):
        if start <= day <= end:
            months.setdefault(min(int((day - start).days // _MONTH_DAYS), last), []).append(value)
    return sorted((m, statistics.mean(v)) for m, v in months.items())


def _pct(v: float) -> str:
    return f"{v:.0f}%"


def _approval_chart(p: President, everyone: list[President], db: Session) -> dict | None:
    mine = _monthly_approval(p, db)
    if not mine:
        return None
    others = {o: pts for o in everyone if o.id != p.id and (pts := _monthly_approval(o, db))}
    chart = _line_chart(p, mine, others, _pct, 47, "Month")
    last_x, last_y = mine[-1]
    band = next((b for b in chart["band"] if b["x"] == last_x), None)
    caption = f"Approval in month {last_x + 1} of the term: {_pct(last_y)}."
    if band:
        caption += (f" At the same point, the middle half of {band['n']} other presidencies ran from "
                    f"{_pct(band['low'])} to {_pct(band['high'])}.")
    return {
        "key": "approval", "title": "Approval through the term",
        "why": "How the public's approval moved over the term, beside other presidencies at the same point.",
        "xLabel": "Month of the term", "xUnit": "month", "yLabel": "Approve",
        "window": "Polls from the start of the term to its end, averaged by month of the term; polling began in 1945.",
        "source": {"name": "American Presidency Project",
                   "url": "https://www.presidency.ucsb.edu/statistics/data/presidential-job-approval"},
        "caption": caption, "kind": "line", "yFormat": "pct", **chart,
    }


def _jobs_points(p: President, payrolls: dict[int, float]) -> list[tuple[int, float]]:
    start = int(p.term_start[:4])
    if start not in payrolls:
        return []
    # The year the term ends in belongs to the successor, as for growth.
    last = min(_end(p).year - (1 if p.term_end else 0), max(payrolls))
    # PAYEMS is in thousands of jobs: millions added since the inauguration year.
    return [(y - start, (payrolls[y] - payrolls[start]) / 1000) for y in range(start, last + 1) if y in payrolls]


def _millions(v: float) -> str:
    return f"{v:+.1f}M"


def _jobs_chart(p: President, everyone: list[President], db: Session) -> dict | None:
    payrolls = stored_annual_series(db, PAYROLLS)
    if not payrolls:
        return None
    mine = _jobs_points(p, payrolls)
    if len(mine) < 2:
        return None
    others = {o: pts for o in everyone if o.id != p.id and len(pts := _jobs_points(o, payrolls)) >= 2}
    chart = _line_chart(p, mine, others, _millions, 4, "Year")
    last_x, last_y = mine[-1]
    band = next((b for b in chart["band"] if b["x"] == last_x), None)
    caption = f"Jobs added since the year of the inauguration, by year {last_x + 1} of the term: {_millions(last_y)}."
    if band:
        caption += (f" At the same point, the middle half of {band['n']} other presidencies since 1939 ran from "
                    f"{_millions(band['low'])} to {_millions(band['high'])}.")
    return {
        "key": "jobs", "title": "Jobs since the inauguration",
        "why": "How many payroll jobs were added during the term, beside other presidencies at the same point.",
        "xLabel": "Year of the term", "xUnit": "year", "yLabel": "Jobs added",
        "window": ("Annual average payrolls, each year against the inauguration year's; the series starts in "
                   "1939, so the comparison covers presidencies since then. Only complete years are counted."),
        "source": {"name": "BLS payrolls via FRED", "url": "https://fred.stlouisfed.org/series/PAYEMS"},
        "caption": caption, "kind": "line", "yFormat": "millions", **chart,
    }


def _term_growth(p: President, gdp: dict[int, float]) -> list[tuple[int, float]]:
    start, last = int(p.term_start[:4]), _end(p).year
    if p.term_end:
        last -= 1  # the year the term ends in belongs to the successor
    return [(y, (gdp[y] / gdp[y - 1] - 1) * 100) for y in range(start, last + 1) if y in gdp and y - 1 in gdp]


def _growth_chart(p: President, everyone: list[President], db: Session) -> dict | None:
    gdp = stored_real_gdp(db)
    if not gdp:
        return None
    mine = _term_growth(p, gdp)
    if not mine:
        return None
    postwar = peer_comparable(int(p.term_start[:4]))
    era_others = [o for o in everyone if o.id != p.id and peer_comparable(int(o.term_start[:4])) == postwar]
    years = [g for o in era_others for _, g in _term_growth(o, gdp)]
    era = "since 1947" if postwar else "before 1947"
    low, mid, high = _quartiles(years) if len(years) >= MIN_BAND else (None, None, None)
    lo_g, hi_g = min(g for _, g in mine), max(g for _, g in mine)
    caption = (f"Real growth in the one complete year of the term on record: {lo_g:.1f}%." if len(mine) == 1
               else f"Real growth in each year of the term ran from {lo_g:.1f}% to {hi_g:.1f}%.")
    if low is not None:
        caption += (f" Across the {len(years)} years of {len(era_others)} other presidencies {era}, the middle "
                    f"half ran from {low:.1f}% to {high:.1f}%, with a median of {mid:.1f}%.")
    return {
        "key": "growth", "title": "Growth in each year of the term",
        "why": "How fast the economy grew each calendar year of the term, beside the years of other presidencies.",
        "xLabel": "Year", "xUnit": "calendar year", "yLabel": "Real GDP growth",
        "window": (f"Calendar years from the inauguration year to the year before the term ended, each against "
                   f"the year before; compared with presidencies {era}. The first year mostly reflects the "
                   f"previous administration."),
        "source": {"name": "MeasuringWorth", "url": "https://www.measuringworth.com/datasets/usgdp/"},
        "caption": caption, "kind": "bars", "yFormat": "pct1",
        "bars": [{"label": str(y), "value": g, "shown": f"{g:.1f}%", "first": i == 0}
                 for i, (y, g) in enumerate(mine)],
        "marks": [mark(str(y), str(y), f"{g:.1f}% real growth",
                       context=_growth_context(i == 0, g, low, high))
                  for i, (y, g) in enumerate(mine)],
        "eraBand": None if low is None else {"low": low, "median": mid, "high": high,
                                             "years": len(years), "presidencies": len(era_others)},
        "yMin": (y_min := min([g for _, g in mine] + ([low] if low is not None else []) + [0])),
        "yMax": (y_max := max([g for _, g in mine] + ([high] if high is not None else []) + [0])),
        "yTop": f"{y_max:.1f}%",
        "yBottom": f"{y_min:.1f}%",
        "bandShown": None if low is None else f"middle half {low:.1f}% to {high:.1f}%, median {mid:.1f}%",
        "n": len(era_others),
    }


def _growth_context(first: bool, g: float, low: float | None, high: float | None) -> str | None:
    """Where a year of growth sits against the era's middle half, and the
    first year's caveat."""
    # Compared as printed (one decimal), so a year shown equal to an end of
    # the band is never called outside it.
    g, low, high = round(g, 1), low if low is None else round(low, 1), high if high is None else round(high, 1)
    where = None if low is None else (
        "above the other presidencies' middle half" if g > high
        else "below the other presidencies' middle half" if g < low
        else "within the other presidencies' middle half")
    parts = [s for s in ("first year of the term" if first else None, where) if s]
    return ", ".join(parts) or None


def _elections_chart(p: President, db: Session) -> dict | None:
    rows = stored_elections(db)
    if not rows:
        return None
    mine = [r for r in rows if r["presidentId"] == p.id]
    shares = [r["evShare"] for r in rows]
    margins = [r["popularMargin"] for r in rows if r["popularMargin"] is not None]
    mid_share = statistics.median(shares)
    mid_margin = statistics.median(margins) if margins else None
    first_popular = min((r["year"] for r in rows if r["popularMargin"] is not None), default=None)

    def won(r: dict) -> str:
        margin = ("no national popular vote tabulated" if r["popularMargin"] is None
                  else f"a popular margin of {r['popularMargin']:+.1f} points")
        house = ", decided by the House of Representatives" if r["decidedByHouse"] else ""
        return f"{r['year']}: {r['ev']} of {r['electors']} electoral votes ({r['evShare']:.1f}%), {margin}{house}"

    if mine:
        caption = (f"Won {len(mine)} presidential election{'s' if len(mine) > 1 else ''}. "
                   + "; ".join(won(r) for r in mine) + ".")
    else:
        caption = ("Never won a presidential election: came to office by succession, so no election of "
                   "this presidency is drawn.")
    caption += (f" Across all {len(rows)} elections since {rows[0]['year']}, the median winner took "
                f"{mid_share:.1f}% of electoral votes")
    caption += f" and won the popular vote by {mid_margin:+.1f} points." if mid_margin is not None else "."
    return {
        "key": "elections", "kind": "elections", "title": "Elections won",
        "why": "How decisively the country chose the president: electoral votes and the popular vote, beside "
               "every other election.",
        "xLabel": "Election", "yLabel": "Popular margin",
        "window": (f"Every presidential election since {rows[0]['year']}, each credited to the presidency it put "
                   "in office. Electoral share is votes won of all electors appointed (before 1804 each elector "
                   "cast two votes)."
                   + (f" A national popular vote is tabulated from {first_popular}." if first_popular else "")),
        "source": {"name": "National Archives (electoral votes)",
                   "url": "https://www.archives.gov/electoral-college/results"},
        "source2": {"name": "American Presidency Project (popular margins)",
                    "url": "https://www.presidency.ucsb.edu/statistics/data/presidential-election-mandates"},
        "caption": caption,
        "rows": [{"year": r["year"], "president": r["president"], "presidentId": r["presidentId"],
                  "evShare": r["evShare"], "evShown": f"{r['ev']} of {r['electors']} ({r['evShare']:.1f}%)",
                  "popularMargin": r["popularMargin"],
                  "marginShown": "not tabulated" if r["popularMargin"] is None else f"{r['popularMargin']:+.1f}",
                  "mine": r["presidentId"] == p.id, "decidedByHouse": r["decidedByHouse"]} for r in rows],
        "medianShare": mid_share, "medianMargin": mid_margin,
        "medianShareShown": f"{mid_share:.1f}%",
        # One readout per election, both panels' columns: who won, the
        # electoral votes, the popular margin; this presidency's first.
        "marks": [mark(str(r["year"]), str(r["year"]), f"{r['ev']} of {r['electors']} electoral votes "
                       f"({r['evShare']:.1f}%)", detail=r["president"],
                       context=("no national popular vote tabulated" if r["popularMargin"] is None
                                else f"popular margin {r['popularMargin']:+.1f} points")
                       + (", decided by the House" if r["decidedByHouse"] else ""),
                       href=f"/politicians/{r['presidentId']}")
                  for r in rows],
        "yMin": min(margins + [0]), "yMax": max(margins + [0]),
        "yTop": f"{max(margins + [0]):+.0f}", "yBottom": f"{min(margins + [0]):+.0f}",
        "n": len(rows) - len(mine),
    }


def president_charts(db: Session, president_id: str) -> dict | None:
    """The charts a presidency has the series for, in page order; None for
    no such president."""
    p = db.query(President).filter(President.id == president_id).first()
    if p is None:
        return None
    everyone = db.query(President).all()
    charts = [c for c in (_elections_chart(p, db), _approval_chart(p, everyone, db), _jobs_chart(p, everyone, db),
                          _growth_chart(p, everyone, db)) if c]
    return {"charts": charts, "minBand": MIN_BAND}
