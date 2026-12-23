"""Cross-process leases: one row in api_cache per lease, owned by one holder
at a time, in any process.

Acquiring is a plain INSERT, and api_cache's (tier, cache_key) primary key
makes a second acquirer's insert fail atomically — no check-then-insert
race, no schema of its own. The holder rewrites the row's cached_at every
BEAT_S seconds while it holds it, and a row that has gone its tier's stale
window without a beat belongs to a dead holder, whoever it was, and is taken
over. Heartbeat and release touch only the row carrying the holder's token,
so a holder that stalled past the window and lost the lease can never renew
or delete its successor's.

Every lease is one of TIERS below; nothing should hand-roll another.
"""

import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.database import is_locked
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

# The admin data reset's lease (api/admin.py). Every other writer holds a lock
# of its own — a pipeline's run lock, or one of the leases below — and checks
# this inside that lock's own insert, before committing (acquire's
# `yield_to`, run_tracker.acquire_pipeline_lock_why); the reset checks theirs
# only after committing this one. Each writes its claim before reading the
# other's, and SQLite serializes writers, so at least one of any two sees the
# other. A job that yields just rolls back: backing out writes nothing.
DATA_RESET = "data-reset-lock"
ACTION_REFRESH = "action-refresh-lock"
# A Senate run holds this for its duration, so a process can tell a Senate
# run that is live elsewhere from one a dead process left behind
# (main._invalidate_orphaned_pipelines).
SENATE_RUN = "senate-run-lock"
STARTUP_RESCORE = "startup-rescore-lock"
JUSTICE_PIPELINE = "justice-pipeline-lock"
PRESIDENT_PIPELINE = "president-pipeline-lock"
# The explore ingest (trigger and startup bootstrap) and the re-embed: all
# rewrite the explore tables and their indexes, so one at a time.
EXPLORE = "explore-lock"
BILL_REFRESH = "bill-refresh-lock"
BALLOT_SYNC = "ballot-sync-lock"
COVERAGE_REFRESH = "coverage-refresh-lock"
CONGRESS_SYNC = "congress-sync-lock"
# The White House signing and veto statements (analyze/bill_milestones.py).
# The few-minute floor watch holds CONGRESS_SYNC instead: it writes the
# sync's own floor-log rows.
BILL_MILESTONES = "bill-milestones-lock"
NOMINATIONS_SYNC = "nominations-sync-lock"
RESULTS_SYNC = "results-sync-lock"
# The daily read of each state's certified count (live_results/certified.py).
CERTIFIED_SYNC = "certified-sync-lock"
# The weekly agency list and budget sync (fetch/agencies.py).
AGENCY_SYNC = "agency-sync-lock"
# /data/district_pvi.json's writers, and every House run: a House run holds
# it from settling the sitting Congress's district lines until its scoring
# is done (fetch/district_pvi.run_house_on_sitting_lines), so the lines can
# neither change under a House run nor be refreshed twice at once.
DISTRICT_LINES = "district-lines-lock"
# The daily refresh of generated data files (app/data_refresh.py): one at a
# time, and none during a data reset.
DATA_REFRESH = "data-refresh-lock"
# Every lease, which the data reset's wipe leaves in api_cache — its own, and
# any other that may be live — with what each one's holder is.
TIERS = {
    DATA_RESET: "Another data reset",
    ACTION_REFRESH: "Action Center refresh",
    SENATE_RUN: "Senate run",
    STARTUP_RESCORE: "Startup rescore",
    JUSTICE_PIPELINE: "Justice pipeline",
    PRESIDENT_PIPELINE: "President pipeline",
    EXPLORE: "Explore ingest or re-embed",
    BILL_REFRESH: "Bill status refresh",
    BALLOT_SYNC: "Ballot sync",
    COVERAGE_REFRESH: "Election coverage refresh",
    CONGRESS_SYNC: "Congress record sync",
    BILL_MILESTONES: "White House bill statements",
    NOMINATIONS_SYNC: "Nominations sync",
    RESULTS_SYNC: "Live results sync",
    CERTIFIED_SYNC: "Certified results sync",
    AGENCY_SYNC: "Agency sync",
    DISTRICT_LINES: "House run or district PVI refresh",
    DATA_REFRESH: "Data file refresh",
}

