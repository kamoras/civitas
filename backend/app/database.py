import logging
import os
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

logger = logging.getLogger(__name__)

# Named (not inline) so callers that need to temporarily override and
# restore a connection's busy-timeout (e.g. api/visits.py's track-visit,
# a best-effort write that shouldn't hold a pool connection for the full
# default wait under contention) have a single source of truth rather
# than a second hardcoded copy of this number that could drift.
SQLITE_BUSY_TIMEOUT_S = 30

def _sqlite_connect_args_for(url: str) -> dict:
    if "sqlite" not in url:
        return {}
    return {
        "check_same_thread": False,
        "timeout": SQLITE_BUSY_TIMEOUT_S,  # wait up to 30s for a write lock before raising
    }


def _derive_visits_database_url(main_url: str) -> str:
    """SiteVisit/PageView (api/visits.py's track-visit — by far the
    highest-frequency write in the app) get their own SQLite file,
    separate from the main database the nightly pipeline writes to.

    SQLite allows only one writer at a time even in WAL mode, and the
    nightly pipeline can hold that lock for extended stretches while
    processing a batch between commits. track-visit sharing that same
    file means a blocked write holds a pool connection for the full
    busy-timeout under contention, which can exhaust the pool and OOM
    the container. Graceful degradation (see api/visits.py) makes that
    contention survivable; giving these two tables their own file —
    SQLite's writer lock is scoped per-file — means the two write
    patterns physically can't contend at all.

    Only meaningful for SQLite: other backends (e.g. Postgres) handle
    concurrent writers natively via MVCC, so there's no lock to isolate
    and this just returns main_url unchanged.
    """
    if "sqlite" not in main_url:
        return main_url
    if main_url.endswith(":memory:"):
        return main_url  # a second, independent in-memory db is fine
    prefix, _, filename = main_url.rpartition("/")
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        return f"{main_url}_visits"
    return f"{prefix}/{stem}_visits{dot}{ext}"


VISITS_DATABASE_URL = _derive_visits_database_url(settings.DATABASE_URL)

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=_sqlite_connect_args_for(settings.DATABASE_URL),
    echo=False,
    pool_pre_ping=True,
)
visits_engine = create_engine(
    VISITS_DATABASE_URL,
    connect_args=_sqlite_connect_args_for(VISITS_DATABASE_URL),
    echo=False,
    pool_pre_ping=True,
)


# Page cache per connection, in MB. The API process keeps up to 15 pooled
# connections per worker, each with its own cache. Measured 2026-11-29 by replaying 6,000 production requests against
# a copy of the data volume: at 32 MB a worker's private memory settled at
# 1,379 MB, at 2 MB at 1,089 MB, with the same replay time (398-401 s);
# reads past the cache come from the memory-mapped file below. The pipeline
# process keeps 32 MB: its long queries were not measured.
API_SQLITE_CACHE_MB = 2
SQLITE_CACHE_MB = 32


def _set_sqlite_pragmas(dbapi_conn, _connection_record):
    """Apply WAL mode and performance PRAGMAs to every new pool connection.

    SQLite PRAGMAs are per-connection; setting them only once at init_db
    time leaves connections opened later (e.g. after a pool recycle or in
    a second container) with the default journal_mode=DELETE, which blocks
    concurrent reads during writes and causes 'database is locked' errors.
    Shared by both engine and visits_engine below (both sqlite).
    """
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cache_mb = API_SQLITE_CACHE_MB if settings.PROCESS_ROLE == "api" else SQLITE_CACHE_MB
    cursor.execute(f"PRAGMA cache_size=-{cache_mb * 1000}")  # negative: KiB, not pages
    cursor.execute("PRAGMA mmap_size=268435456")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.close()


# SQLite has one writer. Under pysqlite's implicit transactions the write
# lock is taken by a transaction's first INSERT/UPDATE/DELETE and held until
# its commit or rollback, so a writer that does slow work (a model call, an
# embedding pass, a network fetch) between the two makes every other writer
# wait, and past SQLITE_BUSY_TIMEOUT_S fail. 2026-10-15: the Action Center
# refresh's monitor stage opened one with an orphan sweep and held it across
# an LLM call, and the nightly Senate run (05:26) and the House sponsorship
# step (07:23) each died on "database is locked" inside that window. A hold
# this long is logged, naming where its first write came from, so the next
# one is found from the logs rather than reconstructed from row timestamps.
WRITE_HOLD_WARN_S = 10.0
_DML = ("INSERT", "UPDATE", "DELETE", "REPLACE")


_APP_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep


# Shared write helpers: a hold that began in one is named by its caller too
# (three holds on 2026-10-29/30 named only api_cache_set).
_HELPER_FILES = {os.path.join(_APP_DIR, "pipeline", "cache.py")}


def _first_app_frame() -> str:
    """The innermost caller in this app's own code, outside this module,
    followed by the callers of any shared write helper it is in."""
    frame = sys._getframe(2)
    names = []
    while frame is not None:
        path = os.path.abspath(frame.f_code.co_filename)
        if path.startswith(_APP_DIR) and path != os.path.abspath(__file__):
            names.append(f"{path.removeprefix(_APP_DIR)}:{frame.f_lineno} ({frame.f_code.co_name})")
            if path not in _HELPER_FILES:
                return " < ".join(names)
        frame = frame.f_back
    return " < ".join(names) or "unknown"


def _note_write(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    if "write_began" not in conn.info and statement.lstrip()[:7].upper().startswith(_DML):
        conn.info["write_began"] = (time.monotonic(), _first_app_frame())


def _end_write(conn) -> None:
    began = conn.info.pop("write_began", None)
    if began is not None and (held := time.monotonic() - began[0]) > WRITE_HOLD_WARN_S:
        logger.warning(
            "SQLite write lock held %.1fs (first write at %s): every other writer waited", held, began[1],
        )


def watch_write_holds(bind) -> None:
    """Log write transactions held past WRITE_HOLD_WARN_S on `bind`."""
    event.listen(bind, "before_cursor_execute", _note_write)
    event.listen(bind, "commit", _end_write)
    event.listen(bind, "rollback", _end_write)
    # A connection returned to the pool is rolled back by the pool, not by
    # the Connection, so no rollback event fires: forget its write there,
    # or its next transaction would be timed from this one's start.
    event.listen(bind, "checkin", lambda _dbapi, record: record.info.pop("write_began", None))


# A "database is locked" past the busy timeout on a statement that opens a
# write is retried, a few times with backoff, rather than failing its whole
# run: it was the transaction's first write (a connection already holding
# the lock is never refused it), so nothing earlier is lost by running it
# again. Resilience on top of short transactions, not instead of them: each
# attempt still waits out the busy timeout, so the worst case is
# LOCK_RETRY_ATTEMPTS x 30 s plus the backoff.
LOCK_RETRY_ATTEMPTS = 3
LOCK_RETRY_BACKOFF_S = 2.0


def is_locked(error: OperationalError) -> bool:
    """SQLite's busy timeout ran out: another writer held the database.
    Any other OperationalError (a missing table, a corrupt file) is not
    'busy' and must not be treated as one."""
    return "locked" in str(getattr(error, "orig", error)).lower()


def execute_retrying_lock(db: Session, statement):
    """db.execute(statement), retried while the database is locked."""
    for attempt in range(1, LOCK_RETRY_ATTEMPTS + 1):
        try:
            return db.execute(statement)
        except OperationalError as error:
            if not is_locked(error) or attempt == LOCK_RETRY_ATTEMPTS:
                raise
            wait = LOCK_RETRY_BACKOFF_S * 2 ** (attempt - 1)
            logger.warning("Database locked (attempt %d of %d); retrying in %.0fs",
                           attempt, LOCK_RETRY_ATTEMPTS, wait)
            time.sleep(wait)


if "sqlite" in settings.DATABASE_URL:
    event.listens_for(engine, "connect")(_set_sqlite_pragmas)
    watch_write_holds(engine)
if "sqlite" in VISITS_DATABASE_URL:
    event.listens_for(visits_engine, "connect")(_set_sqlite_pragmas)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
VisitsSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=visits_engine)


