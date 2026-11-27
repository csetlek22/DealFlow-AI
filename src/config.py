"""Configuration and LLM provider factory for DealFlow AI.

Centralizes environment loading and the chat-model provider so the rest of the
application does not depend on a specific provider. DeepSeek is the sole
runtime LLM provider, accessed through its OpenAI-compatible API via
``langchain-openai``.

The factory reads configuration from the environment at call time so tests can
exercise missing-key and override paths deterministically.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

load_dotenv(ENV_FILE)

DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


def get_chat_model() -> ChatOpenAI:
    """Return the configured DeepSeek chat model.

    Raises ``ConfigError`` if ``DEEPSEEK_API_KEY`` is not set. Honors the
    optional ``DEEPSEEK_BASE_URL`` and ``DEEPSEEK_MODEL`` overrides.
    """
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise ConfigError(
            "DEEPSEEK_API_KEY is missing. Set it in .env or the environment."
        )

    model = os.getenv("DEEPSEEK_MODEL", DEEPSEEK_DEFAULT_MODEL)
    base_url = os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL)

    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=base_url,
        temperature=0,
    )
