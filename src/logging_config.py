"""Structured logging with secret redaction (T9).

Central logging seam for the whole app:

- ``configure_logging`` installs one JSON handler on the root logger so every
  module emits machine-readable records (message, level, logger, timestamp plus
  any structured ``extra`` fields).
- ``get_logger`` returns a module logger with a :class:`RedactionFilter`
  attached, so secrets are masked before any handler (including pytest's
  ``caplog``) sees the record.
- ``redact`` is the standalone utility used when logging third-party error
  text that may embed credentials.

A "sensitive" value is the current value of any environment variable named in
:data:`SENSITIVE_ENV_VARS`. Values are read at redaction time, so tests and
run-time changes are honoured. Configuration status is logged as a boolean
(e.g. "set"/"missing"); the names are safe to log, the values never are.
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone

# Environment variables whose *values* must never appear in logs. Both the
# uppercase names and the lowercase aliases used by ``email_service`` are
# included. ``NOTION_DATABASE_ID`` is treated as sensitive in full: whether it
# is configured and what it contains are both kept out of log output.
SENSITIVE_ENV_VARS = (
    "DEEPSEEK_API_KEY",
    "TAVILY_API_KEY",
    "HUNTER_API_KEY",
    "SENDER_EMAIL",
    "SENDER_PASSWORD",
    "NOTION_TOKEN",
    "NOTION_DATABASE_ID",
    "sender_email",
    "sender_password",
)

REDACTED = "***REDACTED***"

# Attributes present on every LogRecord; anything else on the record is a
# structured ``extra`` field supplied by the caller.
_RESERVED_ATTRS = set(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime"}


def _sensitive_values():
    values = set()
    for name in SENSITIVE_ENV_VARS:
        value = os.getenv(name)
        if value and value.strip():
            values.add(value.strip())
    return values


def redact(value):
    """Return ``value`` with every known sensitive value masked.

    ``None`` becomes an empty string. Longer secrets are replaced first so a
    secret that contains another secret is still fully masked.
    """
    text = "" if value is None else str(value)
    for secret in sorted(_sensitive_values(), key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


class RedactionFilter(logging.Filter):
    """Mask sensitive values in the message, args, and exception text."""

    def filter(self, record):
        record.msg = redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    key: redact(val) if isinstance(val, str) else val
                    for key, val in record.args.items()
                }
            else:
                record.args = tuple(
                    redact(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        if record.exc_info:
            record.exc_text = redact(
                logging.Formatter().formatException(record.exc_info)
            )
        return True


class JsonFormatter(logging.Formatter):
    """Serialize a record as one redacted JSON object per line."""

    def format(self, record):
        payload = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED_ATTRS or key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info and not record.exc_text:
            payload["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            payload["exception"] = record.exc_text

        return redact(json.dumps(payload, ensure_ascii=False, default=str))


def configure_logging(level="INFO", stream=None, force=True):
    """Install the structured JSON handler on the root logger.

    ``force=True`` replaces any handler previously installed by this module, so
    repeated calls (app startup, tests) do not duplicate lines.
    """
    root = logging.getLogger()

    if force:
        for handler in list(root.handlers):
            if getattr(handler, "_dealflow_handler", False):
                root.removeHandler(handler)

    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    handler._dealflow_handler = True

    root.addHandler(handler)
    root.setLevel(level)
    return root


def get_logger(name):
    """Return a logger whose records are redacted before reaching handlers."""
    logger = logging.getLogger(name)
    if not any(isinstance(f, RedactionFilter) for f in logger.filters):
        logger.addFilter(RedactionFilter())
    return logger
