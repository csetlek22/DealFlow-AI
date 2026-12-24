"""Daily Run service — tracer bullet (T19, issue #19; spec #17 US1/US3/US5).

Plain-Python orchestration of one Daily Run: it checks the session, reads
seeded conversations through the seven-operation ``LinkedInClient``
interface, saves inbound replies exactly once via the existing
``source_event_key`` dedup, and records the run itself (start/end, status,
phase reached, stop reason, read/write counts) in ``daily_runs``.

After the reads it extracts evidence for every prospect that received new
replies in this run (T25, issue #25): the existing Evidence service records
claims with its usual dedup keys and provenance (``extract_evidence``), so a
re-run over the same replies never duplicates a claim.

It then stages reply drafts (T20, issue #20): one structured Copilot
call per Idea bundles that Idea's stored conversations, and the resulting
drafts are staged versioned in ``reply_drafts``, grouped per Idea in the
run's output. Staging is reads + staging-table writes only — nothing is ever
sent (ADR-003, mock stage).

Before staging, the run executes the operator-approved drafts (T22, issue
#22): one at a time through the client, each verified by reading the same
conversation back in the same run — only an observed match counts as sent,
anything else lands as ``uncertain`` and is never retried (see
``send_service``). Approved sends run before staging so an approval can
never be superseded by a fresh draft in the same run.

Hard-stop scaffolding is active from the first slice: the configurable read
cap stops the run, and every stop is logged with phase, reason, and time
(also persisted on the run record). This is the mock stage of the staged
boundary (ADR-003): the injected client is an in-process fake; no real
LinkedIn is touched.
"""

from agents import conversation_copilot as copilot
from config import ConfigError
from domain.connection_state import GateViolation
from logging_config import get_logger
from services import (
    approval_service,
    conversation_service,
    evidence_service,
    reply_draft_service,
    send_service,
)
from storage.repositories import ideas as ideas_repo
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import daily_runs as daily_runs_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo
from storage.repositories import reply_drafts as drafts_repo

logger = get_logger(__name__)

DEFAULT_READ_CAP = 50
DEFAULT_WRITE_CAP = 10

PHASE_SESSION = "session"
PHASE_READ_CONVERSATIONS = "read-conversations"
PHASE_READ_MESSAGES = "read-messages"
PHASE_SAVE = "save"
PHASE_EVIDENCE = "evidence"
PHASE_SEND = "send"
PHASE_DRAFT = "draft"
PHASE_COMPLETE = "complete"

REASON_READ_CAP = "read-cap-reached"
REASON_WRITE_CAP = "write-cap-reached"
REASON_SESSION_NOT_AUTHENTICATED = "session-not-authenticated"
# The client detected a security/standing problem on the session itself
# (CAPTCHA or identity challenge, account restriction): a logged hard stop,
# never a generic failure (spec #17 US4/US5).
REASON_SESSION_CHALLENGE = "session-challenge"
REASON_SESSION_RESTRICTED = "session-restricted"
# Three consecutive selector/parse failures mean the page shape we read is
# broken: stop hard rather than grind through garbage.
REASON_REPEATED_PARSE_FAILURE = "repeated-parse-failure"
REPEATED_FAILURE_LIMIT = 3
# A run whose process died before it could finalize (spec #17 US26,
# issue #23): recovered by the next manual run, never resumed in place.
REASON_INTERRUPTED = "interrupted"

STATUS_COMPLETED = "completed"
STATUS_STOPPED = "stopped"
STATUS_FAILED = "failed"
STATUS_RUNNING = "running"

_FINALIZE_ACTIONS = {
    STATUS_COMPLETED: "daily_run_completed",
    STATUS_STOPPED: "daily_run_stopped",
    STATUS_FAILED: "daily_run_failed",
}

ACTION_INTERRUPTED = "daily_run_interrupted"
ACTION_CONTINUED = "daily_run_continued_after_interruption"
# A conversation participant we could not match (US14): flagged for manual
# review with its profile URL/name in the metadata.
ACTION_UNMATCHED_PARTICIPANT = "daily_run_unmatched_participant"

SOURCE_DAILY_RUN = "daily-run"
DIRECTION_INBOUND = conversation_service.DIRECTION_INBOUND


def list_runs(conn):
    """Return all run records, newest first (run history)."""
    return daily_runs_repo.list_runs(conn)