class Base(DeclarativeBase):
    pass


class VisitsBase(DeclarativeBase):
    """Separate declarative base for SiteVisit/PageView — see
    _derive_visits_database_url's docstring for why these two tables are
    physically isolated from everything else."""
    pass


def _migrate_columns() -> None:
    """Pre-Alembic bridge step (frozen): align a pre-Alembic database's
    existing tables with the baseline. Runs only from
    _bridge_pre_alembic_schema. Do not add entries: a schema change is an
    Alembic revision (backend/migrations/README.md).
    """
    inspector = inspect(engine)
    additions: list[tuple[str, str, str]] = [
        ("explore_documents", "body_fetched_at", "DATETIME"),
        ("candidates", "confirmed_general", "BOOLEAN DEFAULT 0"),
        ("candidates", "on_primary_ballot", "BOOLEAN DEFAULT 0"),
        ("action_issues", "related_senators", "TEXT DEFAULT '[]'"),
        ("action_issues", "related_monitor_slugs", "TEXT DEFAULT '[]'"),
        ("action_issues", "concerned_count", "INTEGER DEFAULT 0"),
        ("action_issues", "not_priority_count", "INTEGER DEFAULT 0"),
        ("action_issues", "full_story", "TEXT"),
        ("action_issues", "bsky_posted_at", "DATETIME"),
        ("action_issues", "bsky_posted_rank", "INTEGER"),
        ("action_issues", "bsky_last_post_text", "TEXT"),
        ("action_issues", "bsky_posted_facts", "TEXT"),
        ("action_issues", "is_current", "INTEGER DEFAULT 1"),
        ("action_issues", "primary_article_date", "TEXT"),
        ("action_issues", "previous_facts", "TEXT DEFAULT '[]'"),
        ("action_issues", "status", "TEXT DEFAULT 'confirmed'"),
        ("action_issues", "source_type", "TEXT"),
        ("action_issues", "primary_source_url", "TEXT"),
        ("action_issues", "confirmation_deadline", "DATETIME"),
        ("action_issues", "confirmed_at", "DATETIME"),
        ("action_issues", "image_url", "TEXT"),
        ("action_issues", "image_alt", "TEXT DEFAULT ''"),
        ("action_issues", "image_credit", "TEXT DEFAULT ''"),
        ("senators", "website_url", "TEXT DEFAULT ''"),
        ("senators", "contact_form_url", "TEXT DEFAULT ''"),
        ("senators", "office_phone", "TEXT DEFAULT ''"),
        ("senators", "office_address", "TEXT DEFAULT ''"),
        ("representatives", "website_url", "TEXT DEFAULT ''"),
        ("representatives", "contact_form_url", "TEXT DEFAULT ''"),
        ("representatives", "office_phone", "TEXT DEFAULT ''"),
        ("representatives", "office_address", "TEXT DEFAULT ''"),
        ("senators", "score_legislative_effectiveness", "REAL DEFAULT 0.0"),
        ("representatives", "score_legislative_effectiveness", "REAL DEFAULT 0.0"),
        ("senators", "score_confidence", "TEXT DEFAULT '{}'"),
        ("representatives", "score_confidence", "TEXT DEFAULT '{}'"),
        ("score_snapshots", "score_5", "REAL DEFAULT 0.0"),
        ("score_snapshots", "algorithm_version", "TEXT"),
        ("pipeline_runs", "ground_truth_failures", "TEXT"),
        ("campaign_promises", "related_bills", "TEXT DEFAULT '[]'"),
        ("rep_campaign_promises", "related_bills", "TEXT DEFAULT '[]'"),
        ("week_summaries", "bsky_posted_at", "DATETIME"),
        ("bsky_senator_spotlights", "chamber", "TEXT DEFAULT 'senate'"),
        ("senators", "bipartisanship_score", "REAL"),
        ("representatives", "bipartisanship_score", "REAL"),
        ("senators", "attracted_bipartisanship_score", "REAL"),
        ("representatives", "attracted_bipartisanship_score", "REAL"),
        ("senators", "is_current", "BOOLEAN DEFAULT 1"),
        ("senators", "vacancy_reason", "TEXT"),
        ("senators", "left_office_date", "TEXT"),
        ("representatives", "is_current", "BOOLEAN DEFAULT 1"),
        ("representatives", "vacancy_reason", "TEXT"),
        ("representatives", "left_office_date", "TEXT"),
        ("house_pipeline_runs", "ground_truth_failures", "TEXT"),
        ("senators", "leadership_title", "TEXT"),
        ("senators", "committees", "TEXT DEFAULT '[]'"),
        ("representatives", "leadership_title", "TEXT"),
        ("representatives", "committees", "TEXT DEFAULT '[]'"),
        ("sponsored_bills", "stage", "TEXT DEFAULT ''"),
        ("rep_sponsored_bills", "stage", "TEXT DEFAULT ''"),
        ("presidents", "rulemaking_count", "INTEGER"),
        ("presidents", "rulemaking_finalized_pct", "REAL"),
        ("senators", "total_contributions", "REAL"),
        ("representatives", "total_contributions", "REAL"),
        ("senators", "caucus_party", "TEXT"),
        ("representatives", "caucus_party", "TEXT"),
        ("lobbying_matches", "is_consensus_vote", "BOOLEAN"),
        ("rep_lobbying_matches", "is_consensus_vote", "BOOLEAN"),
        ("donors", "committee_type", "TEXT"),
        ("rep_donors", "committee_type", "TEXT"),
        ("house_pipeline_runs", "progress_detail", "TEXT"),
        ("supplementary_pipeline_runs", "progress_detail", "TEXT"),
        ("stock_trades_pipeline_runs", "progress_detail", "TEXT"),
        ("stock_trades_pipeline_runs", "president_trades_ingested", "INTEGER DEFAULT 0"),
        ("presidents", "election_margin", "REAL"),
        ("presidents", "approval_trend", "REAL"),
        ("presidents", "recent_avg_approval", "REAL"),
        ("presidents", "historical_legacy_score", "INTEGER"),
        ("presidents", "score_historical_legacy", "REAL"),
        ("supplementary_pipeline_runs", "committee_leadership_refreshed", "BOOLEAN DEFAULT 0"),
        ("supplementary_pipeline_runs", "committee_leadership_skipped", "BOOLEAN DEFAULT 0"),
        ("supplementary_pipeline_runs", "district_pvi_refreshed", "BOOLEAN DEFAULT 0"),
        ("supplementary_pipeline_runs", "district_pvi_skipped", "BOOLEAN DEFAULT 0"),
        # Citation-graph ranking inputs for explore search. Defaults make an
        # un-migrated corpus rank exactly as it did before: authority 0 for
        # everyone means no document is eligible for the authority signal,
        # so the ranker falls back to relevance + freshness until the first
        # pipeline run fills these in.
        # Ingest-time feed gates for race coverage (analyze/race_relevance.py).
        # relevance has NO default on purpose: NULL means "never scored",
        # which the feed treats as not-displayable, so a pre-existing row
        # stays hidden until an ingest scores it rather than appearing
        # unvetted.
        ("action_issues", "fact_sources", "TEXT DEFAULT '[]'"),
        ("race_coverage_items", "relevance", "REAL"),
        ("race_coverage_items", "has_advocacy", "BOOLEAN DEFAULT 0"),
        ("explore_documents", "identifiers", "TEXT DEFAULT '[]'"),
        ("explore_documents", "authority", "REAL DEFAULT 0.0"),
        ("explore_documents", "cited_by_count", "INTEGER DEFAULT 0"),
    ]

    drops: list[tuple[str, str]] = [
        ("key_votes", "impacted_groups"),
        ("key_votes", "classification"),
        ("key_votes", "corporate_interest"),
        ("key_votes", "public_impact"),
        ("key_votes", "relevant_donors"),
        ("key_votes", "relevant_donor_total"),
        ("key_votes", "stance_vote"),
        ("key_votes", "pro_business_vote"),
        ("key_votes", "affected_industries"),
        ("senators", "punk_nickname"),
        # The same failure the presidents entries below describe, but on
        # the two tables that gain rows ROUTINELY rather than only after a
        # reset — so this one was live, every night. voting_summary and
        # platform_summary were dropped from the Representative/Senator
        # models but survive NOT NULL in the live schema, and SQLAlchemy
        # only supplies the columns the model still declares. Every
        # INSERT of a member therefore died on
        # "NOT NULL constraint failed: representatives.voting_summary".
        #
        # Observed 2026-09-23: house run #67 reported "431 success, 2
        # failed" and status partial, the 2 being newly-seated members
        # that no run could ever insert.
        # An UPDATE of an existing row is unaffected, which is exactly
        # why this stayed invisible -- 431 of 433 kept working. The real
        # exposure is November: a whole freshman class is new rows, and
        # every one of them would have failed the same way.
        #
        # Nothing reads either column (verified: no reference anywhere in
        # backend/app), and a fresh database never had them, so no test
        # or local run could reproduce it -- this is drift that exists
        # only in the deployed database.
        ("representatives", "voting_summary"),
        ("representatives", "platform_summary"),
        ("senators", "voting_summary"),
        ("senators", "platform_summary"),
        # Independence/Follow-Through were removed from the President
        # model, but a NOT NULL column left behind in the live schema
        # blocks any fresh INSERT that no longer supplies them. Harmless
        # on a database that already has presidents rows (this only
        # matters for a fresh INSERT), but fatal — a startup-time crash,
        # not just a failed request — the moment presidents ever needs to
        # re-seed (e.g. after an unrelated reset_all_data() call empties
        # the table).
        ("presidents", "score_independence"),
        ("presidents", "score_follow_through"),
        # Defensive backstop for the same four legacy columns
        # _migrate_presidents_schema_rebuild handles via a full table
        # rebuild (see that function's docstring for why a rebuild, not a
        # plain drop, is the primary mechanism) — these entries only
        # matter if that rebuild's trigger condition is ever bypassed,
        # e.g. a hand-edited schema missing score_competence.
        ("presidents", "score_competence"),
        ("presidents", "eo_court_success_pct"),
        ("presidents", "cabinet_turnover_pct"),
        ("presidents", "summary"),
        ("presidents", "key_achievements"),
        ("presidents", "key_failures"),
    ]

    with engine.begin() as conn:
        for table, column, col_type in additions:
            if not inspector.has_table(table):
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            if column not in existing:
                logger.info("Adding column %s.%s", table, column)
                try:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
                except Exception as exc:
                    if "duplicate column name" in str(exc).lower():
                        pass  # another container added the column concurrently
                    else:
                        raise

        for table, column in drops:
            if not inspector.has_table(table):
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            if column in existing:
                logger.info("Dropping legacy column %s.%s", table, column)
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))

    # Deliberately its own transaction, after the DDL block above has
    # committed. pysqlite implicitly commits around DDL, so a data write
    # sharing that block is not reliably part of the same commit — the
    # ALTER TABLEs landed and this UPDATE silently did not.
    _backfill_bsky_posted_facts()


