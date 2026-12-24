"""Browser-backed LinkedIn client tests (T24, issue #24).

Proves browser mediation end-to-end without LinkedIn, accounts, or
sessions: a real Playwright-driven Chromium drives the local HTML messaging
page through the same seven-operation ``LinkedInClient`` interface the
in-process fake implements, and the identical ``daily_run_service.run_daily``
code runs against either client — only the injected client differs.

The browser-backed tests are skip-guarded (playwright importable + chromium
launchable), so they never wire a hard browser dependency into CI: without
the browser stack they skip, while the page-contract and interface tests
always run.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from linkedin.client import LinkedInClient
from linkedin.fake import FakeLinkedInClient
from linkedin.mock_page import MockMessagingServer
from services import approval_service, daily_run_service
from storage.db import connect
from test_send_execution import FakeModel, _batch, _seed

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # playwright not installed at all
    sync_playwright = None

from linkedin.browser import BrowserLinkedInClient


def _chromium_available():
    """Launch a headless Chromium once: importable AND runnable."""
    if sync_playwright is None:
        return False
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:
        return False


HAS_BROWSER = _chromium_available()
requires_browser = pytest.mark.skipif(
    not HAS_BROWSER,
    reason="playwright/chromium unavailable (pip install playwright && "
    "python -m playwright install chromium)",
)


# --- AC: the browser-backed client implements the same seven-operation
# interface as the fake (always runs, no browser needed) ---


def test_browser_client_is_a_full_linkedin_client():
    assert issubclass(BrowserLinkedInClient, LinkedInClient)
    # All seven abstract operations are implemented.
    assert BrowserLinkedInClient.__abstractmethods__ == frozenset()


# --- AC: reads through a real browser match the fake exactly ---


@requires_browser
def test_browser_reads_match_the_fake_on_the_same_seed():
    with MockMessagingServer() as server:
        with BrowserLinkedInClient(server.url) as browser_client:
            fake_client = FakeLinkedInClient()

            assert browser_client.session_status() == fake_client.session_status()

            # Same inbox identity (the interface promises id/participant/URL;
            # the fake additionally carries the message list inline).
            browser_inbox = browser_client.read_conversations()
            fake_inbox = [
                {k: v for k, v in conversation.items() if k != "messages"}
                for conversation in fake_client.read_conversations()
            ]
            assert browser_inbox == fake_inbox

            for conversation in fake_inbox:
                assert browser_client.read_messages(
                    conversation["conversation_id"]
                ) == fake_client.read_messages(conversation["conversation_id"])

            assert browser_client.read_connections() == fake_client.read_connections()
            assert (
                browser_client.read_sent_invitations()
                == fake_client.read_sent_invitations()
            )
            assert browser_client.read_invitations() == fake_client.read_invitations()


# --- AC: a write through the browser is observed by the read-back ---


@requires_browser
def test_browser_send_lands_in_the_thread_and_read_back_observes_it():
    with MockMessagingServer() as server:
        with BrowserLinkedInClient(server.url) as client:
            client.send_message("conv-1", "How many quotes a week?")
            messages = client.read_messages("conv-1")
            assert any(
                m["direction"] == "outbound"
                and m["content"] == "How many quotes a week?"
                for m in messages
            )
            # Only that thread changed.
            assert len(client.read_messages("conv-2")) == 1


# --- AC: failures surface as failures, never as silent fake success ---


@requires_browser
def test_browser_failures_surface_as_failures():
    with MockMessagingServer() as server:
        with BrowserLinkedInClient(server.url, timeout_ms=750) as client:
            with pytest.raises(KeyError):
                client.read_messages("no-such-conversation")
            with pytest.raises(KeyError):
                client.send_message("no-such-conversation", "hello")

    # Server gone: a write cannot silently "succeed" — the client raises.
    with MockMessagingServer() as server:
        client = BrowserLinkedInClient(server.url, timeout_ms=750)
        try:
            server.stop()
            with pytest.raises(Exception):
                client.send_message("conv-1", "hello")
        finally:
            client.close()


# --- AC: the identical Daily Run loop runs against either client — only
# the injected client changes, never the run logic ---


def _full_loop(conn, client, *, content="How many quotes a week?"):
    """read → save → stage → approve → write → read-back verify.

    Shared by both parametrized cases: the run code below never mentions
    which client it is talking to.
    """
    _, _, prospect_id = _seed(
        conn,
        name="Jane Doe",
        profile_url="https://www.linkedin.com/in/jane-doe",
        domain="janedoe.example",
    )
    staged = daily_run_service.run_daily(
        conn, client=client, model=FakeModel([_batch((prospect_id, content))])
    )
    assert staged["status"] == "completed"
    pending = approval_service.list_pending(conn)
    assert len(pending) == 1
    approval_service.approve(conn, pending[0]["id"], actor="operator")

    executed = daily_run_service.run_daily(conn, client=client, model=FakeModel([_batch()]))
    return executed, pending[0]["id"], content


@pytest.mark.parametrize("use_browser", [False, True], ids=["fake", "browser"])
def test_full_run_loop_through_the_client(use_browser, tmp_path):
    conn = connect(str(tmp_path / "dealflow.db"))
    try:
        if use_browser:
            if not HAS_BROWSER:
                pytest.skip("playwright/chromium unavailable")
            with MockMessagingServer() as server:
                with BrowserLinkedInClient(server.url) as client:
                    _assert_full_loop(conn, client)
        else:
            _assert_full_loop(conn, FakeLinkedInClient())
    finally:
        conn.close()


def _assert_full_loop(conn, client):
    executed, draft_id, content = _full_loop(conn, client)

    # Write then read-back verify: only an observed message marks it sent.
    assert executed["status"] == "completed"
    assert executed["sent"] == [draft_id]
    assert executed["uncertain"] == []
    messages = client.read_messages("conv-1")
    assert any(
        m["direction"] == "outbound" and m["content"] == content for m in messages
    )
    row = conn.execute(
        "SELECT status FROM reply_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    assert row["status"] == "sent"
    assert approval_service.list_approved(conn) == []


@requires_browser
@pytest.mark.parametrize("session_state", ["challenge", "restricted"])
def test_browser_reads_security_states_off_the_session_marker(session_state):
    """The client detects CAPTCHA/restriction states on the page itself.

    Detection lives inside the existing ``session_status()`` contract (its
    richer state enum) — the interface stays exactly seven operations.
    """
    with MockMessagingServer(session_state=session_state) as server:
        with BrowserLinkedInClient(server.url) as client:
            status = client.session_status()

    assert status["state"] == session_state
    assert status["authenticated"] is True


@requires_browser
def test_browser_reports_a_login_redirect_as_logged_out_not_a_crash():
    """A page with no session marker (login redirect) is a state, not a failure."""
    with MockMessagingServer(session_marker=False) as server:
        with BrowserLinkedInClient(server.url) as client:
            status = client.session_status()

    assert status == {"authenticated": False, "profile": None, "state": "logged-out"}


@requires_browser
def test_session_challenge_hard_stops_a_run_started_through_the_browser(tmp_path):
    """End to end: a challenged page stops the run at the session phase."""
    import storage.db as db_module
    from services import daily_run_service

    conn = db_module.connect(str(tmp_path / "dealflow.db"))
    try:
        with MockMessagingServer(session_state="challenge") as server:
            with BrowserLinkedInClient(server.url) as client:
                run = daily_run_service.run_daily(conn, client=client, model=None)
    finally:
        conn.close()

    assert run["status"] == "stopped"
    assert run["stop_reason"] == "session-challenge"
    assert run["phase"] == "session"
    assert run["read_count"] == 0
