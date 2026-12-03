"""Graceful missing-credential behavior (T9, scenario 14).

The legacy pipeline must be importable without credentials, surface an
actionable configuration error instead of a traceback, and never report a
false success. These tests are hermetic: no network and no real SMTP.
"""

import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from config import ConfigError


def test_orchestrator_imports_without_deepseek_key(tmp_path):
    env = dict(os.environ)
    # An empty value blocks a .env file from supplying the key while still
    # exercising the missing-credential import path.
    env["DEEPSEEK_API_KEY"] = ""

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, %r); import orchestrator; "
            "print('IMPORT_OK')" % str(SRC),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "IMPORT_OK" in result.stdout


def test_generate_leads_raises_actionable_config_error(monkeypatch):
    import orchestrator as o

    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(o, "llm", None)
    monkeypatch.setattr(
        o, "get_existing_crm_companies", lambda db_path=None: ([], [])
    )
    monkeypatch.setattr(
        o,
        "search_target_companies",
        lambda profile, max_results_per_query=6: [
            {"title": "Acme", "body": "acme", "url": "https://acme.com"}
        ],
    )

    with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
        o.generate_leads("manufacturing companies")


def test_app_surfaces_config_error_without_traceback(monkeypatch):
    from streamlit.testing.v1 import AppTest

    streamed = []

    orchestrator = types.ModuleType("orchestrator")
    orchestrator.AgentState = dict
    orchestrator.QUALIFIED_SCORE = 6
    orchestrator.crm_node = lambda state: {}
    orchestrator.app = types.SimpleNamespace(
        stream=lambda state, config: streamed.append(state) or []
    )

    def fail(profile):
        raise ConfigError(
            "DEEPSEEK_API_KEY is missing. Set it in .env or the environment."
        )

    orchestrator.generate_leads = fail

    email_service = types.ModuleType("email_service")
    email_service.send_email = lambda to, subject, body: None

    monkeypatch.setitem(sys.modules, "orchestrator", orchestrator)
    monkeypatch.setitem(sys.modules, "email_service", email_service)

    at = AppTest.from_file(str(SRC / "app.py"), default_timeout=60).run()

    button = next(b for b in at.button if "Batch Sourcing" in b.label)
    button.click()
    at.run()

    assert not at.exception, [e.value for e in at.exception]
    assert any("DEEPSEEK_API_KEY" in str(e.value) for e in at.error), (
        [e.value for e in at.error]
    )
    # No graph run and no batch state were created.
    assert streamed == []
    assert at.session_state.batch_companies == []
    assert at.session_state.threads == {}


def test_send_email_without_credentials_raises_clear_error(monkeypatch):
    import email_service

    monkeypatch.delenv("SENDER_EMAIL", raising=False)
    monkeypatch.delenv("SENDER_PASSWORD", raising=False)
    monkeypatch.delenv("sender_email", raising=False)
    monkeypatch.delenv("sender_password", raising=False)

    def no_smtp(*args, **kwargs):
        raise AssertionError("SMTP must not be contacted without credentials")

    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", no_smtp)

    with pytest.raises(ValueError) as excinfo:
        email_service.send_email("jane@acme.com", "Hi", "Body")

    message = str(excinfo.value)
    assert "SENDER_EMAIL" in message
    assert "SENDER_PASSWORD" in message


def test_hunter_returns_none_without_key(monkeypatch):
    import hunter

    monkeypatch.delenv("HUNTER_API_KEY", raising=False)

    def no_request(*args, **kwargs):
        raise AssertionError("Hunter must not be called without an API key")

    monkeypatch.setattr(hunter.requests, "get", no_request)

    assert hunter.enrich_email("acme.com") is None


def test_tavily_search_returns_empty_without_key(monkeypatch):
    import research

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    def no_request(*args, **kwargs):
        raise AssertionError("Tavily must not be called without an API key")

    monkeypatch.setattr(research.requests, "post", no_request)

    assert research._tavily_search("query") == []