# Ten missed beats ride out a SQLite writer holding the database for
# minutes, while a killed holder costs at most ten minutes.
BEAT_S = 60
STALE_S = 10 * 60
# The reset's wipe is one transaction: its own heartbeat can't write until
# it commits, so its lease must outlast the wipe unbeaten — a few table
# deletes, well inside this. A reset whose process died holds writers off
# this long, and each it holds off says so (run_tracker.acquire_pipeline_lock_why).
#
# The Senate run's lease also proves its run dead when it lapses
# (run_tracker._proven_dead): a live run's beats can stall behind a writer
# for minutes, and calling it dead then would let a deploy, a data reset or
# a second run proceed under it — so its window is an hour, and a lease
# that has missed ten beats still counts as held until then. DISTRICT_LINES
# is held for a whole House run, whose beats stall the same way: taken over
# after ten minutes, a refresh could rewrite the lines under a House run
# that is still scoring.
_STALE_S_BY_TIER = {DATA_RESET: 30 * 60, SENATE_RUN: 60 * 60, DISTRICT_LINES: 60 * 60}


def stale_after(tier: str) -> timedelta:
    return timedelta(seconds=_STALE_S_BY_TIER.get(tier, STALE_S))


# How long each lease may be held. A holder renews its lease for max_hold (a
# stale window short of this), so the lease has lapsed by then; without a
# bound a hung holder, whose process lives on, would renew it forever and
# hold its job, and every data reset, off until a restart. A job with its
# own check that proceeds past a run it calls hung does so at max_hold too
# (tracked_job, scheduler.py), so the check and the lease agree — and a
# tracked job's work is cut off there (_bounded, deadline), so it never runs
# beside the one that proceeds; where a job has neither, the lapse is the
# hung-run rule: the next attempt takes the lease over.
def _pipeline_timeout() -> timedelta:
    from app.pipeline.run_tracker import STALE_PIPELINE_TIMEOUT

    return STALE_PIPELINE_TIMEOUT


HUNG_AFTER = {
    DATA_RESET: timedelta(hours=1),
    ACTION_REFRESH: timedelta(hours=4),
    # A pipeline's run lock goes stale at run_tracker.STALE_PIPELINE_TIMEOUT
    # at the latest (its age ceiling; sooner once the run goes quiet, which
    # a lease, beaten from a thread, can't see); the Senate run's lease, the
    # House run's district lines and the Supplementary steps' (whose own
    # runs it bounds), with it.
    SENATE_RUN: _pipeline_timeout(),
    JUSTICE_PIPELINE: _pipeline_timeout(),
    PRESIDENT_PIPELINE: _pipeline_timeout(),
    EXPLORE: _pipeline_timeout(),
    STARTUP_RESCORE: timedelta(hours=2),
    BILL_REFRESH: timedelta(hours=2),
    BALLOT_SYNC: timedelta(hours=2),
    COVERAGE_REFRESH: timedelta(hours=2),
    CONGRESS_SYNC: timedelta(hours=2),
    # A listing and a few statements: seconds. Half an hour means it has
    # hung.
    BILL_MILESTONES: timedelta(minutes=30),
    # A backfill pass reads up to fetch/nominations.MAX_PER_RUN nominations at
    # half a request a second plus Congress.gov's latency: up to about two hours.
    NOMINATIONS_SYNC: timedelta(hours=3),
    # A pass is a few requests per covered state; one still going after
    # half an hour has hung, and the next five-minute tick should proceed.
    RESULTS_SYNC: timedelta(minutes=30),
    # One read per state with a certified reader, a few minutes at most.
    CERTIFIED_SYNC: timedelta(hours=1),
    # About 115 requests, a few minutes; an hour means it has hung.
    AGENCY_SYNC: timedelta(hours=1),
    # Held for a whole House run, whose run lock goes stale at this too.
    DISTRICT_LINES: _pipeline_timeout(),
    # Hung by then unless one generator runs long (the computed lean is allowed
    # ten hours); scheduler._data_refresh keeps one pass at a time in-process.
    DATA_REFRESH: timedelta(hours=6),
}


def max_hold(tier: str) -> timedelta:
    """How long a holder renews the lease: HUNG_AFTER less the stale window."""
    return HUNG_AFTER[tier] - stale_after(tier)


