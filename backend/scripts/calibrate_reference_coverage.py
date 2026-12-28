"""Regenerate app/data/reference_coverage.json — the share of a chamber a
run must have read before it re-measures a population reference.

Each member pipeline measures what its figures are stated against (the
small-gift share a seat is expected to raise, the break rate expected of a
seat's lean) from the members it is about to process (AGENTS.md §3a). When a
step fails part-way, only some members' inputs are read, and a reference
measured on them is measured on a subset. That subset is not random: a read
stops partway through the roster, which is in Congress.gov's order
(2026-10-15: 105 of 433 House members' bills read). Below the floor written
here, the run carries the last reference measured on (near-)full coverage
instead (live_references).

How the floor is measured, per chamber and reference, on the current
members' stored inputs (a full read):
  - what a member's expected value may move by (Chamber.tolerance). A break
    rate: the noise in the rate it is read beside, the binomial standard
    error of the member's own breaks combined with the page's rounding to a
    whole percent. A small-gift share comes from every filed dollar, so has
    no sampling noise: one point, the step the page shows it in;
  - the error of a reference measured on a share s of the chamber, in those
    units (Chamber.error): the 95th-percentile member's change in expected
    value over their tolerance or, for break rates, a party's mean change
    over the standard error of that party's mean, whichever is larger. For a
    random subset (the 90th percentile over DRAWS draws) and for the first s
    of the roster in Congress.gov's order, the shape a stopped read takes,
    the larger of the two;
  - the floor is the smallest share s on the grid from which every larger
    share's error stays under 1.
The party term is what a per-member test misses: a reference shift runs one
way for a whole party, which no amount of member-level noise averages away.

Run inside the backend container against a populated database (a full,
healthy night), then commit the regenerated file:
    docker compose run --rm --no-deps -v "$(pwd)/backend/scripts:/app/scripts" \\
        -e PYTHONPATH=/app backend python scripts/calibrate_reference_coverage.py
"""

import argparse
import datetime
import json
import math
import multiprocessing
import pathlib
import random
import statistics
from concurrent.futures import ProcessPoolExecutor

from app.database import SessionLocal
from app.models import ApiCache, Representative, Senator
from app.pipeline.analyze.member_figures import (
    compute_constituent_reference,
    compute_funding_reference,
    constituent_reference_inputs,
    expected_break_rate,
    party_break_rate,
    small_donor_expected,
)
from app.services._scorecard_common import member_from_rows

OUT = pathlib.Path(__file__).resolve().parent.parent / "app" / "data" / "reference_coverage.json"

# 10% .. 95% in steps of 5, then each point to 100%: a chamber's members
# rarely all prepare (one failing member is 0.2% of the House), so where a
# floor falls near the top matters.
GRID = [round(0.05 * k, 2) for k in range(2, 20)] + [0.96, 0.97, 0.98, 0.99, 1.0]
# Defaults for the checked-in file (each can be set on the command line).
# Every random stream is seeded from a seed, the chamber, the reference and
# the share (calibrate), so a rerun on the same data writes the same file.
#
# More draws did not make a single seed's floor stable: on 2026-10-15's data
# the Senate break-rate floor read 96% or 97% depending on the seed even at
# 500 draws, because the error curve sits right at its threshold over those
# shares. So the run computes the floor under each of SEEDS and keeps the
# strictest, the share every seed agrees is enough, which no single seed's
# luck can lower.
SEEDS = (1, 2, 3, 4, 5)
DRAWS = 500  # random subsets per share, per seed

KEYS = ("funding_reference", "constituent_reference")

# The page shows shares and rates to a whole percent.
SHOWN_STEP = 0.01


def _members(db, model, list_key: str) -> list[dict]:
    """Serving members as their stored rows give them, in the order
    Congress.gov lists them (the order a pipeline read walks)."""
    members = []
    for row in db.query(model).filter(model.is_current.is_(True)).all():
        members.append({**member_from_rows(row), "bioguideId": row.bioguide_id})
    cached = db.query(ApiCache.data_json).filter(ApiCache.cache_key == list_key).scalar()
    order = {m.get("bioguideId"): i for i, m in enumerate(json.loads(cached) if cached else [])}
    return sorted(members, key=lambda m: order.get(m["bioguideId"], len(order)))


def _party(m: dict) -> str | None:
    return m["votingRecord"].get("effectiveParty") or m.get("party")


