"""Reply-draft staging service (T20, issue #20): one Idea, one Copilot call,
versioned staged drafts — reads and staging only, never an outbound action.

Each Daily Run pass is stateless: the batch is rebuilt from stored
Conversation Transcripts, the Idea's Playbook customizes the prompt, and the
latest staged draft/escalation state for each person is carried in as context
(continuity across runs). The structured output must parse — every ``prospect_id``
echoed back must belong to this Idea's batch — before a single row is staged;
a malformed response stages nothing and is reported.

Staging is transactional per Idea (drafts + audit commit atomically). New
versions freeze the previous one (content is never rewritten); a deterministic
operator-judgment trigger (meeting/pricing/...) stages an ``escalated`` row
instead of a customer-facing message, mirroring the conversation copilot's
escalation rule.
"""

from agents import reply_drafter
from domain import evidence as rules
from domain.transcript import render_transcript
from logging_config import get_logger
from services import approval_service, idea_service
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import conversation_events as events_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo
from storage.repositories import reply_drafts as drafts_repo

logger = get_logger(__name__)

# Lifecycle statuses: single import source is the reply-drafts repository
# (the table owns these states), never restated here.
STATUS_PROPOSED = drafts_repo.STATUS_PROPOSED
STATUS_ESCALATED = drafts_repo.STATUS_ESCALATED
STATUS_REPLACED = drafts_repo.STATUS_REPLACED

ERROR_MODEL = "model-error"
ERROR_MALFORMED = "malformed-output"
ERROR_MISSING_CREDENTIALS = "missing-credentials"


def stage_idea_replies(conn, *, run_id, idea_id, model, actor="user",
                       write_budget=None, eligible=None):
    """Stage one Idea's reply drafts from a single structured Copilot call.

    Returns ``{"drafts": [...], "error": None, "truncated": bool}`` on
    success (``drafts`` empty when nothing was warranted) or
    ``{"drafts": [], "error": <reason>, "truncated": False}`` when the
    structured output failed to parse (nothing staged) or the model call
    itself failed after its controlled retry. Commits its own transaction:
    staged drafts and the audit row land together or not at all.

    ``write_budget`` caps how many drafts this call may stage (the run's
    write budget): staging stops the moment the budget is spent and
    ``truncated`` reports that entries remained — one Idea's batch can never
    overshoot the run's write cap.
    """
    idea = ideas_repo.get_idea(conn, idea_id)
    if idea is None:
        raise ValueError(f"Idea not found: {idea_id}")
    config, _ = idea_service.get_playbook_config(conn, idea_id)
    batch = _build_batch(conn, idea_id)
    if eligible is not None:
        batch = [entry for entry in batch if entry["prospect_id"] in eligible]
    if not batch:
        # Nothing stored for this Idea: no call, nothing to stage.
        return {"drafts": [], "error": None, "truncated": False}

    try:
        result = reply_drafter.draft_replies(
            idea_hypothesis=idea["hypothesis"],
            config=config,
            conversations=batch,
            model=model,
        )
    except reply_drafter.ReplyDraftError as exc:
        logger.warning(
            "reply drafting failed for idea %s: %s", idea_id, type(exc).__name__
        )
        return _report_failure(
            conn, run_id=run_id, idea_id=idea_id, reason=ERROR_MODEL, actor=actor
        )

    # Parse gate: the whole batch must map back to this Idea's conversations
    # before anything is staged.
    known = {entry["prospect_id"] for entry in batch}
    wanted = {}
    for draft in result.drafts:
        if draft.prospect_id not in known:
            logger.warning(
                "malformed reply-draft batch for idea %s "
                "(prospect not in this Idea's conversations)",
                idea_id,
            )
            return _report_failure(
                conn,
                run_id=run_id,
                idea_id=idea_id,
                reason=ERROR_MALFORMED,
                actor=actor,
            )
        message = (draft.message or "").strip()
        if message:
            wanted.setdefault(draft.prospect_id, message)

    staged, escalated_count = [], 0
    blocked = []
    truncated = False
    now = now_iso()
    try:
        for entry in batch:
            if eligible is not None:
                # A new sync or operator decision during the model call invalidates the reply.
                pid = entry["prospect_id"]
                current = events_repo.list_events(conn, pid)
                latest = drafts_repo.latest(conn, pid)
                if not current or (current[-1]["id"], latest["id"] if latest else None) != eligible[pid]:
                    continue
                if prospects_repo.get_prospect(conn, pid)["idea_id"] != idea_id:
                    continue
            message = wanted.get(entry["prospect_id"])
            if entry["escalation"]:
                # Operator-judgment trigger wins over any drafted message:
                # stage the escalation for the human, never a customer-facing
                # draft.
                status, content, reason = STATUS_ESCALATED, "", entry["escalation"]
                escalated_count += 1
            elif message:
                # Rules gate (T21): a blocked person never becomes a pending
                # approval. The refusal is audited below — never silent.
                prospect = prospects_repo.get_prospect(conn, entry["prospect_id"])
                block = (
                    approval_service.block_reason(conn, prospect)
                    if prospect is not None
                    else approval_service.BLOCK_FUNNEL_STATE
                )
                if block is not None:
                    blocked.append((entry["prospect_id"], block))
                    continue
                status, content, reason = STATUS_PROPOSED, message, None
            else:
                continue
            if write_budget is not None and len(staged) >= write_budget:
                # Write budget spent with a draft still pending: stop staging
                # here (the run hard-stops on ``truncated``).
                truncated = True
                break
            staged.append(
                _insert_versioned(
                    conn,
                    run_id=run_id,
                    idea_id=idea_id,
                    prospect_id=entry["prospect_id"],
                    content=content,
                    language=config.language,
                    status=status,
                    escalation_reason=reason,
                    now=now,
                )
            )

        for prospect_id, block in blocked:
            audit_repo.write_audit(
                conn,
                actor=actor,
                action=approval_service.ACTION_BLOCKED,
                entity_type="prospect",
                entity_id=prospect_id,
                metadata={
                    "run_id": run_id,
                    "idea_id": idea_id,
                    "reason": block,
                    "at": now,
                },
            )

        if staged:
            audit_repo.write_audit(
                conn,
                actor=actor,
                action="reply_drafts_staged",
                entity_type="idea",
                entity_id=idea_id,
                metadata={
                    "run_id": run_id,
                    "staged": len(staged),
                    "escalated": escalated_count,
                    "versions": {
                        row["prospect_id"]: row["draft_version"]
                        for row in staged
                    },
                },
            )
    except Exception:
        # One Idea = one transaction: a failed write leaves no partial batch.
        conn.rollback()
        raise
    conn.commit()
    logger.info(
        "staged %s draft(s) for idea %s (run %s)",
        len(staged),
        idea_id,
        run_id,
    )
    return {"drafts": staged, "error": None, "truncated": truncated}


