"""Daily Run service — tracer bullet (T19, issue #19; spec #17 US1/US3/US5).

Plain-Python orchestration of one Daily Run: it checks the session, reads
seeded conversations through the seven-operation ``LinkedInClient``
interface, saves inbound replies exactly once via the existing
``source_event_key`` dedup, and records the run itself (start/end, status,
phase reached, stop reason, read/write counts) in ``daily_runs``.

Hard-stop scaffolding is active from the first slice: the configurable read
cap stops the run, and every stop is logged with phase, reason, and time
(also persisted on the run record). This is the mock stage of the staged
boundary (ADR-003): the injected client is an in-process fake; no real
LinkedIn is touched.
"""

from logging_config import get_logger
from services import conversation_service
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import daily_runs as daily_runs_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo

logger = get_logger(__name__)

DEFAULT_READ_CAP = 50

PHASE_SESSION = "session"
PHASE_READ_CONVERSATIONS = "read-conversations"
PHASE_READ_MESSAGES = "read-messages"
PHASE_SAVE = "save"
PHASE_COMPLETE = "complete"

REASON_READ_CAP = "read-cap-reached"
REASON_SESSION_NOT_AUTHENTICATED = "session-not-authenticated"

STATUS_COMPLETED = "completed"
STATUS_STOPPED = "stopped"
STATUS_FAILED = "failed"

_FINALIZE_ACTIONS = {
    STATUS_COMPLETED: "daily_run_completed",
    STATUS_STOPPED: "daily_run_stopped",
    STATUS_FAILED: "daily_run_failed",
}

SOURCE_DAILY_RUN = "daily-run"
DIRECTION_INBOUND = conversation_service.DIRECTION_INBOUND


def list_runs(conn):
    """Return all run records, newest first (run history)."""
    return daily_runs_repo.list_runs(conn)


def run_daily(conn, *, client, read_cap=DEFAULT_READ_CAP, actor="user"):
    """Execute one Daily Run and return its stored run record.

    Reads go through ``client`` only; every write goes through
    ``conversation_service`` inside its own transaction (idempotent by
    ``source_event_key``). The run record is created before any read and
    finalized on completion, hard stop, or failure.
    """
    if read_cap < 1:
        raise ValueError(f"read_cap must be >= 1; got {read_cap!r}")

    run = daily_runs_repo.create(conn, phase=PHASE_SESSION)
    audit_repo.write_audit(
        conn,
        entity_type="daily_run",
        entity_id=run["id"],
        action="daily_run_started",
        actor=actor,
        metadata={"phase": PHASE_SESSION, "at": now_iso()},
    )
    conn.commit()

    phase = PHASE_SESSION
    read_count = 0
    write_count = 0
    stop_reason = None
    stop_phase = None
    status = STATUS_COMPLETED

    try:
        session = client.session_status()
        if not session.get("authenticated"):
            stop_reason = REASON_SESSION_NOT_AUTHENTICATED
            raise _HardStop(stop_reason)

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
            messages = client.read_messages(conversation["conversation_id"])
            read_count += len(messages)
            read.append((conversation, messages))

        # Save phase: matched prospects only; inbound replies only, exactly
        # once via source_event_key (unmatched conversations are skipped).
        phase = PHASE_SAVE
        for conversation, messages in read:
            prospect = _match_prospect(conn, conversation)
            if prospect is None:
                continue
            for message in messages:
                if message.get("direction") != DIRECTION_INBOUND:
                    continue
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

        if stop_reason is not None:
            status = STATUS_STOPPED
            phase = stop_phase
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
    return run


class _HardStop(Exception):
    """Internal control flow for a deliberate stop (cap, session)."""


def _finalize(conn, run_id, *, status, phase, stop_reason, read_count, write_count, actor):
    """Stamp the run's end state, write the lifecycle audit row, commit."""
    run = daily_runs_repo.finish(
        conn,
        run_id,
        status=status,
        phase=phase,
        stop_reason=stop_reason,
        read_count=read_count,
        write_count=write_count,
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


def _match_prospect(conn, conversation):
    """Return the prospect for a conversation's participant, or ``None``.

    Exact (normalized) LinkedIn profile-URL match; an unknown participant is
    skipped and never creates a prospect.
    """
    person = people_repo.find_by_linkedin_url(conn, conversation.get("profile_url"))
    if person is None:
        return None
    return prospects_repo.find_by_person(conn, person["id"])
