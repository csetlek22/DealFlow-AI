"""In-process fake LinkedIn client seeded with conversations/connections.

The mock-stage implementation of ``LinkedInClient``: no network, no browser.
Seed data is plain Python data so tests and the Daily Run page can drive the
whole run end-to-end. Every read is recorded in ``read_log`` so tests can
assert what was (and was not) read under a read cap.
"""

from linkedin.client import (
    SESSION_ACTIVE,
    SESSION_CHALLENGE,
    SESSION_LOGGED_OUT,
    SESSION_RESTRICTED,
    LinkedInClient,
)


class FakeLinkedInClient(LinkedInClient):
    """Seeded, in-memory stand-in for LinkedIn."""

    def __init__(
        self,
        *,
        conversations=None,
        connections=None,
        sent_invitations=None,
        invitations=None,
        authenticated=True,
        session_state=SESSION_ACTIVE,
    ):
        self._conversations = (
            list(conversations) if conversations is not None else default_conversations()
        )
        self._connections = (
            list(connections) if connections is not None else default_connections()
        )
        self._sent_invitations = (
            list(sent_invitations)
            if sent_invitations is not None
            else default_sent_invitations()
        )
        self._invitations = (
            list(invitations) if invitations is not None else default_invitations()
        )
        self._authenticated = authenticated
        self._session_state = session_state
        self._sent_messages = []
        self.read_log = []

    # --- session ---

    def session_status(self):
        """Report the mock page's own session state (``SESSION_*`` enum).

        ``authenticated=False`` (or ``session_state="logged-out"``) models a
        forced logout / login redirect; ``"challenge"`` and ``"restricted"``
        model the CAPTCHA and account-restriction interstitials the browser
        client detects on the page.
        """
        state = self._session_state
        authenticated = self._authenticated and state != SESSION_LOGGED_OUT
        if not authenticated:
            state = SESSION_LOGGED_OUT
        elif state not in (SESSION_ACTIVE, SESSION_CHALLENGE, SESSION_RESTRICTED):
            state = SESSION_ACTIVE
        return {
            "authenticated": authenticated,
            "profile": "mock-operator" if authenticated else None,
            "state": state,
        }

    # --- reads ---

    def read_conversations(self):
        self.read_log.append("conversations")
        return [dict(c) for c in self._conversations]

    def read_messages(self, conversation_id):
        self.read_log.append(f"messages:{conversation_id}")
        for conversation in self._conversations:
            if conversation["conversation_id"] == conversation_id:
                return [dict(m) for m in conversation["messages"]]
        raise KeyError(f"unknown conversation: {conversation_id}")

    def read_connections(self):
        self.read_log.append("connections")
        return [dict(c) for c in self._connections]

    def read_sent_invitations(self):
        self.read_log.append("sent_invitations")
        return [dict(i) for i in self._sent_invitations]

    def read_invitations(self):
        self.read_log.append("invitations")
        return [dict(i) for i in self._invitations]

    # --- writes ---

    def send_message(self, conversation_id, text):
        message = {
            "message_id": f"sent-{len(self._sent_messages) + 1}",
            "conversation_id": conversation_id,
            "direction": "outbound",
            "content": text,
            "sent_at": "2026-12-04T12:00:00+00:00",
        }
        self._sent_messages.append(message)
        # The message lands in the conversation, exactly like LinkedIn: a
        # later read-back of this thread observes it (delivery verification).
        for conversation in self._conversations:
            if conversation["conversation_id"] == conversation_id:
                conversation["messages"].append(dict(message))
                break
        return dict(message)


def default_conversations():
    """Two seeded inbox conversations with realistic LinkedIn-shaped data."""
    return [
        {
            "conversation_id": "conv-1",
            "participant_name": "Jane Doe",
            "profile_url": "https://www.linkedin.com/in/jane-doe",
            "messages": [
                {
                    "message_id": "m-1-1",
                    "direction": "inbound",
                    "content": "Thanks for the invite — happy to chat.",
                    "sent_at": "2026-12-01T09:00:00+00:00",
                },
                {
                    "message_id": "m-1-2",
                    "direction": "outbound",
                    "content": "Great! What does your team look like today?",
                    "sent_at": "2026-12-01T09:05:00+00:00",
                },
                {
                    "message_id": "m-1-3",
                    "direction": "inbound",
                    "content": "We are five people, all engineers.",
                    "sent_at": "2026-12-01T09:12:00+00:00",
                },
            ],
        },
        {
            "conversation_id": "conv-2",
            "participant_name": "John Smith",
            "profile_url": "https://www.linkedin.com/in/john-smith",
            "messages": [
                {
                    "message_id": "m-2-1",
                    "direction": "inbound",
                    "content": "Tell me more about what you are building.",
                    "sent_at": "2026-12-02T14:30:00+00:00",
                },
            ],
        },
    ]


def default_connections():
    return [
        {
            "name": "Ada Lovelace",
            "profile_url": "https://www.linkedin.com/in/ada-lovelace",
        }
    ]


def default_sent_invitations():
    return [
        {
            "name": "Grace Hopper",
            "profile_url": "https://www.linkedin.com/in/grace-hopper",
            "sent_at": "2026-11-30T10:00:00+00:00",
            "status": "pending",
        }
    ]


def default_invitations():
    return [
        {
            "name": "Alan Turing",
            "profile_url": "https://www.linkedin.com/in/alan-turing",
            "received_at": "2026-12-03T08:15:00+00:00",
        }
    ]
