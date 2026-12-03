"""Hermetic regression tests for the legacy discovery -> email pipeline (T9).

These tests exercise the *real* LangGraph workflow and the real Streamlit app
while replacing every external dependency (LLM, web search, Hunter, SMTP) with
in-memory fakes. They pin scenario 12:

1. Discovery -> qualification -> research -> contact -> email still runs and
   produces a draft, stopping at the human-approval gate without sending email
   or writing to the CRM.
2. Sending and CRM persistence are gated behind explicit human approval.

No network, credentials, or real SMTP are used. The graph is compiled against
an in-memory checkpointer so the repository ``state.db`` is never touched, and
the interrupt configuration is read from the production ``orchestrator.app``
rather than duplicated here.
"""

import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

# ``orchestrator`` is import-safe without a key (T9 behavior 2); the LLM is
# faked below, so a dummy value only keeps this module deterministic if some
# dependency reads the environment at import time.
import os

os.environ.setdefault("DEEPSEEK_API_KEY", "test-deepseek-key")

import orchestrator as o
from langgraph.checkpoint.memory import MemorySaver
from schemas import (
    CompanyCandidate,
    CompanyCandidateList,
    CompanyResearch,
    ContactResearch,
    EmailDraft,
    LeadAnalysis,
)

THREAD_ID = "regression-acme"


class FakeLLM:
    """Return queued structured results in call order, asserting the schema.

    Each ``with_structured_output(schema)`` is immediately followed by
    ``invoke`` in ``orchestrator``; queuing ``(schema, result)`` pairs pins both
    the order and the schema each node requests.
    """

    def __init__(self, results):
        self._results = list(results)
        self._schema = None
        self.calls = []

    def with_structured_output(self, schema):
        self._schema = schema
        return self

    def invoke(self, prompt):
        expected, result = self._results.pop(0)
        assert expected is self._schema, (
            f"expected {expected.__name__}, got {self._schema.__name__}"
        )
        self.calls.append(expected.__name__)
        return result


def _pipeline_llm():
    return FakeLLM(
        [
            (
                CompanyCandidateList,
                CompanyCandidateList(
                    candidates=[
                        CompanyCandidate(
                            company_name="Acme Corp",
                            website="https://acme.com",
                        ),
                        # Already in the CRM; discovery filtering must drop it.
                        CompanyCandidate(company_name="Globex"),
                    ]
                ),
            ),
            (
                CompanyCandidateList,
                CompanyCandidateList(
                    candidates=[
                        CompanyCandidate(
                            company_name="Acme Corp",
                            website="https://acme.com",
                        )
                    ]
                ),
            ),
            (
                CompanyResearch,
                CompanyResearch(
                    company_name="Acme Corp",
                    website="https://acme.com",
                    industry="Manufacturing",
                    company_summary="Growing manufacturer.",
                    evidence_quality="high",
                ),
            ),
            (
                LeadAnalysis,
                LeadAnalysis(
                    company_name="Acme Corp",
                    fit_score=8,
                    icp_score=3,
                    business_need_score=2,
                    recency_score=1,
                    signal_strength_score=1,
                    signal="hiring in operations",
                    rationale="Expanding operations team.",
                    signal_category="hiring",
                    confidence="high",
                ),
            ),
            (
                ContactResearch,
                ContactResearch(
                    contact_name="Jane Doe",
                    title="COO",
                    contact_email="jane@acme.com",
                    email_source="public",
                    provider="search",
                    rationale="Named COO on the company site.",
                    confidence="high",
                ),
            ),
            (
                EmailDraft,
                EmailDraft(
                    subject="Quick question about Acme's operations",
                    body="Hi Jane, saw your operations hiring push. Worth a chat?",
                ),
            ),
        ]
    )


def _patch_pipeline(monkeypatch):
    """Replace every external dependency with an in-memory fake."""
    llm = _pipeline_llm()
    monkeypatch.setattr(o, "get_llm", lambda: llm)
    monkeypatch.setattr(o, "get_existing_crm_companies", lambda: ({"Globex"}, set()))
    monkeypatch.setattr(
        o,
        "search_target_companies",
        lambda profile, max_results_per_query=8: [
            {"title": "Acme", "body": "acme", "url": "https://acme.com"}
        ],
    )
    monkeypatch.setattr(
        o,
        "search_company",
        lambda company, max_results_per_query=4: [
            {"title": "Acme", "body": "acme", "url": "https://acme.com"}
        ],
    )
    monkeypatch.setattr(
        o,
        "search_contact",
        lambda company, analysis=None, max_results_per_query=3: [
            {"title": "Jane", "body": "jane", "url": "https://acme.com/team"}
        ],
    )
    monkeypatch.setattr(
        o, "format_search_results", lambda results, max_chars: "search context"
    )
    monkeypatch.setattr(
        o, "get_source_urls", lambda results: ["https://acme.com"]
    )
    monkeypatch.setattr(o, "enrich_email", lambda domain: None)

    # No CRM writes during the pipeline; record any that happen.
    crm_writes = []

    def record_org(conn, **kwargs):
        crm_writes.append(("organization", kwargs))
        return "org-id", True

    def record_person(conn, **kwargs):
        crm_writes.append(("person", kwargs))
        return "person-id", True

    monkeypatch.setattr(o, "upsert_organization", record_org)
    monkeypatch.setattr(o, "upsert_person", record_person)
    return llm, crm_writes


def _initial_state():
    return {
        "target_profile": "manufacturing companies",
        "target_company": "Acme Corp",
        "research_data": "",
        "source_urls": [],
        "company_research": {},
        "analysis": {},
        "contact": {},
        "draft_email": {},
        "human_feedback": "",
        "approved": False,
        "crm_page_id": "",
        "final_status": "",
    }


