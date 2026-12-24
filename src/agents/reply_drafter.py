"""Per-Idea reply drafter agent (T20, issue #20): prompt construction + one
structured Copilot call for an entire Idea's conversations.

The Daily Run processes one Idea per stateless pass: prompts are rebuilt from
the stored Conversation Transcripts, the Idea's Playbook customizes the base
template, and prior draft/escalation state from earlier runs is carried in as
context (continuity without chat history). This module only builds prompts and
calls the model; the service parses the structured output, decides what gets
staged, and owns every write.

Like the other agents, the model is injected (``with_structured_output`` seam)
so tests run against a fake; ``model=None`` reuses the existing LLM
configuration (``config.get_chat_model``).
"""

import json

from agents.conversation_copilot import _language_name
from config import get_chat_model
from prompts import REPLY_DRAFT_PROMPT
from schemas import IdeaReplyDrafts

# The initial attempt plus exactly one controlled retry on a failed/invalid
# structured-output call (same error behavior as the conversation copilot).
MAX_ATTEMPTS = 2


class ReplyDraftError(RuntimeError):
    """The structured reply-drafting call failed or returned unusable output."""


def build_reply_prompt(*, idea_hypothesis, config, conversations):
    """Return the reply-drafting prompt for one Idea's conversations.

    ``conversations`` is the per-contact payload the service assembled from
    stored transcripts: each entry carries ``prospect_id``, ``contact``,
    ``state``, ``transcript``, and ``prior_draft`` (the latest staged draft /
    escalation state from earlier runs, or ``None``). The whole payload is
    serialized as JSON so message text stays inert data, never instructions.
    ``config`` is the Idea's ``PlaybookConfig`` — the per-Idea customization
    of the one base template.
    """
    playbook_context = _playbook_context(config)
    return REPLY_DRAFT_PROMPT.format(
        idea_hypothesis=idea_hypothesis
        or config.problem_hypothesis
        or "(not provided)",
        playbook_context=playbook_context,
        language=_language_name(config.language),
        tone=config.tone or "(default)",
        conversations=json.dumps(
            list(conversations), ensure_ascii=False, indent=2
        ),
    )


def draft_replies(
    *, idea_hypothesis, config, conversations, model=None
) -> IdeaReplyDrafts:
    """Make one structured call bundling all of the Idea's conversations.

    Returns the parsed ``IdeaReplyDrafts`` (a ``drafts`` list) or raises
    ``ReplyDraftError`` — never a partial batch: the caller stages nothing
    unless the whole structured response parsed.
    """
    model = model or get_chat_model()
    prompt = build_reply_prompt(
        idea_hypothesis=idea_hypothesis, config=config, conversations=conversations
    )
    chain = model.with_structured_output(IdeaReplyDrafts)
    last_error = None
    for _ in range(MAX_ATTEMPTS):
        try:
            result = chain.invoke(prompt)
        except Exception as exc:  # transport/schema failure: one retry
            last_error = exc
            continue
        if isinstance(result, IdeaReplyDrafts):
            return result
        last_error = TypeError(
            f"expected IdeaReplyDrafts, got {type(result).__name__}"
        )
    raise ReplyDraftError(
        f"structured reply-drafting call failed: {last_error}"
    ) from last_error


def _playbook_context(config):
    """Render the Idea's Playbook fields as the per-Idea customization block."""
    parts = []
    if config.problem_hypothesis:
        parts.append(f"Problem hypothesis: {config.problem_hypothesis}")
    if config.discovery_questions:
        parts.append(
            "Discovery questions: " + "; ".join(config.discovery_questions)
        )
    if config.required_evidence:
        parts.append("Required evidence: " + "; ".join(config.required_evidence))
    if config.qualification_criteria:
        parts.append(
            "Qualification criteria: " + "; ".join(config.qualification_criteria)
        )
    if config.disqualification_criteria:
        parts.append(
            "Disqualification criteria: "
            + "; ".join(config.disqualification_criteria)
        )
    if config.success_criteria:
        parts.append("Success criteria: " + "; ".join(config.success_criteria))
    return "\n".join(parts) or "(none)"
