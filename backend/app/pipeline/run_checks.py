"""Post-run checks and alerts shared by the Senate and House pipelines:
whether every feed produced something (analyze/input_integrity), and one
ops alert each for members that failed and sponsorship records that went
unread. All non-fatal."""

import hashlib
import json
import logging
from typing import Any

from app.error_utils import count_source_failure, exception_summary
from app.models import HousePipelineRun, PipelineRun, ScoreSnapshot
from app.score_keeping import hold_record
from app.time_utils import utcnow
from app.ops_alerts import resolve_ops_alert, send_ops_alert

logger = logging.getLogger(__name__)


def check_inputs_arrived(db: Any, run: Any, model: Any, chamber: str) -> None:
    """input_integrity.check_inputs over ``chamber``'s stored members: its
    failures kept on the run record (the admin status reads them) and
    alerted; a clean check closes the chamber's open alert. Never raises."""
    try:
        from app.pipeline.analyze.input_integrity import check_inputs

        failures = check_inputs(db, model)
        run.ground_truth_failures = json.dumps(failures)
        db.commit()
        condition = f"inputs-missing-{chamber}"
        if not failures:
            resolve_ops_alert(condition)
            return
        send_ops_alert(
            f"{chamber.capitalize()} pipeline: a feed produced nothing ({len(failures)})",
            f"Run #{run.id}, over the serving members:\n"
            + "\n".join(f"- {f['input']}: {f['rationale']}" for f in failures),
            dedupe_key=f"{condition}-run-{run.id}",
            condition=condition,
        )
    except Exception:
        logger.exception("Input check failed (non-fatal)")


# How much of a member-failure alert is spelled out: an outage can fail a
# whole chamber, and the alert has to stay readable on a phone.
_FAILURE_IDS_SHOWN = 10
_FAILURE_KINDS_SHOWN = 8
_FAILURE_MESSAGE_CHARS = 200


def member_failure_condition(chamber: str) -> str:
    return f"member-failed-{chamber}"


def alert_member_failures(
    chamber: str, failures: list[tuple[str, BaseException]], *, close_when_clean: bool = True,
) -> None:
    """One ops alert per ``chamber`` run naming every member whose prepare
    or figures step raised, or the chamber's open one closed when none did.

    A failed member keeps the scorecard of the last run it passed, and
    until 2026-10-09 the count on the run record was the only trace: one
    senator failed every night from v6.31 on, and nobody saw it for a day.
    One alert per run, not per member, so an outage that fails the whole
    chamber is one alert; identical exceptions are grouped. Deduped on the
    set of (member, exception type): the same set the next night says
    nothing new, a changed set alerts again and supersedes the old one.
    ``close_when_clean=False`` for a run over only some members (a
    single-senator trigger): its having no failures says nothing about the
    others'. Never raises."""
    try:
        condition = member_failure_condition(chamber)
        if not failures:
            if close_when_clean:
                resolve_ops_alert(condition)
            return
        groups: dict[str, list[str]] = {}
        for member_id, exc in failures:
            detail = exception_summary(exc)
            if len(detail) > _FAILURE_MESSAGE_CHARS:
                detail = detail[: _FAILURE_MESSAGE_CHARS - 1] + "…"
            groups.setdefault(detail, []).append(member_id)
        kinds = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        lines = []
        for detail, ids in kinds[:_FAILURE_KINDS_SHOWN]:
            shown = ", ".join(ids[:_FAILURE_IDS_SHOWN])
            more = f", and {len(ids) - _FAILURE_IDS_SHOWN} more" if len(ids) > _FAILURE_IDS_SHOWN else ""
            lines.append(f"- {detail} ×{len(ids)}: {shown}{more}")
        if len(kinds) > _FAILURE_KINDS_SHOWN:
            rest = kinds[_FAILURE_KINDS_SHOWN:]
            lines.append(f"- and {len(rest)} other errors ({sum(len(ids) for _, ids in rest)} members)")
        identity = sorted({(member_id, type(exc).__name__) for member_id, exc in failures})
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
        n = len({member_id for member_id, _ in failures})
        send_ops_alert(
            f"{chamber.capitalize()} pipeline: {n} member{'s' if n != 1 else ''} failed",
            "These members keep the scorecard of the last run they passed:\n" + "\n".join(lines),
            dedupe_key=f"{condition}-{digest}",
            condition=condition,
        )
    except Exception:
        logger.exception("Member-failure alert failed (non-fatal)")