def _compiled_graph():
    """Compile the real workflow hermetically, reusing the production interrupts."""
    assert o.app.interrupt_before_nodes == ["Human_Approval"], (
        "the legacy graph must pause before Human_Approval"
    )
    return o.workflow.compile(
        checkpointer=MemorySaver(),
        interrupt_before=o.app.interrupt_before_nodes,
    )


def test_pipeline_runs_to_approval_without_sending_or_crm_write(monkeypatch):
    import email_service

    def no_smtp(*args, **kwargs):
        raise AssertionError("SMTP must not be contacted by the pipeline")

    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", no_smtp)

    llm, crm_writes = _patch_pipeline(monkeypatch)

    companies = o.generate_leads("manufacturing companies")
    assert companies == ["Acme Corp"], companies

    graph = _compiled_graph()
    config = {"configurable": {"thread_id": THREAD_ID}}
    for _ in graph.stream(_initial_state(), config):
        pass

    state = graph.get_state(config)

    # The run pauses at the human-approval gate, unapproved.
    assert state.next == ("Human_Approval",), state.next
    assert state.values["approved"] is False

    # The full pipeline produced a draft from the mocked model.
    assert state.values["draft_email"] == {
        "subject": "Quick question about Acme's operations",
        "body": "Hi Jane, saw your operations hiring push. Worth a chat?",
    }
    assert state.values["contact"]["contact_email"] == "jane@acme.com"

    # Evidence -> contact -> copywriter requested the expected schemas in order.
    assert llm.calls == [
        "CompanyCandidateList",  # discovery
        "CompanyCandidateList",  # qualification
        "CompanyResearch",
        "LeadAnalysis",
        "ContactResearch",
        "EmailDraft",
    ]

    # Nothing was sent and nothing was persisted before approval.
    assert crm_writes == [], crm_writes


class _FakeUIApp:
    """Stand-in for the compiled graph used by ``app.py``."""

    def __init__(self, state):
        self.state = state
        self.updates = []

    def get_state(self, config):
        return types.SimpleNamespace(values=dict(self.state), next=())

    def update_state(self, config, values, as_node=None):
        self.updates.append((dict(values), as_node))
        for key, value in values.items():
            if isinstance(value, dict) and isinstance(self.state.get(key), dict):
                self.state[key] = {**self.state[key], **value}
            else:
                self.state[key] = value

    def stream(self, initial_state, config):
        return iter(())


def _install_fake_ui(monkeypatch):
    sent = []
    crm = []

    state = {
        "analysis": {
            "fit_score": 8,
            "icp_score": 3,
            "business_need_score": 2,
            "recency_score": 1,
            "signal_strength_score": 1,
            "signal": "hiring",
            "rationale": "growing",
            "signal_category": "hiring",
        },
        "contact": {
            "contact_name": "Jane Doe",
            "title": "COO",
            "contact_email": "jane@acme.com",
        },
        "company_research": {},
        "source_urls": [],
        "draft_email": {
            "subject": "Quick question about Acme's operations",
            "body": "Hi Jane, saw your operations hiring push. Worth a chat?",
        },
        "human_feedback": "",
        "approved": False,
        "final_status": "",
    }

    fake_app = _FakeUIApp(state)

    orchestrator = types.ModuleType("orchestrator")
    orchestrator.app = fake_app
    orchestrator.AgentState = dict
    orchestrator.QUALIFIED_SCORE = 6
    orchestrator.generate_leads = lambda profile: ["Acme Corp"]

    def crm_node(current_state):
        crm.append(dict(current_state))
        return {"final_status": "Saved to CRM"}

    orchestrator.crm_node = crm_node

    email_service = types.ModuleType("email_service")
    email_service.send_email = lambda to, subject, body: sent.append(
        (to, subject, body)
    )

    monkeypatch.setitem(sys.modules, "orchestrator", orchestrator)
    monkeypatch.setitem(sys.modules, "email_service", email_service)
    return sent, crm, fake_app.updates, state


def test_send_and_crm_are_gated_behind_human_approval(monkeypatch):
    from streamlit.testing.v1 import AppTest

    sent, crm, updates, state = _install_fake_ui(monkeypatch)

    at = AppTest.from_file(str(SRC / "app.py"), default_timeout=60).run()
    at.session_state["batch_companies"] = ["Acme Corp"]
    at.session_state["threads"] = {"Acme Corp": THREAD_ID}
    at.run()

    assert not at.exception, [e.value for e in at.exception]

    # Before approval the send/save actions are inert and disabled.
    send = at.button(key=f"send_{THREAD_ID}")
    save = at.button(key=f"save_{THREAD_ID}")
    assert send.disabled and save.disabled
    assert sent == []
    assert crm == []

    # Explicit human approval unlocks the actions.
    at.button(key=f"approve_{THREAD_ID}").click()
    at.run()

    assert not at.exception, [e.value for e in at.exception]
    assert state["approved"] is True
    assert any(values.get("approved") for values, _ in updates)
    assert not at.button(key=f"send_{THREAD_ID}").disabled
    assert not at.button(key=f"save_{THREAD_ID}").disabled
    assert sent == []  # approval alone does not send

    # Send uses the current draft/recipient and only then persists to the CRM.
    at.button(key=f"send_{THREAD_ID}").click()
    at.run()

    assert not at.exception, [e.value for e in at.exception]
    assert sent == [
        (
            "jane@acme.com",
            "Quick question about Acme's operations",
            "Hi Jane, saw your operations hiring push. Worth a chat?",
        )
    ]
    assert len(crm) == 1