def run_daily(
    conn,
    *,
    client,
    read_cap=DEFAULT_READ_CAP,
    write_cap=DEFAULT_WRITE_CAP,
    model=None,
    actor="user",
):
    """Execute one Daily Run and return its run output.

    Reads go through ``client`` only; every write goes through a service
    inside its own transaction (idempotent by ``source_event_key``). The run
    record is created before any read and finalized on completion, hard stop,
    or failure.

    ``write_cap`` bounds every write of one run — saved replies and staged
    drafts both count — and hard-stops the run when the budget is exhausted
    while work remains (a stop reason of ``write-cap-reached``). The
    browser-backed client keeps its own configured mutation caps as a
    backstop; this gate bounds the application side.

    The return value is the run record plus the staging output: ``drafts``
    (staged reply drafts grouped per Idea, processing order),
    ``draft_errors`` (per-Idea staging failure reasons), ``draft_error``
    (a global reason such as missing LLM credentials that skipped the pass),
    and the execution outcome: ``sent`` (approved drafts whose delivery was
    confirmed by reading the conversation back) and ``uncertain`` (sends that
    failed or were never observed — operator resolution, never retried).
    """
    if read_cap < 1:
        raise ValueError(f"read_cap must be >= 1; got {read_cap!r}")
    if write_cap < 1:
        raise ValueError(f"write_cap must be >= 1; got {write_cap!r}")

    run = daily_runs_repo.create(conn, phase=PHASE_SESSION)
    # AC3 (issue #23): this fresh manual run declares, in its own audit
    # trail, that it continued after an interruption — with the reason —
    # and any run record left stuck ``running`` by process death is
    # finalized as interrupted first (never resumed in place).
    interrupted = _recover_interrupted_runs(conn, run_id=run["id"], actor=actor)
    audit_repo.write_audit(
        conn,
        entity_type="daily_run",
        entity_id=run["id"],
        action="daily_run_started",
        actor=actor,
        metadata={"phase": PHASE_SESSION, "at": now_iso()},
    )
    if interrupted is not None:
        audit_repo.write_audit(
            conn,
            entity_type="daily_run",
            entity_id=run["id"],
            action=ACTION_CONTINUED,
            actor=actor,
            metadata={
                "interrupted_run_id": interrupted["id"],
                "interrupted_phase": interrupted["phase"],
                "reason": interrupted["reason"],
                "at": now_iso(),
            },
        )
    conn.commit()

    # T21 (spec #17 US20): approvals past their TTL revert to pending before
    # this run could treat them as executable.
    approval_service.expire_stale(conn, actor=actor)
    # A send interrupted by a crash is never re-executed: strand it as
    # uncertain for the operator before this run executes anything.
    send_service.recover_in_flight(conn, actor=actor)

    phase = PHASE_SESSION
    read_count = 0
    write_count = 0
    stop_reason = None
    stop_phase = None
    status = STATUS_COMPLETED
    drafts_by_idea = {}
    draft_errors = {}
    draft_error = None
    sent_ids = []
    uncertain_ids = []
    new_reply_prospects = []
    evidence_counts = {}
    unmatched = 0
    consecutive_failures = 0

    try:
        session = client.session_status()
        session_stop = _session_stop_reason(session)
        if session_stop is not None:
            raise _HardStop(session_stop)

        phase = PHASE_READ_CONVERSATIONS
        conversations = client.read_conversations()

        # Read phase: read conversation by conversation until the cap. The cap
        # is checked between conversations (one read_messages call is atomic),
        # so a run reads at most one conversation past the cap boundary.
        phase = PHASE_READ_MESSAGES
        read = []
        for conversation in conversations:
            if read_count >= read_cap:
                stop_reason = REASON_READ_CAP
                stop_phase = phase
                break
            conversation_id = conversation.get("conversation_id")
            messages = None
            if conversation_id:
                try:
                    messages = client.read_messages(conversation_id)
                except Exception as exc:  # selector/parse failure on the page
                    logger.warning(
                        "daily run conversation read failed",
                        extra={
                            "run_id": run["id"],
                            "conversation_id": conversation_id,
                            "error": type(exc).__name__,
                            "at": now_iso(),
                        },
                    )
            if messages is None:
                # Three in a row means the page shape we read is broken:
                # hard stop with a reason instead of failing generically.
                consecutive_failures += 1
                if consecutive_failures >= REPEATED_FAILURE_LIMIT:
                    stop_reason = REASON_REPEATED_PARSE_FAILURE
                    stop_phase = phase
                    break
                continue
            consecutive_failures = 0
            read_count += len(messages)
            read.append((conversation, messages))

        # Save phase: matched prospects only; inbound replies only, exactly
        # once via source_event_key (unmatched conversations are skipped).
        phase = PHASE_SAVE
        for conversation, messages in read:
            prospect = _match_prospect(conn, conversation)
            if prospect is None:
                # US14: an unmatched participant is recorded visibly (audit
                # row + run count) for manual review — never a silent skip,
                # and never a person/prospect created on our side.
                unmatched += 1
                audit_repo.write_audit(
                    conn,
                    entity_type="daily_run",
                    entity_id=run["id"],
                    action=ACTION_UNMATCHED_PARTICIPANT,
                    actor=actor,
                    metadata={
                        "conversation_id": conversation.get("conversation_id"),
                        "name": conversation.get("participant_name"),
                        "profile_url": conversation.get("profile_url"),
                        "reason": "no matching prospect",
                        "at": now_iso(),
                    },
                )
                conn.commit()
                continue
            for message in messages:
                if message.get("direction") != DIRECTION_INBOUND:
                    continue
                if write_count >= write_cap:
                    # Write budget exhausted with a write still pending: hard
                    # stop (mirrors the read cap's between-unit check).
                    stop_reason = REASON_WRITE_CAP
                    stop_phase = phase
                    break
                result = conversation_service.record_message(
                    conn,
                    prospect_id=prospect["id"],
                    direction=DIRECTION_INBOUND,
                    content=message["content"],
                    source=SOURCE_DAILY_RUN,
                    source_event_key=(
                        f"linkedin:{conversation['conversation_id']}:"
                        f"{message['message_id']}"
                    ),
                )
                if result["created"]:
                    write_count += 1
                    if prospect["id"] not in new_reply_prospects:
                        new_reply_prospects.append(prospect["id"])

        # Evidence phase (spec #17 US30, issue #25): replies saved in this
        # run are extracted through the existing Evidence service — same
        # dedup keys, same provenance as the conversation Copilot. A
        # pre-acceptance prospect is skipped (the database's rules are the
        # source of truth); a hard stop never reaches this phase.
        if stop_reason is None and new_reply_prospects:
            phase = PHASE_EVIDENCE
            evidence_counts = _extract_run_evidence(
                conn, new_reply_prospects, model=model, actor=actor
            )

        # Execute the operator-approved sends (T22): one at a time, each
        # verified by reading the conversation back in this same run. Runs
        # before staging so an approval is never superseded in-flight.
        if stop_reason is None:
            phase = PHASE_SEND
            result = send_service.execute_approved(
                conn,
                client=client,
                conversations=conversations,
                run_id=run["id"],
                write_budget=write_cap - write_count,
                actor=actor,
            )
            read_count += result["reads"]
            write_count += result["writes"]
            sent_ids = result["sent"]
            uncertain_ids = result["uncertain"]
            if result["cap_hit"]:
                # Approved work remains and the write budget is gone: the
                # cap is a hard stop — logged with phase and reason below.
                stop_reason = REASON_WRITE_CAP
                stop_phase = phase

        if stop_reason is not None:
            status = STATUS_STOPPED
            phase = stop_phase
            _log_hard_stop(run["id"], phase=phase, reason=stop_reason)
        else:
            # Draft phase: one structured Copilot call per Idea, staging only.
            # Hard stops (cap/session) never reach it; a stopped run stops
            # before anything is drafted.
            phase = PHASE_DRAFT
            drafts_by_idea, draft_errors, draft_error, stage_stop = (
                _stage_reply_drafts(
                    conn,
                    run_id=run["id"],
                    model=model,
                    actor=actor,
                    write_budget=write_cap - write_count,
                    consecutive_failures=consecutive_failures,
                )
            )
            write_count += sum(len(v) for v in drafts_by_idea.values())
            if stage_stop is not None:
                status = STATUS_STOPPED
                stop_reason = stage_stop
                stop_phase = PHASE_DRAFT
                phase = PHASE_DRAFT
                _log_hard_stop(run["id"], phase=phase, reason=stop_reason)
            else:
                phase = PHASE_COMPLETE
    except _HardStop as stop:
        status = STATUS_STOPPED
        stop_reason = str(stop)
        _log_hard_stop(run["id"], phase=phase, reason=stop_reason)
    except Exception as exc:
        status = STATUS_FAILED
        stop_reason = str(exc) or type(exc).__name__
        logger.exception(
            "daily run failed",
            extra={
                "run_id": run["id"],
                "phase": phase,
                "reason": stop_reason,
                "at": now_iso(),
            },
        )
        _finalize(
            conn,
            run["id"],
            status=status,
            phase=phase,
            stop_reason=stop_reason,
            read_count=read_count,
            write_count=write_count,
            unmatched_count=unmatched,
            actor=actor,
        )
        raise

    run = _finalize(
        conn,
        run["id"],
        status=status,
        phase=phase,
        stop_reason=stop_reason,
        read_count=read_count,
        write_count=write_count,
        unmatched_count=unmatched,
        actor=actor,
    )
    logger.info(
        "daily run finished",
        extra={
            "run_id": run["id"],
            "status": status,
            "phase": phase,
            "reason": stop_reason,
            "read_count": read_count,
            "write_count": write_count,
            "at": now_iso(),
        },
    )
    return _output(
        run,
        drafts=drafts_by_idea,
        draft_errors=draft_errors,
        draft_error=draft_error,
        sent=sent_ids,
        uncertain=uncertain_ids,
        evidence=evidence_counts,
    )


