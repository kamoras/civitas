"""President data pipeline: reads each presidency's record from its sources,
stores it, and measures the averages a president's figures are shown beside.

  - GDP: historical_gdp.py (MeasuringWorth, 1790 to the present), and since
    1947 growth per person beside the peer economies (peer_gdp.py).
  - Jobs: BLS payrolls, from 1939.
  - Approval: presidential_approval.py from Truman on; before polling, the
    margins of the president's own elections (presidential_elections.py).
  - The historians' survey: cspan_historians_survey.py.

A figure with no source for a president stays NULL. The figures themselves
are worked out on request from the stored inputs (president_figures,
president_service.get_president_score_breakdown).

Identity data (name, party, term dates, number) is never hand-typed:
`_sync_roster` creates and updates every President row from
presidential_roster.py's live UCSB read on every run, so an empty database is
filled by this pipeline's first pass.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy.orm import Session

from app.http_client import make_async_client
from app.models import President
from app.pipeline.analyze.president_figures import (
    approval_by_group,
    compute_president_reference,
    keep_fuller,
    congress_of_year,
    macro_reference,
    macro_window,
    peer_comparable,
    stored_approval_groups,
    stored_macro,
    FULL_TERM_DAYS,
    term_days,
    term_polarization,
    window_reference,
)
from app.pipeline.fetch.cspan_historians_survey import fetch_cspan_historians_survey
from app.pipeline.fetch.economic_data import fetch_jobs_for_president
from app.pipeline.fetch.historical_executive_orders import eo_entry, fetch_historical_eo_counts
from app.pipeline.fetch.historical_gdp import compute_term_gdp_growth, fetch_historical_real_gdp
from app.pipeline.fetch.peer_gdp import (
    bundled_last_year,
    bundled_per_capita,
    convergence_rate,
    fetch_world_bank_per_capita,
    peer_relative_growth,
)
from app.pipeline.fetch.presidential_approval import (
    approval_slugs,
    dated_approvals,
    dated_by_party,
    fetch_president_approval_history,
    recent_polls,
)
from app.pipeline.fetch.electoral_college import fetch_elections
from app.pipeline.fetch.president_portraits import fetch_president_portraits
from app.pipeline.fetch.macro_series import (
    CONSUMER_PRICES,
    PAYROLLS,
    UNEMPLOYMENT,
    fetch_annual_series,
    inflation_by_year,
)
from app.pipeline.fetch.presidential_elections import fetch_election_margins
from app.pipeline.fetch.voteview import fetch_house_party_distance
from app.pipeline.fetch.presidential_roster import fetch_presidential_roster
from app.time_utils import utcnow

from app.pipeline.analyze.population_reference import PRESIDENT_REFERENCE

logger = logging.getLogger(__name__)

# BLS payroll data starts 1939 — presidents whose full term falls after
# that get a real jobs-created figure; earlier presidents' Effectiveness
# has GDP growth alone (see economy_facts).
_BLS_COVERAGE_START_YEAR = 1939


def _term_years(start: str, end: str | None) -> float:
    """Calculate term length in years."""
    s = datetime.strptime(start, "%Y-%m-%d")
    if end:
        e = datetime.strptime(end, "%Y-%m-%d")
    else:
        e = utcnow()
    return max((e - s).days / 365.25, 0.1)


# Party labels the roster's source gets wrong, each corrected from a cited
# primary source. "U" is no party. The American Presidency Project's tables
# tag George Washington "(F)", Federalist; he never joined a party and is the
# only president who represented none (George Washington's Mount Vernon,
# "Political Parties", mountvernon.org/george-washington/the-first-president/
# political-parties). Voteview codes him "Pro-Administration" for the 1st to
# 3rd Congresses, a faction label, then Federalist.
PARTY_CORRECTIONS = {"washington-1": "U"}


def _sync_roster(db: Session, roster, eo_data: dict) -> int:
    """Create/update each President row's identity fields (name, party,
    term dates, number, is_current) from the live UCSB roster fetch —
    replaces what used to be a hand-typed SEED_PRESIDENTS list (2026-07).
    Party comes from historical_executive_orders.py's EO-table fetch
    (already run this pipeline pass) rather than a second roster-page
    scrape, since that table already lists it per-president.

    Runs before the per-president loop below so a fresh/empty DB
    gets its president rows populated in the same pass that first
    reads their figures — no separate seed step, no startup-time
    network fetch (see database.py's init_db, which now creates zero
    president rows and simply waits for this pipeline's first run).

    Per-entry commit, not one commit after the whole loop (2026-07
    incident): `party` is NOT NULL on a brand-new row, and used to be
    silently left unset whenever the EO-table name match missed for
    that entry (`if party:` guarded the assignment with no fallback).
    A single miss — one EO-fetch hiccup, one unmatched name — raised
    IntegrityError on the shared session's *next* autoflush, which
    aborted the entire batch and rolled back every president already
    queued in this run, not just the one that failed. Confirmed live:
    this left the presidents table fully
    empty, the same failure class the per-president loop below
    already isolates per-president for (#218 review S5) — this
    function was the one place still missing that isolation.
    """
    synced = 0
    for entry in roster:
        try:
            p = db.query(President).filter(President.id == entry.id).first()
            party = PARTY_CORRECTIONS.get(entry.id) or eo_entry(eo_data, entry.id, entry.name).get("party") or entry.party
            is_current = entry.term_end is None
            if p is None:
                if not party:
                    # A brand-new row has no existing party to fall back
                    # on — inserting with party=None would violate the
                    # NOT NULL constraint. Skip until a later run's EO
                    # fetch resolves the name match rather than guess.
                    logger.warning(
                        "Skipping new president %s (%s): no party match from EO table",
                        entry.id, entry.name,
                    )
                    continue
                p = President(id=entry.id, party=party)
                db.add(p)
            elif party:
                p.party = party
            p.name = entry.name
            p.number = entry.number
            p.term_start = entry.term_start
            p.term_end = entry.term_end
            p.is_current = is_current
            db.commit()
            synced += 1
        except Exception:
            logger.exception("Failed to sync president %s (%s) — skipping", entry.id, entry.name)
            db.rollback()
    return synced


@dataclass
class _PresidentRun:
    """One run's presidents and what each source returned for them. A
    source that couldn't be read leaves its field empty (or None), and every
    stored figure it feeds is then kept as stored."""

    db: Session
    presidents: list[President]
    eo_data: dict
    current_year: int = 0
    gdp_by_year: dict = field(default_factory=dict)
    unemployment_by_year: dict | None = None
    inflation_series: dict | None = None
    peer_bundled: dict = field(default_factory=dict)
    world_bank_gdp: dict | None = None
    convergence: float | None = None
    jobs_data: dict[str, float] = field(default_factory=dict)
    # The approval pages: the presidencies whose polls were read, and from
    # them the term average, the first quarter's average and the trend
    # (last quarter minus first), the dated series (the sitting president's
    # elapsed-time comparison reads predecessors' polls), the dated by-party
    # series (Public Mandate's by-party comparison within an era, president
    # v9) and the last 90 days' average.
    slugs: dict[str, str] = field(default_factory=dict)
    approval_read: set[str] = field(default_factory=set)
    approval_avg: dict[str, float] = field(default_factory=dict)
    approval_start: dict[str, float] = field(default_factory=dict)
    approval_trend: dict[str, float] = field(default_factory=dict)
    approval_series: dict[str, list[tuple[date, float]]] = field(default_factory=dict)
    party_series: dict[str, list] = field(default_factory=dict)
    recent_approval: dict[str, float] = field(default_factory=dict)
    polarization_by_congress: dict[int, float] = field(default_factory=dict)
    election_margin_data: dict[str, float] = field(default_factory=dict)
    historical_legacy_data: dict[str, int] = field(default_factory=dict)
    # Years in office of each president whose inputs were stored, and how
    # many failed.
    term_years: dict[str, float] = field(default_factory=dict)
    failed: int = 0


def _shorter_than_a_term(p: President) -> bool:
    """The sitting presidency, or one cut short: compared with the others
    over its own length rather than with completed full terms."""
    return p.is_current or (term_days(p.term_start, p.term_end) or FULL_TERM_DAYS) < FULL_TERM_DAYS


async def run_president_pipeline(db: Session) -> dict:
    """Fetch and store every president's record, then measure the averages
    they are compared with.

    Returns summary dict with counts.
    """
    logger.info("Starting president pipeline...")

    async with make_async_client() as client:
        logger.info("Fetching executive-order counts (UCSB, all presidents)...")
        eo_data = await fetch_historical_eo_counts(db)
        # Each president's public-domain portrait for the page
        # (served through /photo/president/<id>); an outage keeps the last set.
        await fetch_president_portraits(client, db)
        logger.info("EO data fetched for %d presidents", len(eo_data))

        logger.info("Fetching presidential roster (UCSB)...")
        roster = await fetch_presidential_roster(db)
        synced = _sync_roster(db, roster, eo_data)
        logger.info("Roster synced for %d presidents", synced)

        presidents = db.query(President).all()
        if not presidents:
            logger.warning("No presidents in database and roster fetch found none — nothing to do")
            return {"updated": 0}

        run = _PresidentRun(db=db, presidents=presidents, eo_data=eo_data)
        await _read_sources(run, client)
        await _read_approval(run)

    # Every president's inputs first, then the averages over all of them.
    for president in presidents:
        try:
            _store_inputs(run, president)
            president.updated_at = utcnow()
            db.commit()
            run.term_years[president.id] = _term_years(president.term_start, president.term_end)
        except Exception:
            # One president at a time: a single bad row (an unparseable
            # term_start) must not leave every later one un-updated.
            logger.exception("President pipeline failed to update %s's inputs", president.id)
            db.rollback()
            run.failed += 1

    _measure_reference(run)
    updated = len(run.term_years)
    logger.info("President pipeline complete: %d presidents updated, %d failed", updated, run.failed)

    return {
        "updated": updated,
        "failed": run.failed,
        "eo_data_count": len(eo_data),
        "gdp_years_count": len(run.gdp_by_year),
        "jobs_data_count": len(run.jobs_data),
        "approval_data_count": len(run.approval_avg),
        "election_margin_data_count": len(run.election_margin_data),
        "historical_legacy_data_count": len(run.historical_legacy_data),
    }


async def _read_sources(run: _PresidentRun, client) -> None:
    """Every source but the approval pages: GDP, unemployment and prices,
    the peer economies, BLS jobs, House polarization, election margins and
    the historians' survey."""
    db = run.db
    logger.info("Fetching real GDP series 1790-present (MeasuringWorth)...")
    run.current_year = utcnow().year
    run.gdp_by_year = await fetch_historical_real_gdp(client, db, 1790, run.current_year)
    logger.info("GDP data fetched for %d years", len(run.gdp_by_year))

    logger.info("Fetching unemployment and consumer prices (FRED/BLS)...")
    run.unemployment_by_year = await fetch_annual_series(client, db, UNEMPLOYMENT)
    cpi_by_year = await fetch_annual_series(client, db, CONSUMER_PRICES)
    # Every election's electoral vote (National Archives)
    # and popular margin, for the president page's elections chart.
    await fetch_elections(db)
    # Kept for the president page's jobs chart
    # (app/president_charts.py), which reads it stored.
    await fetch_annual_series(client, db, PAYROLLS)
    run.inflation_series = inflation_by_year(cpi_by_year) if cpi_by_year else None

    logger.info("Fetching real GDP per person, US and peer economies (World Bank)...")
    run.peer_bundled = bundled_per_capita()
    run.world_bank_gdp = await fetch_world_bank_per_capita(
        client, db, bundled_last_year(run.peer_bundled), run.current_year,
    )
    run.convergence = (
        convergence_rate(run.world_bank_gdp, run.peer_bundled, run.current_year)
        if run.world_bank_gdp is not None else None
    )
    logger.info("Peer catch-up growth: %s points per log income gap", run.convergence)

    logger.info("Fetching BLS employment data (1939 onward)...")
    for p in run.presidents:
        if int(p.term_start[:4]) < _BLS_COVERAGE_START_YEAR:
            continue
        jobs = await fetch_jobs_for_president(client, p.term_start, p.term_end)
        if jobs is not None:
            run.jobs_data[p.id] = jobs

    # Polarization over every polling-era Congress (Truman's first, the
    # 79th, to the sitting one), for the by-party comparison.
    logger.info("Fetching House party polarization per Congress (Voteview)...")
    sitting = congress_of_year(run.current_year)
    run.polarization_by_congress = await fetch_house_party_distance(db, list(range(79, sitting + 1)), sitting)
    logger.info("Polarization read for %d Congresses", len(run.polarization_by_congress))

    logger.info("Fetching historical election-margin data (UCSB)...")
    run.election_margin_data = await fetch_election_margins(db)
    logger.info("Election-margin data fetched for %d presidents", len(run.election_margin_data))

    logger.info("Fetching the newest C-SPAN Presidential Historians Survey...")
    run.historical_legacy_data = await fetch_cspan_historians_survey(client, db)
    logger.info("Historians-survey data fetched for %d presidents", len(run.historical_legacy_data))


async def _read_approval(run: _PresidentRun) -> None:
    """Each polling-era presidency's approval polls (the American Presidency
    Project), reduced to the figures the page states."""
    logger.info("Fetching approval-poll history from UCSB American Presidency Project...")
    run.slugs = await approval_slugs(run.db, run.presidents)
    for pid, slug in run.slugs.items():
        polls = await fetch_president_approval_history(run.db, pid, slug)
        if not polls:
            continue
        run.approval_read.add(pid)
        values = [poll.approving for poll in polls if poll.approving is not None]
        if values:
            run.approval_avg[pid] = sum(values) / len(values)
            # Last-quartile-minus-first-quartile average approval —
            # president_figures.approval_window, the same split (not a
            # linear regression slope) and why it's compared against
            # the population's own average trend rather than zero.
            q = max(1, len(values) // 4)
            run.approval_start[pid] = sum(values[:q]) / q
            run.approval_trend[pid] = (sum(values[-q:]) / q) - run.approval_start[pid]
        run.approval_series[pid] = dated_approvals(polls)
        run.party_series[pid] = dated_by_party(polls)

        recent_values = [poll.approving for poll in recent_polls(polls) if poll.approving is not None]
        if recent_values:
            run.recent_approval[pid] = sum(recent_values) / len(recent_values)
    logger.info("Approval data fetched for %d presidents", len(run.approval_avg))


# A stored field is only OVERWRITTEN when this run's fetch returned something
# for this president (2026-07, #218 review B2): "couldn't fetch this run"
# means "keep what we had", never "no longer known".


def _store_inputs(run: _PresidentRun, president: President) -> None:
    """Store what this run read for one president."""
    term_start_year = int(president.term_start[:4])
    term_end_year = int(president.term_end[:4]) if president.term_end else utcnow().year

    eo = eo_entry(run.eo_data, president.id, president.name) or None
    if eo is not None:
        president.eo_count = eo["total_orders"]

    _store_economy(run, president, term_start_year, term_end_year)
    _store_approval(run, president, term_start_year, term_end_year)

    if president.id in run.historical_legacy_data:
        president.historical_legacy_score = run.historical_legacy_data[president.id]


def _store_economy(run: _PresidentRun, president: President,
                   term_start_year: int, term_end_year: int) -> None:
    """The economy over the term: GDP growth, growth beside the peer economies,
    unemployment and inflation, and jobs created."""
    gdp_growth = compute_term_gdp_growth(run.gdp_by_year, term_start_year, term_end_year)
    if gdp_growth is not None:
        president.gdp_growth_avg = gdp_growth

    # Kept as stored when the World Bank couldn't be fetched this run.
    peer = (
        peer_relative_growth(term_start_year, term_end_year, run.world_bank_gdp, run.peer_bundled, run.convergence)
        if run.convergence is not None and peer_comparable(term_start_year)
        else None
    )
    if peer is not None:
        president.gdp_growth_per_person = peer["us"]
        president.gdp_growth_peer_median = peer["peers"]
        president.gdp_growth_relative = peer["relative"]

    # Unemployment and inflation over the credited years, for a term
    # from 1947 on; kept as stored when this run couldn't read them.
    unemployment, inflation = run.unemployment_by_year, run.inflation_series
    if unemployment and inflation and peer_comparable(term_start_year):
        last = term_end_year if president.term_end else min(max(unemployment), max(inflation))
        window = macro_window(unemployment, inflation, term_start_year, last)
        if window:
            president.unemployment_start = window["unemp_start"]
            president.unemployment_change = window["unemp_change"]
            president.inflation_start = window["infl_start"]
            president.inflation_average = window["infl_avg"]
            president.economy_years = window["years"]

    if president.id in run.jobs_data:
        president.jobs_created_millions = run.jobs_data[president.id]


def _store_approval(run: _PresidentRun, president: President,
                    term_start_year: int, term_end_year: int) -> None:
    """What the public said: approval (by party too) and the term's
    polarization, or the election margin for a president before polling."""
    pid = president.id
    if pid in run.approval_avg:
        president.avg_approval = run.approval_avg[pid]
        president.approval_trend = run.approval_trend.get(pid)
        president.approval_start = run.approval_start.get(pid)
    elif pid not in run.slugs and pid in run.election_margin_data:
        # Election margin is only ever stored for
        # a president with no approval-polling source at all
        # (pre-Truman) — never a stand-in for a modern president
        # whose approval fetch merely failed this run, which would
        # silently flip what that president's page shows night to
        # night (#218 review B2).
        president.election_margin = run.election_margin_data[pid]

    # Approval by party and the term's polarization; each kept as
    # stored when this run couldn't read it.
    groups = approval_by_group(run.party_series.get(pid) or [], president.party)
    if groups:
        president.approval_own_party = groups["own"]
        president.approval_other_party = groups["opp"]
        president.approval_independents = groups["ind"]
    polarization = term_polarization(
        term_start_year, term_end_year if president.term_end else run.current_year + 1, run.polarization_by_congress,
    )
    if polarization is not None:
        president.term_polarization = polarization

    # NULL
    # (not stale) once a president leaves office and the recent-90-
    # day window has no new polls to populate it; kept as stored
    # when this run couldn't read the president's polls.
    if pid in run.approval_read:
        president.recent_avg_approval = run.recent_approval.get(pid)


def _measure_reference(run: _PresidentRun) -> None:
    """The averages the figures are shown beside, measured on
    the stored inputs and persisted, a stat this run measured on fewer
    presidencies than the stored one keeping the stored one."""
    presidents = run.presidents
    # Margins come from this run's fetch for EVERY elected presidency (the
    # population the 2026-07 constants were measured over) — the stored
    # election_margin column only holds the pre-polling-era ones. A stat this run couldn't measure (a source down) keeps
    # its last persisted value rather than disappearing from the reference.
    measured = compute_president_reference([
        {
            "id": p.id, "name": p.name, "avg_approval": p.avg_approval,
            "approval_trend": p.approval_trend,
            "approval_start": p.approval_start,
            "approval_groups": stored_approval_groups(p),
            "macro": stored_macro(p),
            "polarization": p.term_polarization,
            "is_current": p.is_current,
            "election_margin": run.election_margin_data.get(p.id),
            "historical_legacy_score": p.historical_legacy_score,
            "gdp_growth_avg": p.gdp_growth_avg,
            "gdp_growth_per_person": p.gdp_growth_per_person,
            "gdp_growth_peer_median": p.gdp_growth_peer_median,
            "gdp_growth_relative": p.gdp_growth_relative,
            "term_start_year": int(p.term_start[:4]) if p.term_start else None,
            "jobs_created_millions": p.jobs_created_millions,
            "term_years": run.term_years.get(p.id, 0.0),
            "term_days": term_days(p.term_start, p.term_end),
        }
        for p in presidents
    ])
    previous = PRESIDENT_REFERENCE.load().get("presidents") or {}
    # A presidency shorter than a full term (the sitting one, or one cut
    # short) is compared with every other completed presidency over its own
    # number of days.
    series = run.approval_series
    completed_series = {p.id: series[p.id] for p in presidents if not p.is_current and series.get(p.id)}
    measured["term_windows"] = {
        p.id: window
        for p in presidents
        if series.get(p.id) and _shorter_than_a_term(p)
        and (window := window_reference(
            series[p.id], {pid: s for pid, s in completed_series.items() if pid != p.id},
            [
                (run.party_series[q.id], q.party, q.term_polarization)
                for q in presidents
                if q.id != p.id and not q.is_current and run.party_series.get(q.id)
                and q.term_polarization is not None
            ],
        ))
    }
    # A short presidency whose polls this run couldn't read keeps the window
    # stored for it. The windows carry no count for keep_fuller to compare,
    # so without this an approval outage left the sitting president with no
    # window and judged them against completed full terms instead.
    short = {p.id for p in presidents if _shorter_than_a_term(p)}
    for pid, window in (previous.get("term_windows") or {}).items():
        if pid in short and pid not in run.approval_read:
            measured["term_windows"].setdefault(pid, window)
    # A presidency shorter than a full term is judged on unemployment and
    # inflation against other postwar presidencies over the same number of
    # credited years.
    unemployment, inflation = run.unemployment_by_year, run.inflation_series
    if unemployment and inflation:
        others = [
            q for q in presidents
            if not q.is_current and q.term_end and peer_comparable(int(q.term_start[:4]))
        ]
        measured["macro_windows"] = {
            p.id: block
            for p in presidents
            if (macro := stored_macro(p)) and _shorter_than_a_term(p)
            and (block := macro_reference([
                macro_window(
                    unemployment, inflation, int(q.term_start[:4]), int(q.term_end[:4]),
                    years=macro["years"],
                )
                for q in others
                if q.id != p.id and int(q.term_end[:4]) - int(q.term_start[:4]) >= macro["years"]
            ]))
        }
    reference = PRESIDENT_REFERENCE.with_live("presidents", keep_fuller(previous, measured)).get("presidents")
    logger.info("President reference: %s", reference)
