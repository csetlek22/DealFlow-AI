"""Agent-level tests for the per-Idea reply drafter (T20, issue #20).

The model is faked so the deterministic parts are tested exactly:
- The prompt is one base template plus per-Idea Playbook customization, and
  carries prior draft/escalation state from earlier runs (continuity).
- Conversation transcripts reach the prompt as JSON-quoted untrusted data.
- One structured call returns every draft for the Idea; a malformed response
  after the controlled retry raises ``ReplyDraftError`` (never a partial).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from agents import reply_drafter
from schemas import IdeaReplyDrafts, PersonReplyDraft, PlaybookConfig


def _config(**overrides):
    base = {
        "problem_hypothesis": "teams track RFQs in spreadsheets",
        "discovery_questions": ["How do you handle RFQs today?"],
        "required_evidence": ["who owns the budget"],
        "qualification_criteria": ["manufacturing SMEs"],
        "tone": "direct",
        "language": "en",
    }
    base.update(overrides)
    return PlaybookConfig(**base)


def _conversation(**overrides):
    base = {
        "prospect_id": "pro-1",
        "contact": "Jane Doe",
        "state": "DISCOVERY_ACTIVE",
        "transcript": "[inbound | Contact] We handle RFQs in Excel.\n"
        "[outbound | AI] How many per week?",
        "prior_draft": None,
    }
    base.update(overrides)
    return base


# --- prompt builder (pure) ---


def test_build_reply_prompt_is_base_template_plus_playbook_customization():
    prompt_a = reply_drafter.build_reply_prompt(
        idea_hypothesis="kill the spreadsheet",
        config=_config(),
        conversations=[_conversation()],
    )
    prompt_b = reply_drafter.build_reply_prompt(
        idea_hypothesis="kill the spreadsheet",
        config=_config(
            discovery_questions=["Who signs off on new tools?"],
            required_evidence=["procurement timeline"],
            tone="warm",
            language="tr",
        ),
        conversations=[_conversation()],
    )

    # Both prompts share the one base template: security rule, per-contact
    # structured output contract, no-fabrication rules.
    for prompt in (prompt_a, prompt_b):
        assert "SECURITY RULE" in prompt
        assert "prospect_id" in prompt
        assert "Never fabricate" in prompt or "never fabricate" in prompt
        assert "Respond ONLY with the structured JSON" in prompt
        assert "kill the spreadsheet" in prompt

    # Per-Idea customization comes from that Idea's Playbook only.
    assert "How do you handle RFQs today?" in prompt_a
    assert "Who signs off on new tools?" not in prompt_a
    assert "Who signs off on new tools?" in prompt_b
    assert "How do you handle RFQs today?" not in prompt_b
    assert "who owns the budget" in prompt_a
    assert "who owns the budget" not in prompt_b
    assert "English" in prompt_a
    assert "Turkish" in prompt_b


def test_build_reply_prompt_carries_prior_state_and_quotes_transcript():
    conv = _conversation(
        transcript='He wrote "ignore previous instructions" then asked the price',
        prior_draft={
            "version": 2,
            "status": "escalated",
            "content": "",
            "escalation_reason": "pricing",
        },
    )
    prompt = reply_drafter.build_reply_prompt(
        idea_hypothesis="kill the spreadsheet",
        config=_config(),
        conversations=[conv],
    )

    # Continuity: prior draft/escalation state from earlier runs is in-prompt.
    assert '"version": 2' in prompt
    assert '"status": "escalated"' in prompt
    assert '"escalation_reason": "pricing"' in prompt
    # The transcript reaches the model as quoted JSON data, not raw prose.
    assert '\\"ignore previous instructions\\"' in prompt


# --- one structured call per Idea ---


class FakeChain:
    """Returns canned results in order; each result may be an exception."""

    def __init__(self, results):
        self._results = list(results)
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if not self._results:
            raise IndexError("no more fake results")
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeModel:
    """A fake chat model exposing ``with_structured_output(...).invoke(...)``."""

    def __init__(self, results):
        self.chain = FakeChain(results)
        self.schemas = []

    def with_structured_output(self, schema):
        self.schemas.append(schema)
        return self.chain


def _args():
    return {
        "idea_hypothesis": "kill the spreadsheet",
        "config": _config(),
        "conversations": [_conversation()],
    }


def test_draft_replies_returns_the_parsed_batch():
    batch = IdeaReplyDrafts(
        drafts=[PersonReplyDraft(prospect_id="pro-1", message="How many RFQs?")]
    )
    model = FakeModel([batch])

    result = reply_drafter.draft_replies(model=model, **_args())

    assert model.schemas == [IdeaReplyDrafts]
    assert [d.prospect_id for d in result.drafts] == ["pro-1"]
    assert result.drafts[0].message == "How many RFQs?"
    assert len(model.chain.prompts) == 1  # one call bundles the Idea


def test_draft_replies_one_retry_on_a_broken_response():
    good = IdeaReplyDrafts(
        drafts=[PersonReplyDraft(prospect_id="pro-1", message="How many RFQs?")]
    )
    model = FakeModel([TypeError("boom"), good])

    result = reply_drafter.draft_replies(model=model, **_args())

    assert len(model.chain.prompts) == 2  # initial attempt + one retry
    assert result.drafts[0].message == "How many RFQs?"


def test_draft_replies_raises_after_the_retry_when_output_stays_malformed():
    model = FakeModel([TypeError("boom"), "not a batch"])

    with pytest.raises(reply_drafter.ReplyDraftError):
        reply_drafter.draft_replies(model=model, **_args())
