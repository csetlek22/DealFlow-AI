"""Deterministic tests for the DeepSeek provider factory.

These tests prove that:

- ``config.get_chat_model()`` returns a ``ChatOpenAI`` bound to DeepSeek's
  OpenAI-compatible endpoint using the ``DEEPSEEK_API_KEY``.
- A missing ``DEEPSEEK_API_KEY`` raises a clear, deterministic error (no
  silent fallback to a default provider).
- The factory honours ``DEEPSEEK_BASE_URL`` / ``DEEPSEEK_MODEL`` overrides.
- The returned model binds the existing Pydantic output schemas via
  ``with_structured_output`` without erroring (structured output setup is
  offline; no network call is made).

These tests are hermetic: no network access and no real credentials.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

import config
from schemas import CompanyCandidateList, LeadAnalysis, EmailDraft


def test_get_chat_model_missing_key_raises(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(config.ConfigError):
        config.get_chat_model()


def test_get_chat_model_returns_deepseek_defaults(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)

    model = config.get_chat_model()

    assert model.model_name == "deepseek-chat"
    assert model.openai_api_base == "https://api.deepseek.com"
    assert model.temperature == 0.0


def test_get_chat_model_honours_overrides(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.com/v1")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")

    model = config.get_chat_model()

    assert model.model_name == "deepseek-reasoner"
    assert model.openai_api_base == "https://example.com/v1"


def test_chat_model_binds_existing_schemas(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    model = config.get_chat_model()

    # Binding is offline (no request); it must succeed for every schema the
    # pipeline currently relies on for structured LLM output.
    for schema in (CompanyCandidateList, LeadAnalysis, EmailDraft):
        runnable = model.with_structured_output(schema)
        assert callable(getattr(runnable, "invoke", None)), schema.__name__
