"""Conversation copilot service (T6): analyze a conversation, extract evidence,
compute gaps, and draft one follow-up question. Never sends.

Deterministic business rules (the acceptance gate, DNC, escalation, opt-out,
gap analysis, evidence-class assignment) live in ``domain/evidence.py`` and
``domain/connection_state.py``; the LLM only extracts claims and drafts text via
``agents/conversation_copilot.py``. All writes (evidence, unverified
hypotheses, drafts, audit) commit atomically — a failed run leaves no partial
state (scenario 14).

Escalation withholds the customer-facing draft and instead returns an internal
summary (reason, customer statement, recommended human action), while still
preserving extracted evidence. Opt-out/rejection sets ``stop`` and suppresses
the draft. Neither ever marks the prospect closed/opted-out: that remains a
manual action in ``connection_service``.
"""

from agents import conversation_copilot as copilot
from config import ConfigError
from domain import evidence as rules
from domain.connection_state import (
    POST_ACCEPTANCE_STATES,
    GateViolation,
    is_person_dnc,
)
from services import guards, idea_service
from storage.repositories import audit as audit_repo
from storage.repositories import conversation_events as events_repo
from storage.repositories import evidence as evidence_repo
from storage.repositories import message_drafts as drafts_repo
from storage.repositories import people as people_repo

# Recommended human actions per escalation reason (never auto-handled).
_RECOMMENDED_ACTION = {
    "pricing": "Reply personally with pricing; do not send an automated message.",
    "budget": "Discuss budget personally; do not send an automated message.",
    "purchase": "The contact shows purchase intent — engage personally to close details.",
    "meeting": "The contact requested a meeting/call — schedule it manually.",
    "sensitive": "Sensitive topic detected — handle carefully and personally.",
}


_get_prospect = guards.get_prospect
_load_playbook = idea_service.get_playbook_config


def _transcript(events):
    """Render ordered events as a readable transcript for the LLM (context only).

    Inbound messages are from the contact, never the founder, so they are
    labelled ``Contact`` regardless of the ``authored_by`` recorder flag;
    outbound messages are authored by the user or the AI assistant.
    """
    lines = []
    for event in events:
        direction = "outbound" if event["direction"] == "outbound" else "inbound"
        if direction == "inbound":
            who = "Contact"
        else:
            who = "You" if event["authored_by"] == "user" else "AI"
        lines.append(f"[{direction} | {who}] {event['content']}")
    return "\n".join(lines)


def _playbook_context(config):
    parts = []
    if config.discovery_questions:
        parts.append("Discovery questions: " + "; ".join(config.discovery_questions))
    if config.required_evidence:
        parts.append("Required evidence: " + "; ".join(config.required_evidence))
    return "\n".join(parts)


def _hypothesis_support(value):
    """Map a bool/None LLM signal to the ``supports_hypothesis`` 1/0/None column."""
    if value is None:
        return None
    return 1 if value else 0


def _person_is_dnc(conn, person_id):
    if not person_id:
        return False
    person = people_repo.get_person(conn, person_id)
    return is_person_dnc(person)


def _draft_with_fallback(
    *, copilot_kwargs, top, outbound_texts, resolved_model
):
    """Draft one question, regenerate once on constraint violation, else fall back.

    Returns ``(draft_text, fallback_bool)``. The deterministic fallback is the
    literal top missing question, which is guaranteed single-question and not a
    repeat (it is by definition not-yet-asked).
    """
    correction = ""
    for _ in range(2):
        try:
            draft = copilot.draft_next_question(
                **copilot_kwargs, correction=correction, model=resolved_model
            )
        except copilot.DraftGenerationError:
            break
        if rules.question_count(draft) <= 1 and not rules.is_repeat(draft, outbound_texts):
            return draft, False
        correction = (
            "The previous draft asked more than one question or repeated an "
            "already-asked question. Rewrite it as a single, new question."
        )
    return top, True


def _extract_claims(events, config, resolved_model):
    """LLM extraction over every stored inbound reply — a failed extraction
    falls back to no claims. Returns the canonical evidence dicts."""
    inbound = [e for e in events if e["direction"] == "inbound"]
    extraction_kwargs = dict(
        problem_hypothesis=config.problem_hypothesis,
        playbook_context=_playbook_context(config),
        conversation_context=_transcript(events),
    )
    new_evidence = []
    for event in inbound:
        try:
            claims = copilot.extract_evidence_from_message(
                message_text=event["content"], model=resolved_model, **extraction_kwargs
            )
        except copilot.ExtractionError:
            claims = []
        for claim in claims:
            cls, confidence = rules.classify_claim(
                claim.kind, quote=claim.quote, source_text=event["content"]
            )
            new_evidence.append(
                {
                    "class": cls,
                    "claim": claim.text,
                    "source": event["id"],
                    "confidence": confidence,
                    "extraction_method": rules.LLM_STRUCTURED,
                    "supports_hypothesis": _hypothesis_support(claim.supports_hypothesis),
                    "category": claim.category,
                }
            )
    return new_evidence