# The run table each chamber's members are processed in: the run kind a
# member's source failure is counted under.
_MEMBER_RUN_KINDS = {
    "senator": PipelineRun.__tablename__,
    "representative": HousePipelineRun.__tablename__,
}


def record_member_holds(db: Any, model: Any, entity_type: str, failures: list[tuple[str, BaseException]]) -> None:
    """Mark each member the run could not process as holding an earlier run's
    figures (``score_held``): the run of the member's latest snapshot, and the
    source the run could not read when the exception names one. The
    profile and compare page say so beside the figures; the next run that
    processes the member clears it (upsert). Never raises.

    A member who failed because a source refused or couldn't be read
    (ExpectedSourceFailure) is also counted, as a step "member" of the
    chamber's run, beside the steps record_exception counts."""
    try:
        today = utcnow().date().isoformat()
        run_kind = _MEMBER_RUN_KINDS.get(entity_type, entity_type)
        for member_id, exc in failures:
            count_source_failure(db, run_kind, "member", exc)
            row = db.get(model, member_id)
            if row is None:  # never stored: nothing is shown, so nothing is held
                continue
            snap = (
                db.query(ScoreSnapshot.date, ScoreSnapshot.algorithm_version)
                .filter(ScoreSnapshot.entity_type == entity_type, ScoreSnapshot.entity_id == member_id)
                .order_by(ScoreSnapshot.date.desc())
                .first()
            )
            row.score_held = hold_record(exc, today, snap.date if snap else None, snap.algorithm_version if snap else None)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Recording held figures failed (non-fatal)")


def unread_sponsorship_condition(chamber: str) -> str:
    return f"sponsorship-unread-{chamber}"


def alert_unread_sponsorship(
    chamber: str, unread_bills: list[str], carried: list[str], unmeasured: list[str],
    *, close_when_clean: bool = True,
) -> None:
    """One ops alert per ``chamber`` run for what Congress.gov couldn't give
    the run's bill and sponsorship reads, each degraded only itself: bill
    records that couldn't be read, each entry naming the part (actions:
    staged from the latest action; cosponsors: the bill left out of the
    cosponsorship graphs, not read as having none; summary / titles:
    classified from what was read),
    members whose sponsored legislation couldn't be read and were counted on
    their stored bills (``carried``), and members with none stored, whose
    bill figures went unmeasured (``unmeasured``).
    Until 2026-10-15 one such bill stopped the House read for 296 members.
    Deduped on what was named, so the same gap the next night says nothing
    new; the chamber's open alert is closed by a clean run (not a filtered
    one, ``close_when_clean=False``). Never raises."""
    try:
        condition = unread_sponsorship_condition(chamber)
        if not (unread_bills or carried or unmeasured):
            if close_when_clean:
                resolve_ops_alert(condition)
            return
        lines = []
        for label, ids in (
            ("bill records that couldn't be read (each degraded only itself)", unread_bills),
            ("members counted on their stored bills", carried),
            ("members with no stored bills (bill figures not measured)", unmeasured),
        ):
            if ids:
                shown = ", ".join(ids[:_FAILURE_IDS_SHOWN])
                more = f", and {len(ids) - _FAILURE_IDS_SHOWN} more" if len(ids) > _FAILURE_IDS_SHOWN else ""
                lines.append(f"- {len(ids)} {label}: {shown}{more}")
        digest = hashlib.sha256(
            json.dumps([sorted(unread_bills), sorted(carried), sorted(unmeasured)]).encode(),
        ).hexdigest()[:16]
        send_ops_alert(
            f"{chamber.capitalize()} pipeline: Congress.gov sponsorship data unread",
            "Each gap degraded only itself; no member was counted as having no bills:\n" + "\n".join(lines),
            dedupe_key=f"{condition}-{digest}",
            condition=condition,
        )
    except Exception:
        logger.exception("Unread-sponsorship alert failed (non-fatal)")
