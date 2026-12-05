"""Conversation transcript rendering for LLM context (shared by services).

One formatter for every prompt that quotes a conversation: the Conversation
Copilot's evidence pass and the Reply Drafter both render stored
conversation events with these exact labels, so a transcript means the same
thing to both models (and to the tests that pin the format).
"""


def render_transcript(events):
    """Render ordered events as ``[direction | who] text`` lines.

    Inbound messages are from the contact, never the founder, so they are
    labelled ``Contact`` regardless of the ``authored_by`` recorder flag;
    outbound messages are labelled ``You`` (authored by the user) or ``AI``.
    """
    lines = []
    for event in events:
        direction = "outbound" if event["direction"] == "outbound" else "inbound"
        if direction == "inbound":
            who = "Contact"
        else:
            who = "You" if event["authored_by"] == "user" else "AI"
        lines.append(f"[{direction} | {who}] {event['content']}")
    return "\n".join(lines)
