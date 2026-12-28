"""Fetch per-justice voting data from the Oyez API.

The Oyez case detail endpoint (api.oyez.org/cases/{term}/{docket}) includes
a `decisions` array with per-justice vote records: majority/minority,
opinion type (author, dissent, concurrence), and who they joined.

We fetch case details for recent terms and extract structured vote records
for each sitting justice.
"""

import asyncio
import logging
from dataclasses import dataclass, field

import httpx

from app.photos import photo_source_allowed
from app.pipeline.fetch.http_utils import DEFAULT_FETCH_TIMEOUT_S
from app.pipeline.fetch.oyez_common import OYEZ_BASE, unix_to_date as _unix_to_date
from app.pipeline.fetch.supreme_court import fetch_slip_opinions
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

async def fetch_justice_list(client: httpx.AsyncClient) -> list[dict] | None:
    """Oyez's list of every justice who has served, or None when it can't
    be read (never [] for an outage: an empty list would read as a Court
    with nobody on it)."""
    try:
        resp = await client.get(f"{OYEZ_BASE}/justices", timeout=DEFAULT_FETCH_TIMEOUT_S)
    except httpx.HTTPError as e:
        logger.warning("Oyez justices endpoint unreachable: %s", e)
        return None
    if resp.status_code != 200:
        logger.warning("Oyez justices endpoint returned %d", resp.status_code)
        return None
    all_justices = resp.json()
    return all_justices if isinstance(all_justices, list) else None


def service_ended(all_justices: list[dict]) -> dict[str, str | None]:
    """{id: last day of service} for every justice with no current role on
    Oyez's list — who has left the Court, and when (None when Oyez gives no
    date). A justice who left one seat for another (an associate justice
    made Chief) still has a current role and is not here."""
    ended = {}
    for j in all_justices:
        roles = j.get("roles") or []
        if roles and not any(r.get("date_end") == 0 for r in roles):
            last = max(r.get("date_end") or 0 for r in roles)
            ended[j.get("identifier", "")] = (_unix_to_date(last) or None) if last else None
    return ended


async def fetch_current_justices(client: httpx.AsyncClient | None, all_justices: list[dict] | None = None) -> list[dict]:
    """The sitting justices from Oyez's list ([] when it can't be read)."""
    if all_justices is None:
        all_justices = await fetch_justice_list(client) or []

    current = []
    for j in all_justices:
        roles = j.get("roles") or []
        is_active = any(r.get("date_end") == 0 for r in roles)
        if not is_active:
            continue

        active_role = next((r for r in roles if r.get("date_end") == 0), roles[-1] if roles else {})
        appointing = active_role.get("appointing_president") or ""
        thumb = (j.get("thumbnail") or {}).get("href", "")
        # Only from the hosts the site's photo route will fetch from
        # (app/photos.py); anything else would show no photo anyway.
        if thumb and not photo_source_allowed("justice", thumb):
            logger.warning("Oyez thumbnail on a host not allowed for justice photos: %s", thumb)
            thumb = ""

        jid = j.get("identifier", "")

        current.append({
            "id": jid,
            "name": j.get("name", ""),
            "last_name": j.get("last_name", ""),
            "role_title": active_role.get("role_title", "Associate Justice"),
            # Oyez leaves this empty for some justices (Ketanji Brown
            # Jackson); justice_pipeline.resolve_appointment fills it, and
            # the party, from the presidents table.
            "appointing_president": appointing,
            "date_start": _unix_to_date(active_role.get("date_start")),
            "date_end": None,
            "is_active": True,
            "thumbnail_url": thumb,
        })

    logger.info("Found %d active justices from Oyez", len(current))
    return current


def _one_vote_per_justice(votes: list[dict], case_id: str) -> list[tuple[str, str, str]]:
    """(justice_id, vote, opinion_type) per justice in one decision.

    Oyez sometimes lists a justice twice. For two 2025-term cases (Enbridge
    Energy v. Nessel, 24-783; Hencely v. Fluor, 24-924) Ketanji Brown
    Jackson appears twice and another justice not at all, and the second
    row broke JusticeVote's (justice_id, case_id) key: every Sunday's
    justice refresh rolled back and left all nine scorecards stale. Rows
    that agree are one vote; rows that disagree cannot say which is right,
    so that justice's vote in that case is left out. The missing justice's
    vote is never reconstructed.
    """
    by_justice: dict[str, set[tuple[str, str]]] = {}
    for v in votes:
        justice_id = (v.get("member") or {}).get("identifier", "")
        if justice_id:
            by_justice.setdefault(justice_id, set()).add(
                (v.get("vote", ""), v.get("opinion_type", "none") or "none")
            )
    kept = []
    for justice_id, sides in by_justice.items():
        if len(sides) > 1:
            logger.warning("Oyez lists conflicting votes for %s in %s — leaving that vote out", justice_id, case_id)
            continue
        (vote, opinion), = sides
        kept.append((justice_id, vote, opinion))
    duplicated = sum(1 for v in votes if (v.get("member") or {}).get("identifier")) - len(by_justice)
    if duplicated:
        logger.warning("Oyez lists %d justice(s) more than once in %s", duplicated, case_id)
    return kept


def decided_on(case: dict, slip: dict | None) -> str | None:
    """The day an Oyez case was decided, or None while it is pending. The
    Court's own date where it has posted the opinion: Oyez's "Decided" event
    is a copy, a month late for some (Trump v. Slaughter), and never entered
    for others (Havana Docks v. Royal Caribbean, 24-983, had all nine votes
    and no such event, so the site left the case out until 2026-12-28). A
    case with no such event counts only if it was argued, which keeps an
    unargued per curiam out of a record of argued cases."""
    slip_date = (slip or {}).get("date")
    dates = {e.get("event"): e.get("dates") or [] for e in case.get("timeline") or [] if e}
    if dates.get("Decided"):
        return slip_date or _unix_to_date(dates["Decided"][-1]) or None
    return slip_date if "Argued" in dates or "Reargued" in dates else None


