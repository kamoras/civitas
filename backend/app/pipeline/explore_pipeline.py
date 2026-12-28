"""Explore pipeline — fetches government activity from multiple sources and
indexes it for semantic search.

Sources:
  1. Senate floor proceedings (Congressional Record via GovInfo)
  2. House floor proceedings (Congressional Record via GovInfo)
  3. Presidential actions (Federal Register: EOs, memoranda, proclamations)
  4. Supreme Court opinions (Oyez API)
  5. Federal Register rulemaking (rules, proposed rules, notices)

Each document is stored in the explore_documents table, which then feeds
three search structures rebuilt from it at the end of every run: the
sentence-transformer embeddings in `vec_explore` (sqlite-vec), the BM25F
keyword index in `explore_fts` (SQLite FTS5), and the citation graph behind
each document's PageRank authority. See `services/explore_search.py` for how
the three are combined at query time.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import UTC, timedelta

import httpx
from sqlalchemy import func as sa_func, or_
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.http_client import make_async_client
from app.models import ExploreDocument, Justice, President, Representative, Senator
from app.config import settings
from app.pipeline.cache import api_cache_get, api_cache_set
from app.pipeline.analyze.floor_speech import speech_flags, titled_speeches
from app.pipeline.fetch.congressional_record import (
    CHAMBERS,
    congress_start,
    fetch_crec_packages,
    fetch_day_speeches,
)
from app.pipeline.fetch.presidential_actions import (
    fetch_recent_presidential_actions,
    _fetch_body_text,
)
from app.pipeline.fetch.fr_rulemaking import (
    PAGE_MARKER_RE,
    fetch_fr_metadata,
    issuing_agency,
    fetch_fr_rulemaking,
    _fetch_body_text as _fetch_rulemaking_body_text,
)
from app.pipeline.fetch.supreme_court import fetch_scotus_cases
from app.pipeline.transform.normalize_members import STATE_NAME_TO_CODE, strip_accents
from app.pipeline.analyze.document_authority import update_document_authority
from app.pipeline.explore_ranking import calibrate_and_store
from app.pipeline.lexical_index import rebuild_index
from app.time_utils import utcnow
from app.pipeline.vector_store import (
    _META_FIELDS,
    alert_rebuild_failed,
    delete_explore_vectors,
    explore_embed_dict,
    explore_meta_hash,
    explore_text_hash,
    get_embedded_explore_ids,
    get_embedded_hashes,
    index_is_whole,
    is_busy_error,
    rebuild_explore_index,
    top_up_explore_index,
    wait_for_rebuild,
)

logger = logging.getLogger(__name__)

EXPLORE_SEED_VERSION = "v12"


def _stable_hash(text: str) -> str:
    """Deterministic 8-hex-char digest, unlike Python's built-in hash().

    hash() on strings is randomized per-process (PYTHONHASHSEED, on since
    Python 3.3 for hash-flooding-DoS protection) — the same real speech
    text produces a DIFFERENT external_id after every container restart,
    which silently defeats the ExploreDocument.external_id dedup check
    below and re-inserts a duplicate row. Found live (2026-07 audit):
    1,758 exact-duplicate floor-speech rows (31% of all explore_documents)
    from repeated deploys re-ingesting the same recent-window speeches
    under a new hash seed each time.
    """
    return hashlib.sha256(text.encode()).hexdigest()[:8]


_NAME_SUFFIXES = frozenset({"JR", "SR", "II", "III", "IV"})


def _surname_keys(name: str) -> set[str]:
    """The ways the Record may print a member's surname: the last word, and
    the last two or three for a surname of several words ("VAN DER BERG",
    "VAN WEST", "DE LA PAZ"),
    accents dropped ("LUJAN") and suffixes ignored ("Robert P., Jr. Casey")."""
    words = [w for w in strip_accents(name).upper().replace(",", " ").replace(".", " ").split()
             if w not in _NAME_SUFFIXES]
    if not words:
        return set()
    return {words[-1], " ".join(words[-2:]), " ".join(words[-3:])}


class _SpeakerLookup:
    """A Record speaker ("SCOTT", "SCOTT of Florida") -> member id, or None.

    A surname is linked only when it names exactly one member: sitting
    members first, then anyone still on file. It used to be a dict of last
    name -> id built over every row, so of two members sharing a surname
    the later row won, a departed member could take a sitting one's
    speeches, and a "Jr." or a two-word surname never matched at all.
    """

    def __init__(self, rows):
        self._current: dict[tuple[str, str | None], set[str]] = {}
        self._anyone: dict[tuple[str, str | None], set[str]] = {}
        for member_id, name, state, is_current in rows:
            for key in _surname_keys(name or ""):
                for index in ((key, None), (key, state)):
                    self._anyone.setdefault(index, set()).add(member_id)
                    if is_current:
                        self._current.setdefault(index, set()).add(member_id)

    def get(self, speaker: str) -> str | None:
        surname, _, state_name = speaker.partition(" of ")
        state = STATE_NAME_TO_CODE.get(state_name.strip()) if state_name else None
        if state_name and state is None:
            return None
        key = (strip_accents(surname).upper().strip(), state)
        for index in (self._current, self._anyone):
            ids = index.get(key)
            if ids:
                return next(iter(ids)) if len(ids) == 1 else None
        return None


def _senator_lookup(db: Session) -> _SpeakerLookup:
    return _SpeakerLookup(db.query(Senator.id, Senator.name, Senator.state, Senator.is_current).all())


def _rep_lookup(db: Session) -> _SpeakerLookup:
    return _SpeakerLookup(
        db.query(Representative.id, Representative.name, Representative.state, Representative.is_current).all()
    )


def _speaker_surname(speaker: str) -> str:
    """"SCOTT of Florida" -> "Scott", for the document's politician name."""
    return speaker.partition(" of ")[0].title()


