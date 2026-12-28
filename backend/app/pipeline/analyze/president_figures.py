"""The figures behind a president's page, each beside what it is compared
with.

Everything here is worked out from fetched data (polls, election results,
GDP, jobs, prices, the historians' survey). A figure a president has no
source for is None, never a placeholder: before Truman there is no approval
series, and the survey rates only completed terms.

  - approval_facts: average approval and its change over the term (UCSB
    American Presidency Project), beside past presidents', by party beside
    what the era's polarization predicts; before polling, the average
    margin of the president's own election wins.
  - economy_facts: GDP growth, jobs, unemployment and inflation over the
    credited years, beside the presidencies they can be compared with.
  - historians_facts: C-SPAN's Presidential Historians Survey points.

The comparison values are measured from the stored presidents every run
(compute_president_reference) and persisted, never typed in.
"""

import logging
import math
import statistics
from datetime import date

from app.pipeline.analyze.population_reference import PRESIDENT_REFERENCE

logger = logging.getLogger(__name__)

# GDP growth is compared within its data regime. Pre-1947 real-GDP
# estimates overstate business-cycle volatility by construction (Romer 1989,
# "The Prewar Business Cycle Reconsidered", JPE 97(1)), and measured term
# growth bears that out: presidencies before 1947 vary 2.5x as much as those
# after (SD 2.87 vs 1.13 points, Maddison Project data — docs/research/
# president-scores.md), so neither era's average says much about the other.
_GDP_REGIME_SPLIT_YEAR = 1947


def _gdp_reference_key(term_start_year: int | None) -> str:
    if term_start_year is not None and term_start_year < _GDP_REGIME_SPLIT_YEAR:
        return "gdp_growth_prewar"
    return "gdp_growth_postwar"


def jobs_per_attributed_year(jobs_created_millions: float, term_years: float) -> float:
    """Jobs per year over the window the jobs figure covers: from January of
    the term's second year (the same year-1 exclusion as GDP — see
    economic_data.calculate_jobs_created), so the divisor is the term minus
    one year, floored so a young in-progress term doesn't divide by ~zero.
    One definition for the figure and the population it is compared with."""
    return jobs_created_millions / max(term_years - 1.0, 0.5)


def peer_relative(term_start_year: int | None, gdp_relative: float | None) -> float | None:
    """A postwar term's growth relative to the peer economies (catch-up set
    aside, fetch/peer_gdp.py); None before 1947 or when not measured."""
    return gdp_relative if peer_comparable(term_start_year) else None


def peer_comparable(term_start_year: int | None) -> bool:
    """Whether a term's growth is compared with peer economies: postwar
    terms, the ones the peer series covers (fetch/peer_gdp.py)."""
    return _gdp_reference_key(term_start_year) == "gdp_growth_postwar"


