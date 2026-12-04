"""Local HTML messaging page tests (T24, issue #24).

The mock-stage page behind the browser-backed LinkedIn client: a tiny local
HTTP server seeds the same conversations/connections/invitations as the
in-process fake (shared seed data, no accounts, no external network) and
serves a static HTML page that renders them. These tests pin the page
contract — the selectors and data attributes ``BrowserLinkedInClient`` maps
onto — so the mapping is always tested even when the browser stack is not
installed (the Playwright-driven tests skip in that case).
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin import fake
from linkedin.mock_page import HTML_TOKENS, MockMessagingServer, SELECTORS


@pytest.fixture
def server():
    with MockMessagingServer() as srv:
        yield srv


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read().decode("utf-8")


def _post(url, payload):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


# --- AC: a local HTML messaging page with seeded conversations exists
# (no accounts, no external network) ---


def test_page_serves_html_with_the_client_selector_contract(server):
    status, html = _get(f"{server.url}/")
    assert status == 200
    # Every selector the browser client drives resolves in the served page.
    assert set(HTML_TOKENS) == set(SELECTORS)
    for name, token in HTML_TOKENS.items():
        assert token in html, f"page is missing markup for {name}: {token}"


def test_state_endpoint_seeds_the_same_data_as_the_fake(server):
    status, body = _get(f"{server.url}/api/state")
    assert status == 200
    state = json.loads(body)
    assert state["authenticated"] is True
    assert state["profile"] == "mock-operator"
    # Shared seed: the fake and the page are interchangeable fixtures.
    assert state["conversations"] == fake.default_conversations()
    assert state["connections"] == fake.default_connections()
    assert state["sent_invitations"] == fake.default_sent_invitations()
    assert state["invitations"] == fake.default_invitations()


def test_send_endpoint_persists_and_a_later_read_observes_the_write(server):
    _, raw_before = _get(f"{server.url}/api/conversations/conv-1/messages")
    before = json.loads(raw_before)
    assert len(before) == 3

    status, sent = _post(
        f"{server.url}/api/send",
        {"conversation_id": "conv-1", "text": "How many quotes a week?"},
    )
    assert status == 200
    assert sent["direction"] == "outbound"
    assert sent["content"] == "How many quotes a week?"

    # Delivery verification is read-then-observe: the thread itself holds it.
    _, raw_after = _get(f"{server.url}/api/conversations/conv-1/messages")
    after = json.loads(raw_after)
    assert any(
        m["direction"] == "outbound" and m["content"] == "How many quotes a week?"
        for m in after
    )
    # The other conversation is untouched.
    _, raw_other = _get(f"{server.url}/api/conversations/conv-2/messages")
    assert len(json.loads(raw_other)) == 1


def test_send_to_an_unknown_conversation_is_a_failure(server):
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post(
            f"{server.url}/api/send",
            {"conversation_id": "nope", "text": "hello"},
        )
    assert excinfo.value.code == 404


def test_page_is_local_only_and_needs_no_credentials(server):
    # No login form, no credential fields: the mock page auto-authenticates
    # (ADR-0003: manual login applies to the real browser profile, not here).
    _, html = _get(f"{server.url}/")
    assert "password" not in html.lower()
    assert "cookie" not in html.lower()