def _justice_lookup(db: Session) -> dict[str, str]:
    """Build a map of UPPERCASE last name -> justice ID for linking."""
    lookup: dict[str, str] = {}
    for j in db.query(Justice.id, Justice.last_name).filter(Justice.is_active == True).all():  # noqa: E712
        # The stored surname: a name's last word is "Jr." for two justices.
        if j.last_name:
            lookup[j.last_name.upper()] = j.id
    return lookup


def _president_id_for(db: Session, name: str, on_date: str) -> str | None:
    """The presidency a document belongs to: the president whose term holds
    its date, among those whose surname the Federal Register's name for the
    signer contains. A name table mapped every "trump" to the second term,
    and a document from the first would have been credited to it."""
    words = set((name or "").lower().replace(".", " ").split())
    for p in db.query(President).all():
        names = p.name.lower().replace(".", " ").split()
        in_term = p.term_start <= on_date and (p.term_end is None or on_date <= p.term_end)
        if in_term and any(w in words for w in names[1:]):
            return p.id
    return None


# How far back stored Federal Register documents are re-read for what the
# Register changes after publication (a comment period extended, reopened
# or set late; a placeholder title replaced): a 60-day comment period and
# a 30-day extension. Every stale value found on 2026-10-09 (41 of 4,251
# documents checked) was on a document inside it.
FR_REFRESH_DAYS = 90
# Older rulemaking documents whose issuing agency hasn't been read yet
# (stored before explore_documents.agency_slug), read by the same refresh a
# batch a night: about 9,400 in 2026-10, so a week of nights at this size,
# 100 requests each.
AGENCY_BACKFILL_PER_RUN = 2000


async def _refresh_federal_register(db: Session, client: httpx.AsyncClient) -> dict[str, int]:
    """Bring stored Federal Register documents up to the Register: those
    from the last FR_REFRESH_DAYS, and any whose comment period is still
    open. Ingest reads only the newest pages and stores a document once, so
    a comment period changed after its first night stayed as first read, and
    a document listed under a provisional number kept that number after the
    Register re-issued it under its own (a second copy, a dead link). A
    number the Register says it has no document for is removed; nothing is
    touched when it can't be asked."""
    today = utcnow().date()
    recent = or_(ExploreDocument.date >= (today - timedelta(days=FR_REFRESH_DAYS)).isoformat(),
                 sa_func.coalesce(ExploreDocument.comments_close_on, "") >= today.isoformat())
    rows = db.query(ExploreDocument).filter(ExploreDocument.source == "Federal Register", recent).all()
    rows += db.query(ExploreDocument).filter(
        ExploreDocument.chamber == "Regulatory", ExploreDocument.agency_slug.is_(None), ~recent,
    ).order_by(ExploreDocument.date.desc()).limit(AGENCY_BACKFILL_PER_RUN).all()
    by_number = {
        r.external_id.removeprefix("fr-reg-") if r.external_id.startswith("fr-reg-")
        else r.external_id.removeprefix("fr-"): r
        for r in rows
    }
    got = await fetch_fr_metadata(client, list(by_number))
    if got is None:
        return {"updated": 0, "removed": 0}
    found, missing = got
    updated = removed = 0
    for number, row in by_number.items():
        if number in missing:
            db.delete(row)
            removed += 1
            continue
        doc = found.get(number)
        if doc is None:
            continue
        title = doc.get("title") or row.title
        if row.doc_type == "Executive Order" and doc.get("executive_order_number"):
            title = f"EO {doc['executive_order_number']}: {title}"
        fresh = {"title": title}
        if row.chamber == "Regulatory":
            fresh.update(
                date=doc.get("publication_date") or row.date,
                comments_close_on=doc.get("comments_close_on") or None,
                # The Register drops a document's comment link once its
                # period closes (787 of 5,460 on 2026-10-09); the stored
                # link still names the docket, so only a new one replaces it.
                comment_url=doc.get("comment_url") or row.comment_url,
            )
            if "agencies" in doc:
                fresh["agency_name"], fresh["agency_slug"] = issuing_agency(doc["agencies"] or [])
        else:
            fresh["date"] = doc.get("signing_date") or doc.get("publication_date") or row.date
        changed = {k: v for k, v in fresh.items() if getattr(row, k) != v}
        for k, v in changed.items():
            setattr(row, k, v)
        updated += bool(changed)
    db.commit()
    return {"updated": updated, "removed": removed}


def _drop_overlapping_granule_copies(db: Session) -> int:
    """Remove a floor speech stored twice from one day's Record: GovInfo's
    granules overlap, a section's heading granule ("STATEMENTS ON INTRODUCED
    BILLS AND JOINT RESOLUTIONS") also holding the statement the next
    granule holds under its own title. The two copies share the speaker and
    text, so their external ids end in the same hash; the later granule in
    the Record (the higher id: a day is stored in Record order) is the
    statement's own and is kept. Returns how many were removed (5 pairs of
    1,080 speeches, 2026-10-09)."""
    rows = db.query(ExploreDocument.id, ExploreDocument.external_id, ExploreDocument.date).filter(
        ExploreDocument.external_id.like(f"{_SPEECH_ID_PREFIX}%")
    ).all()
    newest: dict[tuple[str, str], int] = {}
    for row_id, ext, day in rows:
        key = (day, ext.rsplit("-", 1)[-1])
        newest[key] = max(newest.get(key, row_id), row_id)
    drop = [row_id for row_id, ext, day in rows if newest[(day, ext.rsplit("-", 1)[-1])] != row_id]
    if drop:
        db.query(ExploreDocument).filter(ExploreDocument.id.in_(drop)).delete(synchronize_session=False)
        db.commit()
    return len(drop)