def economy_facts(
    jobs_created_millions: float | None,
    gdp_growth_avg: float | None,
    term_years: float,
    term_start_year: int | None = None,
    reference: dict | None = None,
    gdp_per_person: float | None = None,
    gdp_peer_median: float | None = None,
    gdp_relative: float | None = None,
    macro: dict | None = None,
    president_id: str | None = None,
) -> dict:
    """The economy over a term, each figure beside the presidencies it is
    compared with (compute_president_reference):

      - GDP growth. Since 1947: average annual real growth per person over
        the years after the term's first (an annual stand-in for Blinder &
        Watson 2016's attribution lag), minus the median of the peer
        economies (PEER_COUNTRIES) over the same years, with the part of
        that gap the peers' catch-up growth predicts set aside
        (fetch/peer_gdp.py), beside other postwar presidencies' figure. Most
        of a term's growth is shared with those economies (55% of the
        variance since 1961, docs/research/president-scores.md), so raw
        growth mostly describes the world economy a president presided over.
        Before 1947 no peer series covers the terms, so it is average annual
        real growth, first year excluded and peak-relative after a
        contraction (historical_gdp.compute_term_gdp_growth), beside other
        prewar presidencies (see _GDP_REGIME_SPLIT_YEAR). A postwar term
        whose peer figures haven't been fetched yet is stated the prewar
        way beside postwar presidencies until they are.
      - Jobs: payroll jobs per attributed year, BLS 1939 onward only.
        Absolute jobs rather than percent growth: across presidencies since
        1945 the absolute rate shows no trend with era (Spearman 0.01) while
        the percent rate falls with the labor force's own slowing growth
        (-0.52).
      - Unemployment (since 1947): the change in the unemployment rate from
        the year the term began to its last credited year, beside the change
        presidents who started at the same rate went on to see
        (macro_reference).
      - Inflation (since 1947): average annual consumer-price inflation over
        the credited years, beside what presidents who started at the same
        rate averaged.

    What growth beside peers still includes: anything that moved the US
    alone without a president causing it (a domestic financial crisis
    building before the term, a population shift). It removes the shocks the
    peers shared, not every shock."""
    facts: dict = {"jobsMillions": jobs_created_millions, "jobsPerYear": None, "jobsMean": None,
                   "gdpGrowth": gdp_growth_avg, "gdpMean": None, "gdpSince": None,
                   "gdpPerPerson": None, "gdpPeers": None, "gdpCatchUp": None,
                   "gdpRelative": None, "gdpRelativeMean": None}

    gdp_key = _gdp_reference_key(term_start_year)
    gdp_mean = _president_mean(reference, gdp_key)
    relative = peer_relative(term_start_year, gdp_relative)
    relative_mean = _president_mean(reference, "gdp_growth_relative")
    if (relative is not None and relative_mean is not None
            and gdp_per_person is not None and gdp_peer_median is not None):
        # The points of US-minus-peers growth the peers' catch-up accounted
        # for, set aside in `relative`.
        catch_up = round(gdp_per_person - gdp_peer_median - relative, 4)
        facts.update(gdpPerPerson=gdp_per_person, gdpPeers=gdp_peer_median, gdpCatchUp=catch_up,
                     gdpRelative=relative, gdpRelativeMean=relative_mean, gdpSince=True)
    elif gdp_growth_avg is not None and gdp_mean is not None:
        facts.update(gdpMean=gdp_mean, gdpSince=gdp_key == "gdp_growth_postwar")

    jobs_mean = _president_mean(reference, "jobs_per_year")
    if jobs_created_millions is not None and term_years > 0 and jobs_mean is not None:
        facts.update(jobsPerYear=round(jobs_per_attributed_year(jobs_created_millions, term_years), 3),
                     jobsMean=jobs_mean)

    if macro and peer_comparable(term_start_year):
        population = _macro_reference(reference, president_id)
        unemployment_fit, inflation_fit = population.get("unemployment_fit"), population.get("inflation_fit")
        if unemployment_fit:
            expected = unemployment_fit["intercept"] + unemployment_fit["slope"] * macro["unemp_start"]
            facts.update(unemploymentStart=round(macro["unemp_start"], 2),
                         unemploymentChange=round(macro["unemp_change"], 2),
                         unemploymentExpected=round(expected, 2), economyYears=macro["years"])
        if inflation_fit:
            expected = inflation_fit["intercept"] + inflation_fit["slope"] * macro["infl_start"]
            facts.update(inflationStart=round(macro["infl_start"], 2), inflationAverage=round(macro["infl_avg"], 2),
                         inflationExpected=round(expected, 2), economyYears=macro["years"])
    return facts


def macro_window(
    unemployment: dict[int, float], inflation: dict[int, float], start_year: int, last_year: int,
    years: int | None = None,
) -> dict | None:
    """{"unemp_start", "unemp_change", "infl_start", "infl_avg", "years"}:
    the unemployment rate the year a term began and its change to the last
    credited year, and inflation the year it began and its average over the
    credited years (the years after the first, as for GDP; Blinder & Watson
    2016's attribution lag). `years` takes only the first that many credited
    years, for comparing a shorter presidency with others over the same
    time. None with no credited year or a missing figure."""
    k = (last_year - start_year) if years is None else years
    if k < 1:
        return None
    end = start_year + k
    credited = range(start_year + 1, end + 1)
    if start_year not in unemployment or end not in unemployment or any(
        y not in inflation for y in (start_year, *credited)
    ):
        return None
    return {
        "unemp_start": unemployment[start_year],
        "unemp_change": unemployment[end] - unemployment[start_year],
        "infl_start": inflation[start_year],
        "infl_avg": statistics.mean(inflation[y] for y in credited),
        "years": k,
    }


