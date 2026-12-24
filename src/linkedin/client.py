"""Thin LinkedIn client interface (ADR-003 staged boundary).

The single route to browser-level LinkedIn access: exactly seven operations,
nothing else. At the mock stage the application talks only to the in-process
fake (``linkedin.fake``); a browser-backed implementation arrives later and
must implement this same interface. Reads and writes are separate operations
so a stage can be read-only by construction.
"""

from abc import ABC, abstractmethod

# The session states a client may report inside ``session_status()`` — the
# richer enum the Daily Run maps to its logged hard stops (still exactly
# seven operations; detection lives in this contract, not in an eighth op).
SESSION_ACTIVE = "active"        # usable session, nothing to report
SESSION_CHALLENGE = "challenge"  # CAPTCHA / identity challenge interstitial
SESSION_RESTRICTED = "restricted"  # account restriction / warning
SESSION_LOGGED_OUT = "logged-out"  # forced logout or login redirect
SESSION_STATES = frozenset(
    {SESSION_ACTIVE, SESSION_CHALLENGE, SESSION_RESTRICTED, SESSION_LOGGED_OUT}
)


class LinkedInClient(ABC):
    """The seven operations the Daily Run may perform against LinkedIn."""

    @abstractmethod
    def session_status(self):
        """Return session/login status and state.

        Shaped ``{"authenticated": bool, "profile": str | None,
        "state": str}`` where ``state`` is one of the ``SESSION_*`` values
        above: a CAPTCHA/identity challenge, an account restriction, or a
        forced logout/login redirect are reported here so the run can stop
        hard with their own reason instead of a generic failure. Login itself
        is manual (persistent browser profile); this reports whether a
        logged-in session exists and what state it is in.
        """

    @abstractmethod
    def read_conversations(self):
        """Return the inbox: one item per conversation (id, participant, URL)."""

    @abstractmethod
    def read_messages(self, conversation_id):
        """Return the ordered messages of one conversation."""

    @abstractmethod
    def send_message(self, conversation_id, text):
        """Send one message (stages: mock now, human-approved writes later)."""

    @abstractmethod
    def read_connections(self):
        """Return the current first-degree connections."""

    @abstractmethod
    def read_sent_invitations(self):
        """Return invitations the operator has sent (pending + accepted)."""

    @abstractmethod
    def read_invitations(self):
        """Return invitations received from other LinkedIn members."""
