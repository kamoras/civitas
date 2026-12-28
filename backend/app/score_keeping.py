"""What is stored beside a member's record: the figures the run worked out,
and, when the latest run could not process the member, which run's figures
they are and why.

Outside app/pipeline/ on purpose, like score_display: how a figure is kept
and labelled must not move the analysis-code fingerprint. The columns keep
the names they had when the site scored members (score_breakdown,
score_held): a rename breaks the image a rollback runs.
"""

import json
from typing import Any

from app.time_utils import utcnow

# The source a fetcher's "could not read" exception names, by class name so
# this module imports no fetcher: what a held record's note says the run
# could not read. Any other exception names no source.
_UNREAD_SOURCE = {
    "FecUnavailable": "FEC filings",
    "CongressUnavailable": "Congress.gov",
    "GovinfoUnavailable": "GovInfo",
    "SecUnavailable": "SEC records",
}


def stored_breakdown(breakdown: dict | None) -> str | None:
    """The score_breakdown column's value for a run's member_figures,
    stamped with when it was worked out; None when the run computed none."""
    if not breakdown:
        return None
    return json.dumps({"scoredAt": utcnow().strftime("%Y-%m-%dT%H:%MZ"), "dimensions": breakdown})


def load_breakdown(entity: Any) -> tuple[dict | None, str | None]:
    """(dimensions, scoredAt) as the member's last run worked them out, or
    (None, None) for a record stored before they were kept."""
    try:
        kept = json.loads(getattr(entity, "score_breakdown", None) or "null")
    except (TypeError, ValueError):
        return None, None
    if not isinstance(kept, dict) or not isinstance(kept.get("dimensions"), dict):
        return None, None
    return kept["dimensions"], kept.get("scoredAt")


def unread_source(exc: BaseException) -> str | None:
    """The source a run failed to read, from the exception or one it was
    raised from; None when it names none."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        source = _UNREAD_SOURCE.get(type(exc).__name__)
        if source:
            return source
        exc = exc.__cause__ or exc.__context__
    return None


def hold_record(exc: BaseException, failed_on: str, scored_on: str | None, version: str | None) -> str:
    """The score_held column's value for a member the run of `failed_on`
    could not process, whose stored figures are the run of `scored_on`'s."""
    return json.dumps({
        "failedOn": failed_on,
        "source": unread_source(exc),
        "scoredOn": scored_on,
        "algorithmVersion": version,
    })


def held(entity: Any) -> dict | None:
    """{failedOn, source, scoredOn, algorithmVersion} when the member's
    stored figures are held from an earlier run (score_held), else None."""
    try:
        record = json.loads(getattr(entity, "score_held", None) or "null")
    except (TypeError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("failedOn") else None
