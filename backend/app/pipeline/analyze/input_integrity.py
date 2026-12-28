"""Whether a chamber's inputs arrived at all.

Runs at the end of each member pipeline run. A feed that silently zeroes
out (PAC totals of 0 for every member, no party-line vote anywhere) leaves
figures that look measured and are not, and no single member's record shows
it: a senator with no PAC money is possible, a hundred of them is a fetch
that failed. Each check is an existence check over the members now in
office, so there is no threshold to set and no member to name. Failures
are kept on the run record and alerted (run_checks.persist_input_failures);
the run still publishes.
"""

import logging

from app.pipeline.analyze.member_figures import party_line_tally
from app.pipeline.analyze.party_line_record import load_record

logger = logging.getLogger(__name__)

# Fewer serving members than this say nothing about a feed (a test
# database, a first run stopped early).
MIN_POPULATION = 10


def check_inputs(db, model) -> list[dict]:
    """The feeds that produced nothing for any serving member of `model`
    (Senator or Representative): [{input, expected, rationale}], empty when
    every one arrived."""
    members = db.query(model).filter(model.is_current.is_(True)).all()
    if len(members) < MIN_POPULATION:
        return []
    label = model.__tablename__.rstrip("s")
    funded = [m for m in members if (m.total_raised or 0) > 0]
    line_votes = sum(
        party_line_tally({"partyLineRecord": load_record(m.party_line_record)})[1]
        or sum(1 for v in m.key_votes if v.voted_with_party is not None)
        for m in members
    )
    probes = [
        (not funded, "receipts", "total receipts above 0 for someone",
         f"every serving {label} has zero receipts: the funding fetch produced no data"),
        (bool(funded) and all((m.total_from_pacs or 0) == 0 for m in funded), "PAC money",
         "PAC money above 0 for someone", f"PAC money is zero for every funded {label}"),
        (bool(funded) and all((m.small_donor_percentage or 0) == 0 for m in funded), "small gifts",
         "a small-gift share above 0 for someone",
         f"the small-gift share is zero for every funded {label}: unitemized contributions are missing"),
        (line_votes == 0, "party-line votes", "a party-line vote for someone",
         f"no {label} has a party-line vote: the vote fetch or the party labels produced nothing"),
        (not any(m.sponsored_bills for m in members), "sponsored bills", "a sponsored bill for someone",
         f"no {label} has a sponsored bill: the sponsored-legislation fetch produced nothing"),
    ]
    failures = [
        {"input": name, "expected": expected, "rationale": rationale}
        for failed, name, expected, rationale in probes if failed
    ]
    for f in failures:
        logger.warning("INPUT CHECK FAIL (%s): %s", f["input"], f["rationale"])
    return failures
