"""Thin LinkedIn client interface (ADR-003 staged boundary).

The single route to browser-level LinkedIn access: exactly seven operations,
nothing else. At the mock stage the application talks only to the in-process
fake (``linkedin.fake``); a browser-backed implementation arrives later and
must implement this same interface. Reads and writes are separate operations
so a stage can be read-only by construction.
"""

from abc import ABC, abstractmethod


class LinkedInClient(ABC):
    """The seven operations the Daily Run may perform against LinkedIn."""

    @abstractmethod
    def session_status(self):
        """Return session/login status (``{"authenticated": bool, ...}``).

        Login itself is manual (persistent browser profile); this reports
        whether a logged-in session exists.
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