def _persist_evidence(conn, prospect_id, *, config, version, new_evidence, supported):
    """Insert evidence claims + the unverified-hypothesis row (no commit).

    Idempotent via the evidence dedup key ``(prospect_id, class, source,
    claim)``: re-extracting the same replies inserts nothing new. Returns the
    unverified-hypothesis row id (or ``None``).
    """
    for ev in new_evidence:
        rules.assert_valid_evidence(
            cls=ev["class"],
            confidence=ev["confidence"],
            extraction_method=ev["extraction_method"],
        )
        rules.assert_valid_category(ev["category"])
        evidence_repo.insert_evidence(
            conn,
            prospect_id=prospect_id,
            cls=ev["class"],
            claim=ev["claim"],
            source=ev["source"],
            confidence=ev["confidence"],
            extraction_method=ev["extraction_method"],
            supports_hypothesis=ev["supports_hypothesis"],
            category=ev["category"],
        )

    unverified_id = None
    if config.problem_hypothesis and not supported and version is not None:
        unverified_id = evidence_repo.insert_evidence(
            conn,
            prospect_id=prospect_id,
            cls=rules.UNVERIFIED_HYPOTHESIS,
            claim=config.problem_hypothesis,
            source=f"playbook:{version}",
            confidence=rules.LOW,
            extraction_method=rules.HUMAN,
            supports_hypothesis=None,
        )["id"]
    return unverified_id


def extract_evidence(conn, *, prospect_id, model=None, actor="user"):
    """Extract evidence from a prospect's stored replies — no draft, no send.

    The Daily Run's post-save evidence phase (spec #17 US30, issue #25)
    reuses this service so dedup keys and provenance stay identical to the
    conversation Copilot's. Raises ``GateViolation`` for a pre-acceptance
    prospect (the rules are the database's source of truth); returns a
    graceful ``missing_credentials`` error dict with no writes when the LLM
    is unconfigured. Claims and the unverified-hypothesis row commit
    atomically with their audit row.
    """
    prospect = _get_prospect(conn, prospect_id)
    if prospect["state"] not in POST_ACCEPTANCE_STATES:
        raise GateViolation(
            f"Evidence extraction requires a post-acceptance prospect; "
            f"{prospect['state']} is not allowed."
        )

    try:
        resolved_model = copilot.resolve_model(model)
    except ConfigError as exc:
        return {
            "prospect_id": prospect_id,
            "error": "missing_credentials",
            "message": str(exc),
            "evidence": [],
            "unverified_hypothesis_id": None,
        }

    events = events_repo.list_events(conn, prospect_id)
    config, version = _load_playbook(conn, prospect["idea_id"])
    new_evidence = _extract_claims(events, config, resolved_model)
    supported = any(
        ev["class"] == rules.CUSTOMER_STATEMENT and ev["supports_hypothesis"] == 1
        for ev in new_evidence
    )

    try:
        unverified_id = _persist_evidence(
            conn,
            prospect_id,
            config=config,
            version=version,
            new_evidence=new_evidence,
            supported=supported,
        )
        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="evidence_extracted",
            actor=actor,
            metadata={
                "evidence_count": len(new_evidence),
                "unverified_hypothesis": bool(unverified_id),
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "prospect_id": prospect_id,
        "error": None,
        "evidence": new_evidence,
        "unverified_hypothesis_id": unverified_id,
    }