def macro_reference(windows: list[dict]) -> dict | None:
    """Each measure's fit on its starting rate over presidencies' windows.
    Where a term starts explains most of where it goes: across the 13
    postwar presidencies the change in unemployment correlates -0.84 with
    its starting rate (a term that starts near a peak falls furthest) and
    average inflation +0.74 with the rate inherited (FRED/BLS, 2026-10-07).
    Judging each against what its start predicts is the same regression
    adjustment the approval trend uses (fit_trend_on_start); the slopes are
    stable leaving any one presidency out (unemployment -1.19 to -1.38,
    inflation 0.43 to 0.68)."""
    windows = [w for w in windows if w]
    block = {
        "unemployment_fit": fit_trend_on_start([(w["unemp_start"], w["unemp_change"]) for w in windows]),
        "inflation_fit": fit_trend_on_start([(w["infl_start"], w["infl_avg"]) for w in windows]),
    }
    block = {k: v for k, v in block.items() if v is not None}
    return block or None


def _macro_reference(reference: dict | None, president_id: str | None) -> dict:
    """The fits a president's unemployment and inflation are judged by: over
    the same number of credited years for a presidency shorter than a full
    term (the sitting one, or one cut short), else over completed full-term
    presidencies; this run's reference first, then the persisted one."""
    persisted = PRESIDENT_REFERENCE.load().get("presidents") or {}
    windows = (reference or {}).get("macro_windows") or persisted.get("macro_windows") or {}
    if president_id and windows.get(president_id):
        return windows[president_id]
    return (reference or {}).get("macro") or persisted.get("macro") or {}


# Population statistics for the term-average-approval, approval-trend, and
# election-margin components below, and for Historical Legacy.
#
# MEASURED EACH PIPELINE RUN from the stored presidential population
# (compute_president_reference, president_pipeline.py) and persisted to
# /data/president_reference.json for the API's breakdowns, with the bundled
# app/data/president_reference.json as the pre-first-run fallback. They used
# to be hand-typed literals (approval 50.93/9.06, trend -13.72/14.65,
# election margin 8.39/7.51, C-SPAN 549.14/157.61) — AGENTS.md §3a.
#
# Why trend is compared with the population average rather than zero: the
# typical president's approval drops over a term (the "honeymoon fades"
# pattern in the approval literature), so comparing to zero would count
# normal, universal decline as a failure for nearly every president.
#
# Election margin is the pre-polling-era proxy: the average margin of victory
# across a president's own election win(s), with electoral margins and
# pre-1824 electoral shares rescaled onto the popular-margin scale (see
# presidential_elections.py). Presidents who never won a presidential
# election in their own right have neither approval nor margin data.

# No count of presidents is typed (it was 10). A stat needs what its
# arithmetic needs (two values for a standard deviation, three for a line
# and the spread around it), and a run never replaces a persisted stat
# with one measured on fewer presidencies (keep_fuller): the population
# only grows, a presidency at a time, so fewer values is a source this run
# couldn't read, and the standard error of a mean at a given spread grows
# as the count falls. Comparing standard errors directly would freeze the
# reference whenever a new presidency widened the spread.
_MIN_FIT_POINTS = 3


def _mean_stdev(values: list[float]) -> dict | None:
    if len(values) < 2:
        return None
    return {
        "mean": round(statistics.mean(values), 4),
        "stdev": round(statistics.stdev(values), 4),
        "n": len(values),
    }


def keep_fuller(previous: dict, measured: dict) -> dict:
    """The reference to persist: this run's stats, except where the
    persisted one was measured on more presidencies ("n"): the population
    only grows, so a stat on fewer is a source this run couldn't read."""
    merged = {**previous, **measured}
    for key, stat in measured.items():
        old = previous.get(key)
        if (isinstance(stat, dict) and isinstance(old, dict)
                and isinstance(stat.get("n"), int) and isinstance(old.get("n"), int) and stat["n"] < old["n"]):
            merged[key] = old
    return merged