def _backfill_bsky_posted_facts() -> None:
    """Seed action_issues.bsky_posted_facts for rows that were already
    posted to Bluesky before the column existed (#310).

    #310 made the repost gate measure new facts against the facts as of
    the last post (bsky_posted_facts) instead of the live `facts` column,
    which every hourly refresh overwrites. Rows predating the column have
    it NULL, and the gate falls back to `match.facts` for those — the
    ratcheting baseline #310 exists to eliminate.

    That fallback cannot resolve itself. bsky_posted_facts is only ever
    written by the Bluesky poster, the poster only sees issues whose
    bsky_posted_at is NULL, and for an already-posted issue only the
    repost gate can clear that — the same gate that is stuck on the old
    behavior. So every ongoing story carried across the migration keeps
    the pre-#310 ratchet indefinitely, and those are exactly the rows the
    fix was written for.

    Seeding the baseline to the current `facts` breaks the deadlock
    without the repost burst the NULL fallback was protecting against:
    the pinned baseline equals what the gate would have compared against
    on the very next run anyway, so nothing reads as newly-new. It just
    stops moving from then on.

    Safe to run on every startup rather than only when the column is
    added, which is why it isn't gated on that: the poster writes
    bsky_posted_at and bsky_posted_facts in the same commit, so a row
    with the former set and the latter NULL can only be one that predates
    the column. Once seeded it stops matching, and a baseline the poster
    has since advanced is never re-pinned. Running unconditionally also
    means a process that dies between the ALTER and this UPDATE — the
    ALTER having already committed, per the note above — repairs itself
    on the next boot instead of silently keeping the old behavior
    forever. test_bluesky_poster pins the write-both invariant this
    relies on.
    """
    if not inspect(engine).has_table("action_issues"):
        return
    with engine.begin() as conn:
        result = conn.execute(text(
            "UPDATE action_issues SET bsky_posted_facts = facts "
            "WHERE bsky_posted_at IS NOT NULL AND bsky_posted_facts IS NULL"
        ))
    if result.rowcount:
        logger.info(
            "Backfilled bsky_posted_facts for %d previously-posted action issue(s)",
            result.rowcount,
        )