async def _backfill_presidential_bodies(db: Session) -> list[int]:
    """Fetch body text for presidential documents that have empty body/summary.

    Returns the ids of documents whose body changed, for the log. The embed
    step finds them by their text hash, not by this list."""
    docs = (
        db.query(ExploreDocument)
        .filter(
            ExploreDocument.doc_type.in_(["Executive Order", "Proclamation", "Presidential Memorandum"]),
            ExploreDocument.body == "",
        )
        .all()
    )
    if not docs:
        return []

    logger.info("Backfilling body content for %d presidential documents...", len(docs))

    BATCH = 5
    filled: list[int] = []
    async with make_async_client() as backfill_client:
        for i in range(0, len(docs), BATCH):
            batch = docs[i : i + BATCH]
            urls = []
            for d in batch:
                doc_num = (d.external_id or "").removeprefix("fr-")
                html_url = ""
                if doc_num and d.url:
                    m = re.search(r"/documents/(\d{4}/\d{2}/\d{2})/", d.url)
                    if m:
                        html_url = (
                            f"https://www.federalregister.gov/documents/full_text/html/"
                            f"{m.group(1)}/{doc_num}.html"
                        )
                urls.append(html_url)

            bodies = await asyncio.gather(
                *[_fetch_body_text(backfill_client, u) for u in urls]
            )

            for d, body_text in zip(batch, bodies):
                # Same change-detection rule as the rulemaking backfill
                # below: a re-fetch that returns the text already stored
                # is not a refresh, and must not force a re-embed.
                if body_text and body_text != d.body:
                    d.body = body_text
                    if not d.summary:
                        d.summary = body_text[:500]
                    filled.append(d.id)

    if filled:
        db.commit()
        logger.info("Backfilled body content for %d presidential documents", len(filled))
    return filled


# Stored documents cleaned of the Register's page markers per run
# (fr_rulemaking.UNPRINTED_XPATH): each changed body is embedded again, and
# 500 average-length rulemaking bodies are about 5 million characters, some
# ten minutes of the Pi's embedding. 7,571 bodies had markers (2026-10-11),
# so the stored text is clean in about sixteen runs; new documents arrive
# without them.
PAGE_MARKER_CLEANUP_PER_RUN = 500
_PAGE_MARKER_LIKE = "%( printed page %"
_BLANK_LINES = re.compile(r"\n[ \t]*(?:\n[ \t]*){2,}")


def _without_page_markers(text: str | None) -> str:
    return _BLANK_LINES.sub("\n\n", PAGE_MARKER_RE.sub("", text or "")).strip()


def _strip_page_markers(db: Session, limit: int = PAGE_MARKER_CLEANUP_PER_RUN) -> list[int]:
    """Clean up to `limit` stored documents of the page markers read into
    them before the fetchers dropped them, presidential documents first
    (a marker began their summaries), then newest first. Returns the ids
    changed; the embed step finds them by their text hash."""
    docs = (
        db.query(ExploreDocument)
        .filter(or_(ExploreDocument.body.like(_PAGE_MARKER_LIKE), ExploreDocument.summary.like(_PAGE_MARKER_LIKE)))
        .order_by((ExploreDocument.chamber == "Executive").desc(), ExploreDocument.date.desc())
        .limit(limit)
        .all()
    )
    for d in docs:
        d.body = _without_page_markers(d.body)
        d.summary = _without_page_markers(d.summary)
    if docs:
        db.commit()
    return [d.id for d in docs]


async def _backfill_rulemaking_bodies(db: Session) -> list[int]:
    """Fetch full body text for rulemaking docs that only have the abstract.

    Returns the ids of documents whose body changed, for the log, as
    _backfill_presidential_bodies."""
    docs = (
        db.query(ExploreDocument)
        .filter(
            ExploreDocument.chamber == "Regulatory",
            ExploreDocument.url.isnot(None),
            # Never successfully fetched. Without this the selection below
            # is non-convergent: it matches on body shape, which a
            # genuinely short but complete document keeps matching after
            # every fetch, so the same 476 documents were re-downloaded
            # nightly forever. See ExploreDocument.body_fetched_at.
            ExploreDocument.body_fetched_at.is_(None),
            or_(
                sa_func.length(ExploreDocument.body) < 2000,
                ExploreDocument.body.like("Document Headings%"),
            ),
        )
        .all()
    )
    if not docs:
        return []

    logger.info("Backfilling body content for %d rulemaking documents...", len(docs))

    BATCH = 8
    filled: list[int] = []
    fetched = 0
    async with make_async_client() as backfill_client:
        for i in range(0, len(docs), BATCH):
            batch = docs[i : i + BATCH]
            body_html_urls = []
            for d in batch:
                doc_num = (d.external_id or "").removeprefix("fr-reg-")
                html_url = ""
                if doc_num and d.url:
                    m = re.search(r"/documents/(\d{4}/\d{2}/\d{2})/", d.url)
                    if m:
                        html_url = (
                            f"https://www.federalregister.gov/documents/full_text/html/"
                            f"{m.group(1)}/{doc_num}.html"
                        )
                body_html_urls.append(html_url)

            bodies = await asyncio.gather(
                *[_fetch_rulemaking_body_text(backfill_client, u)
                  for u in body_html_urls]
            )

            for d, body_text in zip(batch, bodies):
                # Only a body that actually CHANGED counts as refreshed.
                # The query above selects on `length(body) < 2000`, and a
                # short Federal Register notice whose real full text is
                # genuinely under that never stops matching it: 469 real
                # documents did on 2026-09-20, every one already complete
                # (longest body: 1,999 characters). Appending regardless
                # of change meant all 468 that fetched cleanly were
                # reported as refreshed every night, and step 7 re-chunked
                # and re-embedded each one into identical vectors -- a
                # permanent, growing nightly cost for zero new
                # information.
                if not body_text:
                    continue  # leave body_fetched_at NULL so this retries
                fetched += 1
                d.body_fetched_at = utcnow().replace(tzinfo=UTC)
                if body_text != d.body:
                    d.body = body_text
                    filled.append(d.id)

            await asyncio.sleep(0.3)

    # Commits on `fetched`, not on `filled`: the whole point of the marks
    # is the run where nothing changed, and committing only on a change
    # would throw them away and re-fetch the same documents tomorrow.
    if fetched:
        db.commit()
        logger.info(
            "Backfilled %d rulemaking documents (%d bodies changed)",
            fetched, len(filled),
        )
    return filled


