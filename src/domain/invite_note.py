"""Invitation-note rules (T3): length, non-empty, and language.

Pure, deterministic logic — no I/O. The LLM drafts the note; these rules are the
domain's enforcement of the constraints issue #9 requires: notes are ≤ the
configured max length, must be non-empty before "invitation sent" can be
recorded, and are English or Turkish. Length is enforced by raising — the system
never silently truncates an AI-generated note (the generator performs one
controlled regeneration, then surfaces an error).
"""

DEFAULT_INVITE_NOTE_MAX_CHARS = 200

SUPPORTED_LANGUAGES = ("en", "tr")


class InviteNoteTooLong(ValueError):
    """Raised when a note exceeds the configured maximum character count."""


def char_count(note):
    """Return the number of characters in ``note`` (``None`` counts as empty)."""
    return len(note or "")


def is_non_empty(note):
    """Return ``True`` when ``note`` contains at least one non-whitespace char."""
    return bool((note or "").strip())


def normalize_language(language):
    """Return the canonical language tag ``en`` or ``tr``, else raise ``ValueError``."""
    lang = (language or "").strip().lower()
    if lang not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported invitation language: {language!r}")
    return lang


def assert_within_limit(note, max_chars):
    """Raise ``InviteNoteTooLong`` when ``note`` exceeds ``max_chars``.

    This is validation, not truncation: the caller decides how to recover (the
    generator regenerates; the UI prompts the user to shorten).
    """
    if char_count(note) > max_chars:
        raise InviteNoteTooLong(
            f"Invitation note is {char_count(note)} characters; "
            f"maximum is {max_chars}."
        )
