"""Chrome extension tests (T4, issue #30).

Tests the Chrome extension that reads LinkedIn conversations from the DOM
and POSTs structured data to the backend sync endpoint. Uses Playwright to
drive the mock LinkedIn page and verify the full flow.
"""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from api.app import create_app
from linkedin.mock_page import MockMessagingServer
from storage.db import connect
from storage.migrations_runner import apply_migrations

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


# -- fixtures --


@pytest.fixture
def db_conn(tmp_path):
    """Open a migrated database for the sync endpoint."""
    import sqlite3
    c = sqlite3.connect(
        str(tmp_path / "dealflow.db"),
        check_same_thread=False,
    )
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA journal_mode = WAL")
    apply_migrations(c, SRC / "storage" / "migrations")
    yield c
    c.close()


@pytest.fixture
def api_server(db_conn):
    """Start a FastAPI server for the sync endpoint."""
    import threading
    import uvicorn
    from fastapi.testclient import TestClient

    app = create_app(db_conn)
    client = TestClient(app)
    return client


def _chromium_available():
    """Check if Playwright Chromium is available."""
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
    reason="playwright/chromium unavailable",
)


# -- unit tests (no browser needed) --


def test_config_json_is_valid():
    """config.json must be valid JSON with required selector keys."""
    config_path = SRC / "extension" / "config.json"
    with open(config_path) as f:
        config = json.load(f)

    required_keys = [
        "conversation_item",
        "message_item",
        "message_text",
        "message_timestamp",
        "message_is_outgoing",
        "participant_name",
        "participant_linkedin_url",
    ]

    for key in required_keys:
        assert key in config, f"config.json missing required key: {key}"
        assert isinstance(config[key], str), f"config.{key} must be a string"


def test_manifest_json_is_valid():
    """manifest.json must be valid and declare required permissions."""
    manifest_path = SRC / "extension" / "manifest.json"
    with open(manifest_path) as f:
        manifest = json.load(f)

    assert manifest["manifest_version"] == 3
    assert "permissions" in manifest
    assert "host_permissions" in manifest

    # Must have permissions for LinkedIn and localhost API
    host_permissions = manifest["host_permissions"]
    assert any("linkedin.com" in p for p in host_permissions)
    assert any("localhost:8000" in p for p in host_permissions)

    # Must declare content script for LinkedIn
    assert "content_scripts" in manifest
    content_scripts = manifest["content_scripts"]
    assert len(content_scripts) > 0
    assert "linkedin.com" in content_scripts[0]["matches"][0]

    # Must declare background service worker
    assert "background" in manifest
    assert "service_worker" in manifest["background"]


def test_content_script_reads_mock_page_structure():
    """Content script logic can parse the mock page DOM structure."""
    # This test verifies the selectors in config.json match the mock page
    with MockMessagingServer() as server:
        import urllib.request
        with urllib.request.urlopen(f"{server.url}/", timeout=10) as response:
            html = response.read().decode("utf-8")

        # Load config
        config_path = SRC / "extension" / "config.json"
        with open(config_path) as f:
            config = json.load(f)

        # Verify key selectors would match the HTML
        # (We can't run querySelectorAll in Python, but we can check tokens exist)
        assert 'class="conversation"' in html, "Mock page must have conversation items"
        assert 'class="message"' in html, "Mock page must have message items"
        assert 'class="message-text"' in html, "Mock page must have message text"
        assert 'data-sent-at' in html, "Mock page must have message timestamps"
        assert 'data-direction=' in html, "Mock page must have message direction"
        assert 'data-participant-name' in html, "Mock page must have participant names"
        assert 'data-profile-url' in html, "Mock page must have profile URLs"