# Floor speeches, stored per day of the Record: read for the whole sitting
# Congress (AGENTS.md §6), and kept after it (_purge_old_format_speeches). Bump SPEECH_FORMAT when what a day becomes
# changes (the parse, the floor-business test, titles, the external_id):
# every day is then read again, SPEECH_DAYS_PER_RUN a run, and each day's
# documents are replaced as it is read — the old ones stay searchable
# until then.
SPEECH_FORMAT = "v1"
_SPEECH_TYPES = {"Senate": "Senate Floor Speech", "House": "House Floor Speech"}
# How long a day stays recorded as read: past the Congress, since the
# Record of a day does not change once published.
_DAY_READ_TTL_HOURS = 24 * 365 * 3
_SPEECH_ID_PREFIX = f"crec-{SPEECH_FORMAT}-"

# Days of the Record read per run, newest unread first: new issues, then
# the back-fill toward the start of the Congress. Each costs, for a full
# session day (measured over 14 days of the Record, 2026-03 to 2026-09):
# about 73 GovInfo requests at GOVINFO_RPS = 1, so ~75 s waiting on the
# rate limiter (the event loop free throughout); ~1,270 paragraphs through
# the floor-business test (436/s on a desktop CPU, so ~32 s on the Pi,
# which embedded at 8 windows/s against the desktop's 86 — run 2026-09-20)
# in a worker thread; and ~286,000 characters of speech for the embed
# step, ~320 windows or ~40 s on the Pi, also in a worker thread. About
# 2.5 minutes a day, so 15 days add at most ~36 minutes to the nightly
# Supplementary run (8-hour overrun budget); pro forma days cost a few
# requests. The 119th Congress had 372 issues on 2026-10-08 (GovInfo's
# CREC sitemaps), so a full back-fill, or a SPEECH_FORMAT re-read, takes
# about 25 nights. The work on the event loop itself is parsing a
# granule's text (~2 ms) and one commit a day.
SPEECH_DAYS_PER_RUN = 15


def _day_read_key(package_id: str) -> str:
    return f"crec-speeches-{SPEECH_FORMAT}-{package_id}"


def _read_frontier(packages: list[str], read: set[str]) -> str | None:
    """The cursor: the oldest date down to which every issue, from the
    newest, has been read in this format — the Congress's first day once
    all have; None when the newest has not been. A day that failed holds
    it until a later run reads that day."""
    frontier = None
    for package_id in packages:  # newest first
        if package_id not in read:
            return frontier
        frontier = package_id.removeprefix("CREC-")
    return congress_start(settings.CURRENT_CONGRESS).isoformat()


def _purge_old_format_speeches(db: Session, frontier: str | None) -> int:
    """Delete floor speeches in an older format dated on or after the read
    frontier.

    Speeches of past Congresses are kept, never purged: each has a
    permanent address that citations and shared links point at (services/
    explore_keys.py), and a past Congress's Record does not change. Until
    2026-10 every speech outside the sitting Congress was deleted, all of
    them (9,131) at each January 3 rollover. Keeping them costs about 120 MB
    a Congress on the Pi (2026-10-16: speech rows ~33 MB of
    explore_documents, their share of explore_fts ~13 MB and of vectors.db
    ~75 MB, for 19 months of the 119th). Only the sitting Congress is read
    (fetch_crec_packages), so nothing older arrives.

    An older format's speech — before SPEECH_FORMAT, "senate-floor-"/
    "house-floor-" ids, each turn cut to 400/500 characters and titled
    after its whole Record section — goes when its day is read again (the
    day's documents are replaced). What this sweeps is what is left past
    the frontier, where every issue has been read: rows on a date with no
    issue. Nothing older than the frontier is touched, so search has no
    gap while the back-fill runs, and a past Congress keeps the format it
    was read in.
    """
    if frontier is None:
        return 0
    rows = (
        db.query(ExploreDocument.id, ExploreDocument.date, ExploreDocument.external_id)
        .filter(ExploreDocument.doc_type.in_(_SPEECH_TYPES.values()), ExploreDocument.date >= frontier)
        .all()
    )
    doomed = [r.id for r in rows if not (r.external_id or "").startswith(_SPEECH_ID_PREFIX)]
    for i in range(0, len(doomed), 500):
        (db.query(ExploreDocument)
           .filter(ExploreDocument.id.in_(doomed[i:i + 500]))
           .delete(synchronize_session=False))
    db.commit()
    if doomed:
        logger.info("Purged %d floor speeches in an old format past the read frontier", len(doomed))
    return len(doomed)


def _speech_documents(chamber: str, speeches: list[dict], lookup: "_SpeakerLookup") -> list[ExploreDocument]:
    return [
        ExploreDocument(
            doc_type=_SPEECH_TYPES[chamber],
            source="Congressional Record (GovInfo)",
            title=s["title"],
            summary=s["text"][:300],
            body=s["text"],
            date=s["date"],
            url=s["url"],
            politician_name=_speaker_surname(s["speaker"]),
            politician_id=lookup.get(s["speaker"]),
            chamber=chamber,
            external_id=f"{_SPEECH_ID_PREFIX}{s['granule_id']}-{_stable_hash(s['speaker'] + chr(10) + s['text'])}",
        )
        for s in speeches
    ]


