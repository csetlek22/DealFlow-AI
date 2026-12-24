# Architecture

Target architecture for the AI Customer Discovery OS, evolving the existing
DealFlow AI codebase without rewriting working functionality.

## 1. Principles

- The repository is the source of truth; prefer existing modules.
- Keep the existing Python/Streamlit/LangGraph/SQLite stack. No FastAPI, Postgres,
  Redis, Celery, microservices, or frontend rewrite unless a concrete need appears.
- Strict layering: **UI → services → domain → agents → integrations → storage**.
- Domain rules (the acceptance gate, state transitions, evidence integrity) live in
  plain, deterministic Python and are tested directly. The LLM drafts text; it does
  **not** decide permissions or transitions.
- Provider-agnostic model configuration (see §5).
- Dependency injection where it aids testability; typed Python; Pydantic at
  boundaries; small cohesive modules.

## 2. Layer map

```
src/
├── app.py                 (entry point; Streamlit main script)
├── pages/                 (native Streamlit multipage wrappers; one per ui/ page)
│   └── 1_Ideas.py         (→ ui/ideas.py)
├── ui/                    (Streamlit page logic, thin; call services, no domain rules)
│   ├── overview.py ideas.py prospects.py outreach_queue.py
│   ├── conversations.py insights.py settings.py
│   └── components.py      (shared widgets: note editor, char counter, copy)
├── services/              (use-cases orchestrating domain + agents + storage)
│   ├── idea_service.py
│   ├── research_service.py   (wraps existing discovery→qualification→research)
│   ├── outreach_service.py   (invite generation, manual-send recording)
│   ├── connection_service.py (the acceptance gate lives here / in domain)
│   ├── conversation_service.py
│   ├── evidence_service.py
│   ├── import_service.py
│   └── metrics_service.py
├── domain/                (pure logic, no I/O, fully unit-tested)
│   ├── connection_state.py   (states + transition table + gate invariant)
│   ├── evidence.py           (evidence classes, provenance, confidence)
│   ├── dedup.py              (normalization + identity keys)
│   ├── scoring.py            (fit scoring rules, thresholds)
│   └── invite_note.py        (char limit, language, tone rules)
├── agents/                (LLM only drafts/parses; never decides transitions)
│   ├── discovery_graph.py    (LangGraph: wraps existing orchestrator pipeline)
│   ├── conversation_copilot.py  (plain-function agent, not a graph — see §3)
│   └── prompts/              (templates)
├── integrations/          (external I/O, all network boundaries)
│   ├── search.py             (Tavily + DDGS fallback; extract from research.py)
│   ├── enrichment.py         (Hunter.io; extract from hunter.py)
│   ├── notion.py             (optional CRM sync)
│   ├── email.py              (legacy Gmail SMTP; from email_service.py)
│   └── linkedin_import.py    (user-initiated export parsing ONLY)
├── storage/               (SQLite = system of record; checkpoints stay separate)
│   ├── db.py                 (dealflow.db connection + PRAGMA foreign_keys)
│   ├── migrations/           (forward-only .sql migrations)
│   └── repositories/         (idea, playbook, org, person, prospect, ...)
├── schemas.py             (Pydantic models; expanded)
└── config.py              (env-driven settings, model provider selection)
```

## 3. Boundaries

- **UI never enforces safety.** It calls services. A tampered/alternate UI cannot
  bypass the gate.
- **Agents never write state transitions or send anything.** They return drafts and
  structured parses; services apply deterministic rules.
- **The Conversation Copilot is a plain-function agent, not a LangGraph graph.**
  It is a linear two-step workflow (extract evidence, then draft one question) that
  needs no checkpoints; the SQLite conversation history is its memory. Its module
  (`src/agents/conversation_copilot.py`) owns prompt construction and DeepSeek
  structured-output calls only, while `src/domain/evidence.py` and
  `src/services/evidence_service.py` own every deterministic rule, transition, and
  write (see `docs/specs/CONVERSATION_COPILOT.md`).
- **Integrations are the only network I/O.** Domain/services never touch the network.
- **SQLite is the system of record** (`dealflow.db`). LangGraph checkpoints stay
  in the separate `state.db`. Notion is an optional future sync target, not a
  runtime dependency (ADR-002). Any new persistent data model change requires
  explicit approval (see open decisions).

## 4. The acceptance gate (enforcement point)

`domain/connection_state.py` exposes a single `can_enter_post_acceptance(prospect)`
(or equivalent) predicate plus an explicit transition table. `services/`
`connection_service` is the **only** code that advances a prospect past
`ACCEPTED_VERIFIED`. It requires: invitation recorded sent, note non-empty,
acceptance verified with `{accepted_by, accepted_at, acceptance_method}`, and the
contact not blocked/opted-out/disconnected/archived. A reply before acceptance never
advances state.