def _migrate_state_office_tables() -> None:
    """Drop statewide_nominees / state_leg_nominees when they predate a
    column or a uniqueness rule the current models rely on.

    These two tables gained shape AFTER they first shipped, and
    create_all never alters a table that already exists:
    statewide_nominees gained `district` (a statewide body seated by
    district, like Georgia's Public Service Commission) and
    state_leg_nominees gained `seat` (Idaho and Washington elect two
    members from one district). Both also widened their unique key to
    include display_name, because a top-two state legitimately advances
    two same-party candidates from one contest.

    A database created before those changes therefore raises
    "no such column: statewide_nominees.district" on the very first
    ballot-page request — confirmed live against production, which
    created the table under the original shape — and would reject a
    second same-party nominee with an IntegrityError even once the
    column existed, because SQLite cannot drop a table-level UNIQUE
    constraint without rebuilding the table.

    Every row in both tables is re-derived nightly from each state's own
    results feed, exactly as presidents are (see
    _migrate_presidents_schema_rebuild, whose reasoning this mirrors), so
    there is nothing to preserve: dropping the stale table and letting
    create_all rebuild it is the whole migration.

    Must run BEFORE create_all.
    """
    inspector = inspect(engine)
    required = {
        "statewide_nominees": {"district", "display_name"},
        "state_leg_nominees": {"seat", "display_name"},
    }
    for table, needed in required.items():
        if not inspector.has_table(table):
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        missing = needed - existing
        # A unique key that predates display_name would reject a
        # legitimate second same-party nominee and cannot be altered in
        # place, so it counts as a stale shape too. Read via
        # get_unique_constraints, NOT get_indexes: these are table-level
        # UNIQUE constraints, which SQLite implements as an autoindex
        # that get_indexes hides by default — production's is exactly
        # that, so checking indexes would have missed it entirely.
        stale_unique = any(
            "display_name" not in (uq.get("column_names") or [])
            for uq in inspector.get_unique_constraints(table)
        )
        if not missing and not stale_unique:
            continue
        logger.info(
            "Rebuilding %s: missing %s%s — rows are re-derived nightly",
            table, sorted(missing) or "nothing",
            ", stale unique index" if stale_unique else "",
        )
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {table}"))


def _migrate_presidents_schema_rebuild() -> None:
    """#218 makes score_public_mandate/score_effectiveness/
    score_agency_alignment nullable (previously NOT NULL DEFAULT 0.0) and
    drops score_competence/summary/key_achievements/key_failures
    entirely. SQLite has no ALTER COLUMN to relax a NOT NULL constraint,
    so an existing database still on the old schema would otherwise raise
    IntegrityError the moment the pipeline writes a legitimate None to
    one of those three now-nullable columns, or _sync_roster inserts a
    new president row without the four now-removed ones. Every
    president's figures are recomputed nightly from live sources — there
    is no user-entered data in this table worth preserving through a
    migration — so the simplest correct fix is to drop the whole table
    when the old shape is detected and let the next run_president_
    pipeline call repopulate it from scratch.

    Must run before create_all (which only creates tables that don't
    already exist) and after _migrate_president_ids (so a pending
    bush-41 rename isn't skipped by an empty table — see that function).
    """
    inspector = inspect(engine)
    if not inspector.has_table("presidents"):
        return
    existing = {c["name"] for c in inspector.get_columns("presidents")}
    if "score_competence" not in existing:
        return  # already on the current schema
    logger.warning(
        "Legacy presidents schema detected (score_competence still present) — "
        "dropping table for a full rebuild by the next president pipeline run"
    )
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE presidents"))


def _migrate_president_ids() -> None:
    """One-off id rename: George H.W. Bush's president_id changes from
    "bush-41" to "ghwbush-41".

    Every new UCSB-derived fetcher this platform's president pipeline
    uses (historical_executive_orders.py, presidential_elections.py,
    presidential_approval.py) — and economic_data.py, which pre-dates
    this rewrite — all independently converged on "ghwbush-41" to avoid
    ambiguity with George W. Bush's "gwbush-43". Only the now-removed
    hand-typed SEED_PRESIDENTS list used "bush-41". Without this rename,
    a production database seeded under the old id would get a second,
    duplicate president row from _sync_roster (president_pipeline.py)
    instead of updating the existing one, and orphan that row's snapshot
    history. Idempotent and a no-op on a fresh database that never had
    "bush-41" to begin with.
    """
    inspector = inspect(engine)
    if not inspector.has_table("presidents"):
        return
    with engine.begin() as conn:
        old_exists = conn.execute(
            text("SELECT 1 FROM presidents WHERE id = 'bush-41'"),
        ).first()
        if not old_exists:
            return
        new_exists = conn.execute(
            text("SELECT 1 FROM presidents WHERE id = 'ghwbush-41'"),
        ).first()
        if new_exists:
            # Both rows exist (shouldn't happen outside a bad manual
            # edit) — drop the stale one rather than guess which to keep.
            logger.warning("Both bush-41 and ghwbush-41 exist — merging bush-41's snapshot history into ghwbush-41 and dropping the stale row")
            conn.execute(text("DELETE FROM presidents WHERE id = 'bush-41'"))
            if inspector.has_table("score_snapshots"):
                # Move any bush-41 snapshot whose date doesn't already have
                # a ghwbush-41 row, rather than dropping bush-41's
                # score_snapshots rows entirely and permanently orphaning
                # that trend data — the single-row rename path below
                # already migrates them, this branch just hadn't. A
                # date with both is a genuine duplicate, dropped under
                # bush-41 afterward.
                conn.execute(text(
                    "UPDATE score_snapshots SET entity_id = 'ghwbush-41' "
                    "WHERE entity_type = 'president' AND entity_id = 'bush-41' "
                    "AND date NOT IN ("
                    "  SELECT date FROM score_snapshots "
                    "  WHERE entity_type = 'president' AND entity_id = 'ghwbush-41'"
                    ")"
                ))
                conn.execute(text(
                    "DELETE FROM score_snapshots WHERE entity_type = 'president' AND entity_id = 'bush-41'"
                ))
            return
        logger.info("Renaming president id bush-41 -> ghwbush-41")
        conn.execute(text("UPDATE presidents SET id = 'ghwbush-41' WHERE id = 'bush-41'"))
        if inspector.has_table("score_snapshots"):
            conn.execute(text(
                "UPDATE score_snapshots SET entity_id = 'ghwbush-41' "
                "WHERE entity_type = 'president' AND entity_id = 'bush-41'"
            ))


