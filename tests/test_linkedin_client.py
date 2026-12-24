"""LinkedIn client boundary tests (T19, issue #19).

The client interface is the only route to browser-level LinkedIn access
(ADR-003, spec #17 US5): it exposes exactly seven operations and nothing
else. The in-process fake implements the same interface for the mock stage.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.client import LinkedInClient
from linkedin.fake import FakeLinkedInClient

EXPECTED_OPERATIONS = {
    "read_conversations",
    "read_messages",
    "send_message",
    "read_connections",
    "read_sent_invitations",
    "read_invitations",
    "session_status",
}


def test_interface_exposes_exactly_seven_operations():
    public = {name for name in dir(LinkedInClient) if not name.startswith("_")}
    assert public == EXPECTED_OPERATIONS, sorted(public)


def test_fake_client_implements_the_interface():
    client = FakeLinkedInClient()
    assert isinstance(client, LinkedInClient)
    # Every operation is callable on the fake (instantiating an ABC with
    # unimplemented abstract methods raises TypeError).
    for name in EXPECTED_OPERATIONS:
        assert callable(getattr(client, name)), name
