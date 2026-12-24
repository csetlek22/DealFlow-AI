"""Structured logging and secret-redaction tests (T9, behavior 1).

These pin the public logging seam:

- ``redact`` masks every value of a sensitive environment variable.
- ``configure_logging`` emits machine-readable JSON records with structured
  ``extra`` fields.
- Secrets are absent from captured output whether they appear in the message or
  inside an exception traceback.
- Legacy modules (``hunter``, ``research``) log structured events instead of
  printing to stdout, and never leak the credential that caused a failure.
"""

import io
import json
import logging
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

import logging_config

SECRET = "sk-super-secret-9000"


def _drain(stream):
    return stream.getvalue()


def test_redact_masks_sensitive_env_values(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)

    out = logging_config.redact(f"request failed with api_key={SECRET}")

    assert SECRET not in out
    assert logging_config.REDACTED in out


def test_redact_is_noop_without_secrets(monkeypatch):
    for name in logging_config.SENSITIVE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    assert logging_config.redact("nothing sensitive here") == "nothing sensitive here"
    assert logging_config.redact(None) == ""


def test_structured_record_is_json_with_extra_fields(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    buf = io.StringIO()
    logging_config.configure_logging(stream=buf, level="INFO", force=True)

    logger = logging_config.get_logger("dealflow.test")
    logger.info(
        "discovered candidates",
        extra={"event": "discovery.done", "count": 3, "api_key": SECRET},
    )

    output = _drain(buf).strip()
    assert output, "expected a log line"
    payload = json.loads(output.splitlines()[-1])

    assert payload["event"] == "discovery.done"
    assert payload["count"] == 3
    assert payload["level"] == "INFO"
    assert payload["logger"] == "dealflow.test"
    assert payload["message"] == "discovered candidates"
    assert "timestamp" in payload
    # The secret in an extra field is masked in the serialized record.
    assert SECRET not in output


def test_exception_traceback_is_redacted(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    buf = io.StringIO()
    logging_config.configure_logging(stream=buf, level="INFO", force=True)

    logger = logging_config.get_logger("dealflow.test.exc")
    try:
        raise RuntimeError(f"upstream rejected key {SECRET}")
    except RuntimeError:
        logger.exception("request failed")

    output = _drain(buf)
    assert "request failed" in output
    assert "RuntimeError" in output
    assert SECRET not in output


def test_hunter_failure_logs_instead_of_printing_and_never_leaks_key(
    monkeypatch, capsys
):
    monkeypatch.setenv("HUNTER_API_KEY", SECRET)

    import hunter

    buf = io.StringIO()
    logging_config.configure_logging(stream=buf, level="INFO", force=True)

    def fail(*args, **kwargs):
        raise RuntimeError(f"HTTP 401 for api_key={SECRET}")

    monkeypatch.setattr(hunter.requests, "get", fail)

    assert hunter.enrich_email("acme.com") is None

    captured = capsys.readouterr()
    assert captured.out == "", f"expected no stdout prints, got {captured.out!r}"

    output = _drain(buf)
    assert "hunter" in output.lower()
    assert SECRET not in output


def test_research_tavily_failure_logs_instead_of_printing(monkeypatch, capsys):
    monkeypatch.setenv("TAVILY_API_KEY", SECRET)

    import research

    buf = io.StringIO()
    logging_config.configure_logging(stream=buf, level="INFO", force=True)

    def fail(*args, **kwargs):
        raise RuntimeError(f"tavily boom {SECRET}")

    monkeypatch.setattr(research.requests, "post", fail)

    assert research._tavily_search("query") == []

    captured = capsys.readouterr()
    assert captured.out == "", f"expected no stdout prints, got {captured.out!r}"

    output = _drain(buf)
    assert "Tavily" in output
    assert SECRET not in output