@dataclass
class CaseVotes:
    """What one crawl of Oyez read, and what it couldn't: the caller keeps
    the stored votes of an unread case or term (justice_pipeline), since a
    request that failed says nothing about the case."""

    votes: list[dict] = field(default_factory=list)
    unread_cases: set[str] = field(default_factory=set)
    unread_terms: set[str] = field(default_factory=set)


async def _read_json(client: httpx.AsyncClient, url: str, **kwargs) -> dict | list | None:
    """The JSON at an Oyez address, asked a second time if the first fails;
    None when both do."""
    why: object = None
    for attempt in range(2):
        if attempt:
            await asyncio.sleep(1)
        try:
            resp = await client.get(url, timeout=DEFAULT_FETCH_TIMEOUT_S, **kwargs)
            if resp.status_code == 200:
                return resp.json()
            why = resp.status_code
        except (httpx.HTTPError, ValueError) as e:
            why = repr(e)
    logger.warning("Oyez could not be read at %s: %s", url, why)
    return None


async def fetch_case_votes(
    client: httpx.AsyncClient,
    terms: list[str] | None = None,
    per_page: int = 100,
) -> CaseVotes:
    """Fetch per-justice vote data for cases in the given SCOTUS terms.

    A case is decided when Oyez or the Court's own slip-opinion list says
    so (decided_on). A case or term Oyez didn't answer for is
    named in the result, never passed over: until 2026-12-28 it was, and
    the refresh then deleted the votes stored for it.

    A case's `decisions` array can legitimately hold more than one entry —
    e.g. Moyle v. United States (2023-23-726) carries both a "dismissal -
    improvidently granted" decision (5-4) and a separate "per curiam"
    decision (6-3) for the same docket, with different vote splits and, for
    some justices, different vote sides. Flattening every decision's votes
    (2026-08 audit) wrote 2 rows per justice for cases like this, one of
    them not uncommonly the opposite of the other. JusticeVote has no way
    to represent two decisions for one case, so only the LAST decision is
    kept — same "final/most recent event wins" convention this function
    already uses for decided_date below (`dates[-1]`).

    Each vote record:
    {
        "case_id": str,
        "case_name": str,
        "case_term": str,
        "decided_date": str,
        "justice_id": str,
        "vote": "majority" | "minority",
        "opinion_type": "majority" | "dissent" | "concurrence" | "none",
        "is_unanimous": bool,
        "is_close": bool,
        "majority_votes": int,
        "minority_votes": int,
    }
    """
    if terms is None:
        current_year = utcnow().year
        terms = [str(y) for y in range(current_year, current_year - 4, -1)]

    out = CaseVotes()
    slips: dict[str, dict[str, dict] | None] = {}
    case_refs: list[dict] = []
    for term in terms:
        cases = await _read_json(client, f"{OYEZ_BASE}/cases", params={"per_page": per_page, "filter": f"term:{term}"})
        if not isinstance(cases, list):
            out.unread_terms.add(term)
            continue
        listed = await fetch_slip_opinions(client, term)
        # In capitals, as the Court writes a docket: Oyez has "25a312" too.
        slips[term] = None if listed is None else {docket.upper(): slip for docket, slip in listed.items()}
        for c in cases:
            docket = (c.get("docket_number") or "").strip()
            if docket:
                case_refs.append({"term": term, "docket": docket, "href": c.get("href", "")})
        await asyncio.sleep(0.3)

    logger.info("Found %d case refs across terms %s", len(case_refs), ", ".join(terms))

    for i, ref in enumerate(case_refs):
        case_id = f"scotus-{ref['term']}-{ref['docket']}"
        case_data = await _read_json(client, ref["href"] or f"{OYEZ_BASE}/cases/{ref['term']}/{ref['docket']}")
        if not isinstance(case_data, dict):
            out.unread_cases.add(case_id)
            continue
        decisions = case_data.get("decisions") or []
        listed = slips[ref["term"]]
        decided_date = decided_on(case_data, (listed or {}).get(ref["docket"].upper()))
        if decisions and not decided_date and listed is None:
            out.unread_cases.add(case_id)  # the Court's list might have dated it
        elif decisions and decided_date:
            case_name = case_data.get("name", "")

            # Only the last decision — see this function's docstring on why
            # a case can carry more than one and why "last" is the tie-break.
            decision = decisions[-1]
            votes = decision.get("votes") or []
            maj_count = decision.get("majority_vote") or 0
            min_count = decision.get("minority_vote") or 0
            is_unanimous = min_count == 0 and maj_count > 0
            is_close = (maj_count - min_count) <= 1 and min_count > 0

            for justice_id, vote_side, opinion in _one_vote_per_justice(votes, case_id):
                out.votes.append({
                    "case_id": case_id,
                    "case_name": case_name,
                    "case_term": ref["term"],
                    "decided_date": decided_date,
                    "justice_id": justice_id,
                    "vote": vote_side,
                    "opinion_type": opinion,
                    "is_unanimous": is_unanimous,
                    "is_close": is_close,
                    "majority_votes": maj_count,
                    "minority_votes": min_count,
                })

        if (i + 1) % 20 == 0:
            logger.info("  Fetched case details: %d/%d", i + 1, len(case_refs))
            await asyncio.sleep(0.5)
        else:
            await asyncio.sleep(0.2)

    logger.info("Extracted %d vote records from %d cases", len(out.votes), len(case_refs))
    return out
