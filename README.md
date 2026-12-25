# DealFlow AI

DealFlow AI is a local-first AI customer-discovery and outreach copilot for B2B
prospecting. It discovers companies that match a target customer profile,
qualifies them against evidence, finds a relevant decision maker, and drafts a
personalized outreach email or LinkedIn message. A human reviews and approves
every lead before anything is written to the CRM or sent.

The application has two cooperating surfaces:

- A **legacy batch pipeline** (`src/app.py`) that runs discovery → qualification
  → research → contact research → email draft, pausing at a human-approval gate.
- A **local-first workflow** (`src/pages/`) covering Ideas, Prospects, the
  Outreach Queue, Conversations, Validation Insights, and Settings.

> **Local-first:** the CRM system of record is a local SQLite database
> (`dealflow.db`). Notion is an optional, one-time read-only import source, not a
> runtime dependency. See ADR-002.

> **Staged LinkedIn boundary:** LinkedIn access advances only through explicit
> stages — a local mock first, then real LinkedIn read-only, then
> human-approved writes, then (gated) unattended execution. At every stage:
> no stealth, no CAPTCHA bypass, no restriction or limit evasion, and no
> unattended writes yet. A user-initiated static export can be imported, but
> that is **not** a live sync. See ADR-003 (supersedes ADR-001).

## LinkedIn inbox on Windows

Install Python dependencies from `requirements.txt` in `.venv` and run `npm ci`
in `src/frontend`. Load `src/extension` as an unpacked Chrome extension or reload
it after an update. Refresh existing LinkedIn tabs. If the extension ID differs,
set `NEXT_PUBLIC_DEALFLOW_EXTENSION_ID` in `src/frontend/.env.local`.