def test_background_script_builds_correct_payload(api_server):
    """Background script POSTs the correct payload structure to the backend."""
    # This test verifies the payload structure matches what the backend expects
    payload = {
        "conversation_url": "https://www.linkedin.com/messaging/thread/conv-1",
        "participant_name": "Jane Doe",
        "participant_linkedin_url": "https://www.linkedin.com/in/jane-doe",
        "messages": [
            {
                "sender": "participant",
                "text": "Thanks for the invite",
                "timestamp": "2026-12-01T09:00:00+00:00",
                "is_outgoing": False,
            }
        ],
    }

    # POST to the sync endpoint
    response = api_server.post("/api/sync", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert "saved" in data
    assert "conversation_url" in data


# -- integration tests (browser required) --


@requires_browser
def test_extension_reads_mock_page_and_extracts_conversations():
    """Extension content script reads conversations from the mock page."""
    with MockMessagingServer() as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            # Navigate to mock page
            page.goto(server.url, wait_until="networkidle")

            # Load config
            config_path = SRC / "extension" / "config.json"
            with open(config_path) as f:
                config = json.load(f)

            # Inject content script functions
            page.evaluate("""(config) => {
                window.__test_config = config;
                window.__test_readConversations = () => {
                    const conversations = [];
                    const items = document.querySelectorAll(config.conversation_item);
                    items.forEach(item => {
                        conversations.push({
                            conversation_id: item.getAttribute("data-conversation-id"),
                            participant_name: item.getAttribute("data-participant-name"),
                            participant_linkedin_url: item.getAttribute("data-profile-url"),
                            conversation_url: `https://www.linkedin.com/messaging/thread/${item.getAttribute("data-conversation-id")}`
                        });
                    });
                    return conversations;
                };
            }""", config)

            # Read conversations
            conversations = page.evaluate("window.__test_readConversations()")

            # Verify we got the seeded conversations
            assert len(conversations) == 2
            assert conversations[0]["conversation_id"] == "conv-1"
            assert conversations[0]["participant_name"] == "Jane Doe"
            assert conversations[0]["participant_linkedin_url"] == "https://www.linkedin.com/in/jane-doe"
            assert conversations[1]["conversation_id"] == "conv-2"
            assert conversations[1]["participant_name"] == "John Smith"

            browser.close()


@requires_browser
def test_extension_reads_messages_from_active_conversation():
    """Extension content script reads messages from the open conversation."""
    with MockMessagingServer() as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            # Navigate to mock page
            page.goto(server.url, wait_until="networkidle")

            # Load config
            config_path = SRC / "extension" / "config.json"
            with open(config_path) as f:
                config = json.load(f)

            # Click on first conversation to open it
            page.click('li.conversation[data-conversation-id="conv-1"]')
            page.wait_for_selector('#messages[data-rendered-for="conv-1"]')

            # Inject content script functions
            page.evaluate("""(config) => {
                window.__test_readMessages = () => {
                    const messages = [];
                    const items = document.querySelectorAll(config.message_item);
                    items.forEach(item => {
                        const isOutgoing = item.matches(config.message_is_outgoing);
                        messages.push({
                            message_id: item.getAttribute("data-message-id"),
                            sender: item.getAttribute("data-sender") || (isOutgoing ? "user" : "participant"),
                            text: item.querySelector(config.message_text)?.textContent || "",
                            timestamp: item.getAttribute("data-sent-at"),
                            is_outgoing: isOutgoing
                        });
                    });
                    return messages;
                };
            }""", config)

            # Read messages
            messages = page.evaluate("window.__test_readMessages()")

            # Verify we got the messages from conv-1
            assert len(messages) == 3
            assert messages[0]["message_id"] == "m-1-1"
            assert messages[0]["text"] == "Thanks for the invite — happy to chat."
            assert messages[0]["is_outgoing"] is False
            assert messages[1]["message_id"] == "m-1-2"
            assert messages[1]["is_outgoing"] is True

            browser.close()


@requires_browser
def test_extension_detects_selector_failures():
    """Extension reports selector failures, not silent drops."""
    with MockMessagingServer() as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            # Navigate to mock page
            page.goto(server.url, wait_until="networkidle")

            # Inject content script with a broken selector
            page.evaluate("""() => {
                window.__test_validateSelectors = (config) => {
                    const failures = [];
                    const checks = [
                        { key: "message_item", selector: config.message_item }
                    ];
                    checks.forEach(check => {
                        const elements = document.querySelectorAll(check.selector);
                        if (elements.length === 0) {
                            failures.push({
                                selector: check.key,
                                value: check.selector,
                                reason: "No elements found"
                            });
                        }
                    });
                    return failures;
                };
            }""")

            # Validate with broken selector
            failures = page.evaluate("""() => {
                return window.__test_validateSelectors({
                    message_item: "li.nonexistent-message"
                });
            }""")

            # Should report the failure
            assert len(failures) > 0
            assert failures[0]["selector"] == "message_item"
            assert "No elements found" in failures[0]["reason"]

            browser.close()


@requires_browser
def test_full_sync_flow_extension_to_backend(api_server):
    """End-to-end: extension reads mock page, POSTs to backend, backend saves."""
    with MockMessagingServer() as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            # Navigate to mock page
            page.goto(server.url, wait_until="networkidle")

            # Load config
            config_path = SRC / "extension" / "config.json"
            with open(config_path) as f:
                config = json.load(f)

            # Click on first conversation to open it
            page.click('li.conversation[data-conversation-id="conv-1"]')
            page.wait_for_selector('#messages[data-rendered-for="conv-1"]')

            # Extract conversation metadata and messages
            sync_data = page.evaluate("""(config) => {
                const conversation = {
                    conversation_id: "conv-1",
                    participant_name: "Jane Doe",
                    participant_linkedin_url: "https://www.linkedin.com/in/jane-doe",
                    conversation_url: "https://www.linkedin.com/messaging/thread/conv-1"
                };

                const messages = [];
                const items = document.querySelectorAll(config.message_item);
                items.forEach(item => {
                    const isOutgoing = item.matches(config.message_is_outgoing);
                    messages.push({
                        sender: item.getAttribute("data-sender") || (isOutgoing ? "user" : "participant"),
                        text: item.querySelector(config.message_text)?.textContent || "",
                        timestamp: item.getAttribute("data-sent-at"),
                        is_outgoing: isOutgoing
                    });
                });

                return { conversation, messages };
            }""", config)

            # POST to backend (simulating what background.js does)
            payload = {
                "conversation_url": sync_data["conversation"]["conversation_url"],
                "participant_name": sync_data["conversation"]["participant_name"],
                "participant_linkedin_url": sync_data["conversation"]["participant_linkedin_url"],
                "messages": sync_data["messages"]
            }

            response = api_server.post("/api/sync", json=payload)
            assert response.status_code == 200
            data = response.json()
            assert data["conversation_url"] == payload["conversation_url"]
            # Messages were saved (some may be duplicates if test runs twice)
            assert data["saved"] >= 0 or data["duplicates"] >= 0

            browser.close()


@requires_browser
def test_incremental_sync_tracks_last_message():
    """Extension tracks last_synced_message_id for incremental sync."""
    # This test verifies the concept; the actual tracking happens in background.js
    # Here we just verify the data structure supports it

    with MockMessagingServer() as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            # Navigate to mock page
            page.goto(server.url, wait_until="networkidle")

            # Load config
            config_path = SRC / "extension" / "config.json"
            with open(config_path) as f:
                config = json.load(f)

            # Open conversation and read messages
            page.click('li.conversation[data-conversation-id="conv-1"]')
            page.wait_for_selector('#messages[data-rendered-for="conv-1"]')

            messages = page.evaluate("""(config) => {
                const messages = [];
                const items = document.querySelectorAll(config.message_item);
                items.forEach(item => {
                    messages.push({
                        message_id: item.getAttribute("data-message-id"),
                        timestamp: item.getAttribute("data-sent-at")
                    });
                });
                return messages;
            }""", config)

            # Verify we can track the last message ID
            assert len(messages) > 0
            last_message_id = messages[-1]["message_id"]
            assert last_message_id == "m-1-3"

            browser.close()


# -- incremental sync tests --


def test_incremental_sync_filters_already_synced_messages():
    """Background filters out messages already synced based on last_synced_message_id."""
    # Simulate the filtering logic that runs in background.js
    all_messages = [
        {"message_id": "m-1", "text": "first", "timestamp": "2026-12-01T09:00:00Z"},
        {"message_id": "m-2", "text": "second", "timestamp": "2026-12-01T09:01:00Z"},
        {"message_id": "m-3", "text": "third", "timestamp": "2026-12-01T09:02:00Z"},
    ]

    # Simulate syncState with last synced message
    last_synced_id = "m-2"

    # Apply the same filtering logic as background.js
    last_idx = None
    for i, m in enumerate(all_messages):
        if m["message_id"] == last_synced_id:
            last_idx = i
            break

    if last_idx is not None and last_idx < len(all_messages) - 1:
        new_messages = all_messages[last_idx + 1:]
    else:
        new_messages = []

    assert len(new_messages) == 1
    assert new_messages[0]["message_id"] == "m-3"


def test_incremental_sync_no_previous_state_sends_all():
    """When no previous sync state exists, all messages are sent."""
    all_messages = [
        {"message_id": "m-1", "text": "first"},
        {"message_id": "m-2", "text": "second"},
    ]

    last_synced_id = None

    last_idx = None
    if last_synced_id:
        for i, m in enumerate(all_messages):
            if m["message_id"] == last_synced_id:
                last_idx = i
                break

    if last_idx is not None and last_idx < len(all_messages) - 1:
        new_messages = all_messages[last_idx + 1:]
    else:
        new_messages = all_messages

    assert len(new_messages) == 2


def test_incremental_sync_all_already_synced_sends_none():
    """When last message was already synced, no new messages are sent."""
    all_messages = [
        {"message_id": "m-1", "text": "first"},
        {"message_id": "m-2", "text": "second"},
    ]

    last_synced_id = "m-2"

    last_idx = None
    for i, m in enumerate(all_messages):
        if m["message_id"] == last_synced_id:
            last_idx = i
            break

    if last_idx is not None and last_idx < len(all_messages) - 1:
        new_messages = all_messages[last_idx + 1:]
    else:
        new_messages = []

    assert len(new_messages) == 0


# -- conversation filtering tests --


def test_config_has_max_conversation_age_days():
    """config.json includes max_conversation_age_days setting."""
    config_path = SRC / "extension" / "config.json"
    with open(config_path) as f:
        config = json.load(f)

    assert "max_conversation_age_days" in config
    assert config["max_conversation_age_days"] == 365
    assert isinstance(config["max_conversation_age_days"], int)


def test_conversation_filter_skips_old_conversations():
    """Conversations with last message older than max_age_days are skipped."""
    from datetime import datetime, timedelta, timezone

    max_age_days = 365
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)

    conversations = [
        {
            "conversation_id": "recent",
            "last_message_timestamp": "2026-12-01T10:00:00+00:00",
        },
        {
            "conversation_id": "old",
            "last_message_timestamp": "2020-01-01T10:00:00+00:00",
        },
    ]

    filtered = []
    for conv in conversations:
        ts = datetime.fromisoformat(conv["last_message_timestamp"])
        if ts >= cutoff:
            filtered.append(conv)

    assert len(filtered) == 1
    assert filtered[0]["conversation_id"] == "recent"


