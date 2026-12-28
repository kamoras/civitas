"""This run's measured comparison values, shared by the Senate and House
pipelines.

Each chamber pipeline measures what its figures are stated against (the
small-gift share expected of a senator's state or a representative's
chamber, the break rate expected of a seat's lean) from the members it is
about to process, and persists them for readers outside the run
(AGENTS.md §3a).
"""

import logging

from app.pipeline.analyze.population_reference import (
    CONSTITUENT_REFERENCE,
    FUNDING_REFERENCE,
    reference_coverage_floor,
)
from app.ops_alerts import resolve_ops_alert, send_ops_alert
from app.time_utils import utcnow

logger = logging.getLogger(__name__)


def _coverage(measured: int, roster: int) -> dict:
    """The coverage fields a written reference records, which a later run
    reads to tell a full measurement from a partial one (last_good)."""
    return {"coverage": round(measured / roster, 4), "roster": roster}


def _coverage_condition(name: str, chamber: str) -> str:
    return f"reference-coverage-{name}-{chamber}"


def _coverage_alert(
    name: str, chamber: str, measured: int, roster: int, floor: float, carried: dict | None,
    quiet: bool,
) -> None:
    """One ops alert per run and reference that wasn't measured on the run's
    own reads: how many were read, the floor, and what stood in. Never
    raises."""
    if carried is not None:
        when = carried.get("computed_at") or carried.get("measured_on") or "(undated)"
        outcome = f"carried the reference measured {when}"
    else:
        outcome = "no full-coverage reference on file, so measured on the members read"
    logger.warning(
        "%s (%s): %d of %d members read, under the %.0f%% floor — %s",
        name, chamber, measured, roster, floor * 100, outcome,
    )
    if quiet:
        return
    try:
        send_ops_alert(
            f"{chamber.capitalize()} {name} not re-measured: {measured} of {roster} members read",
            f"Under the {floor:.0%} coverage floor (app/data/reference_coverage.json), a reference measured "
            f"on the members read would lean toward where the read stopped; {outcome}.",
            dedupe_key=f"{_coverage_condition(name, chamber)}-{utcnow().date().isoformat()}",
            condition=_coverage_condition(name, chamber),
        )
    except Exception:
        logger.exception("Reference-coverage alert failed (non-fatal)")


def _coverage_resolved(name: str, chamber: str, quiet: bool) -> None:
    """Close a reference's open coverage alert once a run measures it whole."""
    if quiet:
        return
    try:
        resolve_ops_alert(_coverage_condition(name, chamber))
    except Exception:
        logger.exception("Reference-coverage alert resolve failed (non-fatal)")


def _under_floor(reference, chamber: str, measured: int, roster: int, quiet: bool) -> dict | None:
    """The reference a run that read too little of ``chamber`` carries, or
    None to measure its own. A read that stops part-way stops at a point in
    the roster, so its members are not a random sample of the chamber
    (reference_coverage_floor is the measured bar). Opens or closes the
    coverage alert; with no full-coverage reference on file, the run
    measures on the members it has."""
    floor = reference_coverage_floor(reference.name, chamber)
    if not roster or measured / roster >= floor:
        _coverage_resolved(reference.name, chamber, quiet)
        return None
    carried = reference.last_good(chamber, roster, floor)
    _coverage_alert(reference.name, chamber, measured, roster, floor, carried, quiet)
    return carried


# What live_funding_reference keeps from the last run when this one couldn't
# measure it.
_FUNDING_STATS = ("small_donor_median", "small_donor_fit")


def live_funding_reference(
    chamber: str, fundings: list[dict], states: list[str] | None = None,
    roster: int | None = None, quiet: bool = False,
) -> dict:
    """This run's small-gift reference for `chamber`
    (member_figures.compute_funding_reference), persisted for the API and
    merged with the other chamber's last one. Falls back to the last
    persisted reference when too few members have funding.

    `fundings` are the members this run prepared; `roster` the chamber's
    serving members. A member whose FEC read failed is not among them, so
    an outage leaves a subset: below reference_coverage_floor the last
    full-coverage reference is carried (_under_floor). `quiet` for a
    deliberately partial run: a single-member filter."""
    from app.pipeline.analyze.member_figures import compute_funding_reference

    roster = roster or len(fundings)
    carried = _under_floor(FUNDING_REFERENCE, chamber, len(fundings), roster, quiet)
    if carried is not None:
        return {**FUNDING_REFERENCE.load(), chamber: carried}

    ref = compute_funding_reference(fundings, states)
    if ref is None:
        logger.warning(
            "Too few %s members with funding to measure the small-gift reference "
            "this run — comparing with the last persisted one", chamber,
        )
        return FUNDING_REFERENCE.load()
    last = FUNDING_REFERENCE.load().get(chamber) or {}
    ref = {**{k: last[k] for k in _FUNDING_STATS if k in last}, **ref, **_coverage(len(fundings), roster)}
    logger.info("Funding reference (%s): %s", chamber, ref)
    return FUNDING_REFERENCE.with_live(chamber, ref)


def live_constituent_reference(
    chamber: str, members: list[dict], roster: int | None = None, quiet: bool = False,
) -> dict:
    """This run's expected break rate by seat lean, per party, for `chamber`
    (member_figures.compute_constituent_reference), persisted and merged the
    same way as live_funding_reference. `members` are member_figures-shaped
    dicts. Falls back to the last persisted reference when either party has
    too few measurable members (early in a Congress, or a single-member
    filtered run); `roster` and `quiet` as there."""
    from app.pipeline.analyze.member_figures import (
        compute_constituent_reference,
        constituent_reference_inputs,
    )

    roster = roster or len(members)
    carried = _under_floor(CONSTITUENT_REFERENCE, chamber, len(members), roster, quiet)
    if carried is not None:
        return {**CONSTITUENT_REFERENCE.load(), chamber: carried}

    ref = compute_constituent_reference(constituent_reference_inputs(members))
    if ref is None:
        logger.warning(
            "Too few %s members with enough party-line votes, per party, to measure the "
            "expected break rate this run — expected early in a Congress; comparing with "
            "the last persisted one", chamber,
        )
        return CONSTITUENT_REFERENCE.load()
    ref = {**ref, **_coverage(len(members), roster)}
    logger.info("Expected break rate (%s): %s", chamber, ref)
    return CONSTITUENT_REFERENCE.with_live(chamber, ref)