class Chamber:
    def __init__(self, name: str, members: list[dict]):
        self.name = name
        self.members = members
        self.full = {key: self.reference(key, members) for key in KEYS}
        # Each member's expected value on the full reference and what it may
        # move by, which error() compares every subset against: the same for
        # every draw, so worked out once. Only members a reference states a
        # value for.
        self.expected = {key: self._all_expected(key, self.full[key]) for key in KEYS}
        self.tolerances = {
            key: {m["bioguideId"]: self.tolerance(key, m) for m in members if m["bioguideId"] in self.expected[key]}
            for key in KEYS
        }

    def reference(self, key: str, members: list[dict]) -> dict | None:
        if key == "funding_reference":
            ref = compute_funding_reference(
                [m["funding"] for m in members],
                [m["state"] for m in members] if self.name == "senate" else None,
            )
            # As live_funding_reference does: a stat this subset couldn't
            # measure keeps the full one.
            return None if ref is None else {**(getattr(self, "full", {}).get(key) or {}), **ref}
        return compute_constituent_reference(constituent_reference_inputs(members))

    def expect(self, key: str, m: dict, ref: dict) -> float | None:
        """The value (0-1) the member's own is stated beside, on `ref`; None
        when the member has no figure to state it beside."""
        if key == "funding_reference":
            if m["funding"].get("smallDonorPercentage") is None:
                return None
            share = small_donor_expected(m["state"], m.get("district"), ref)
            return None if share is None else share / 100
        if not party_break_rate(m["votingRecord"])[1]:
            return None
        return expected_break_rate(
            m["state"], m.get("party", "I"), m["votingRecord"].get("effectiveParty"), m.get("district"),
            {self.name: ref},
        )

    def _all_expected(self, key: str, ref: dict | None) -> dict[str, float]:
        if ref is None:
            return {}
        values = {m["bioguideId"]: self.expect(key, m, ref) for m in self.members}
        return {b: v for b, v in values.items() if v is not None}

    def tolerance(self, key: str, m: dict) -> float:
        """How far the member's expected value may move before it says
        something else about them. Break rate: the binomial standard error
        of their own rate (Jeffreys, so a member who never broke still has
        one) with the page's rounding (uniform, SD step/sqrt(12)).
        Small-gift share: one step of the page."""
        if key == "funding_reference":
            return SHOWN_STEP
        rate, n = party_break_rate(m["votingRecord"])
        p = (rate * n + 0.5) / (n + 1)
        return math.sqrt(p * (1 - p) / n + SHOWN_STEP ** 2 / 12)

    def error(self, key: str, subset: list[dict]) -> float | None:
        """How far measuring `key` on `subset` instead of the whole chamber
        moves members' expected values, in units of tolerance. The larger of:
          - the 95th-percentile member's change over that member's tolerance;
          - for break rates, each party's mean change over the standard
            error of that mean (its members' noise over the square root of
            their number): a shift shared by a whole party does not average
            out the way noise does, so it is held to the noise of the
            party's average.
        """
        ref = self.reference(key, subset)
        if ref is None:
            return None  # too few to measure at all: the pipeline keeps the last one anyway
        full, tol = self.expected[key], self.tolerances[key]
        moved = self._all_expected(key, ref)
        deltas = {b: moved[b] - v for b, v in full.items() if b in moved}
        if not deltas:
            return None
        ratios = sorted(abs(d) / tol[b] for b, d in deltas.items())
        member = ratios[min(len(ratios) - 1, math.ceil(0.95 * len(ratios)) - 1)]
        if key == "funding_reference":
            return member
        party = 0.0
        for p in ("D", "R"):
            ids = [m["bioguideId"] for m in self.members if _party(m) == p and m["bioguideId"] in deltas]
            if len(ids) < 2:
                continue
            se = math.sqrt(statistics.fmean(tol[b] ** 2 for b in ids) / len(ids))
            party = max(party, abs(statistics.fmean(deltas[b] for b in ids)) / se)
        return max(member, party)