Double-click **DealFlow.bat** in the project root or run `./go` in Git Bash.
Both shortcuts enable DeepSeek inbox suggestions and open
[Conversations](http://localhost:3000/conversations). Keep the terminal open.
Press Ctrl+C to stop. The launcher currently uses an isolated
`dealflow-inbox.db` for both sync and review. It persists between launches.
Opening Conversations does not start a LinkedIn scan. The default view starts
empty and shows only messages newly saved by the current scan. Reloading the
page clears this view without deleting stored records. Daily automation runs
independently when enabled.
**Geçmişi göster** opens stored history. Use the two number fields to set
the maximum number of recent threads and visible messages per thread (1–100,
default 10 each). Manual and daily bulk checks share these settings in Chrome.
Checks follow the current LinkedIn list order and skip older history pages.
They still open recent threads to detect changes and can mark them read.
To return to the original database explicitly, run
`.\Start-DealFlow.ps1 -UseMainDatabase -OpenBrowser` in PowerShell.
Use **Son görüşmeleri senkronize et** for an immediate import or enable the
daily checkbox. Chrome checks one minute after enabling and every 15 minutes
thereafter for a daily run after 09:00 local time. Keep Chrome signed in with
at most one messaging tab. The extension opens one if necessary. Opening threads
can mark them read. Only threads and history available through the current list
are accessible. Resolve login or security prompts yourself before restarting.

These shortcuts send the first five messages of unlabeled individual inbox
threads to DeepSeek for topic suggestions. This can incur provider charges.
For local inbox suggestions, run `.\Start-DealFlow.ps1` in PowerShell
with `DEALFLOW_CLASSIFY_INBOX` unset and open the page manually.
The separate reply copilot uses the configured model and `DEEPSEEK_API_KEY`
for eligible CRM histories after imports and on subsequent days. Only main
database mode also reviews stored history on startup. The launcher verifies
its own API instance on port 8000 and stops it when the launcher exits.
Review proposed
replies in [Daily Run](http://localhost:3000/daily-run). No automatic sending.

## What it does

- **Company discovery** via the Tavily search API (with DuckDuckGo fallback).
- **CRM duplicate filtering** so already-known companies are not proposed again.
- **AI qualification** of discovered companies against the target profile using DeepSeek.
- **Multi-query company research** covering profile, news, hiring, leadership, and operations.
- **Contact research** to identify a relevant decision maker from public sources.
- **Hunter.io email enrichment** as an additional verified-email provider.
- **Personalized outreach generation** with an editable draft and natural-language rewrite.
- **Manual outreach tracking** — ideas, prospects, invitations, acceptance, and conversations.
- **Conversation copilot** that extracts evidence and drafts one follow-up question.
- **Human approval** before any CRM write or email send.

## Design principles

- **Local-first.** Application data lives in `dealflow.db` on your machine.
- **Human in the loop.** The app never acts on a lead automatically. The legacy
  graph interrupts before the human-approval stage; conversation copilot drafts
  are display-only. CRM writes and email sends happen only when you explicitly
  click the button after approval.
- **Staged LinkedIn boundary.** Automation is earned stage by stage (mock →
  real read-only → human-approved writes → gated unattended), and the
  forbidden list — stealth, CAPTCHA bypass, evasion — never relaxes
  (ADR-003).
- **Honest provenance.** Contact data comes from user entry, permitted
  enrichment, or the user's own export. AI-authored content is labelled as such
  and is never presented as a customer statement.
- **Strict layering:** UI → services → domain → agents → integrations → storage.
  Domain rules (acceptance gate, state transitions, evidence integrity) are
  plain, deterministic Python; the LLM drafts text and parses evidence but does
  not decide permissions or transitions.
- **Fail loudly, never falsely.** Missing credentials produce actionable
  configuration errors and never a false success or partial write.

## Requirements

- Python 3.10+
- A DeepSeek API key for AI features
- Optional: Tavily, Hunter.io, and Gmail SMTP credentials

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate

pip install -e ".[dev]"
```

Copy `.env_example` to `.env` and fill in the values you need. The file lists
only the variable names; never commit real credentials.

### Environment variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | Yes, for AI features | DeepSeek chat model (OpenAI-compatible endpoint) |
| `DEEPSEEK_MODEL` | No | Override the model name (default `deepseek-chat`) |
| `DEEPSEEK_BASE_URL` | No | Override the API base URL (default `https://api.deepseek.com`) |
| `TAVILY_API_KEY` | No | Web search; DuckDuckGo is used as a fallback |
| `HUNTER_API_KEY` | No | Verified-email enrichment |
| `SENDER_EMAIL` | Only to send email | Gmail sender address (`sender_email` alias accepted) |
| `SENDER_PASSWORD` | Only to send email | Gmail app password (`sender_password` alias accepted) |
| `NOTION_TOKEN` | No | One-time Notion → SQLite import only |
| `NOTION_DATABASE_ID` | No | One-time Notion → SQLite import only |

Without its key, an integration logs a clear warning and is skipped rather than
failing mid-run or reporting success. Without `DEEPSEEK_API_KEY`, AI features
raise an actionable `ConfigError` naming the missing variable. Secrets are
never written to logs; structured logging redacts known secret values.

## Running the app

```bash
streamlit run src/app.py
```

Streamlit serves the legacy pipeline page and auto-discovers the multipage
workflow under `src/pages/`. Two SQLite files are created at the repository
root:

1. **`dealflow.db`** — the application system of record (ideas, organizations,
   people, prospects, outreach, conversations, evidence, tasks, audit). Schema in
   `docs/architecture/DATA_MODEL.md`.
2. **`state.db`** — LangGraph checkpoints for the legacy discovery graph.

The two databases are intentionally separate. To reset local state, stop the
app and delete the file(s) you want to rebuild.

## Manual workflow

1. **Ideas / Playbooks** — define what you are selling and who you target.
2. **Prospects** — review organizations and people, deduplicated against the CRM.
3. **Outreach Queue** — generate and copy invitation notes, then record
   "invitation sent". LinkedIn actions stay manual in the current stage
   (stage 1, mock — see ADR-003).
4. **Acceptance gate** — post-acceptance messaging unlocks only when a
   personalized invitation was recorded as sent, its note is non-empty,
   acceptance was manually verified (who, when, method), and the contact is not
   blocked/opted-out/disconnected/archived. A reply alone is not acceptance.
5. **Conversations** — record inbound/outbound messages manually, run the
   copilot to extract evidence and draft one follow-up question. AI-written and
   AI-extracted content is clearly labelled.
6. **Validation Insights** — review evidence and outreach metrics.

The legacy pipeline follows the same principle: it reaches `Human_Approval`,
then CRM save and email send are separate, explicit human actions.

## Duplicate prevention

Before qualification, the app reads the CRM (`dealflow.db`) and excludes
companies already present:

- **Name matching** — names are normalized (lowercased, punctuation stripped,
  whitespace collapsed) and compared.
- **Domain matching** — a candidate's website domain is compared against domains
  stored in the CRM.
- **Final safety check** — the qualified result is filtered again against the
  CRM.

If the CRM cannot be queried, the batch is skipped (no results rather than
duplicate proposals).

## Project structure

```text
Lead-Getter/
├── src/
│   ├── app.py                  # Streamlit entry point; legacy pipeline page
│   ├── pages/                  # Native Streamlit multipage wrappers
│   ├── ui/                     # Thin page logic (calls services only)
│   ├── services/               # Use-cases: outreach, connection, conversation, evidence, metrics
│   ├── domain/                 # Pure rules: state machine, evidence, dedup, scoring
│   ├── agents/                 # LLM drafting/parsing (conversation copilot)
│   ├── integrations/           # Network boundaries (search, enrichment, LinkedIn export)
│   ├── storage/                # SQLite connection, forward-only migrations, repositories
│   ├── orchestrator.py         # Legacy LangGraph discovery → email pipeline
│   ├── research.py             # Tavily / DDGS search
│   ├── hunter.py               # Hunter.io enrichment
│   ├── email_service.py        # Legacy Gmail SMTP send
│   ├── config.py               # Environment and model-provider factory
│   ├── logging_config.py       # Structured JSON logging + secret redaction
│   ├── prompts.py
│   └── schemas.py              # Pydantic boundary models
├── tests/
│   ├── regression/             # Hermetic legacy-pipeline regression tests
│   └── ...                     # Domain, service, UI, and migration tests
├── docs/
│   ├── architecture/           # ARCHITECTURE.md, DATA_MODEL.md, MIGRATIONS.md
│   ├── specs/                  # Acceptance criteria, tickets, state machine, copilot, evidence
│   └── adr/                    # 0001 manual boundary (superseded), 0002 local-first SQLite, 0003 staged LinkedIn boundary
├── .env_example
├── pyproject.toml
└── README.md
```

## Technology stack

- Python 3.10+
- Streamlit
- LangGraph (`langgraph-checkpoint-sqlite`)
- DeepSeek (via `langchain-openai`'s OpenAI-compatible client)
- Tavily Search API (DuckDuckGo fallback)
- Hunter.io
- SMTP / Gmail
- SQLite (system of record + separate LangGraph checkpoints)
- Pydantic
- pytest

## Testing

```bash
pytest
# or
python -m pytest -q
```

The suite is hermetic: external services are mocked and no network, credentials,
or real SMTP are used.

- `tests/regression/` pins the legacy discovery → qualification → research →
  contact → email flow. It drives the real LangGraph workflow and the real
  Streamlit approval UI with a fake model, fake search, fake Hunter, and fake
  SMTP, and asserts that email send and CRM persistence are gated behind human
  approval.
- Domain rules are unit-tested directly; services are tested against in-memory
  SQLite; UI pages are smoke-tested with Streamlit's `AppTest`.
- Missing-credential behavior, structured logging, and secret redaction have
  dedicated tests.

## Documentation

- `docs/architecture/ARCHITECTURE.md` — layering, boundaries, provider config.
- `docs/architecture/DATA_MODEL.md` — SQLite schema and entity relationships.
- `docs/architecture/MIGRATIONS.md` — forward-only migration workflow.
- `docs/specs/ACCEPTANCE_CRITERIA.md` — mandatory behaviors and scenarios.
- `docs/specs/IMPLEMENTATION_TICKETS.md` — delivery tickets and definitions of done.
- `docs/specs/CONNECTION_STATE_MACHINE.md` — prospect states and transitions.
- `docs/specs/CONVERSATION_COPILOT.md` — evidence extraction and drafting rules.
- `docs/specs/EVIDENCE_MODEL.md` — evidence classes, provenance, and confidence.
- `docs/adr/0003-linkedin-staged-boundary.md` — the staged LinkedIn boundary
  (supersedes ADR-001, `docs/adr/0001-linkedin-manual-boundary.md`).
- `docs/adr/0002-local-first-sqlite.md` — why SQLite is the system of record.
- `GLOSSARY.md` — shared domain vocabulary.

## Limitations and safety notes

- Research is web-grounded, but AI output can still be wrong; verify names,
  titles, emails, and claims before outreach.
- Email sending uses SMTP/Gmail and requires sender credentials.
- There is no live LinkedIn access yet: the Daily Run cycle runs on a local
  mock (stage 1 of ADR-003). Real LinkedIn begins read-only, behind a separate
  explicit go decision. The only current LinkedIn data path is a
  user-initiated export/import.
- The legacy pipeline writes LangGraph checkpoints to `state.db`; all new
  application data belongs in `dealflow.db`.