## 5. Model provider configuration

**Decision (approved and implemented):** DeepSeek is the sole runtime LLM
provider. `src/config.py` exposes `get_chat_model()`, which returns a
`langchain_openai.ChatOpenAI` bound to DeepSeek's OpenAI-compatible endpoint
(`https://api.deepseek.com`, model `deepseek-chat`, `temperature=0`), keyed by
`DEEPSEEK_API_KEY`. `src/orchestrator.py` obtains the model via this factory
(`llm = get_chat_model()`). Optional `DEEPSEEK_BASE_URL` and `DEEPSEEK_MODEL`
overrides are honored. Structured outputs still use
`llm.with_structured_output(Schema)` with the existing Pydantic models.

There are no remaining Gemini imports, dependencies, or credentials:
`langchain-google-genai` is removed from `pyproject.toml`, `requirements.txt`,
and `uv.lock`; `GOOGLE_API_KEY` is no longer required or read anywhere.

## 6. Reuse vs. new

| Component | Disposition |
| --- | --- |
| `research.py` (Tavily/DDGS search, query building, formatting) | Keep; move under `integrations/` (light refactor) |
| `hunter.py` (enrichment) | Keep; move under `integrations/` |
| `prompts.py` (research prompts) | Keep for research; extend for invite/copilot |
| `schemas.py` (Pydantic models) | Keep + extend |
| `orchestrator.py` (LangGraph discovery pipeline) | Refactor: extract state machine + qualify logic; keep graph as `agents/discovery_graph.py` |
| `email_service.py` | Keep as-is (legacy path); move under `integrations/` |
| `app.py` (single-page UI) | Keep as native Streamlit main script; multipage via `src/pages/` wrappers over `ui/`; migrate approval flow into Outreach/Conversations |
| Notion CRM read/dedup + write | Migrate to local SQLite (approved, ADR-002); keep a read-only Notion import path for the one-time migration |
| `state.db` (LangGraph checkpoints) | Keep for graph checkpoints only; new app data goes to `dealflow.db` (approved schema) |

## 7. Data storage

**SQLite is the system of record** (ADR-002). Two files:

1. **`dealflow.db`** — application data: ideas, playbooks, organizations,
   people, prospects, outreach, conversations, evidence, tasks, audit. See
   `docs/architecture/DATA_MODEL.md` for the schema.
2. **`state.db`** — LangGraph checkpoints (existing, unchanged).

Notion is an optional future sync target behind `src/integrations/notion.py`,
not a runtime dependency. The existing `get_existing_crm_companies()` read and
`crm_node()` write migrate to `dealflow.db`; a one-time read-only import pulls
existing Notion data into SQLite (never deleting or overwriting Notion). The
daily-Run orchestration is a future goal, not an implemented LinkedIn
automation.

## 8. Testing strategy

- `domain/` is pure and covered by fast `pytest` unit tests with deterministic
  fixtures.
- Services tested with in-memory SQLite and mocked integrations.
- Agent output tested with golden conversations (evidence extraction, next-question
  selection).
- External services mocked in unit tests.
- Convert the two existing plain-python test scripts to `pytest`.

See `docs/specs/ACCEPTANCE_CRITERIA.md` for the mandatory scenarios.

## 9. LinkedIn synchronization feasibility

**Verified (2026-11-20):** there is no officially authorized API for a standard
LinkedIn Premium personal account to automatically sync connection status or read
1:1 conversation messages.

- **Consumer self-serve APIs** (any developer): Sign in with LinkedIn (OpenID
  Connect), Verified on LinkedIn, Share on LinkedIn (UGC posting only,
  `w_member_social`), and Plugins. None expose connections or messaging.
- **Messaging API**: part of the Marketing Developer Platform (partnership
  application); oriented to sponsored/organizational messaging, not reading a
  member's own 1:1 inbox.
- **Sales Navigator Sync Services** (Data Validation, Profile Associations):
  require CRM Sync enabled in a Sales Navigator contract — enrichment of CRM
  leads/contacts, not conversation or connection-state sync.
- **Compliance API**: for regulated organizations archiving communications; not
  applicable to a solo founder.

**Consequence:** compliant automatic sync is unavailable. The staged LinkedIn
boundary (ADR-003, supersedes ADR-001) remains the architecture: LinkedIn
access advances only mock → real read-only → human-approved writes → gated
unattended, with no stealth, CAPTCHA bypass, or evasion at any stage. Until
those stages are entered by explicit operator decision, the human records
"invitation sent" / "accepted" / "message delivered" and pastes/imports
messages; the only current LinkedIn data path is user-initiated
CSV/LinkedIn-export import. Optionally, Sales Navigator CRM Sync if the user
upgrades. See `docs/adr/0003-linkedin-staged-boundary.md`.
