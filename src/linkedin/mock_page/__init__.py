"""Local HTML messaging page (T24, issue #24): mock-stage mediation target.

A tiny loopback HTTP server that serves a static HTML messaging page with
seeded conversations, connections, and invitations — the same seed data as
``linkedin.fake`` (shared defaults, so the two fixtures are interchangeable).
No accounts, no credentials, no external network: everything binds to
127.0.0.1 on an ephemeral port.

The page contract lives here: ``SELECTORS`` are the CSS selectors the
browser-backed client drives, and ``HTML_TOKENS`` are the markup tokens the
served page must contain for those selectors to match (pinned by tests, so
the mapping holds even when no browser is installed).
"""

import json
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from linkedin import fake
from linkedin.client import SESSION_ACTIVE

PAGE_PATH = Path(__file__).with_name("index.html")

# CSS selectors the browser-backed client uses to drive the page.
SELECTORS = {
    "session": "#session",
    "messages": "#messages",
    "message": "li.message",
    "message_text": ".message-text",
    "message_sent_at": "li.message[data-sent-at]",
    "message_input": "#message-input",
    "send_button": "#send-button",
    "conversations": "#conversations",
    "conversation": "li.conversation",
    "connections": "#connections",
    "connection": "li.connection",
    "sent_invitations": "#sent-invitations",
    "sent_invitation": "li.sent-invitation",
    "invitations": "#invitations",
    "invitation": "li.invitation",
}

# Markup tokens in the served HTML that make the selectors above resolve.
HTML_TOKENS = {
    "session": 'id="session"',
    "messages": 'id="messages"',
    "message": 'class="message"',
    "message_text": 'class="message-text"',
    "message_sent_at": "data-sent-at",
    "message_input": 'id="message-input"',
    "send_button": 'id="send-button"',
    "conversations": 'id="conversations"',
    "conversation": 'class="conversation"',
    "connections": 'id="connections"',
    "connection": 'class="connection"',
    "sent_invitations": 'id="sent-invitations"',
    "sent_invitation": 'class="sent-invitation"',
    "invitations": 'id="invitations"',
    "invitation": 'class="invitation"',
}


class MockMessagingServer:
    """Loopback HTTP server for the local messaging page.

    Usage::

        with MockMessagingServer() as server:
            ...  # server.url points at the seeded page
    """

    def __init__(
        self,
        *,
        conversations=None,
        connections=None,
        sent_invitations=None,
        invitations=None,
        authenticated=True,
        session_state=SESSION_ACTIVE,
        session_marker=True,
    ):
        self.session_state = session_state
        self.session_marker = session_marker
        self.state = {
            "authenticated": authenticated,
            "profile": "mock-operator" if authenticated else None,
            "conversations": conversations or fake.default_conversations(),
            "connections": connections or fake.default_connections(),
            "sent_invitations": sent_invitations or fake.default_sent_invitations(),
            "invitations": invitations or fake.default_invitations(),
        }
        self._httpd = None
        self._thread = None
        self.url = None

    def start(self):
        if self._httpd is not None:
            raise RuntimeError("server already started")
        server = self
        state = self.state

        # The served page mirrors the session state: a challenge/restriction
        # shows on the marker's data-state, and a login/challenge
        # interstitial has no session marker at all.
        page = PAGE_PATH.read_text(encoding="utf-8")
        if not self.session_marker:
            page = re.sub(r'<div id="session"[^>]*>.*?</div>\n?', "", page, count=1)
        elif self.session_state != SESSION_ACTIVE:
            page = page.replace(
                'data-state="active"', f'data-state="{self.session_state}"', 1
            )

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output quiet
                pass

            def _send_json(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/":
                    body = page.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/api/state":
                    self._send_json(200, state)
                    return
                if self.path.startswith("/api/conversations/") and (
                    self.path.endswith("/messages")
                ):
                    conversation_id = self.path[
                        len("/api/conversations/") : -len("/messages")
                    ]
                    for conversation in state["conversations"]:
                        if conversation["conversation_id"] == conversation_id:
                            self._send_json(200, conversation["messages"])
                            return
                    self._send_json(404, {"error": "unknown conversation"})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self):
                if self.path != "/api/send":
                    self._send_json(404, {"error": "not found"})
                    return
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                conversation_id = payload.get("conversation_id")
                text = payload.get("text")
                for conversation in state["conversations"]:
                    if conversation["conversation_id"] == conversation_id:
                        message = {
                            "message_id": f"page-{len(server._sent) + 1}",
                            "conversation_id": conversation_id,
                            "direction": "outbound",
                            "content": text,
                            "sent_at": datetime.now(timezone.utc).isoformat(),
                        }
                        conversation["messages"].append(message)
                        server._sent.append(message)
                        self._send_json(200, message)
                        return
                self._send_json(404, {"error": "unknown conversation"})

        server._sent = []
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )
        self._thread.start()
        return self

    def stop(self):
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=10)
        self._httpd = None
        self._thread = None
        self.url = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()
        return False
