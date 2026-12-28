"""The president figures: approval, elections and historians, each beside
the presidencies it is compared with. A figure with no data is None, never a
fabricated or neutral number."""

from datetime import date, timedelta

from app.pipeline.analyze.president_figures import (
    FULL_TERM_DAYS,
    approval_facts,
    approval_window,
    compute_president_reference,
    fit_trend_on_start,
    historians_facts,
    keep_fuller,
    term_days,
    window_reference,
)


def test_nothing_on_file_is_no_figure():
    facts = approval_facts(None, None, None)
    assert facts["approval"] is None and facts["approvalTrend"] is None and facts["electionMargin"] is None
    assert historians_facts(None)["points"] is None


def test_historians_points_are_beside_the_average_presidents():
    assert historians_facts(897, {"historical_legacy": {"mean": 549.14, "stdev": 1.0}}) == {
        "points": 897, "pointsMean": 549.14}


# ── Approval trend against the starting level ──────────────────

# The 14 completed polling-era presidencies' (start, trend), 2026-10-01:
# the higher the start, the steeper the fall (r = -0.67).
_HISTORY = [
    (55.4, -26.8), (47.9, -10.8), (48.7, -4.3), (57.8, -22.2), (49.3, -2.7), (65.0, -34.0),
    (70.1, -37.5), (52.2, 0.0), (49.5, 12.0), (71.7, -31.4), (74.9, -26.9), (66.9, -4.1),
    (77.7, -14.0), (38.5, 3.8),
]


def test_the_trend_fit_finds_that_high_starters_fall_further():
    fit = fit_trend_on_start(_HISTORY)
    assert fit["n"] == 14 and fit["slope"] < -0.5
    assert fit_trend_on_start(_HISTORY[:2]) is None  # a line and its spread need three
    assert fit_trend_on_start(_HISTORY[:3])["n"] == 3


def test_a_run_never_replaces_a_stat_measured_on_more_presidencies():
    """The population only grows, so a stat on fewer presidencies is a
    source the run couldn't read: the persisted one stands."""
    old = {"avg_approval": {"mean": 50.0, "stdev": 9.0, "n": 15}, "macro": {"x": 1}}
    new = {"avg_approval": {"mean": 70.0, "stdev": 2.0, "n": 4},
           "election_margin": {"mean": 8.0, "stdev": 7.0, "n": 42}}
    merged = keep_fuller(old, new)
    assert merged["avg_approval"]["n"] == 15 and merged["election_margin"]["n"] == 42
    assert merged["macro"] == {"x": 1}
    grown = keep_fuller(old, {"avg_approval": {"mean": 49.0, "stdev": 12.0, "n": 16}})
    assert grown["avg_approval"]["n"] == 16  # a wider spread from a new presidency still replaces it


def test_a_change_is_stated_beside_what_its_start_predicts():
    """A small decline from a low start is beside what presidents starting
    that low went on to do, which is a gain, not beside the average fall of
    all presidents."""
    reference = {
        "avg_approval": {"mean": 51.9, "stdev": 9.0, "n": 14},
        "approval_trend": {"mean": -14.2, "stdev": 15.6, "n": 14},
        "approval_trend_fit": fit_trend_on_start(_HISTORY),
    }
    assert approval_facts(37.3, -5.6, None, reference, approval_start=41.0)["trendExpected"] > 0
    # The same change from a high start beats expectation.
    assert approval_facts(60.0, -5.6, None, reference, approval_start=70.0)["trendExpected"] < -5.6


def _series(start_day: date, values: list[float], step: int = 30) -> list[tuple[date, float]]:
    return [(start_day + timedelta(days=i * step), v) for i, v in enumerate(values)]


def test_approval_window_reads_only_the_first_days():
    s = _series(date(2001, 1, 20), [60, 60, 60, 60, 40, 40, 40, 40])
    assert approval_window(s)["trend"] == -20
    early = approval_window(s, days=90)  # the first four polls
    assert early["avg"] == 60 and early["trend"] == 0