def acquire(
    db: Session, tier: str, *, yield_to: str | None = None, who: str | None = None,
    on_replace: Callable[[Session, dict], None] | None = None,
) -> str | None:
    """Take the lease; the holder's token, or None when it is held — or, with
    `yield_to`, when that lease is held once this one's row is in (checked
    before committing, so yielding just rolls back; see DATA_RESET), or when
    the database stays locked past the busy timeout (a writer holding it:
    busy, not a failure). A holder's row that has gone stale is replaced;
    a live one never is. `who` names the holder to anyone it
    refuses (lease.holder): the tier's job, by default — a job some other
    run also does a step of (the nightly election run's ballot step) says so.
    `on_replace(db, row)` runs, in the take's own transaction, for a stale
    row it replaces — for the caller to act on what that row said (a dead
    run to mark) in the same commit that removes it, or not at all.
    """
    from app.models import ApiCache

    now = utcnow()
    token = uuid.uuid4().hex
    try:
        stale = db.query(ApiCache).filter(
            ApiCache.tier == tier, ApiCache.cache_key == "lock", ApiCache.cached_at < now - stale_after(tier),
        )
        if on_replace is not None:
            found = stale.first()
            if found is not None:
                try:
                    data = json.loads(found.data_json)
                except (TypeError, ValueError):
                    data = {}
                on_replace(db, data if isinstance(data, dict) else {})
                # Exactly the row just read: a beat landing in between leaves
                # it, and the insert below fails as for a live holder.
                stale = stale.filter(ApiCache.cached_at == found.cached_at, ApiCache.data_json == found.data_json)
        stale.delete()
        row = {"holder": token, "who": who or TIERS[tier]}
        # A Core insert, not db.add: the session may already hold the live
        # holder's row (read by held()), and an ORM add of the same key
        # warns before failing on the unique key as the refusal below.
        db.execute(insert(ApiCache).values(tier=tier, cache_key="lock", data_json=json.dumps(row), cached_at=now))
        if yield_to is not None and held(db, yield_to):
            db.rollback()
            return None
        db.commit()
        return token
    except IntegrityError:
        db.rollback()
        return None
    except OperationalError as error:
        db.rollback()
        if not is_locked(error):
            raise
        logger.warning("The %s lease wasn't taken: the database is locked by another writer", tier)
        return None


def _live_row(db: Session, tier: str):
    from app.models import ApiCache

    return db.query(ApiCache).filter(
        ApiCache.tier == tier, ApiCache.cache_key == "lock",
        ApiCache.cached_at >= utcnow() - stale_after(tier),
    ).first()


def holder(db: Session, tier: str) -> str | None:
    """Who holds `tier`'s lease, as its holder named itself (acquire's
    `who`; the tier's job when a row doesn't say), or None when no live
    holder has it — one that has beaten within its tier's stale window.
    One read: whether it is held and by whom can't disagree."""
    row = _live_row(db, tier)
    if row is None:
        return None
    try:
        who = json.loads(row.data_json).get("who")
    except (TypeError, ValueError, AttributeError):
        who = None
    return who or TIERS[tier]


def lease_record(db: Session, tier: str) -> "tuple[datetime, int | None] | None":
    """`tier`'s lease row, live or stale: (last beat, the run it names —
    tag() — or None), or None when there is no row."""
    from app.models import ApiCache

    row = db.query(ApiCache.cached_at, ApiCache.data_json).filter(
        ApiCache.tier == tier, ApiCache.cache_key == "lock",
    ).first()
    if row is None:
        return None
    try:
        run = json.loads(row[1]).get("run")
    except (TypeError, ValueError, AttributeError):
        run = None
    return row[0], run if isinstance(run, int) else None


def tag(db: Session, tier: str, token: str, run_id: int) -> bool:
    """Name, on the lease row `token` holds, the run it covers — flushed on
    `db`, for the caller to commit with that run's row, so the lease never
    covers a run without saying which: when its beats stop, the proof of
    death is about exactly that run (run_tracker._proven_dead). False when
    the row is no longer `token`'s (taken over meanwhile): the run must not
    start unnamed."""
    from sqlalchemy import func

    from app.models import ApiCache

    return _own_row(db, tier, token).update(
        {"data_json": func.json_set(ApiCache.data_json, "$.run", run_id)}, synchronize_session=False,
    ) == 1


def held(db: Session, tier: str) -> bool:
    """Whether a live holder has the lease (holder)."""
    return holder(db, tier) is not None


def _own_row(db: Session, tier: str, token: str):
    from sqlalchemy import func

    from app.models import ApiCache

    return db.query(ApiCache).filter(
        ApiCache.tier == tier, ApiCache.cache_key == "lock",
        func.json_extract(ApiCache.data_json, "$.holder") == token,
    )