async def _ingest_floor_speeches(db: Session, client: httpx.AsyncClient) -> dict[str, int]:
    """Store the sitting Congress's floor speeches, up to
    SPEECH_DAYS_PER_RUN days of the Record a run, newest unread first;
    returns how many were added per chamber.

    A day is read whole (every granule in which the Record lists a member
    speaking), its turns sorted into speeches and floor business
    (analyze/floor_speech.py), and its stored speeches — any format —
    replaced by what it holds now; then it is recorded as read and not
    fetched again. A day that could not be fetched whole is left
    unrecorded: it holds the read frontier (_read_frontier) and is tried
    next run, never taken as a day with no speeches.
    """
    added = {chamber: 0 for chamber in CHAMBERS}
    packages = await fetch_crec_packages(client)
    if packages is None:
        logger.warning("Congressional Record index unavailable — floor speeches not updated this run")
        return added
    read = {p for p in packages
            if api_cache_get(db, "govinfo", _day_read_key(p), max_age_hours=_DAY_READ_TTL_HOURS)}
    lookups = {"Senate": _senator_lookup(db), "House": _rep_lookup(db)}
    failed: list[str] = []
    for package_id in [p for p in packages if p not in read][:SPEECH_DAYS_PER_RUN]:
        day = await fetch_day_speeches(client, package_id)
        if day is None:
            failed.append(package_id)
            continue
        stored = {
            r.external_id: r.id for r in db.query(ExploreDocument.id, ExploreDocument.external_id).filter(
                ExploreDocument.doc_type.in_(_SPEECH_TYPES.values()),
                ExploreDocument.date == package_id.removeprefix("CREC-"))
        }
        new: list[ExploreDocument] = []
        seen: set[str] = set()
        for chamber, turns in day.items():
            # CPU: an embedding per paragraph. Off the event loop.
            flags = await asyncio.to_thread(speech_flags, [t["text"] for t in turns])
            for doc in _speech_documents(chamber, titled_speeches(turns, flags), lookups[chamber]):
                if doc.external_id in seen:
                    continue
                seen.add(doc.external_id)
                if doc.external_id not in stored:
                    new.append(doc)
                    added[chamber] += 1
        stale = [i for ext, i in stored.items() if ext not in seen]  # held before, gone now
        if stale:
            db.query(ExploreDocument).filter(ExploreDocument.id.in_(stale)).delete(synchronize_session=False)
        db.add_all(new)
        api_cache_set(db, "govinfo", _day_read_key(package_id), True,
                      normal_ttl_hours=_DAY_READ_TTL_HOURS, commit=False)
        db.commit()
        read.add(package_id)
    dropped = _drop_overlapping_granule_copies(db)
    if dropped:
        logger.info("Congressional Record: removed %d speeches stored twice from overlapping granules", dropped)
    frontier = _read_frontier(packages, read)
    _purge_old_format_speeches(db, frontier)
    logger.info("Congressional Record: %d of %d days read in format %s, frontier %s",
                len(read), len(packages), SPEECH_FORMAT, frontier or "none yet")
    if failed:
        logger.warning("Congressional Record: %d days could not be read whole (%s) — retried next run",
                       len(failed), ", ".join(failed))
    return added


async def _embed_step(db: Session) -> int:
    """Step 7: bring the vector index up to the corpus; returns how many
    documents were embedded.

    An index that isn't a complete build by this model (a rebuild that
    failed or was cut off, a model or layout change) is rebuilt whole, here
    and under this run's lease, rather than topped up: an incremental pass
    can't make it whole, and calibration measures it. Otherwise only
    documents missing from it, or whose text has changed since their vectors
    were written (a body backfilled, a re-ingest — explore_text_hash, which
    every embed records with the vectors), are encoded: re-encoding the
    whole corpus every night is what made the old 72h skip gate look
    necessary.

    A look or a rebuild that only meets a lock skips the step: the index may
    well be whole (no reason to drop it) and may not be (a top-up beside a
    rebuild would insert chunks twice). Nothing is lost by skipping: what
    is missing or changed still reads so to the next run.
    """
    from app.ops_alerts import resolve_ops_alert

    whole = await _index_is_whole_or_none()
    outcome = "skipped"  # or "failed", "rebuilt", "topped up", "whole, top-up skipped"
    embedded = 0
    if whole is False:
        logger.info("Explore pipeline: vector index incomplete — rebuilding it whole...")
        try:
            # Waiting out one already running (a start's): embedding beside
            # it would insert every missing document's chunks twice.
            rebuilt = await asyncio.to_thread(rebuild_explore_index, SessionLocal, wait=True, if_incomplete=True)
        except Exception as exc:
            # A lock before the swap touched nothing: skipped. After it
            # (RebuildFailed, whatever the cause) the index is gone: failed.
            if is_busy_error(exc):
                logger.warning("Explore pipeline: vector index busy — rebuild left to the next run (%s)", exc)
            else:
                logger.exception("Explore pipeline: vector index rebuild failed")
                outcome = "failed"
                await asyncio.to_thread(alert_rebuild_failed, "Explore run", exc)
        else:
            if rebuilt is not None:
                outcome, embedded = "rebuilt", rebuilt
            else:
                # A start's rebuild finished it while this waited: topped up
                # below. That rebuild reads documents by id without this
                # run's lease, so one this run deleted meanwhile may have
                # been embedded after the purge above.
                await asyncio.to_thread(_purge_orphaned_vectors, db)
                whole = True
    if whole is True:
        try:
            embedded = await _top_up(db)
            outcome = "topped up"
        except Exception as exc:
            # Each document is left as it was or as it now is (a batch of
            # whole documents per transaction): what wasn't reached still
            # reads as missing or changed. A lock skips the step; anything
            # else fails the run as it always has.
            if not is_busy_error(exc):
                raise
            logger.warning("Explore pipeline: vector index busy — top-up left to the next run (%s)", exc)
            outcome = "whole, top-up skipped"  # whole all the same: its alert ends

    if outcome == "skipped":
        logger.warning("Explore pipeline: vector index busy — embed step skipped this run")
    elif outcome != "failed":
        # Whole now, by this run or a start's: a failed rebuild's alert ends.
        await asyncio.to_thread(resolve_ops_alert, "explore-index-rebuild")
    return embedded


