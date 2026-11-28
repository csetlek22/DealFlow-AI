"""Pure domain rules for invitation notes (T3).

Covers the deterministic part of issue #9:
- Character counting and the default 200-char limit.
- The non-empty invariant (a whitespace-only note is not "non-empty").
- Language normalization (en / tr) and rejection of unsupported languages.
- Length enforcement raises ``InviteNoteTooLong`` (never silently truncates).
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain import invite_note
from domain.connection_state import GateViolation
from domain.invite_note import InviteNoteTooLong


def test_default_max_chars_is_200():
    assert invite_note.DEFAULT_INVITE_NOTE_MAX_CHARS == 200


def test_char_count_counts_characters():
    assert invite_note.char_count("") == 0
    assert invite_note.char_count("Hi") == 2
    assert invite_note.char_count(None) == 0
    # Turkish characters count as single characters, not bytes.
    assert invite_note.char_count("Merhaba, işbirliği") == len("Merhaba, işbirliği")


def test_is_non_empty():
    assert invite_note.is_non_empty("Hello") is True
    assert invite_note.is_non_empty("  ") is False
    assert invite_note.is_non_empty("") is False
    assert invite_note.is_non_empty(None) is False


def test_normalize_language_accepts_en_and_tr():
    assert invite_note.normalize_language("en") == "en"
    assert invite_note.normalize_language("tr") == "tr"
    assert invite_note.normalize_language(" EN ") == "en"
    assert invite_note.normalize_language("TR") == "tr"


def test_normalize_language_rejects_unsupported():
    with pytest.raises(ValueError):
        invite_note.normalize_language("fr")
    with pytest.raises(ValueError):
        invite_note.normalize_language("")
    with pytest.raises(ValueError):
        invite_note.normalize_language(None)


def test_assert_within_limit_allows_at_and_under_limit():
    invite_note.assert_within_limit("x" * 200, 200)
    invite_note.assert_within_limit("x" * 199, 200)


def test_assert_within_limit_raises_over_limit():
    with pytest.raises(InviteNoteTooLong):
        invite_note.assert_within_limit("x" * 201, 200)


def test_gate_violation_is_an_exception():
    assert issubclass(GateViolation, Exception)