def beat(db: Session, tier: str, token: str) -> bool:
    """Renew the lease. False once the row is no longer this holder's."""
    renewed = _own_row(db, tier, token).update({"cached_at": utcnow()})
    db.commit()
    return renewed == 1


def release(db: Session, tier: str, token: str) -> None:
    """Never raises: a release that fails leaves the row to go stale, and a
    holder's own error (lease.holding) stays the one that surfaces."""
    try:
        _own_row(db, tier, token).delete()
        db.commit()
    except Exception:
        logger.exception("Failed to release the %s lease (it will expire as stale)", tier)
        try:
            db.rollback()
        except Exception:
            logger.exception("Rolling back the failed %s lease release failed too", tier)


def _keep(bind, tier: str, token: str, stop: threading.Event, beat_s: float, until: float | None) -> None:
    """Heartbeat thread: beats on its own session (a Session is not
    thread-safe) until stopped, or until `until` (time.monotonic()) — past
    which a holder still running is presumed hung, and its lease lapses so
    the job's own hung-run handling can take over. A beat that meets a
    locked database is only logged — the lease has ten beats of slack."""
    import time

    while not stop.wait(beat_s):
        if until is not None and time.monotonic() >= until:
            logger.warning("The %s lease's holder has run past its limit — letting the lease lapse", tier)
            return
        db = Session(bind=bind)
        try:
            if not beat(db, tier, token):
                logger.warning("The %s lease was taken over — its holder is no longer exclusive", tier)
                return
        except OperationalError as error:
            db.rollback()
            if is_locked(error):
                logger.warning("The %s lease's heartbeat waited out a locked database; the next beat retries", tier)
            else:
                logger.exception("The %s lease's heartbeat failed", tier)
        except Exception:
            logger.exception("The %s lease's heartbeat failed", tier)
            db.rollback()
        finally:
            db.close()


class _Held:
    """A taken lease and its heartbeat, from _take until _let_go."""

    def __init__(self, db: Session, tier: str, token: str) -> None:
        import time

        self.db, self.tier, self.token = db, tier, token
        self.stop = threading.Event()
        until = time.monotonic() + max_hold(tier).total_seconds()
        self.heartbeat = threading.Thread(
            target=_keep, args=(db.get_bind(), tier, token, self.stop, BEAT_S, until),
            name=f"{tier}-beat", daemon=True,
        )
        self.heartbeat.start()


def _take(
    db: Session, tier: str, yield_to: str | None, who: str | None = None, on_replace=None,
) -> _Held | None:
    token = acquire(db, tier, yield_to=yield_to, who=who, on_replace=on_replace)
    return _Held(db, tier, token) if token is not None else None


def _let_go(held_lease: _Held) -> None:
    """Stop the heartbeat and join it before the release, so no beat in
    flight meets a row that is already gone."""
    held_lease.stop.set()
    held_lease.heartbeat.join()
    release(held_lease.db, held_lease.tier, held_lease.token)


@contextmanager
def holding(
    db: Session, tier: str, *, yield_to: str | None = None, who: str | None = None, on_replace=None,
) -> Iterator[str | None]:
    """Hold the lease for the enclosed work, beating it throughout (for its
    tier's max_hold, see _keep); yields the token, or None (and holds
    nothing) when acquire refused."""
    held_lease = _take(db, tier, yield_to, who, on_replace)
    if held_lease is None:
        yield None
        return
    try:
        yield held_lease.token
    except BaseException:
        # The holder failed: its uncommitted work on this session isn't the
        # release's to commit — the release below commits on `db`. A
        # rollback that fails too mustn't replace the holder's error.
        try:
            db.rollback()
        except Exception:
            logger.exception("Rolling back the %s lease holder's work failed", tier)
        raise
    finally:
        _let_go(held_lease)


# Why a lease couldn't be taken (refusal_code).
REFUSED_BY_RESET, REFUSED_HELD, REFUSED_BUSY = "data_reset", "held_elsewhere", "busy"


def _refused(db: Session, tier: str) -> tuple[str, str | None]:
    """(refusal_code, the holder when it is REFUSED_HELD)."""
    if held(db, DATA_RESET):
        return REFUSED_BY_RESET, None
    who = holder(db, tier)
    return (REFUSED_HELD, who) if who is not None else (REFUSED_BUSY, None)


def refusal_code(db: Session, tier: str) -> str:
    """Why `tier` couldn't be taken, read just after acquire refused."""
    return _refused(db, tier)[0]