def _ensure_indexes() -> None:
    """Create indexes on FK columns that may pre-date the index=True addition."""
    desired = [
        ("ix_lobbying_matches_senator_id", "lobbying_matches", "senator_id"),
        ("ix_campaign_promises_senator_id", "campaign_promises", "senator_id"),
        ("ix_sponsored_bills_senator_id", "sponsored_bills", "senator_id"),
        ("ix_sponsored_bills_stage", "sponsored_bills", "stage"),
        ("ix_rep_sponsored_bills_stage", "rep_sponsored_bills", "stage"),
        # get_bill_detail (bill_service.py) looks bills up by bill_id; both
        # tables previously scanned ~8-9k rows per detail-page hit.
        ("ix_sponsored_bills_bill_id", "sponsored_bills", "bill_id"),
        ("ix_rep_sponsored_bills_bill_id", "rep_sponsored_bills", "bill_id"),
    ]
    # The rep_* models' representative_id column already has index=True,
    # which SQLAlchemy names ix_{table}_representative_id — this list used
    # to also request ix_{table}_rep_id for the same column under an older
    # naming convention, creating a second, genuinely redundant index on
    # every affected table.
    # Drop the old-named duplicates once; don't recreate them.
    legacy_duplicate_indexes = [
        "ix_rep_lobbying_matches_rep_id",
        "ix_rep_campaign_promises_rep_id",
        "ix_rep_sponsored_bills_rep_id",
    ]
    inspector = inspect(engine)
    with engine.begin() as conn:
        for idx_name in legacy_duplicate_indexes:
            conn.execute(text(f"DROP INDEX IF EXISTS {idx_name}"))
        for idx_name, table, column in desired:
            if not inspector.has_table(table):
                continue
            existing = {idx["name"] for idx in inspector.get_indexes(table)}
            if idx_name not in existing:
                logger.info("Creating index %s on %s(%s)", idx_name, table, column)
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({column})"
                ))

        # At most ONE running row per pipeline-run table, enforced by the
        # database: a check-then-insert acquire pattern isn't atomic on
        # its own — two containers hitting the same tick during a
        # blue/green overlap could both pass the check and both start a
        # full pipeline run. A partial UNIQUE index turns the second
        # insert into an IntegrityError the acquirer handles
        # (insert-then-catch), which is race-free without transaction-
        # isolation gymnastics. Partial (WHERE status = 'running') so the
        # unbounded history of completed/failed/stale rows is unaffected.
        #
        # Applies to House, Stock, and Supplementary too, alongside a
        # stale-row auto-clear (run_tracker.acquire_pipeline_lock_why) — a row
        # orphaned by a killed process (a deploy restarting the container
        # mid-run) would otherwise stay "running" forever, silently
        # blocking every future run of that pipeline.
        for table, index_name in (
            ("pipeline_runs", "ux_pipeline_runs_one_running"),
            ("house_pipeline_runs", "ux_house_pipeline_runs_one_running"),
            ("stock_trades_pipeline_runs", "ux_stock_trades_pipeline_runs_one_running"),
            ("supplementary_pipeline_runs", "ux_supplementary_pipeline_runs_one_running"),
            ("election_pipeline_runs", "ux_election_pipeline_runs_one_running"),
        ):
            if inspector.has_table(table):
                conn.execute(text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table} (status) WHERE status = 'running'"
                ))

        # One coverage item per (race, url), enforced by the database
        # (2026-07 review B3): ingestion is check-then-insert, and the
        # 15-minute election-season refresh + nightly pipeline could
        # otherwise both pass the check during an overlap window. The
        # model declares the same UniqueConstraint for fresh installs;
        # this covers a database whose table predates the constraint
        # (create_all never ALTERs existing tables — see this function's
        # docstring).
        if inspector.has_table("race_coverage_items"):
            # Dedupe first (keep the earliest row) — a pre-constraint
            # database may hold duplicates from exactly the concurrency
            # window this index closes, and CREATE UNIQUE INDEX on a
            # table with duplicates fails, which would wedge startup.
            conn.execute(text(
                "DELETE FROM race_coverage_items WHERE id NOT IN "
                "(SELECT MIN(id) FROM race_coverage_items GROUP BY race_id, url)"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_race_coverage_race_url "
                "ON race_coverage_items (race_id, url)"
            ))

        # One vote per (justice, case), enforced by the database (2026-08
        # audit): upsert_justice's delete-then-recreate had no protection
        # against a single Oyez case carrying more than one `decisions`
        # entry (justice_votes.fetch_case_votes flattened all of them),
        # so an affected case wrote 2 rows per justice — see JusticeVote's
        # docstring. The model declares the same UniqueConstraint for
        # fresh installs; this covers a database whose table predates it.
        if inspector.has_table("justice_votes"):
            # Dedupe first — a pre-constraint database may hold duplicate
            # rows from exactly this bug, and CREATE UNIQUE INDEX on a
            # table with duplicates fails, which would wedge startup.
            # Keep MIN(id) (arbitrary but consistent): the two rows can
            # correspond to genuinely different real decisions in the
            # same case (e.g. a "dismissal - improvidently granted" and a
            # separate "per curiam" order), and this schema has no way to
            # keep both, so there is no objectively "correct" survivor.
            conn.execute(text(
                "DELETE FROM justice_votes WHERE id NOT IN "
                "(SELECT MIN(id) FROM justice_votes GROUP BY justice_id, case_id)"
            ))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_justice_vote_justice_case "
                "ON justice_votes (justice_id, case_id)"
            ))


def _migrate_visits_data_to_own_db() -> None:
    """One-time copy of any pre-split SiteVisit/PageView rows out of the
    main database into their new dedicated file (see
    _derive_visits_database_url's docstring). Only does anything on an
    existing deployment that had these tables in the main engine before
    2026-07; a fresh install never has anything to copy. Idempotent: once
    the visits engine has rows, this is a no-op on every later restart,
    so it's safe to leave in permanently rather than treat as a one-shot
    script to run and remove.
    """
    main_inspector = inspect(engine)
    if not main_inspector.has_table("site_visits") and not main_inspector.has_table("page_views"):
        return  # already migrated (or a fresh install) — old table is gone

    with visits_engine.begin() as visits_conn:
        already_migrated = visits_conn.execute(
            text("SELECT COUNT(*) FROM site_visits")
        ).scalar() or visits_conn.execute(
            text("SELECT COUNT(*) FROM page_views")
        ).scalar()
        if already_migrated:
            return

        with engine.begin() as main_conn:
            if main_inspector.has_table("site_visits"):
                rows = main_conn.execute(text("SELECT * FROM site_visits")).mappings().all()
                for row in rows:
                    visits_conn.execute(
                        text(
                            "INSERT OR IGNORE INTO site_visits "
                            "(date, visitor_hash, browser, os, device_type) "
                            "VALUES (:date, :visitor_hash, :browser, :os, :device_type)"
                        ),
                        dict(row),
                    )
            if main_inspector.has_table("page_views"):
                rows = main_conn.execute(text("SELECT * FROM page_views")).mappings().all()
                for row in rows:
                    visits_conn.execute(
                        text(
                            "INSERT OR IGNORE INTO page_views (date, path, count) "
                            "VALUES (:date, :path, :count)"
                        ),
                        dict(row),
                    )
    logger.info("Migrated SiteVisit/PageView data to their own database file")


