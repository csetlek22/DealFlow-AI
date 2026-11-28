"""Agent-level tests for invitation-note generation (T3).

The model is faked so the deterministic parts are tested exactly:
- The prompt carries the right language, length limit, and no-fabrication rules.
- A valid note is returned unchanged (English and Turkish pass through).
- An over-length note triggers exactly one controlled regeneration, then an
  explicit ``InviteNoteTooLong`` error (never silent truncation).
- An unsupported language is rejected before any model call.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from agents.invite_note import build_invite_prompt, generate_invite_note
from domain.invite_note import InviteNoteTooLong
from schemas import InviteNote


class FakeChain:
    """A fake LangChain chain: returns canned ``InviteNote`` results in order."""

    def __init__(self, notes):
        self._notes = list(notes)
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return InviteNote(note=self._notes.pop(0))


class FakeModel:
    """A fake chat model exposing ``with_structured_output(...).invoke(...)``."""

    def __init__(self, notes):
        self.chain = FakeChain(notes)

    def with_structured_output(self, schema):
        return self.chain


def _context():
    return {
        "person_name": "Jane Doe",
        "person_title": "Operations Director",
        "organization": "Acme Logistics",
        "industry": "freight forwarding",
        "idea_hypothesis": "manual RFQ processing",
        "rationale": "recent expansion in the operations team",
        "guidelines": "be concise",
        "tone": "direct",
    }


def test_build_invite_prompt_embeds_language_and_rules():
    prompt = build_invite_prompt(**_context(), language="tr", max_chars=200)

    assert "Jane Doe" in prompt
    assert "Turkish" in prompt
    assert "200" in prompt
    assert "Never fabricate" in prompt
    assert "common acquaintance" in prompt


def test_build_invite_prompt_english():
    prompt = build_invite_prompt(**_context(), language="en", max_chars=150)
    assert "English" in prompt
    assert "150" in prompt


def test_generate_invite_note_returns_valid_english_note():
    model = FakeModel(["Hi Jane, your ops expansion caught my eye."])
    note = generate_invite_note(
        context=_context(), max_chars=200, language="en", model=model
    )
    assert note == "Hi Jane, your ops expansion caught my eye."
    # The prompt asked for English.
    assert "English" in model.chain.prompts[0]


def test_generate_invite_note_returns_valid_turkish_note():
    model = FakeModel(["Merhaba Jane, operasyon büyümeniz ilgimi çekti."])
    note = generate_invite_note(
        context=_context(), max_chars=200, language="tr", model=model
    )
    assert note == "Merhaba Jane, operasyon büyümeniz ilgimi çekti."
    # The prompt asked for Turkish.
    assert "Turkish" in model.chain.prompts[0]


def test_generate_invite_note_normalizes_language():
    model = FakeModel(["Hello Jane."])
    note = generate_invite_note(
        context=_context(), max_chars=200, language=" EN ", model=model
    )
    assert note == "Hello Jane."
    assert "English" in model.chain.prompts[0]


def test_generate_invite_note_regenerates_once_on_overlength():
    long_note = "x" * 250
    valid_note = "A concise note."
    model = FakeModel([long_note, valid_note])

    note = generate_invite_note(
        context=_context(), max_chars=200, language="en", model=model
    )

    assert note == valid_note
    assert len(model.chain.prompts) == 2
    # The regeneration prompt mentions the limit.
    assert "200-character limit" in model.chain.prompts[1]


def test_generate_invite_note_raises_after_regeneration():
    model = FakeModel(["x" * 250, "y" * 250])

    with pytest.raises(InviteNoteTooLong):
        generate_invite_note(
            context=_context(), max_chars=200, language="en", model=model
        )

    assert len(model.chain.prompts) == 2


def test_generate_invite_note_rejects_unsupported_language():
    model = FakeModel(["Hello."])
    with pytest.raises(ValueError):
        generate_invite_note(
            context=_context(), max_chars=200, language="fr", model=model
        )
    # No model call happened for an unsupported language.
    assert model.chain.prompts == []