def refusal_text(code: str, tier: str | None = None, who: str | None = None) -> str:
    """A refusal_code, as a skip message says it — naming the holder, when
    it is another run of `tier`'s job: `who` (lease.holder), or the tier's
    job."""
    who = who or (TIERS[tier] if tier else "another run of it")
    return {
        REFUSED_BY_RESET: (
            "an admin data reset holds the database — if none is running, one died mid-wipe and "
            "its lease lapses within the half hour"
        ),
        REFUSED_HELD: f"{who} is already running (this process or another)",
        REFUSED_BUSY: "the database stayed locked by another writer",
    }[code]


def refusal(db: Session, tier: str) -> str:
    """refusal_code, as a skip message says it, naming the holder."""
    return code_and_refusal(db, tier)[1]


def refused(db: Session, tier: str) -> "Granted":
    """A refusal read once, just after acquire refused: its words, its
    code, and the holder (for REFUSED_HELD) all from the same read, so a
    caller acting on one can't be told another."""
    code, who = _refused(db, tier)
    return Granted(refusal_text(code, tier, who), code=code, holder=who)


def code_and_refusal(db: Session, tier: str) -> tuple[str, str]:
    """(refusal_code, refusal) from one read, for a caller that acts on the
    code too."""
    code, who = _refused(db, tier)
    return code, refusal_text(code, tier, who)


class Granted:
    """What job() and job_async() yield: true while the lease is held; when
    it isn't, `why` says so (refusal), and for a refusal read from the
    lease row (refused), `code` is its refusal_code and `holder` who holds
    the lease (REFUSED_HELD only) — from the same read as `why`."""

    def __init__(self, why: str | None, *, code: str | None = None, holder: str | None = None) -> None:
        self.why = why
        self.code = code
        self.holder = holder

    def __bool__(self) -> bool:
        return self.why is None


def _log_skip(tier: str, who: str | None, granted: Granted) -> None:
    if not granted:
        logger.info("%s skipped: %s", who or TIERS[tier], granted.why)