def _warn_on_insert_blocking_drift() -> None:
    """Log any DB-only column that would make an INSERT impossible.

    A column dropped from a model but left NOT NULL with no default in a
    DEPLOYED database silently breaks every insert into that table, while
    updates to existing rows keep working — so the failure is invisible
    until something new needs a row, and CI can never see it because a
    fresh database is built from the models and has no drift at all.

    That is not hypothetical. representatives and senators carried
    voting_summary and platform_summary in exactly this state, so NO new
    member of Congress could be inserted in production; it surfaced only
    as "431 success, 2 failed" in a nightly run, months after the model
    change, and would have dropped the entire freshman class in November.
    Alembic (from the 0001 baseline) prevents new instances; this reports
    any the pre-Alembic history left behind.

    Warn-only, and deliberately so: refusing to start over a schema
    mismatch would take the site down for a condition that is usually
    harmless, and the whole point is that the dangerous subset (NOT NULL,
    no default, absent from the model) is narrow enough to name exactly.
    """
    inspector = inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        if not inspector.has_table(table_name):
            continue
        model_columns = {c.name for c in table.columns}
        blocking = [
            col["name"]
            for col in inspector.get_columns(table_name)
            if col["name"] not in model_columns
            and not col.get("nullable", True)
            and col.get("default") is None
        ]
        if blocking:
            logger.error(
                "Schema drift blocks INSERTs into %s: %s are NOT NULL with no "
                "default but absent from the model. Drop them in an Alembic revision "
                "(backend/migrations/README.md).",
                table_name, ", ".join(sorted(blocking)),
            )


BASELINE_REVISION = "0001"


def _alembic_config():
    from pathlib import Path

    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent.parent / "migrations"))
    return cfg


def _run_migrations(revision: str = "head", bind=None) -> None:
    """Upgrade the main database through backend/migrations/ (Alembic).

    Schema changes are Alembic revisions from the baseline on. Before it,
    they were hand-written here and could not be checked before deploy: a
    fresh database is built from the models and has no drift, so the
    failures only existed in production (#220, #592, #611 — a removed
    column left NOT NULL, a table create_all could not alter). A revision
    history lets CI rebuild the deployed schema and diff it against the
    models (tests/test_alembic_migrations.py).
    """
    from alembic import command
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    cfg = _alembic_config()
    with (bind or engine).begin() as conn:
        # A database at a revision this image doesn't have was migrated by a
        # NEWER image — the case Swarm's automatic rollback creates: the new
        # task upgrades the shared database, fails its health check, and the
        # previous image starts against the migrated schema. Alembic would
        # raise "Can't locate revision" and crash-loop the rollback. Every
        # release only expands the schema (migrations/README.md, "Expand,
        # then contract"), so this image can still read it: leave the schema
        # alone and start.
        script_dir = ScriptDirectory.from_config(cfg)
        known = {script.revision for script in script_dir.walk_revisions()}
        unknown = set(MigrationContext.configure(conn).get_current_heads()) - known
        if unknown and _all_later_than_head(unknown, script_dir.get_current_head()):
            logger.warning(
                "Database is at revision %s, newer than this image's migrations — "
                "not migrating (expected during a rollback)", ", ".join(sorted(unknown)),
            )
            return
        # Any other unknown revision (not a number, or not past this image's
        # head) is not a rollback: let Alembic fail loudly on it, as it
        # always has. The number comparison is sound because only main is
        # deployed and its revisions form one numbered chain
        # (tests/test_alembic_migrations.py checks it): a branch revision
        # sharing a number with main's fails that check once merged.
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)


def _all_later_than_head(revisions: set[str], head: str | None) -> bool:
    """True when every revision is a later one in this project's sequence.

    Revisions are numbered ("0001", "0002", ... — migrations/README.md), so
    "later than this image's head" is a number comparison. That is what
    tells a rollback (the database was migrated by the next release) from a
    database stamped by something this image should refuse to start on.
    """
    if not head or not head.isdigit():
        return False
    return all(rev.isdigit() and int(rev) > int(head) for rev in revisions)


def _baseline_metadata():
    """The baseline revision's schema, reflected from a scratch in-memory
    database. The bridge below targets THIS shape, not the current models:
    a column a later revision adds must be left for that revision."""
    from sqlalchemy import MetaData

    scratch = create_engine("sqlite://")
    _run_migrations(BASELINE_REVISION, bind=scratch)
    meta = MetaData()
    meta.reflect(bind=scratch)
    scratch.dispose()
    return meta


def _add_missing_baseline_columns() -> None:
    """Add any baseline column an existing table lacks that SQLite can add
    in place (nullable). A NOT NULL column with no default cannot be added
    with ALTER TABLE; those are logged, since the stamp would otherwise
    claim a column the table does not have."""
    inspector = inspect(engine)
    with engine.begin() as conn:
        for name, table in _baseline_metadata().tables.items():
            if not inspector.has_table(name):
                continue
            have = {c["name"] for c in inspector.get_columns(name)}
            for col in table.columns:
                if col.name in have:
                    continue
                if not col.nullable:
                    logger.error("Pre-Alembic table %s lacks NOT NULL column %s; add it by hand", name, col.name)
                    continue
                logger.info("Adding column %s.%s (pre-Alembic bridge)", name, col.name)
                conn.execute(text(
                    f"ALTER TABLE {name} ADD COLUMN {col.name} {col.type.compile(dialect=engine.dialect)}"
                ))


def _bridge_pre_alembic_schema() -> None:
    """One time, for a database created before Alembic: bring its existing
    tables to the baseline's shape so the baseline can be applied (it only
    creates tables that are absent). These are the hand-written migrations
    that used to run on every start. They are frozen: nothing new goes
    here — a schema change is an Alembic revision."""
    logger.warning("Database predates Alembic — reconciling to the baseline before upgrading")
    _migrate_president_ids()
    _migrate_presidents_schema_rebuild()
    _migrate_state_office_tables()
    _migrate_columns()
    _add_missing_baseline_columns()


def _init_lock_path() -> str | None:
    """Path of the cross-process lock file guarding init_db, or None.

    Derived from the database file so every process pointed at the same
    database serialises on the same lock, and two stacks pointed at
    different databases never block each other. None for in-memory or
    non-SQLite URLs, where there is nothing to serialise (an in-memory
    database is private to its process).
    """
    url = settings.DATABASE_URL
    if "sqlite" not in url or url.endswith(":memory:"):
        return None
    path = url.split("sqlite:///", 1)[-1].lstrip("/")
    return "/" + path + ".init.lock" if url.startswith("sqlite:////") else path + ".init.lock"


@contextmanager
def _init_lock():
    """Serialise init_db across worker processes.

    Two backend processes can start together — Swarm's start-first
    rollout overlaps the old and new task on one database — and each runs
    its own FastAPI lifespan, so two of them can call init_db at the same
    moment. Every step inside is check-then-act — `create_all` inspects
    `sqlite_master` before issuing CREATE TABLE, `_migrate_columns`
    inspects columns before ALTER, `_ensure_indexes` inspects indexes
    before CREATE INDEX — so two processes can both observe "absent" and
    both issue the DDL. The loser gets "table X already exists" and its
    whole initialisation aborts partway through, leaving migrations and
    the keyword index unapplied in that worker while the other worker
    reports a clean start.

    An advisory `flock` is the right shape here: the workers share a host
    and a filesystem (single-node Swarm, one volume), it costs nothing on
    the uncontended path, and the loser simply waits and then runs the
    same idempotent steps, finding everything already done.

    Never fails startup on the lock itself. If the lock file cannot be
    created — a read-only mount, a permissions problem — this logs and
    proceeds unlocked, which is exactly the behaviour that existed before.
    """
    import fcntl

    path = _init_lock_path()
    if path is None:
        yield
        return

    handle = None
    try:
        handle = open(path, "w")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:
        logger.warning(
            "Could not acquire the init lock at %s — initialising unlocked. "
            "Concurrent worker startups may log spurious 'already exists' errors.",
            path, exc_info=True,
        )
        if handle is not None:
            handle.close()
            handle = None

    try:
        yield
    finally:
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def init_db() -> None:
    """Bring the database to the current schema: Alembic revisions for the
    main database (after a one-time bridge for a pre-Alembic one), then the
    visits database, indexes and the keyword index.

    Serialised across worker processes — see `_init_lock`. Every step below
    is idempotent, so the process that waits for the lock still runs them
    all and simply finds the work already done.
    """
    with _init_lock():
        _init_db_locked()