def test_the_sitting_president_is_compared_over_the_same_elapsed_time():
    first = date(2001, 1, 20)
    # Twelve predecessors who started high and fell after day 90, and one
    # whose term ended before the window closed.
    completed = {
        f"p{i}": _series(first, [70 + i, 70 + i, 70 + i, 70 + i, 50, 50, 50, 50, 50, 50]) for i in range(12)
    }
    completed["short"] = _series(first, [55, 55])
    current = _series(date(2025, 1, 20), [45, 45, 45, 45])  # 90 days in
    window = window_reference(current, completed)
    assert window["days"] == 90
    # Over their first 90 days predecessors averaged 70-81, not their
    # full-term ~58, and the short presidency is left out.
    assert window["avg_approval"]["n"] == 12
    assert window["avg_approval"]["mean"] > 70
    # Each predecessor's own window figures are kept by id for the page's
    # ranking; the short presidency has none.
    assert window["values"]["p3"] == {"avg": 73.0, "trend": 0.0}
    assert set(window["values"]) == {f"p{i}" for i in range(12)}


def test_a_sitting_presidents_partial_term_stays_out_of_the_full_term_population():
    pres = [
        {"id": f"p{i}", "avg_approval": 50.0 + i, "approval_trend": -10.0 - i, "approval_start": 60.0 + i}
        for i in range(12)
    ]
    pres.append({"id": "now", "avg_approval": 10.0, "approval_trend": 40.0, "approval_start": 5.0, "is_current": True})
    ref = compute_president_reference(pres)
    assert ref["avg_approval"]["n"] == 12
    assert ref["approval_trend_fit"]["n"] == 12


def test_the_sitting_president_uses_the_elapsed_window_reference():
    window = {
        "days": 598,
        "avg_approval": {"mean": 57.5, "stdev": 8.0, "n": 14},
        "approval_trend_fit": fit_trend_on_start(_HISTORY),
    }
    reference = {"avg_approval": {"mean": 40.0, "stdev": 8.0, "n": 14}, "sitting_window": window}
    sitting = approval_facts(45.0, -5.0, None, reference, approval_start=45.0, is_current=True)
    assert sitting["comparedOverDays"] == 598
    assert sitting["approvalMean"] == 57.5
    past = approval_facts(45.0, -5.0, None, reference, approval_start=45.0)
    assert past["approvalMean"] == 40.0


def test_a_presidency_cut_short_stays_out_of_the_full_term_population():
    """A presidency shorter than a full term had no time for the decline
    later in a term; it is compared over its own days instead."""
    pres = [
        {"id": f"p{i}", "avg_approval": 50.0 + i, "approval_trend": -10.0 - i, "approval_start": 60.0 + i,
         "term_days": FULL_TERM_DAYS}
        for i in range(12)
    ]
    pres.append({"id": "short", "avg_approval": 70.0, "approval_trend": 2.0, "approval_start": 75.0, "term_days": 1036})
    ref = compute_president_reference(pres)
    assert ref["avg_approval"]["n"] == 12
    assert ref["approval_trend_fit"]["n"] == 12


def test_a_presidency_cut_short_uses_its_own_window():
    window = {
        "days": 1000,
        "avg_approval": {"mean": 62.0, "stdev": 8.0, "n": 12},
        "approval_trend_fit": fit_trend_on_start(_HISTORY),
    }
    reference = {"avg_approval": {"mean": 50.0, "stdev": 8.0, "n": 12}, "term_windows": {"short-35": window}}
    short = approval_facts(70.0, -2.0, None, reference, approval_start=75.0, president_id="short-35")
    assert short["comparedOverDays"] == 1000
    assert short["approvalMean"] == 62.0
    other = approval_facts(70.0, -2.0, None, reference, approval_start=75.0, president_id="full-36")
    assert other["approvalMean"] == 50.0


def test_term_days_counts_a_full_term_as_1461():
    assert term_days("2017-01-20", "2021-01-20") == FULL_TERM_DAYS
    assert term_days("1961-01-20", "1963-11-22") == 1036
    assert term_days("2025-01-20", None) is None