def calibrate(chamber: Chamber, seed: int, draws: int) -> dict:
    """One chamber's floors. Each stream has its own seed (the run's seed,
    the chamber, the reference and the share), so adding a share to GRID or
    a reference to KEYS leaves the others' draws as they were.

    The floor is read from the top of the grid down and the walk stops at
    the first share whose error reaches 1: the shares below it cannot change
    the floor, and the curve is written only as far as it was walked.
    Measuring every share took over three hours on the Pi (each draw refits
    the break-rate reference on its subset), past the data refresh's limit."""
    n = len(chamber.members)
    out = {"members": n, "floors": {}, "curves": {}}
    for key in KEYS:
        curve = {}
        floor = 1.0
        for share in sorted(GRID, reverse=True):
            k = max(1, round(share * n))
            if k >= n:
                curve[share] = 0.0
            else:
                rng = random.Random(f"{seed}-{chamber.name}-{key}-{share}")
                errors = [chamber.error(key, rng.sample(chamber.members, k)) for _ in range(draws)]
                errors = sorted(d for d in errors if d is not None)
                prefix = chamber.error(key, chamber.members[:k])
                random_err = errors[min(len(errors) - 1, math.ceil(0.9 * len(errors)) - 1)] if errors else math.inf
                curve[share] = round(max(random_err, prefix if prefix is not None else math.inf), 3)
            if curve[share] >= 1.0:  # moved past the tolerance (Chamber.error)
                break
            floor = share
        out["floors"][key] = floor
        out["curves"][key] = {str(s): e for s, e in sorted(curve.items())}
        print(f"{chamber.name} {key}: floor {floor:.0%}; {curve}", flush=True)
    return out


def _calibrate_seed(job: tuple) -> tuple[int, dict]:
    """One seed's floors for both chambers (a worker process; the chambers
    are inherited from the parent by fork)."""
    seed, draws = job
    return seed, {name: calibrate(c, seed, draws) for name, c in _CHAMBERS.items()}


_CHAMBERS: dict[str, Chamber] = {}


def _strictest(by_seed: dict[int, dict]) -> dict:
    """Per chamber and reference, the highest floor any seed gave, and the
    error curve's highest value at each share any seed measured."""
    out = {}
    for name in _CHAMBERS:
        runs = [by_seed[s][name] for s in sorted(by_seed)]
        out[name] = {
            "members": runs[0]["members"],
            "floors": {key: max(r["floors"][key] for r in runs) for key in KEYS},
            "floors_by_seed": {key: {str(s): by_seed[s][name]["floors"][key] for s in sorted(by_seed)}
                               for key in KEYS},
            # Each seed walks the grid down to its own floor, so a share
            # appears where any seed reached it.
            "curves": {key: {share: max(r["curves"][key][share] for r in runs if share in r["curves"][key])
                             for share in sorted({s for r in runs for s in r["curves"][key]}, key=float)}
                       for key in KEYS},
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=list(SEEDS))
    parser.add_argument("--draws", type=int, default=DRAWS, help="random subsets per share, per seed")
    parser.add_argument("--out", type=pathlib.Path, default=OUT)
    args = parser.parse_args()
    db = SessionLocal()
    try:
        _CHAMBERS["senate"] = Chamber("senate", _members(db, Senator, "senators-list"))
        _CHAMBERS["house"] = Chamber("house", _members(db, Representative, "representatives-list"))
    finally:
        db.close()
    jobs = [(seed, args.draws) for seed in args.seeds]
    with ProcessPoolExecutor(max_workers=len(jobs), mp_context=multiprocessing.get_context("fork")) as pool:
        by_seed = dict(pool.map(_calibrate_seed, jobs))
    result = _strictest(by_seed)
    for name, r in result.items():
        print(name, r["floors"], flush=True)
    args.out.write_text(json.dumps({
        "_as_of": datetime.date.today().isoformat(),
        "_seeds": args.seeds,
        "_draws": args.draws,
        "_source": (
            "backend/scripts/calibrate_reference_coverage.py over the serving members' stored inputs, "
            f"seeds {', '.join(map(str, args.seeds))}, each with {args.draws} random subsets per share; "
            f"each floor is the strictest the seeds "
            "gave (floors_by_seed), so rerunning with the same seeds and draws on the same data reproduces it. "
            "Per chamber and reference: the smallest share of the chamber whose reference, measured on "
            "a random subset (90th percentile of the draws) or the roster's first members in Congress.gov's "
            "order, keeps the 95th-percentile member's expected value within tolerance (a break rate: the "
            "noise in the member's own rate, display rounding included; a small-gift share: one point) and, for "
            "break rates, each party's mean within its standard error. Each curve runs from 100% down to the first share past that "
            "bar, where the floor is decided. Below it a run carries the last reference measured on full "
            "coverage (live_references). Regenerate after a change to either reference."
        ),
        **result,
    }, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