def compute_president_reference(presidents: list[dict]) -> dict:
    """Population mean/stdev for each presidential figure, from
    stored per-president values: dicts with id, name, avg_approval,
    approval_trend, approval_groups and polarization (Public Mandate's
    by-party comparison), election_margin, historical_legacy_score, and
    (for Effectiveness) gdp_growth_avg, gdp_growth_relative,
    term_start_year, jobs_created_millions, term_years and macro
    (macro_window over the term's credited years).

    Approval, trend and margin are counted per presidency (split terms have
    their own polling and elections). The C-SPAN score is counted once per
    PERSON — the survey rates Grover Cleveland once, and the cleveland-22 /
    cleveland-24 split would otherwise count his score twice. Stats with too
    few values are omitted; the caller keeps the last persisted ones."""
    legacy_by_person: dict[str, float] = {}
    for p in presidents:
        if p.get("historical_legacy_score") is not None:
            legacy_by_person[p.get("name") or p["id"]] = float(p["historical_legacy_score"])

    def values(field: str) -> list[float]:
        return [float(p[field]) for p in presidents if p.get(field) is not None]

    gdp = {"gdp_growth_prewar": [], "gdp_growth_postwar": [], "gdp_growth_relative": []}
    jobs: list[float] = []
    for p in presidents:
        relative = peer_relative(p.get("term_start_year"), p.get("gdp_growth_relative"))
        if relative is not None:
            gdp["gdp_growth_relative"].append(relative)
        if p.get("gdp_growth_avg") is not None:
            gdp[_gdp_reference_key(p.get("term_start_year"))].append(float(p["gdp_growth_avg"]))
        if p.get("jobs_created_millions") is not None and (p.get("term_years") or 0) > 0:
            jobs.append(jobs_per_attributed_year(float(p["jobs_created_millions"]), float(p["term_years"])))

    # The whole-term population is completed presidencies of at least a full
    # term. A sitting president's approval covers part of a term, and a
    # presidency cut short (Kennedy's 1,036 days, Ford's 895) had no time for
    # the decline later in a term; each is compared with predecessors over
    # its own number of days instead (window_reference).
    completed = [
        p for p in presidents
        if not p.get("is_current") and (p.get("term_days") or FULL_TERM_DAYS) >= FULL_TERM_DAYS
    ]

    def completed_values(field: str) -> list[float]:
        return [float(p[field]) for p in completed if p.get(field) is not None]

    stats = {
        "avg_approval": _mean_stdev(completed_values("avg_approval")),
        "approval_trend": _mean_stdev(completed_values("approval_trend")),
        "approval_trend_fit": fit_trend_on_start([
            (float(p["approval_start"]), float(p["approval_trend"]))
            for p in completed
            if p.get("approval_start") is not None and p.get("approval_trend") is not None
        ]),
        "macro": macro_reference([
            p["macro"] for p in completed if p.get("macro") and peer_comparable(p.get("term_start_year"))
        ]),
        "partisan_approval": partisan_reference([
            (float(p["polarization"]), p["approval_groups"])
            for p in completed
            if p.get("polarization") is not None and p.get("approval_groups")
        ]),
        "election_margin": _mean_stdev(values("election_margin")),
        "historical_legacy": _mean_stdev(list(legacy_by_person.values())),
        **{key: _mean_stdev(vals) for key, vals in gdp.items()},
        "jobs_per_year": _mean_stdev(jobs),
    }
    return {k: v for k, v in stats.items() if v is not None}


# A full presidential term (U.S. Const. art. II, sec. 1): four years from
# noon on January 20, 1,461 days. A presidency shorter than one (a death or
# resignation, or a successor's remainder) is compared with predecessors over
# its own number of days, as the sitting president is, rather than with whole
# terms, and is left out of the whole-term population.
FULL_TERM_DAYS = 1461


def term_days(term_start: str | None, term_end: str | None) -> int | None:
    """Days from the term's first day to the day after its last (the next
    term's first), or None for a term that hasn't ended."""
    if not term_start or not term_end:
        return None
    return (date.fromisoformat(term_end) - date.fromisoformat(term_start)).days


