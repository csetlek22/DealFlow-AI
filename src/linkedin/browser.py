"""Browser-backed LinkedIn client (T24, issue #24): real browser, mock page.

Second implementation of the seven-operation ``LinkedInClient`` interface
(ADR-0003): a headless Chromium driven through Playwright drives the local
HTML messaging page (``linkedin.mock_page``). The Daily Run code is
unchanged between this and the in-process fake — only the injected client
differs.

Boundary (ADR-0003, mock stage): no stealth, no CAPTCHA bypass, no evasion,
no credential or cookie handling anywhere — ``session_status`` only reads
the page's own session marker (the mock page auto-authenticates; the manual
login rule applies to a real browser profile, not to this local page).

Failures surface as failures: every operation either returns observed page
state or raises — a send whose confirmation never appears in the thread
raises, so it can never be mistaken for a success.
"""

import re

from linkedin.client import (
    SESSION_ACTIVE,
    SESSION_LOGGED_OUT,
    LinkedInClient,
)
from linkedin.mock_page import SELECTORS

# The thread pane marks which conversation's messages are rendered; the
# page drops the marker before fetching and sets it again once the fresh
# thread is in the DOM (see index.html renderMessages).
_RENDERED_FOR = "#messages[data-rendered-for"


class BrowserLinkedInClient(LinkedInClient):
    """Drives the local messaging page through a real Chromium."""

    def __init__(self, url, *, headless=True, timeout_ms=10_000):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - env dependent
            raise RuntimeError(
                "playwright is not installed; run: pip install playwright && "
                "python -m playwright install chromium"
            ) from exc
        self._url = url
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=headless)
        except Exception:
            self._playwright.stop()
            raise
        self._page = self._browser.new_page()
        self._page.set_default_timeout(timeout_ms)
        self._loaded = False

    # --- lifecycle ---

    def close(self):
        try:
            self._browser.close()
        finally:
            self._playwright.stop()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    def _ensure_loaded(self):
        if not self._loaded:
            self._page.goto(self._url, wait_until="networkidle")
            self._loaded = True

    def _conversation_exists(self, conversation_id):
        return (
            self._page.locator(
                f'li.conversation[data-conversation-id="{conversation_id}"]'
            ).count()
            > 0
        )

    def _open_conversation(self, conversation_id):
        """Select a thread and wait until its fresh messages are rendered."""
        if not self._conversation_exists(conversation_id):
            raise KeyError(f"unknown conversation: {conversation_id}")
        self._page.locator(
            f'li.conversation[data-conversation-id="{conversation_id}"]'
        ).click()
        self._page.wait_for_selector(
            f'{_RENDERED_FOR}="{conversation_id}"]', state="attached"
        )

    # --- session ---

    def session_status(self):
        """Read the page's own session marker (never a credential check).

        The marker's ``data-state`` carries the ``SESSION_*`` enum (challenge,
        restricted, ...); a page with no marker at all is a login/challenge
        interstitial — a forced logout — reported as a state the run stops on
        instead of a generic timeout failure.
        """
        self._ensure_loaded()
        session = self._page.locator(SELECTORS["session"])
        if session.count() == 0:
            return {
                "authenticated": False,
                "profile": None,
                "state": SESSION_LOGGED_OUT,
            }
        return {
            "authenticated": session.get_attribute("data-authenticated") == "true",
            "profile": session.get_attribute("data-profile") or None,
            "state": session.get_attribute("data-state") or SESSION_ACTIVE,
        }

    # --- reads ---

    def read_conversations(self):
        self._ensure_loaded()
        conversations = []
        items = self._page.locator(SELECTORS["conversation"])
        for index in range(items.count()):
            item = items.nth(index)
            conversations.append(
                {
                    "conversation_id": item.get_attribute("data-conversation-id"),
                    "participant_name": item.get_attribute("data-participant-name"),
                    "profile_url": item.get_attribute("data-profile-url"),
                }
            )
        return conversations

    def read_messages(self, conversation_id):
        self._ensure_loaded()
        self._open_conversation(conversation_id)
        messages = []
        items = self._page.locator(SELECTORS["message"])
        for index in range(items.count()):
            item = items.nth(index)
            messages.append(
                {
                    "message_id": item.get_attribute("data-message-id"),
                    "direction": item.get_attribute("data-direction"),
                    "content": item.locator(SELECTORS["message_text"]).inner_text(),
                    "sent_at": item.get_attribute("data-sent-at"),
                }
            )
        return messages

    def read_connections(self):
        self._ensure_loaded()
        return self._read_list(
            SELECTORS["connection"], ("name", "profile_url")
        )

    def read_sent_invitations(self):
        self._ensure_loaded()
        return self._read_list(
            SELECTORS["sent_invitation"],
            ("name", "profile_url", "sent_at", "status"),
        )

    def read_invitations(self):
        self._ensure_loaded()
        return self._read_list(
            SELECTORS["invitation"], ("name", "profile_url", "received_at")
        )

    def _read_list(self, selector, attributes):
        values = []
        items = self._page.locator(selector)
        for index in range(items.count()):
            item = items.nth(index)
            values.append(
                {attribute: item.get_attribute(f"data-{attribute.replace('_', '-')}")
                 for attribute in attributes}
            )
        return values

    # --- write ---

    def send_message(self, conversation_id, text):
        self._ensure_loaded()
        self._open_conversation(conversation_id)
        self._page.locator(SELECTORS["message_input"]).fill(text)
        self._page.locator(SELECTORS["send_button"]).click()
        # Delivery is only a success once the outbound message itself is
        # observed in the freshly rendered thread; otherwise this raises.
        outbound = self._page.locator(
            f'{SELECTORS["message"]}[data-direction="outbound"] '
            f'{SELECTORS["message_text"]}',
            has_text=re.compile(rf"^{re.escape(text)}$"),
        )
        outbound.wait_for(state="attached")
        return {
            "conversation_id": conversation_id,
            "direction": "outbound",
            "content": text,
        }
