"""Invitation-note generation (T3): prompt construction + DeepSeek call.

Pure prompt-building is separated from the model call so tests can inject a fake
model. Length is *validated*, never truncated: the generator makes one controlled
regeneration attempt on an over-length note, then raises ``InviteNoteTooLong``.
"""

from config import get_chat_model
from domain import invite_note as rules
from prompts import INVITE_NOTE_PROMPT
from schemas import InviteNote

# The initial attempt plus exactly one controlled regeneration.
MAX_ATTEMPTS = 2

# Human-readable language names for the prompt (tags are normalized upstream).
_LANGUAGE_NAMES = {"en": "English", "tr": "Turkish"}


def build_invite_prompt(
    *,
    person_name,
    person_title="",
    organization="",
    industry="",
    idea_hypothesis="",
    rationale="",
    guidelines="",
    tone="",
    language="en",
    max_chars,
):
    """Return the invitation-note prompt text for the given prospect context."""
    language_name = _LANGUAGE_NAMES.get(language, language)
    return INVITE_NOTE_PROMPT.format(
        person_name=person_name or "(not provided)",
        person_title=person_title or "(not provided)",
        organization=organization or "(not provided)",
        industry=industry or "(not provided)",
        idea_hypothesis=idea_hypothesis or "(not provided)",
        rationale=rationale or "(not provided)",
        guidelines=guidelines or "(none)",
        tone=tone or "(default)",
        language=language_name,
        max_chars=max_chars,
    )


def generate_invite_note(*, context, max_chars, language="en", model=None):
    """Generate a note within ``max_chars``; one regeneration, then an error.

    ``context`` must carry the keyword arguments of :func:`build_invite_prompt`
    (except ``language`` and ``max_chars``). ``model`` is the LangChain-style
    chat model (``ChatOpenAI``) or a fake with the same
    ``with_structured_output(...).invoke(...)`` interface; when omitted, the
    configured DeepSeek model is used.
    """
    model = model or get_chat_model()
    language = rules.normalize_language(language)
    prompt = build_invite_prompt(language=language, max_chars=max_chars, **context)
    chain = model.with_structured_output(InviteNote)

    for attempt in range(MAX_ATTEMPTS):
        result = chain.invoke(prompt)
        note = (result.note or "").strip()
        try:
            rules.assert_within_limit(note, max_chars)
            return note
        except rules.InviteNoteTooLong:
            if attempt == MAX_ATTEMPTS - 1:
                raise
            prompt += (
                f"\n\nThe previous note exceeded the {max_chars}-character limit. "
                f"Rewrite it to be at most {max_chars} characters."
            )

    # Unreachable: the loop either returns or raises on the final attempt.
    raise rules.InviteNoteTooLong(
        f"Invitation note could not be generated within {max_chars} characters."
    )