def approval_window(series: list[tuple[date, float]], days: int | None = None) -> dict | None:
    """{"avg", "start", "trend"} over the polls in a term's first `days`
    days (every poll when None), from (poll date, approve %) pairs in date
    order: the average, the first quartile's average (where the term
    started) and the last quartile's average minus the first's. The same
    quartile trend the pipeline stores for a whole term."""
    if not series:
        return None
    first = series[0][0]
    values = [approve for day, approve in series if days is None or (day - first).days <= days]
    q = max(1, len(values) // 4)
    start = sum(values[:q]) / q
    return {
        "avg": statistics.mean(values),
        "start": start,
        "trend": sum(values[-q:]) / q - start,
    }


def fit_trend_on_start(points: list[tuple[float, float]]) -> dict | None:
    """Least-squares fit of approval trend on starting approval over
    (start, trend) pairs, with the residual standard deviation around it. None below _MIN_FIT_POINTS presidencies.

    Approval is bounded, and a president who starts high has far further
    to fall: across the 14 completed polling-era presidencies, the starting
    level explains 45% of the trend's variance (r = -0.67, 2026-10-01,
    UCSB American Presidency Project polls). Compared with the population
    average instead, a president who began near the floor looked steady
    for having nowhere to go. Comparing each president with what the
    record predicts from their starting point is regression adjustment
    for that baseline, the standard treatment of a change whose
    room to move depends on where it starts."""
    if len(points) < _MIN_FIT_POINTS:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx
    intercept = my - slope * mx
    residuals = [y - (intercept + slope * x) for x, y in points]
    resid_sd = math.sqrt(sum(r * r for r in residuals) / (len(points) - 2))
    return {
        "intercept": round(intercept, 4),
        "slope": round(slope, 4),
        "resid_sd": round(resid_sd, 4),
        "n": len(points),
    }


# Approval by party, against the era's polarization (president v9). Approval
# among the other party fell from about 49% under Eisenhower to 5% under
# Biden as the parties drifted apart in Congress, and approval among the
# president's own party rose, so raw approval ordered presidents partly by
# when they served: r = -0.40 with the House party distance across the 14
# completed polling-era presidencies (UCSB/Gallup by-party approval,
# Voteview DW-NOMINATE; Jacobson 2019; Donovan, Kellstedt, Key & Lebo 2020).
# A single fit of overall approval on polarization can't be estimated
# from 14 presidencies: its slope ran -17 to -36 leaving one out. Each
# party group's own relationship can (the other party's r = -0.81, slope
# -80 to -98 leaving one out), so each group's approval is compared with
# what that group gave presidents under the same polarization, and the
# three gaps are averaged. That moves no president by more than 2.5
# points when any one presidency is left out of the fits, against a spread
# of 8.5, and its own correlation with the era is +0.16.
# docs/research/president-scores.md has the measurements.
APPROVAL_GROUPS = ("own", "opp", "ind")


def group_parties(party: str | None) -> dict[str, str] | None:
    """{"own", "opp", "ind"} -> the by-party key ("D", "R", "I") for a
    president of `party`, or None for a party with no opposite."""
    if party not in ("D", "R"):
        return None
    return {"own": party, "opp": "R" if party == "D" else "D", "ind": "I"}


def approval_by_group(
    series: list[tuple[date, dict[str, float]]], party: str | None, days: int | None = None,
) -> dict[str, float] | None:
    """Average approval among the president's own party, the other party
    and independents over the polls in the first `days` days (every poll
    when None), from (poll date, {"D", "I", "R"}) pairs in date order."""
    groups = group_parties(party)
    if not series or groups is None:
        return None
    first = series[0][0]
    polls = [by for day, by in series if days is None or (day - first).days <= days]
    if not polls:
        return None
    return {g: statistics.mean(poll[key] for poll in polls) for g, key in groups.items()}


def stored_macro(president) -> dict | None:
    """A stored President's macro_window, or None without all of it."""
    values = (president.unemployment_start, president.unemployment_change, president.inflation_start,
              president.inflation_average, president.economy_years)
    if None in values:
        return None
    return dict(zip(("unemp_start", "unemp_change", "infl_start", "infl_avg", "years"), values))


def stored_approval_groups(president) -> dict[str, float] | None:
    """A stored President's {"own", "opp", "ind"} approval, or None
    without all three."""
    values = (president.approval_own_party, president.approval_other_party, president.approval_independents)
    return None if None in values else dict(zip(APPROVAL_GROUPS, values))


def congress_of_year(year: int) -> int:
    """The Congress sitting for most of a calendar year (the 1st began in
    1789; each runs two years)."""
    return (year - 1789) // 2 + 1


def term_polarization(start_year: int, end_year: int, distance: dict[int, float]) -> float | None:
    """The House party distance averaged over the Congresses a term spans
    (its years, the last exclusive), or None if any is missing."""
    congresses = {congress_of_year(y) for y in range(start_year, max(end_year, start_year + 1))}
    if any(c not in distance for c in congresses):
        return None
    return statistics.mean(distance[c] for c in congresses)


def _theil_sen(xs: list[float], ys: list[float]) -> tuple[float, float] | None:
    """(intercept, slope): the median of pairwise slopes (Theil 1950; Sen
    1968) and the median intercept under it. None when every x is equal."""
    slopes = [
        (ys[j] - ys[i]) / (xs[j] - xs[i])
        for i in range(len(xs)) for j in range(i + 1, len(xs)) if xs[j] != xs[i]
    ]
    if not slopes:
        return None
    slope = statistics.median(slopes)
    return statistics.median(y - slope * x for x, y in zip(xs, ys)), slope


def era_expected(fits: dict, polarization: float) -> dict[str, float]:
    """What each group's approval typically was under this polarization."""
    return {g: fits[g]["intercept"] + fits[g]["slope"] * polarization for g in APPROVAL_GROUPS}


def approval_vs_era(groups: dict[str, float], polarization: float, fits: dict) -> float:
    """How far a president's approval ran above (+) or below (-) what the
    era predicts, in points: the mean of the three groups' gaps."""
    expected = era_expected(fits, polarization)
    return statistics.mean(groups[g] - expected[g] for g in APPROVAL_GROUPS)


def partisan_reference(points: list[tuple[float, dict[str, float]]]) -> dict | None:
    """From (polarization, {"own", "opp", "ind"} approval) per presidency:
    each group's Theil-Sen fit on polarization, and the mean and standard
    deviation of the presidencies' approval_vs_era. None below _MIN_FIT_POINTS presidencies."""
    if len(points) < _MIN_FIT_POINTS:
        return None
    fits = {}
    for g in APPROVAL_GROUPS:
        fit = _theil_sen([pol for pol, _ in points], [groups[g] for _, groups in points])
        if fit is None:
            return None
        fits[g] = {"intercept": round(fit[0], 4), "slope": round(fit[1], 4)}
    gaps = [approval_vs_era(groups, pol, fits) for pol, groups in points]
    return {
        "fits": fits,
        "mean": round(statistics.mean(gaps), 4),
        "stdev": round(statistics.stdev(gaps), 4),
        "n": len(points),
    }


def window_reference(
    current: list[tuple[date, float]], completed: dict[str, list[tuple[date, float]]],
    completed_by_party: list[tuple[list[tuple[date, dict[str, float]]], str, float]] | None = None,
) -> dict | None:
    """The comparison population for a presidency shorter than a full term
    (the sitting president, or one cut short by death or resignation):
    every other completed presidency over the same number of days from its
    first poll. A term's approval falls as it goes on (the completed
    presidencies averaged 57.5% over their first 598 days and 51.9% over
    their full terms), so comparing part of a term with whole terms
    flatters whoever served the shorter time. A presidency shorter than the
    window is left out rather than compared over less time.

    `completed` is each predecessor's series by presidency id; "values"
    keeps each one's window average and trend by id, so a president's page
    can rank the presidency among the same-window figures
    (president_peers), not only against their mean."""
    if len(current) < 2:
        return None
    days = (current[-1][0] - current[0][0]).days
    by_id = {
        pid: w
        for pid, series in completed.items()
        if series and (series[-1][0] - series[0][0]).days >= days
        and (w := approval_window(series, days))
    }
    windows = list(by_id.values())
    # Each predecessor's approval by party over the same days, against the
    # polarization of their own term.
    by_party = [
        (pol, groups)
        for series, party, pol in completed_by_party or []
        if series and (series[-1][0] - series[0][0]).days >= days
        and (groups := approval_by_group(series, party, days))
    ]
    block = {
        "days": days,
        "avg_approval": _mean_stdev([w["avg"] for w in windows]),
        "approval_trend_fit": fit_trend_on_start([(w["start"], w["trend"]) for w in windows]),
        "partisan_approval": partisan_reference(by_party),
    }
    block = {k: v for k, v in block.items() if v is not None}
    block["values"] = {pid: {"avg": round(w["avg"], 4), "trend": round(w["trend"], 4)} for pid, w in by_id.items()}
    return block


def _president_mean(reference: dict | None, key: str) -> float | None:
    """The presidents' mean for one input: this run's reference first, then the
    persisted/bundled one (population_reference.PRESIDENT_REFERENCE)."""
    stat = (reference or {}).get(key) or (PRESIDENT_REFERENCE.load().get("presidents") or {}).get(key)
    return stat["mean"] if stat else None


def _approval_reference(reference: dict | None, is_current: bool, president_id: str | None = None) -> dict:
    """The approval population a president is compared with: for a
    presidency shorter than a full term (the sitting one, or one cut short),
    predecessors over the same elapsed time (window_reference, measured per
    presidency into "term_windows"); otherwise completed full-term
    presidencies. Each key falls back to the persisted/bundled reference
    ("sitting_window" is the pre-v7 sitting president's block)."""
    persisted = PRESIDENT_REFERENCE.load().get("presidents") or {}
    windows = (reference or {}).get("term_windows") or persisted.get("term_windows") or {}
    if president_id and windows.get(president_id):
        return windows[president_id]
    if is_current:
        window = (reference or {}).get("sitting_window") or persisted.get("sitting_window")
        if window:
            return window
    return {
        key: (reference or {}).get(key) or persisted.get(key)
        for key in ("avg_approval", "approval_trend", "approval_trend_fit", "partisan_approval")
    }


def approval_facts(
    avg_approval: float | None,
    approval_trend: float | None,
    election_margin: float | None,
    reference: dict | None = None,
    approval_start: float | None = None,
    is_current: bool = False,
    president_id: str | None = None,
    approval_groups: dict[str, float] | None = None,
    polarization: float | None = None,
) -> dict:
    """What the public said, from whichever record covers the president:
    approval polling (Truman onward, presidential_approval.py), its average
    and its change over the term, each beside past presidents'; by party,
    beside what the era's polarization predicts (approval_vs_era). Before
    polling, the average margin of victory across the president's own
    election wins. A president with neither has None throughout."""
    population = _approval_reference(reference, is_current, president_id)
    approval = population.get("avg_approval")
    trend = population.get("approval_trend")
    fit = population.get("approval_trend_fit")
    facts = {
        "approval": avg_approval, "approvalMean": approval["mean"] if approval else None,
        "approvalTrend": approval_trend, "trendMean": trend["mean"] if trend else None,
        "approvalStart": approval_start, "comparedOverDays": population.get("days"),
        "electionMargin": election_margin, "marginMean": _president_mean(reference, "election_margin"),
    }
    if avg_approval is None:
        return facts
    partisan = population.get("partisan_approval")
    if partisan and approval_groups and polarization is not None:
        facts.update(
            approvalGroups={g: round(v, 1) for g, v in approval_groups.items()},
            approvalExpected={g: round(v, 1) for g, v in era_expected(partisan["fits"], polarization).items()},
            approvalVsEra=round(approval_vs_era(approval_groups, polarization, partisan["fits"]), 1),
            approvalVsEraMean=round(partisan["mean"], 1),
        )
    if approval_trend is not None and fit and approval_start is not None:
        facts["trendExpected"] = round(fit["intercept"] + fit["slope"] * approval_start, 1)
    return facts


def historians_facts(historical_legacy_score: int | None, reference: dict | None = None) -> dict:
    """C-SPAN's Presidential Historians Survey: the president's points and the
    average president's (counted once per person). The survey asks about 142
    historians to rate ten categories; a sitting or just-departed president
    isn't rated yet (fetch/cspan_historians_survey.py)."""
    return {"points": historical_legacy_score, "pointsMean": _president_mean(reference, "historical_legacy")}
