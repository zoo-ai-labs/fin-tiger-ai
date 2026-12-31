"""Language selection shared by the HTTP API and the database-free question catalog."""

import os
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values

Locale = Literal["en", "zh"]
active_locale: ContextVar[Locale | None] = ContextVar("response_locale", default=None)
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


@lru_cache(maxsize=4)
def _file_locale(path: Path):
    return dotenv_values(path).get("AGENT_QUESTION_LOCALE", "en")


def configured_locale(locale: str | None = None, *, env_file: Path = ENV_FILE) -> Locale:
    """Use explicit settings first, then the process environment, then the agent's .env."""
    if locale is None:
        locale = os.getenv("AGENT_QUESTION_LOCALE")
    if locale is None:
        locale = _file_locale(env_file)
    if locale not in ("en", "zh"):
        raise ValueError("AGENT_QUESTION_LOCALE must be en or zh")
    return locale


def request_locale(header: str | None, default: Locale) -> Locale:
    """Use supported language preferences only. Never change a process-wide default."""
    best, weight = default, 0.0
    for entry in (header or "").lower().split(","):
        tag, _, params = entry.partition(";")
        lang = tag.strip().split("-")[0]
        if lang not in ("en", "zh"):
            continue
        try:
            priority = float(params.strip().removeprefix("q=")) if params else 1.0
        except ValueError:
            continue
        if weight < priority <= 1.0:
            best, weight = lang, priority
    return best