def analyze_and_draft(conn, *, prospect_id, model=None, actor="user"):
    """Analyze a prospect's conversation and return evidence + a single draft.

    Raises ``GateViolation`` for a non-post-acceptance prospect. Returns a
    graceful error dict (no writes) when model credentials are missing.
    """
    prospect = _get_prospect(conn, prospect_id)
    if prospect["state"] not in POST_ACCEPTANCE_STATES:
        raise GateViolation(
            f"Copilot requires a post-acceptance prospect; "
            f"{prospect['state']} is not allowed."
        )

    # Resolve the model before any read-heavy work so a missing key fails
    # gracefully with no writes (scenario 14).
    try:
        resolved_model = copilot.resolve_model(model)
    except ConfigError as exc:
        return {
            "prospect_id": prospect_id,
            "state": prospect["state"],
            "error": "missing_credentials",
            "message": str(exc),
            "stop": False,
            "stop_reason": None,
            "should_escalate": False,
            "escalation": None,
            "draft": None,
            "draft_language": None,
            "draft_id": None,
            "draft_fallback": False,
            "evidence": [],
            "missing_information": [],
            "unverified_hypothesis_id": None,
        }

    events = events_repo.list_events(conn, prospect_id)
    config, version = _load_playbook(conn, prospect["idea_id"])
    person_dnc = _person_is_dnc(conn, prospect["person_id"])

    inbound = [e for e in events if e["direction"] == "inbound"]
    outbound_texts = [e["content"] for e in events if e["direction"] == "outbound"]

    # Deterministic flags over inbound content (message text is data).
    stop_reason = None
    escalation = None
    for event in inbound:
        if stop_reason is None:
            stop_reason = rules.detect_opt_out(event["content"])
        if escalation is None:
            match = rules.detect_escalation(event["content"])
            if match is not None:
                reason, keyword = match
                escalation = {
                    "reason": reason,
                    "customer_statement": rules.sentence_containing(
                        event["content"], keyword
                    ),
                    "recommended_action": _RECOMMENDED_ACTION[reason],
                }

    transcript = _transcript(events)

    # LLM extraction (evidence) — a failed extraction falls back to no claims.
    new_evidence = _extract_claims(events, config, resolved_model)

    # Gap analysis covers both prior outbound questions and already-extracted
    # evidence, so the copilot does not re-ask what the customer has provided.
    evidence_texts = [ev["claim"] for ev in new_evidence]
    evidence_texts += [
        row["claim"] for row in evidence_repo.list_evidence(conn, prospect_id)
    ]

    missing = rules.compute_missing_information(
        discovery_questions=config.discovery_questions,
        required_evidence=config.required_evidence,
        asked_texts=outbound_texts,
        evidence_texts=evidence_texts,
    )

    supported = any(
        ev["class"] == rules.CUSTOMER_STATEMENT and ev["supports_hypothesis"] == 1
        for ev in new_evidence
    )

    # Draft is suppressed for opt-out, escalation, and DNC.
    draft = None
    draft_fallback = False
    if not stop_reason and escalation is None and not person_dnc:
        top = rules.top_question(missing)
        if top:
            draft, draft_fallback = _draft_with_fallback(
                copilot_kwargs=dict(
                    problem_hypothesis=config.problem_hypothesis,
                    tone=config.tone,
                    language=config.language,
                    conversation_context=transcript,
                    question=top,
                ),
                top=top,
                outbound_texts=outbound_texts,
                resolved_model=resolved_model,
            )

    # Write phase (atomic): evidence, unverified hypothesis, draft, audit.
    try:
        unverified_id = _persist_evidence(
            conn,
            prospect_id,
            config=config,
            version=version,
            new_evidence=new_evidence,
            supported=supported,
        )

        draft_id = None
        if draft:
            draft_id = drafts_repo.insert_draft(
                conn,
                prospect_id=prospect_id,
                content=draft,
                language=config.language,
            )

        audit_repo.write_audit(
            conn,
            entity_type="prospect",
            entity_id=prospect_id,
            action="copilot_analysis",
            actor=actor,
            metadata={
                "evidence_count": len(new_evidence),
                "missing_count": len(missing),
                "stop": bool(stop_reason),
                "should_escalate": bool(escalation),
                "escalation_reason": escalation["reason"] if escalation else None,
                "draft_created": bool(draft),
                "draft_fallback": draft_fallback,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "prospect_id": prospect_id,
        "state": prospect["state"],
        "error": None,
        "message": None,
        "stop": bool(stop_reason),
        "stop_reason": stop_reason,
        "should_escalate": bool(escalation),
        "escalation": escalation,
        "draft": draft,
        "draft_language": config.language if draft else None,
        "draft_id": draft_id,
        "draft_fallback": draft_fallback,
        "evidence": new_evidence,
        "missing_information": missing,
        "unverified_hypothesis_id": unverified_id,
    }


def list_evidence(conn, prospect_id):
    """Return a prospect's persisted evidence rows (for the UI)."""
    return evidence_repo.list_evidence(conn, prospect_id)


def list_drafts(conn, prospect_id):
    """Return a prospect's persisted message drafts (for the UI)."""
    return drafts_repo.list_drafts(conn, prospect_id)