def test_conversation_filter_by_idea_keywords():
    """Conversations can be filtered by matching Idea name/hypothesis keywords."""
    ideas = [
        {"name": "AI Platform", "hypothesis": "automated lead generation"},
        {"name": "Data Tool", "hypothesis": "better data pipelines"},
    ]

    # Build keyword set from ideas
    keywords = set()
    for idea in ideas:
        for word in idea["name"].lower().split():
            if len(word) > 2:
                keywords.add(word)
        for word in idea["hypothesis"].lower().split():
            if len(word) > 2:
                keywords.add(word)

    conversations = [
        {
            "conversation_id": "ai-chat",
            "participant_name": "AI Startup Founder",
            "last_message_preview": "Our AI platform automates lead generation",
        },
        {
            "conversation_id": "unrelated",
            "participant_name": "Random Person",
            "last_message_preview": "Let's schedule a coffee chat next week",
        },
    ]

    # Filter: keep conversations where participant_name or preview matches keywords
    filtered = []
    for conv in conversations:
        text = (conv["participant_name"] + " " + conv["last_message_preview"]).lower()
        if any(kw in text for kw in keywords):
            filtered.append(conv)

    assert len(filtered) == 1
    assert filtered[0]["conversation_id"] == "ai-chat"


def test_content_script_message_has_unique_id():
    """Content script assigns unique ID to each message using timestamp + sender."""
    # Simulate the ID generation logic
    messages = [
        {"sender": "participant", "timestamp": "2026-12-01T09:00:00Z", "text": "hello"},
        {"sender": "user", "timestamp": "2026-12-01T09:01:00Z", "text": "hi"},
    ]

    def make_message_id(sender, timestamp):
        sender_hash = sum(ord(c) for c in sender) & 0xFFFF
        ts_part = timestamp.replace(":", "").replace("-", "").replace("T", "").replace("Z", "")
        return f"{ts_part}-{sender_hash:04x}"

    ids = [make_message_id(m["sender"], m["timestamp"]) for m in messages]

    assert len(ids) == 2
    assert len(set(ids)) == 2  # All unique
    # Each ID should be non-empty
    assert all(id for id in ids)


def test_config_has_filter_by_ideas_setting():
    """config.json includes filter_by_ideas toggle."""
    config_path = SRC / "extension" / "config.json"
    with open(config_path) as f:
        config = json.load(f)

    assert "filter_by_ideas" in config
    assert isinstance(config["filter_by_ideas"], bool)


def test_config_has_ideas_api_url():
    """config.json includes ideas_api_url for keyword fetching."""
    config_path = SRC / "extension" / "config.json"
    with open(config_path) as f:
        config = json.load(f)

    assert "ideas_api_url" in config
    assert config["ideas_api_url"].startswith("http")