def _top_up_plan(db: Session) -> tuple[list[tuple[dict, str, str | None]], list[tuple[dict, str, str]]]:
    """(the documents to embed, the documents to relabel), each with the
    hash it is written with and the one the index held when this read it:
    to embed, those the index has no record of and those whose text changed
    since their vectors were written; to relabel, those whose metadata
    alone changed (search filters on it: written in place, not
    re-encoded). Read outside the rebuild lock, on a session of its own
    (the run's is left as it was), a batch of rows at a time: bodies are
    long, and most documents are current. An unreadable index raises (a
    lock is a skip): read as empty, it would re-encode the whole corpus."""
    from app.database import own_session

    held = get_embedded_hashes()
    embed: list[tuple[dict, str, str | None]] = []
    relabel: list[tuple[dict, str, str]] = []
    with own_session(db) as scan:
        after = 0
        while True:
            docs = (
                scan.query(ExploreDocument).filter(ExploreDocument.id > after)
                .order_by(ExploreDocument.id).limit(500).all()
            )
            if not docs:
                return embed, relabel
            for d in docs:
                doc = explore_embed_dict(d)
                text = explore_text_hash(doc)
                was_text, was_meta = held.get(d.id, (None, None))
                # Every embed records its document's hashes with its vectors
                # (a document with no text too), so none recorded means
                # never embedded, and a different one means changed since.
                if was_text != text:
                    embed.append((doc, text, was_text))
                elif was_meta != (meta := explore_meta_hash(doc)):
                    # Its id and metadata only: the body isn't written, and
                    # is let go of with the batch.
                    relabel.append(({f: doc[f] for f in ("id", *_META_FIELDS)}, meta, was_meta))
            after = docs[-1].id
            scan.expunge_all()  # the bodies read, let go of


def _still_wanted(plan: list[tuple[dict, str, str | None]], held: dict[int, tuple[str, str]]) -> list[dict]:
    """The embed plan re-checked under the rebuild lock, against the index
    alone (no bodies read or hashed again): only documents the index holds
    as this plan found them. One written since — by a rebuild this waited
    out — was written from the database at least as late as this plan
    read it: not embedded twice, nor put back to the plan's older text.
    `held`: get_embedded_hashes() as read under the lock."""
    return [
        {**doc, "_text_hash": current}
        for doc, current, was in plan
        if held.get(doc["id"], (None, None))[0] == was
    ]


def _still_to_relabel(plan: list[tuple[dict, str, str]], held: dict[int, tuple[str, str]]) -> list[dict]:
    """The relabel plan re-checked the same way: documents whose recorded
    metadata is still what this plan found. The same read serves both: the
    embed between them writes only its own documents, none of these."""
    return [doc for doc, _meta, was in plan if held.get(doc["id"], (None, None))[1] == was]


async def _top_up(db: Session) -> int:
    logger.info("Explore pipeline: embedding documents into vector store...")
    plan, relabel = await asyncio.to_thread(_top_up_plan, db)
    # Off the event loop: encoding is pure CPU inside sentence-transformers
    # and ran for 23 MINUTES in one call against the real corpus (1,557
    # documents / 11,022 chunks, measured on the Pi 2026-09-20). Awaiting it
    # inline froze the whole FastAPI process, so /api/health stopped
    # answering, Swarm's healthcheck (every 30s, 5s timeout, 3 retries -- so
    # ~90s of unresponsiveness is fatal) failed, and the container was
    # SIGKILLed mid-run (exit 137, "unhealthy container") -- which is what
    # actually broke every nightly run from 2026-09-02 onward. The killed
    # process left its run row stuck "active", so the 12h "hang" in the
    # admin view was the NEXT night's staleness sweep, not real running
    # time; House/Stock/Election never ran again because they are chained
    # behind this phase. Same asyncio.to_thread treatment
    # donor_classifier_ai.py and api/explore.py already give their own
    # CPU-bound calls. Under the rebuild lock (top_up_explore_index): a
    # start's rebuild waits for it rather than embed beside it.
    held: dict[int, tuple[str, str]] = {}

    def to_embed() -> list[dict]:
        held.update(get_embedded_hashes())  # under the lock, read once
        return _still_wanted(plan, held)

    return await asyncio.to_thread(top_up_explore_index, to_embed, lambda: _still_to_relabel(relabel, held))


async def _index_is_whole_or_none() -> bool | None:
    """Whether the vector index is a complete build: False when it can't be
    read (a rebuild recreates it), None when it is only locked — after
    waiting out any rebuild in this process and looking once more."""
    for attempt in (1, 2):
        try:
            return await asyncio.to_thread(index_is_whole)
        except Exception as error:
            if not is_busy_error(error):
                logger.exception("Explore pipeline: could not read the vector index — rebuilding it")
                return False
            if attempt == 1:
                await asyncio.to_thread(wait_for_rebuild)
    return None