def _report_failure(conn, *, run_id, idea_id, reason, actor):
    """Audit (and commit) a staging failure; nothing was staged."""
    audit_repo.write_audit(
        conn,
        actor=actor,
        action="reply_draft_staging_failed",
        entity_type="idea",
        entity_id=idea_id,
        metadata={"run_id": run_id, "reason": reason},
    )
    conn.commit()
    return {"drafts": [], "error": reason, "truncated": False}


def _insert_versioned(
    conn,
    *,
    run_id,
    idea_id,
    prospect_id,
    content,
    language,
    status,
    escalation_reason,
    now,
):
    """Freeze the previous version (if any) and insert the new latest one."""
    prior = drafts_repo.latest(conn, prospect_id)
    version = (prior["draft_version"] + 1) if prior else 1
    if prior:
        frozen = STATUS_REPLACED if prior["status"] == STATUS_PROPOSED else prior["status"]
        drafts_repo.supersede_and_mark(conn, prospect_id, status=frozen, now=now)
    draft_id = drafts_repo.insert_draft(
        conn,
        run_id=run_id,
        idea_id=idea_id,
        prospect_id=prospect_id,
        content=content,
        language=language,
        draft_version=version,
        status=status,
        escalation_reason=escalation_reason,
        now=now,
    )
    return {
        "id": draft_id,
        "run_id": run_id,
        "idea_id": idea_id,
        "prospect_id": prospect_id,
        "content": content,
        "language": language,
        "draft_version": version,
        "is_latest": 1,
        "status": status,
        "escalation_reason": escalation_reason,
        "created_at": now,
        "updated_at": now,
    }


def _build_batch(conn, idea_id):
    """Rebuild this Idea's conversations from stored transcripts (stateless).

    Every person-level prospect with at least one stored conversation event is
    included, so a person attached after an earlier run is picked up
    automatically on the next run. Each entry carries the transcript, the
    latest staged draft state (continuity), and any current escalation trigger.
    """
    batch = []
    for row in prospects_repo.list_by_idea(conn, idea_id):
        if not row["person_id"]:
            continue  # org-level prospect: no contact to draft for
        events = events_repo.list_events(conn, row["id"])
        if not events:
            continue  # no conversation yet: nothing to draft from
        person = people_repo.get_person(conn, row["person_id"])
        batch.append(
            {
                "prospect_id": row["id"],
                "contact": person["name"] if person else "",
                "state": row["state"],
                "transcript": render_transcript(events),
                "prior_draft": _prior_state(
                    drafts_repo.latest(conn, row["id"])
                ),
                "escalation": rules.find_escalation(events),
            }
        )
    return batch


def _prior_state(prior):
    """The latest staged draft/escalation state carried across runs."""
    if prior is None:
        return None
    return {
        "version": prior["draft_version"],
        "status": prior["status"],
        "content": prior["content"],
        "escalation_reason": prior["escalation_reason"],
    }
