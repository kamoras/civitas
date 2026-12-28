"""Shared response helpers for the read-only politician/entity API routers.

cached_json was copy-pasted into six router modules (senators, representatives,
presidents, justices, bills, politicians) rather than written once — not a
deliberate per-router choice, just accretion as each entity type's routes
were added over time.
"""

import json
from fastapi import responses
from sqlalchemy.orm import Session

from app.bill_ids import canonical_ids


class JSONResponse(responses.JSONResponse):
    """Every API route's JSON response (and the app's default response
    class): bill ids in the one spelling, at any depth (app/bill_ids.py).
    Stored records name a bill however their source printed it (a Senate roll
    call's "H.R. 997"), so the spelling is settled here, where every response
    passes, rather than in each route. tests/test_bill_ids.py fails on an API
    module that builds a JSON response another way."""

    def render(self, content) -> bytes:
        return super().render(canonical_ids(content))

# Cache-Control max-age tiers shared across the read-only API routers —
# previously each router repeated its own bare-number max_age= literal
# (120, 300, 600, 3600...) with no indication of why that particular
# tier applied to that particular endpoint.
CACHE_TTL_SEARCH_S = 60          # rate-limited, CPU-intensive search endpoints
CACHE_TTL_DETAIL_S = 120         # single-entity detail/breakdown/history
CACHE_TTL_LIST_S = 300           # directories and other paginated/aggregate lists
CACHE_TTL_REFERENCE_S = 600      # rarely-changing reference lists (e.g. states index)
CACHE_TTL_CONFIG_S = 3600        # config — changes only on a deploy

# Party-filter query param validation, shared across every router that
# exposes a ?party= filter — previously each repeated the same regex
# literal independently.
PARTY_QUERY_PATTERN = r"^[DRI]$"

# Canonical chamber metadata values as written by explore_pipeline, keyed by
# the lowercase form callers send (Explore and the public API's search). The
# sqlite-vec metadata filter is an exact string comparison, so a lowercase
# "senate" matched nothing — user input is mapped through this before
# querying. None of the four non-legislative chambers was reachable at all
# before this map existed.
EXPLORE_CHAMBERS: dict[str, str] = {
    "senate": "Senate", "house": "House", "executive": "Executive",
    "judicial": "Judicial", "regulatory": "Regulatory",
}

# Real doc_type values in the index (explore_pipeline). An unknown value is
# an exact-match miss that returns zero results for a reason the caller
# can't see, so both APIs reject it with 422 instead.
EXPLORE_DOC_TYPES: tuple[str, ...] = (
    "Senate Floor Speech", "House Floor Speech", "Executive Order",
    "Proclamation", "Presidential Memorandum", "Supreme Court Opinion",
    "Final Rule", "Proposed Rule", "Notice",
)


def cached_json(data, max_age: int = CACHE_TTL_LIST_S) -> JSONResponse:
    """Wrap data in a JSONResponse with Cache-Control headers."""
    return JSONResponse(
        content=data,
        headers={"Cache-Control": f"public, max-age={max_age}, stale-while-revalidate={max_age}"},
    )


# How long a failed live fetch may be reused. Short, because the failure is
# this moment's, not the resource's; shared rather than no-store, because
# during an outage every reader's refresh would otherwise reach the upstream
# again — this bounds that to one request per URL per period, across all
# visitors. nginx caches it, and once it expires the next request refreshes
# it while the others wait on that one (proxy_cache_lock): no
# stale-while-revalidate is sent, so neither nginx nor a browser nor any
# other cache serves it past this.
FAILURE_RETRY_S = 30


# The Cache-Control of an answer that is only good until the next try: a
# failed live fetch, or a partial answer (Explore search without its vector
# index).
RETRY_SOON_CACHE_CONTROL = f"public, max-age={FAILURE_RETRY_S}"


def retry_soon_json(data) -> JSONResponse:
    """A response that reports a failed live fetch — part of an upstream
    record missing, a ballot that couldn't be read, news feeds down: cached
    for FAILURE_RETRY_S only, never for a success's lifetime."""
    return JSONResponse(content=data, headers={"Cache-Control": RETRY_SOON_CACHE_CONTROL})


def snapshot_facts(stored: str | None) -> dict | None:
    """A snapshot's measures (models.ScoreSnapshot.facts), or None for one
    recorded before they were kept."""
    try:
        facts = json.loads(stored or "null")
    except (TypeError, ValueError):
        return None
    return facts if isinstance(facts, dict) else None


def score_history_json(
    db: Session, entity_type: str, entity_id: str, max_age: int = CACHE_TTL_CONFIG_S,
) -> JSONResponse:
    """The member's snapshots, oldest first: the date, the method version
    and the measures' figures that day."""
    from app.models import ScoreSnapshot

    snapshots = (
        db.query(ScoreSnapshot)
        .filter(ScoreSnapshot.entity_type == entity_type, ScoreSnapshot.entity_id == entity_id)
        .order_by(ScoreSnapshot.date)
        .all()
    )
    return cached_json({
        "snapshots": [
            {
                "date": s.date,
                "algorithmVersion": s.algorithm_version,
                # The measures' figures on the day (app/measures.py), or
                # None for a snapshot recorded before they were kept.
                "facts": snapshot_facts(s.facts),
            }
            for s in snapshots
        ]
    }, max_age=max_age)