@contextmanager
def job(tier: str, *, who: str | None = None) -> Iterator[Granted]:
    """A background job's lease, on its own session, yielding to the data
    reset: yields a Granted, true while held, false — hold nothing, skip the
    work — when a reset is running, another process runs the same job, or
    the database stayed busy (its `why`). A refusal is logged as `who`'s
    skip (the tier's job, by default)."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        with holding(db, tier, yield_to=DATA_RESET, who=who) as token:
            granted = Granted(None) if token is not None else refused(db, tier)
            _log_skip(tier, who, granted)
            yield granted
    finally:
        db.close()


class _Taking:
    """A job_async take in flight, handed between the worker thread that
    takes and the caller that may stop waiting for it: whichever of the two
    finishes second lets go of what was taken, so it is never stranded."""

    def __init__(self, tier: str, who: str | None) -> None:
        self.tier, self.who = tier, who
        self.lock = threading.Lock()
        self.abandoned = False
        self.result: "tuple[Session, _Held | None, Granted | None] | None" = None

    def take(self) -> "tuple[Session, _Held | None, Granted | None]":
        from app.database import SessionLocal

        db = SessionLocal()
        try:
            held_lease = _take(db, self.tier, DATA_RESET, self.who)
            result = (db, held_lease, None if held_lease is not None else refused(db, self.tier))
        except BaseException:
            db.close()
            raise
        with self.lock:
            self.result, abandoned = result, self.abandoned
        if abandoned:
            _let_go_and_close(db, held_lease)
        return result

    def abandon(self) -> None:
        with self.lock:
            self.abandoned, result = True, self.result
        if result is not None:
            threading.Thread(target=_let_go_and_close, args=result[:2], daemon=True).start()


def _let_go_and_close(db: Session, held_lease: "_Held | None") -> None:
    try:
        if held_lease is not None:
            _let_go(held_lease)
    finally:
        db.close()


@asynccontextmanager
async def job_async(tier: str, *, who: str | None = None) -> AsyncIterator[Granted]:
    """job() for async code: the same lease, with its session and all its
    database work in worker threads, off the event loop, which serves every
    request. Cancellation can't strand anything: the take and the release
    each run to completion in their thread whatever happens to the await,
    and a take the caller stopped waiting for is let go of (_Taking)."""
    import asyncio

    taking = _Taking(tier, who)
    try:
        db, held_lease, refusal_ = await asyncio.shield(asyncio.to_thread(taking.take))
    except asyncio.CancelledError:
        taking.abandon()
        raise
    try:
        granted = Granted(None) if held_lease is not None else refusal_
        _log_skip(tier, who, granted)
        yield granted
    finally:
        await asyncio.shield(asyncio.to_thread(_let_go_and_close, db, held_lease))


# A job run from more than one entry point in this process (a scheduled
# job, and a step of a nightly pipeline) is guarded twice: by an in-process
# tracker (run_tracker.PipelineRunTracker) that the entry points share, and
# by its lease, against a run in another process. Every entry point takes
# them the same way:
#   1. Checks the tracker, holding nothing: a run going in this process
#      refuses before anything touches its lease row — which acquire would
#      replace were that run's beats held up, ending its lease for good.
#   2. Takes the lease.
#   3. Starts the tracker. Only a holder of the lease starts it, so nothing
#      can have started it since the check; a run it replaces is one the
#      check presumed hung.
# So a refused entry point holds nothing another would be refused by. A
# tracked run is presumed hung at the lease's max_hold, where its lease
# stops being renewed, so the two guards agree on when to proceed past it —
# and so the work ends by then: tracked_job_async and run_tracked cut it off
# at its next await (CutOff), and a synchronous stretch between awaits that
# could run long checks deadline() itself.


class CutOff(Exception):
    """A tracked job's work stopped at max_hold, where its guards stop
    holding. Not a TimeoutError: a request inside the work raising one is a
    failure, and is reported as that."""


def deadline(tier: str) -> float:
    """time.monotonic() at which work started now under `tier`'s guards
    must stop: for a synchronous stretch the cut-off can't interrupt (it
    fires only at an await)."""
    import time

    return time.monotonic() + max_hold(tier).total_seconds()


def _tracker_refusal(tier: str, tracker, who: str | None) -> Granted | None:
    if not tracker.busy(hung_after=max_hold(tier)):
        return None
    refused = Granted(f"{tracker.holder or TIERS[tier]} is already running in this process")
    _log_skip(tier, who, refused)
    return refused


@contextmanager
def _slot(tier: str, tracker, who: str | None) -> Iterator[None]:
    past = tracker.age
    token = tracker.start(holder=who or TIERS[tier])
    if past is not None:
        logger.warning(
            "%s: the run going in this process has been running for %s — presumed hung, proceeding",
            who or TIERS[tier], past,
        )
    try:
        yield
    finally:
        tracker.stop(token)


@contextmanager
def tracked_job(tier: str, tracker, *, who: str | None = None) -> Iterator[Granted]:
    """`tracker` and job() (see above): true while both are held. The caller
    bounds its own work (run_tracked does)."""
    refused = _tracker_refusal(tier, tracker, who)
    if refused is not None:
        yield refused
        return
    with job(tier, who=who) as granted:
        if not granted:
            yield granted
            return
        with _slot(tier, tracker, who):
            yield granted


@asynccontextmanager
async def _bounded(tier: str, who: str | None) -> AsyncIterator[None]:
    """Cut the enclosed work off at max_hold (CutOff)."""
    import asyncio

    limit = max_hold(tier)
    try:
        async with asyncio.timeout(limit.total_seconds()) as scope:
            yield
    except TimeoutError:
        if scope.expired():
            raise CutOff(f"{who or TIERS[tier]} cut off after {limit}, where its guards stop holding") from None
        raise


@asynccontextmanager
async def tracked_job_async(tier: str, tracker, *, who: str | None = None) -> AsyncIterator[Granted]:
    """`tracker` and job_async() (see above): true while both are held, and
    the body cut off (CutOff) at max_hold, when they stop holding."""
    refused = _tracker_refusal(tier, tracker, who)
    if refused is not None:
        yield refused
        return
    async with job_async(tier, who=who) as granted:
        if not granted:
            yield granted
            return
        with _slot(tier, tracker, who):
            async with _bounded(tier, who):
                yield granted


def run_tracked(tier: str, tracker, work, *, who: str | None = None):
    """A scheduled job's whole run, from a thread: under tracked_job, the
    coroutine `work()` on an event loop of its own, cut off at max_hold.
    Returns what it returned; None when refused (logged) or cut off (logged
    as a warning). Its failures raise."""
    import asyncio

    async def bounded():
        async with _bounded(tier, who):
            return await work()

    with tracked_job(tier, tracker, who=who) as granted:
        if not granted:
            return None
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(bounded())
        except CutOff as cut:
            logger.warning("%s — the next run starts afresh", cut)
            return None
        finally:
            loop.close()