def _output(run, *, drafts, draft_errors, draft_error, sent=None, uncertain=None,
            evidence=None):
    """Attach the staging + send output to the run record."""
    return {
        **dict(run),
        "drafts": drafts,
        "draft_errors": draft_errors,
        "draft_error": draft_error,
        "sent": list(sent or []),
        "uncertain": list(uncertain or []),
        "evidence": dict(evidence or {}),
    }


def _extract_run_evidence(conn, prospect_ids, *, model, actor):
    """Extract evidence for each prospect that received new replies.

    Returns ``{prospect_id: evidence_count}``. A prospect the acceptance gate
    excludes is skipped with a warning (rules are the database's source of
    truth); missing LLM credentials are reported per prospect by the service
    and skipped here — neither ever fails the run. Evidence rows are
    internal records, not outbound actions, so they do not consume the
    run's write budget.
    """
    counts = {}
    for prospect_id in prospect_ids:
        try:
            result = evidence_service.extract_evidence(
                conn, prospect_id=prospect_id, model=model, actor=actor
            )
        except GateViolation as exc:
            logger.warning(
                "daily run evidence skipped: %s",
                exc,
                extra={"prospect_id": prospect_id, "at": now_iso()},
            )
            continue
        except Exception as exc:  # evidence is best-effort, never fatal
            logger.warning(
                "daily run evidence extraction failed: %s",
                type(exc).__name__,
                extra={"prospect_id": prospect_id, "at": now_iso()},
            )
            continue
        if result["error"]:
            logger.warning(
                "daily run evidence extraction skipped: %s",
                result["error"],
                extra={"prospect_id": prospect_id, "at": now_iso()},
            )
            continue
        counts[prospect_id] = len(result["evidence"])
    return counts