def _purge_orphaned_vectors(db: Session) -> int:
    """Drop vectors whose ExploreDocument no longer exists.

    Semantic search answers out of vec_explore's own columns without
    joining back to explore_documents, so an orphaned vector is not
    inert — it keeps being returned as a search hit. Nothing swept these
    before: embed_explore_documents only clears vectors for documents it
    is about to re-embed, which by definition still exist.
    """
    try:
        # Chunks and text-hash rows both (get_embedded_explore_ids): a
        # document with no text has only its hash row.
        embedded = get_embedded_explore_ids()
    except Exception:
        logger.warning("Could not read the vector index — skipping orphan sweep")
        return 0
    from app.database import own_session

    # On a session of its own: this runs on a worker thread, and the run's
    # session is closed under it if the run is cancelled meanwhile.
    with own_session(db) as own:
        live = {row[0] for row in own.query(ExploreDocument.id).all()}
    orphans = embedded - live
    if not orphans:
        return 0
    try:
        removed = delete_explore_vectors(orphans)
    except Exception as exc:
        # A lock is a skip, as it is for the rest of the embed step: the
        # delete rolled back, and the orphans read the same next run.
        if not is_busy_error(exc):
            raise
        logger.warning("Vector index busy — orphan sweep left to the next run (%s)", exc)
        return 0
    logger.info(
        "Purged %d orphaned vector chunks for %d deleted documents",
        removed, len(orphans),
    )
    return removed


async def _ingest_presidential_actions(db: Session, client: httpx.AsyncClient) -> int:
    """The president's newest Federal Register documents not stored yet,
    credited to the presidency whose term holds each. Returns how many were
    added: 0 when it fails, since nothing is then kept."""
    added = 0
    logger.info("Explore pipeline: fetching presidential actions...")
    try:
        actions = await fetch_recent_presidential_actions(client, pages=5)
        for action in actions:
            ext_id = action["external_id"]

            exists = db.query(ExploreDocument.id).filter(
                ExploreDocument.external_id == ext_id
            ).first()
            if exists:
                continue

            president_id = _president_id_for(db, action.get("politician_name", ""), action["date"])

            db.add(ExploreDocument(
                doc_type=action["doc_type"],
                source="Federal Register",
                title=action["title"],
                summary=action["summary"],
                body=action.get("body", ""),
                date=action["date"],
                url=action.get("url"),
                politician_name=action.get("politician_name"),
                politician_id=president_id,
                chamber="Executive",
                external_id=ext_id,
                identifiers=json.dumps(action.get("identifiers") or []),
            ))
            added += 1

        db.commit()
        logger.info("Explore pipeline: ingested %d presidential actions", added)
    except Exception as e:
        logger.warning("Presidential actions fetch failed: %s", e)
        db.rollback()
        return 0  # rolled back: nothing it counted was kept
    return added


async def _ingest_scotus_cases(db: Session, client: httpx.AsyncClient) -> int:
    """The Court's new cases, each linked to its authoring justice, and a
    stored case updated when its opinion is posted. Returns how many were
    added: 0 when it fails, since nothing is then kept."""
    added = 0
    logger.info("Explore pipeline: fetching Supreme Court opinions...")
    justice_map = _justice_lookup(db)
    sitting = [(j.name, j.last_name) for j in db.query(Justice).filter(Justice.is_active == True)]  # noqa: E712
    try:
        scotus_cases = await fetch_scotus_cases(client, justices=sitting)
        for case in scotus_cases:
            ext_id = case["external_id"]

            # Link to the authoring justice when politician_name is set
            author_name = case.get("politician_name") or ""
            author_last = next((last for name, last in sitting if name == author_name), "")
            justice_id = justice_map.get((author_last or "").upper())

            stored = db.query(ExploreDocument).filter(
                # Whichever way its docket was written when it was stored:
                # "25A312" on the Court's list, "25a312" on Oyez.
                ExploreDocument.doc_type == case["doc_type"],
                sa_func.lower(ExploreDocument.external_id) == ext_id.lower(),
            ).first()
            if stored is not None:
                # The Court posts an opinion after the case is first
                # stored: the link, author and holding follow it.
                # So does what Oyez writes about a case first stored from the
                # Court's list alone.
                if case.get("url") and (case["url"] != stored.url
                                        or len(case.get("body", "")) > len(stored.body or "")):
                    stored.url, stored.summary, stored.body = case["url"], case["summary"], case.get("body", "")
                    stored.politician_name, stored.politician_id = author_name or None, justice_id
                if case.get("date") and case["date"] != stored.date:
                    stored.date = case["date"]
                if case.get("identifiers"):
                    stored.identifiers = json.dumps(case["identifiers"])
                continue

            db.add(ExploreDocument(
                doc_type=case["doc_type"],
                source="Supreme Court (supremecourt.gov)",
                title=case["title"],
                summary=case["summary"],
                body=case.get("body", ""),
                date=case["date"],
                url=case.get("url"),
                politician_name=author_name or None,
                politician_id=justice_id,
                chamber="Judicial",
                external_id=ext_id,
                identifiers=json.dumps(case.get("identifiers") or []),
            ))
            added += 1

        db.commit()
        logger.info("Explore pipeline: ingested %d Supreme Court opinions", added)
    except Exception as e:
        logger.warning("Supreme Court fetch failed: %s", e)
        db.rollback()
        return 0  # rolled back: nothing it counted was kept
    return added


async def _ingest_rulemaking(db: Session, client: httpx.AsyncClient) -> int:
    """The Federal Register's new rulemaking documents. Returns how many were
    added: 0 when it fails, since nothing is then kept."""
    added = 0
    logger.info("Explore pipeline: fetching Federal Register rulemaking...")
    try:
        fr_docs = await fetch_fr_rulemaking(client, pages=5)
        for fr_doc in fr_docs:
            ext_id = fr_doc["external_id"]

            exists = db.query(ExploreDocument.id).filter(
                ExploreDocument.external_id == ext_id
            ).first()
            if exists:
                continue

            db.add(ExploreDocument(
                doc_type=fr_doc["doc_type"],
                source="Federal Register",
                title=fr_doc["title"],
                summary=fr_doc["summary"],
                body=fr_doc.get("body", ""),
                date=fr_doc["date"],
                url=fr_doc.get("url"),
                politician_name=None,
                politician_id=None,
                chamber="Regulatory",
                agency_name=fr_doc.get("agency_name"),
                agency_slug=fr_doc.get("agency_slug"),
                comment_url=fr_doc.get("comment_url"),
                comments_close_on=fr_doc.get("comments_close_on"),
                external_id=ext_id,
                identifiers=json.dumps(fr_doc.get("identifiers") or []),
            ))
            added += 1

        db.commit()
        logger.info("Explore pipeline: ingested %d Federal Register rulemaking docs", added)
    except Exception as e:
        logger.warning("Federal Register rulemaking fetch failed: %s", e)
        db.rollback()
        return 0  # rolled back: nothing it counted was kept
    return added


