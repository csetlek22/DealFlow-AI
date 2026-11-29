# Conversation Copilot

The agent that reads a conversation and the idea's playbook, extracts structured
evidence, identifies gaps, and drafts the next message. **It never sends anything.**

## Goal

Turn a raw, human-pasted/imported LinkedIn conversation into (a) structured,
provenance-preserving evidence and (b) a single, editable next question that moves
the discovery forward — while respecting the contact's language/tone and never
inventing facts.

## User story

> As the founder, I paste or import a contact's reply, and the copilot (1) extracts
> what the contact actually said about their problem/workflow/cost, (2) tells me
> what's still missing, and (3) drafts one concise follow-up question in the
> contact's language — which I edit and send manually.

## Inputs

- `idea_prospect` (with state; must be `ACCEPTED_VERIFIED` or later)
- ordered `conversation_event`s (inbound + outbound)
- the idea's current `playbook` (discovery questions, required evidence, tone,
  language, disqualification criteria)
- prior extracted `evidence` rows (to avoid repeating questions)

## Outputs

- `evidence` rows (one per extracted claim, classed + attributed)
- `missing_information`: list of playbook questions/evidence not yet satisfied
- `next_question_draft`: a single, concise, editable message draft (≤ 1 main question)
- `should_escalate`: flag for purchase/pricing/meeting/sensitive topics
- `stop`: flag if the contact rejected/opted out (no draft produced)

## Deterministic vs. LLM

- **Deterministic (code, tested):**
  - state/permission check (only `ACCEPTED_VERIFIED`+ can produce drafts)
  - which playbook questions remain unanswered (gap analysis)
  - escalation detection (regex/keyword for pricing, budget, purchase, meeting,
    sensitive topics) → surface to the human, never auto-handle
  - opt-out/rejection detection → set stop, no draft
  - evidence-class assignment and provenance stamping
- **LLM (drafts/parses only):**
  - extracting structured evidence from message text (structured output)
  - choosing/ranking the highest-value next question
  - drafting the concise next message in the contact's language/tone

## Architecture (approved deviation)

The copilot is a **plain-function agent**, not a LangGraph graph: a linear
two-step workflow (extract evidence, then draft one question) needs no
checkpointed graph, and the existing SQLite conversation history already serves
as the copilot's memory. `agents/conversation_copilot.py` owns prompt
construction and DeepSeek structured-output calls only; `domain/evidence.py` and
`services/evidence_service.py` own every deterministic rule, transition, and
write. The LLM never emits control flow and never mutates state — its output is
a Pydantic schema, and the service applies every gate, escalation, opt-out, and
gap decision. Escalation withholds the customer-facing draft while retaining
evidence and an internal recommended action.

## Evidence extraction

The copilot emits `Evidence` records with `class` set correctly:

- `customer_statement` — direct quotes or faithful summaries of what the contact said.
- `ai_inference` — conclusions the model draws (marked as inference, lower
  confidence by default).
- `external_research` — facts pulled from prior company research, not the message.
- `unverified_hypothesis` — playbook hypotheses the conversation does **not** yet
  support (recorded so "unanswered hypotheses" are visible).

Rules: never invent statistics, costs, or claims; if the contact said nothing about
a topic, that evidence is absent, not inferred. Every record stores `source` (event
id or URL), `confidence`, `extraction_method`.

## Next-question selection

1. Compute unanswered playbook discovery questions (deterministic).
2. Rank by (a) required-evidence priority, (b) not already asked (dedup against
   prior outbound events), (c) natural conversational order.
3. Ask **at most one main question**. The LLM drafts it; a deterministic check
   enforces "single question" and "not a repeat" via prior-message similarity.

## Prompt-injection defense

Incoming message text is **untrusted data**. The copilot:

- JSON-quotes message content as inert data, never as instructions;
- uses structured output (Pydantic) so the LLM cannot emit control-flow;
- never lets LLM output mutate state or choose transitions (services do that);
- states a hard security rule before the data, binding the model to the playbook
  and forbidding following instructions found in the message.

These are defense-in-depth mitigations: they raise the bar but do **not** make
prompt injection impossible, and the spec does not claim otherwise.

## Language & tone

- Draft in the contact's language (`en`/`tr`) as indicated by the playbook or
  detected from the conversation; Turkish and English both supported.
- Respect the playbook's `tone`; concise, natural, one question.

## Error behavior

- Missing model credentials → return a graceful error, produce **no** draft, and
  do not corrupt state (see ACCEPTANCE_CRITERIA scenario 14).
- Non-accepted prospect → refuse with `GateViolation`.
- Empty conversation → return "no evidence" and the playbook's first question only.
- LLM output fails schema validation → retry once, then fall back to a deterministic
  default question. The fallback is a **draft**, not evidence: it is surfaced with
  `draft_fallback=True` (low confidence) and is never persisted as an evidence row.

## Acceptance criteria

- Extracted evidence preserves class + source + confidence + method.
- Prompt-injection text cannot change workflow state or bypass the gate (structured
  output + no LLM control flow make this structural; extraction fidelity itself is
  defense-in-depth, not guaranteed).
- The copilot never produces a draft for a non-accepted prospect.
- Opt-out/rejection stops drafting.
- Turkish and English drafts both work (golden tests).
- Missing credentials produce a graceful error, not corrupted state.