_REKEY_MIGRATION = "rekey_admin_token_visitor_hashes"


def _rekey_legacy_visitor_hashes() -> None:
    """One-time: make visitor hashes written under the old permanent key
    unlinkable.

    Until 2026-09 visitor_hash was HMAC(ip, date) under a key derived from
    ADMIN_TOKEN (or the literal "civitas" when unset). That key never
    rotated, and the IPv4 space is small enough to enumerate, so anyone
    holding it could recover every stored IP. Each old hash is replaced by
    an HMAC of itself under a random key that is generated here and never
    stored: rows stay distinct (so per-day unique counts are unchanged),
    but nothing can map them back to an IP any more. Covers the legacy copy
    in the main database too, if the pre-split table still exists.
    """
    import hashlib
    import hmac
    import secrets

    def rekey(conn) -> int:
        key = secrets.token_bytes(32)
        rows = conn.execute(text("SELECT date, visitor_hash FROM site_visits")).all()
        for day, old in rows:
            conn.execute(
                text("UPDATE site_visits SET visitor_hash = :new WHERE date = :d AND visitor_hash = :old"),
                {"new": hmac.new(key, old.encode(), hashlib.sha256).hexdigest()[:32], "d": day, "old": old},
            )
        return len(rows)

    with visits_engine.begin() as conn:
        if conn.execute(
            text("SELECT 1 FROM visits_migrations WHERE name = :n"), {"n": _REKEY_MIGRATION},
        ).first():
            return
        n = rekey(conn)
        if inspect(engine).has_table("site_visits"):
            with engine.begin() as main_conn:
                n += rekey(main_conn)
        conn.execute(
            text("INSERT INTO visits_migrations (name, applied_at) VALUES (:n, CURRENT_TIMESTAMP)"),
            {"n": _REKEY_MIGRATION},
        )
    logger.info("Re-keyed %d legacy visitor hashes under a discarded random key", n)


_PAGE_LOAD_COPY_MIGRATION = "page_load_timings_to_device_split"


def _copy_page_load_timings() -> None:
    """One-time: carry the load-time histogram over to the device-split
    table (PageLoadTiming, page_load_device_timings), as device "" — a load
    counted before the split. The old table stays until a later release
    drops it: during a start-first rollout the previous image still writes
    to it, and a rollback reads it (expand, then contract)."""
    with visits_engine.begin() as conn:
        if conn.execute(
            text("SELECT 1 FROM visits_migrations WHERE name = :n"), {"n": _PAGE_LOAD_COPY_MIGRATION},
        ).first():
            return
        if inspect(conn).has_table("page_load_timings"):
            conn.execute(text(
                "INSERT OR IGNORE INTO page_load_device_timings (date, path, metric, bucket_ms, device, count) "
                "SELECT date, path, metric, bucket_ms, '', count FROM page_load_timings"
            ))
        conn.execute(
            text("INSERT INTO visits_migrations (name, applied_at) VALUES (:n, CURRENT_TIMESTAMP)"),
            {"n": _PAGE_LOAD_COPY_MIGRATION},
        )


def _init_db_locked() -> None:
    from app import models  # noqa: F401

    inspector = inspect(engine)
    if inspector.get_table_names() and not inspector.has_table("alembic_version"):
        _bridge_pre_alembic_schema()
    _run_migrations()
    VisitsBase.metadata.create_all(bind=visits_engine)
    _warn_on_insert_blocking_drift()
    _ensure_indexes()
    _migrate_visits_data_to_own_db()
    _rekey_legacy_visitor_hashes()
    _copy_page_load_timings()

    # The FTS5 keyword index over explore_documents, plus the triggers that
    # keep it in step with ordinary ORM writes. Created here rather than in
    # the pipeline because the triggers have to exist *before* the next
    # insert, not after the run that would have rebuilt the index. Returns
    # False (never raises) when SQLite has no FTS5 module — explore search
    # then runs semantic-only, which is exactly what it did before.
    from app.pipeline.lexical_index import ensure_lexical_index

    ensure_lexical_index(engine)

    # President rows are no longer seeded here — run_president_pipeline
    # (president_pipeline.py) creates/updates them from a live UCSB
    # roster fetch on every run, so a fresh database is populated by that
    # pipeline's first pass instead of a separate hand-typed seed step
    # (2026-07, see president_pipeline.py's module docstring).


# Tables a reset leaves alone: history no pipeline run can rebuild. A reset
# clears what the pipelines derive from their sources, so the next run can
# rebuild it with the latest code; these record what already happened.
RESET_KEEPS = frozenset({
    # The Action Center's history: each day's issues (with what was posted
    # to Bluesky about them — wiped, the repost gates would have nothing to
    # compare against), the timeline, the monitors and the period summaries.
    # The feeds they came from only carry recent items.
    "action_issues", "timeline_entries", "national_monitors", "monitor_updates",
    "week_summaries", "month_summaries", "year_summaries",
    # Which members the Bluesky account has already spotlighted — posts
    # that were really made. Wiped, the rotation would repeat them.
    "bsky_senator_spotlights",
    # Everything Civitas published: the feeds' entries, and the record the
    # posting modules check before publishing again (broadcast.py). Wiped,
    # every feed would empty, and the Congress days and races posted in
    # the last few days would be posted a second time.
    "broadcast_posts", "broadcast_deliveries",
    # The trend posts' audit (what was eligible, posted and why, and the
    # parties involved) and the trend observations their lifetimes come
    # from: history a re-ingest can't rebuild, since the trends are gone.
    "trend_candidates", "trend_observations",
    # LLM generations captured as fine-tuning data, accumulated over months.
    "llm_generation_samples",
    # Run history. ops_alerts.check_pipeline_staleness reads a pipeline with
    # no runs as a fresh deployment and stays silent, so wiping these would
    # disarm it for a chain that stops after the reset; the phase timings
    # and rate-limit stats exist only as cross-run history.
    "pipeline_runs", "supplementary_pipeline_runs", "house_pipeline_runs",
    "stock_trades_pipeline_runs", "election_pipeline_runs",
    "pipeline_phase_timings", "pipeline_rate_limit_stats",
    # Each held election's frozen record (app/election_archive.py): its
    # pre-election map, ballot and count. Nothing re-reads a past cycle's
    # sources, so wiped, that election's archive would be gone for good.
    "election_archives",
    # The FEC's election calendar, and on each special election's row the
    # count read from its state's feed on the night (live_results/
    # specials.py): the calendar is re-read nightly, but a special's count
    # is read only inside its window, so wiped, it would be gone for good.
    "federal_election_dates",
    # Each race's certified count (live_results/certified.py): read from
    # the states after the results window may have closed, and never read
    # again once the new Congress sits.
    "race_certifications",
})