async def run_explore_pipeline() -> dict:
    """Run the full explore document ingestion pipeline.

    Returns dict with counts of documents ingested per source.
    """
    start = time.time()
    db: Session = SessionLocal()

    # No same-version skip here anymore: the old seed_version gate rode on
    # ApiCache's 72h TTL, so the "nightly" supplementary run actually
    # ingested at most once every 3 days — no new executive orders, rules,
    # or floor speeches on the other two nights — while reporting the skip
    # as success. Bootstrap-on-restart is already guarded by main.py's own
    # emptiness check, ingestion is incremental (external_id dedupe + each
    # fetcher's own ApiCache), and the embed step below only encodes new or
    # refreshed documents, so running every night is cheap.
    try:
        stats = {"senate_floor": 0, "house_floor": 0, "presidential": 0, "scotus": 0, "fr_rulemaking": 0}

        async with make_async_client() as client:
            # --- 1-2. Senate and House floor speeches ---
            logger.info("Explore pipeline: fetching floor speeches...")
            try:
                floor = await _ingest_floor_speeches(db, client)
                stats["senate_floor"], stats["house_floor"] = floor["Senate"], floor["House"]
                logger.info("Explore pipeline: ingested %d Senate and %d House floor speeches",
                            floor["Senate"], floor["House"])
            except Exception as e:
                logger.warning("Floor speech ingest failed: %s", e)
                db.rollback()
            # --- 3-5. Presidential actions, Supreme Court cases, rulemaking ---
            stats["presidential"] = await _ingest_presidential_actions(db, client)
            stats["scotus"] = await _ingest_scotus_cases(db, client)
            stats["fr_rulemaking"] = await _ingest_rulemaking(db, client)

            # --- 5b. Stored Federal Register documents, as the Register has them now ---
            try:
                refreshed = await _refresh_federal_register(db, client)
                logger.info("Explore pipeline: Federal Register refresh updated %d, removed %d",
                            refreshed["updated"], refreshed["removed"])
            except Exception as e:
                logger.warning("Federal Register refresh failed: %s", e)
                db.rollback()

        # --- 6. Backfill docs missing body content ---
        # Their vectors are re-embedded in step 7, whose text hashes show
        # the change.
        backfilled = await _backfill_presidential_bodies(db)
        backfilled += await _backfill_rulemaking_bodies(db)
        backfilled += _strip_page_markers(db)
        if backfilled:
            logger.info("Explore pipeline: backfilled %d document bodies", len(backfilled))

        # --- 7. Embed new/refreshed documents into the vector index ---
        # The orphan sweep goes first: it drops the vectors of documents
        # deleted above (floor speeches out of scope or superseded).
        # Off the loop, which serves summary streams and the admin status
        # check-and-deploy polls: it scans every chunk's document id.
        await asyncio.to_thread(_purge_orphaned_vectors, db)

        embedded = await _embed_step(db)

        # --- 8. Rebuild the keyword index ---
        # Triggers keep explore_fts live between runs, but the backfill
        # steps above rewrite bodies in place and an external-content FTS5
        # index goes quietly wrong if a trigger's 'delete' ever sees values
        # that differ from what was indexed. A full re-tokenise here makes
        # any drift self-healing within a day.
        logger.info("Explore pipeline: rebuilding keyword index...")
        indexed = await asyncio.to_thread(rebuild_index, db)

        # --- 9. Recompute citation-graph authority ---
        # After ingestion, so today's documents both earn citations and
        # count as citing documents in the same pass.
        logger.info("Explore pipeline: recomputing citation authority...")
        try:
            authority_stats = await asyncio.to_thread(update_document_authority, db)
        except Exception:
            logger.exception("Citation authority pass failed — ranking falls back "
                             "to relevance + freshness until the next run")
            db.rollback()
            authority_stats = {"documents": 0, "cited": 0}

        # --- 10. Recalibrate ranking against the corpus just built ---
        # Last, because every derivation reads the finished indexes: field
        # weights are fitted on keyword retrieval, the prior weights on how
        # far the two channels disagree, the pool on how many candidates
        # survive filtering. Ranking parameters therefore always describe
        # the corpus actually being searched, and nobody ever types one.
        logger.info("Explore pipeline: recalibrating ranking...")
        calibration = await asyncio.to_thread(calibrate_and_store, db)

        api_cache_set(db, "explore", "seed_version", EXPLORE_SEED_VERSION)
        db.commit()

        elapsed = time.time() - start
        total = sum(stats.values())
        logger.info(
            "Explore pipeline complete: %d new docs (%d embedded, %d keyword-indexed, "
            "%d cited) in %.1fs",
            total, embedded, indexed, authority_stats["cited"], elapsed,
        )

        return {
            "status": "completed",
            "new_documents": stats,
            "total_embedded": embedded,
            "keyword_indexed": indexed,
            "authority": authority_stats,
            "calibration": calibration,
            "elapsed_seconds": round(elapsed, 1),
        }

    except Exception as e:
        logger.error("Explore pipeline failed: %s", e)
        db.rollback()
        raise
    finally:
        db.close()