def _stage_reply_drafts(
    conn, *, run_id, model, actor, write_budget=None, consecutive_failures=0
):
    """Walk the active Ideas sequentially: one call per Idea, staging only.

    Returns ``(drafts_by_idea, draft_errors, draft_error, stop_reason)``:
    staged drafts grouped per Idea in processing order, a per-Idea reason
    for each failed staging pass (malformed output stages nothing for that
    Idea), a global reason that skipped the whole pass (missing LLM
    credentials), and a reason to hard-stop the run — ``write-cap-reached``
    when the write budget ran out with staging work still pending (inside a
    batch, not just between Ideas) or ``repeated-parse-failure`` after
    three consecutive malformed batches — else ``None``.

    ``consecutive_failures`` continues the run's read/parse-failure streak:
    a malformed batch extends it, a clean staging pass clears it.
    """
    if not _has_staging_work(conn):
        return {}, {}, None, None
    try:
        model = copilot.resolve_model(model)
    except ConfigError:
        logger.warning(
            "reply drafting skipped: LLM credentials missing",
            extra={"run_id": run_id, "at": now_iso()},
        )
        return {}, {}, reply_draft_service.ERROR_MISSING_CREDENTIALS, None

    drafts_by_idea = {}
    errors = {}
    for idea in ideas_repo.list_ideas(conn):
        if write_budget is not None and write_budget <= 0 and _has_staging_work(conn):
            return drafts_by_idea, errors, None, REASON_WRITE_CAP
        result = reply_draft_service.stage_idea_replies(
            conn,
            run_id=run_id,
            idea_id=idea["id"],
            model=model,
            actor=actor,
            write_budget=write_budget,
        )
        if result["error"] == reply_draft_service.ERROR_MALFORMED:
            errors[idea["id"]] = result["error"]
            consecutive_failures += 1
            if consecutive_failures >= REPEATED_FAILURE_LIMIT:
                return drafts_by_idea, errors, None, REASON_REPEATED_PARSE_FAILURE
        else:
            consecutive_failures = 0
            if result["error"]:
                errors[idea["id"]] = result["error"]
            elif result["drafts"]:
                drafts_by_idea[idea["id"]] = result["drafts"]
                if write_budget is not None:
                    write_budget -= len(result["drafts"])
        if result["truncated"]:
            # This Idea's batch spent the last of the budget with drafts
            # still pending: the cap is hit inside the batch, not only
            # between Ideas — hard stop the run.
            return drafts_by_idea, errors, None, REASON_WRITE_CAP
    return drafts_by_idea, errors, None, None