# Tables a reset also leaves alone while an election's results are on show
# (election_phase: from election day until the results window closes) —
# the held election's ballot and its count. Once the day has passed nothing
# rebuilds them: the roster, ballot and measure syncs stand down
# (election_pipeline's election_is_held), because their sources have moved
# on — FEC gives each filer's LATEST district, a state's "next election"
# page lists the next one — and re-reading them would unwrite a certified
# ballot. Wiped, every contest in the live count found no race to belong
# to for the rest of the window, the state pages emptied, and the count's
# own history (what it had announced, when it last moved — which is what
# holds the window open) went with it. The api_cache coverage markers those
# rows' pages read (state_candidates_common.HELD_BALLOT_MARKER_TIERS) are
# kept with them. Outside the window they are ordinary derived data.
RESET_KEEPS_WHILE_RESULTS = frozenset({
    "races", "candidates", "race_coverage_items", "race_results", "election_result_events",
    "live_result_reads", "ballot_measures", "measure_coverage",
    "statewide_nominees", "state_leg_nominees", "judicial_nominees",
})


# api_cache tiers a reset leaves alone, besides the leases: the markers that
# recorded Congress posts made before broadcast_posts existed. Wiped, a reset
# in the days after that deploy would post those days again
# (congress_bluesky._already_published).
RESET_KEEPS_CACHE_TIERS = ("bsky-congress", "bsky-congress-week")


def reset_all_data() -> dict:
    """Drop all pipeline-generated data and start fresh.

    Truncates every table except RESET_KEEPS (and, while an election's
    results are on show, RESET_KEEPS_WHILE_RESULTS) and resets the vector
    store's collections. Presidents come back with the next president
    pipeline run. Returns a summary of what was cleared.
    """
    from app import models  # noqa: F401
    from app.election_phase import counting_election

    summary: dict = {}
    db = SessionLocal()
    try:
        keeps = RESET_KEEPS
        kept_tiers: list[str] = [*RESET_KEEPS_CACHE_TIERS]
        if counting_election(db) is not None:
            from app.pipeline.fetch.state_candidates_common import HELD_BALLOT_MARKER_TIERS

            keeps = RESET_KEEPS | RESET_KEEPS_WHILE_RESULTS
            # The coverage markers the held ballot's pages read beside those
            # rows (statewide, judicial, ballot basis): written by the same
            # syncs, so equally unrebuildable until the window closes.
            kept_tiers += HELD_BALLOT_MARKER_TIERS
            summary["kept_for_election_results"] = sorted(RESET_KEEPS_WHILE_RESULTS)
            logger.info("Data reset during an election's results window: its ballot and count are kept (%s)",
                        ", ".join(sorted(RESET_KEEPS_WHILE_RESULTS)))
        # Every table, children before parents (the bulk deletes skip the
        # ORM cascade and SQLite doesn't enforce foreign keys, so a child
        # left behind would reattach to a recreated member). Derived from the
        # schema rather than listed by hand: a hand-kept list silently
        # missed the election tables (#215), and later the nominee and
        # holdings tables.
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in keeps:
                continue
            wipe = table.delete()
            if table.name == "api_cache":
                # The leases (app.pipeline.lease): the reset's own, which is
                # what holds other processes' writers off while it runs, and
                # any other that may be live.
                from app.pipeline import lease

                wipe = wipe.where(table.c.tier.notin_([*lease.TIERS, *kept_tiers]))
            summary[table.name] = db.execute(wipe).rowcount
        # A kept issue's links to Explore documents name them by rowid, and
        # SQLite hands the rebuilt documents the same rowids again: left, the
        # links would point at unrelated documents. Their permanent keys
        # (related_explore_keys) stay, and find the documents once re-read.
        db.execute(text("UPDATE action_issues SET related_explore_ids = '[]'"))
        # One transaction: a failure partway leaves nothing half-wiped. (The
        # reset's lease outlasts it unbeaten — lease.stale_after.)
        db.commit()
    finally:
        db.close()

    # The FTS5 delete triggers fire per row on the bulk deletes above, so the
    # keyword index is already empty — this is the belt-and-braces rebuild
    # that makes that an invariant rather than a property of how SQLite
    # happens to run DELETE.
    try:
        from app.pipeline.lexical_index import rebuild_index

        rebuild_session = SessionLocal()
        try:
            rebuild_index(rebuild_session)
        finally:
            rebuild_session.close()
    except Exception:
        logger.exception("Keyword index rebuild after reset failed (non-fatal)")

    try:
        from app.pipeline.vector_store import reset_vector_db
        reset_vector_db()
        summary["vector_db_collections"] = 2
    except Exception as exc:
        # Full detail goes to the server log (already unflagged by CodeQL —
        # see error_utils.py's docstring); the admin-facing summary dict
        # gets a static string with zero reference to the exception object,
        # since even a hardcoded-literal classify_exception(exc) call kept
        # getting flagged at this class of sink (see federal_register.py's
        # history for the full trail of what didn't work).
        logger.warning("Vector DB reset failed: %s", exc)
        summary["vector_db_error"] = "reset failed — see server logs"

    logger.info("Full data reset complete: %s", summary)
    # President rows will be recreated by the next run_president_pipeline
    # run (live UCSB roster fetch) — see init_db's comment above.
    return summary


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_visits_db() -> Generator[Session, None, None]:
    """FastAPI dependency for SiteVisit/PageView's dedicated database —
    see VisitsBase/_derive_visits_database_url. Used by the read-only
    admin visitor-stats endpoints; api/visits.py's track_visit uses its
    own _get_db_or_none instead, since that write path also needs to
    degrade gracefully on pool exhaustion rather than raise."""
    db = VisitsSessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """`with`-based session for non-request code (pipeline stages, scripts).

    Guarantees the session is closed even on an early return or exception —
    the drop-in for the hand-rolled ``SessionLocal()`` / ``try`` / ``finally:
    db.close()`` blocks. Does not auto-commit; callers commit explicitly, as
    those blocks did.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def own_session(db: Session) -> Generator[Session, None, None]:
    """A session of its own on `db`'s engine, configured as SessionLocal's.

    For work a request hands to a worker thread: the request's session is
    closed by get_db's cleanup when the request is cancelled (a client
    disconnect), which would otherwise happen under the thread still using
    it. The one way to get such a session (off_loop)."""
    own = SessionLocal(bind=db.get_bind())  # SessionLocal's settings, db's engine
    try:
        yield own
    finally:
        own.close()


async def off_loop(db: Session, fn):
    """fn(session) on a worker thread, on own_session(db): a request path's
    database work off the event loop (a commit can wait out the pipeline's
    write lock), safe against the request being cancelled."""
    import asyncio

    def run():
        with own_session(db) as session:
            return fn(session)

    return await asyncio.to_thread(run)