def _has_staging_work(conn):
    """True when any active Idea has a stored person-level conversation."""
    return drafts_repo.has_staging_work(conn)


class _HardStop(Exception):
    """Internal control flow for a deliberate stop (cap, session)."""


def _recover_interrupted_runs(conn, *, run_id, actor, now=None):
    """Finalize run records left behind by a dead process (issue #23).

    A run whose process died before ``_finalize`` could run stays
    ``running`` forever — corrupt history. The next manual run sweeps
    every such record to ``stopped`` with reason ``interrupted`` (its own
    audit row), and returns the *latest* prior run if it ended as an
    interruption (stuck ``running`` or finalized ``failed``) so the caller
    can state the continuation in the new run's audit trail. Deliberate
    stops and completions are not interruptions.
    """
    rows = daily_runs_repo.list_other_runs(conn, before_run_id=run_id)
    if not rows:
        return None

    latest = rows[0]
    for row in rows:
        if row["status"] != STATUS_RUNNING:
            continue
        daily_runs_repo.finish(
            conn,
            row["id"],
            status=STATUS_STOPPED,
            phase=row["phase"],
            stop_reason=REASON_INTERRUPTED,
            read_count=0,
            write_count=0,
            now=now,
        )
        audit_repo.write_audit(
            conn,
            entity_type="daily_run",
            entity_id=row["id"],
            action=ACTION_INTERRUPTED,
            actor=actor,
            metadata={
                "phase": row["phase"],
                "reason": REASON_INTERRUPTED,
                "at": now or now_iso(),
            },
        )

    if latest["status"] == STATUS_RUNNING:
        return {
            "id": latest["id"],
            "phase": latest["phase"],
            "reason": REASON_INTERRUPTED,
        }
    if latest["status"] == STATUS_FAILED:
        return {
            "id": latest["id"],
            "phase": latest["phase"],
            "reason": latest["stop_reason"],
        }
    return None


def _finalize(conn, run_id, *, status, phase, stop_reason, read_count,
              write_count, unmatched_count=0, actor):
    """Stamp the run's end state, write the lifecycle audit row, commit."""
    run = daily_runs_repo.finish(
        conn,
        run_id,
        status=status,
        phase=phase,
        stop_reason=stop_reason,
        read_count=read_count,
        write_count=write_count,
        unmatched_count=unmatched_count,
    )
    audit_repo.write_audit(
        conn,
        entity_type="daily_run",
        entity_id=run_id,
        action=_FINALIZE_ACTIONS[status],
        actor=actor,
        metadata={
            "phase": phase,
            "reason": stop_reason,
            "read_count": read_count,
            "write_count": write_count,
            "unmatched": unmatched_count,
            "at": now_iso(),
        },
    )
    conn.commit()
    return run


def _log_hard_stop(run_id, *, phase, reason):
    """Log a hard stop with phase, reason, and time (spec #17 US3)."""
    logger.warning(
        "daily run hard stop",
        extra={"run_id": run_id, "phase": phase, "reason": reason, "at": now_iso()},
    )


def _session_stop_reason(session):
    """Map the client's session state to a hard-stop reason, or ``None``.

    The seven-operation client reports security problems on the session
    itself inside ``session_status()``'s state enum (spec #17 US4/US5): a
    CAPTCHA/identity challenge, an account restriction, and a forced logout
    / login redirect each stop the run at the session phase with their own
    logged reason — never a generic failure.
    """
    state = session.get("state", "active")
    if state == "challenge":
        return REASON_SESSION_CHALLENGE
    if state == "restricted":
        return REASON_SESSION_RESTRICTED
    if state == "logged-out" or not session.get("authenticated"):
        return REASON_SESSION_NOT_AUTHENTICATED
    return None


def _match_prospect(conn, conversation):
    """Return the prospect for a conversation's participant, or ``None``.

    Exact (normalized) LinkedIn profile-URL match; an unknown participant is
    skipped and never creates a prospect.
    """
    person = people_repo.find_by_linkedin_url(conn, conversation.get("profile_url"))
    if person is None:
        return None
    return prospects_repo.find_by_person(conn, person["id"])
