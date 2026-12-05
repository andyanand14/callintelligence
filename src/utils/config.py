"""All configuration, loaded once from env vars (SPEC §11, P9).

``load_config()`` is the only place in ``src/`` that reads the environment or the dotenv file.
It fails fast with ``ConfigError``. Error messages name the variable and the allowed values but
never echo a value, so a mistyped secret cannot leak (P11).
"""

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
# Resolved from the module file, never from the cwd.
DOTENV_PATH = _ROOT / ".env"
DEFAULT_PROGRESS_FILE = _ROOT / "docs" / "progress" / "progress.json"

DEFAULT_DB_PATH = "data/calls.db"
SPACE_DB_PATH = "/tmp/calls.db"  # ephemeral Space disk (SPEC §11)

# 2026-11-28 ADR-018: gemini-2.5-flash retires 2026-12-01; llama-3.3-70b-versatile retired on Groq
# 2026-08-16. New defaults below; confirm with `make check-models`.
GEMINI_MODEL_DEFAULT = "gemini-3.5-flash-lite"
GROQ_MODEL_DEFAULT = "openai/gpt-oss-120b"
# 2026-11-29 ADR-019: Anthropic is paid only; Haiku is its cheapest tier. Confirm with
# `make check-models`.
ANTHROPIC_MODEL_DEFAULT = "claude-haiku-5-5"

_BYTES_PER_MB = 1_048_576
_MAX_FILE_SIZE_MB_LIMIT = 50
_TRUE = frozenset({"true", "1", "yes"})
_FALSE = frozenset({"false", "0", "no"})

_PROVIDERS = ("openai", "gemini", "groq", "anthropic", "mock")
_WHISPER_SIZES = ("tiny", "base", "small", "large-v3")
_WHISPER_DEVICES = ("auto", "cpu", "cuda")
_APP_ENVS = ("local", "docker", "space")
MIN_SPACE_SALT_LENGTH = 32  # a Space salt is generated (e.g. 64 hex characters), not typed


class ConfigError(ValueError):
    """An env var is invalid. The message names the variable, never its value."""


def _raw(env: Mapping[str, str], name: str) -> str | None:
    """Stripped value, or None when unset or blank."""
    value = env.get(name)
    if value is None or not value.strip():
        return None
    return value.strip()


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    return _raw(env, name) or default


def _optional(env: Mapping[str, str], name: str) -> str | None:
    return _raw(env, name)


def _choice(env: Mapping[str, str], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = _raw(env, name)
    if value is None:
        return default
    if value not in allowed:
        raise ConfigError(f"{name} must be one of: {', '.join(allowed)}")
    return value


def _int(env: Mapping[str, str], name: str, default: int, *, minimum: int = 1) -> int:
    value = _raw(env, name)
    if value is None:
        return default
    try:
        number = int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer >= {minimum}") from None
    if number < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}")
    return number


def _float(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    low: float,
    high: float,
    low_open: bool = False,
) -> float:
    value = _raw(env, name)
    if value is None:
        return default
    message = f"{name} must be a number {'>' if low_open else '>='} {low:g} and <= {high:g}"
    try:
        number = float(value)
    except ValueError:
        raise ConfigError(message) from None
    above_low = number > low if low_open else number >= low
    if not (above_low and number <= high):  # also rejects NaN
        raise ConfigError(message)
    return number


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = _raw(env, name)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name} must be one of: true, false, 1, 0, yes, no")


def _file_size_mb(env: Mapping[str, str]) -> int:
    number = _int(env, "MAX_FILE_SIZE_MB", _MAX_FILE_SIZE_MB_LIMIT)
    if number > _MAX_FILE_SIZE_MB_LIMIT:
        raise ConfigError(
            f"MAX_FILE_SIZE_MB must be an integer from 1 to {_MAX_FILE_SIZE_MB_LIMIT}"
        )
    return number


def _session_salt(env: Mapping[str, str], app_env: str) -> str | None:
    """The salt for session ids; required on a Space (SPEC §11). The message never shows it."""
    salt = _optional(env, "SESSION_ID_SALT")
    if app_env == "space" and salt is None:
        raise ConfigError("SESSION_ID_SALT is required when APP_ENV=space")
    if app_env == "space" and salt is not None and len(salt) < MIN_SPACE_SALT_LENGTH:
        raise ConfigError(
            f"SESSION_ID_SALT must be at least {MIN_SPACE_SALT_LENGTH} characters "
            "when APP_ENV=space"
        )
    return salt


def _app_env(env: Mapping[str, str]) -> str:
    """Explicit APP_ENV wins; otherwise `space` when Hugging Face sets SPACE_ID."""
    default = "space" if _raw(env, "SPACE_ID") else "local"
    return _choice(env, "APP_ENV", _APP_ENVS, default)


@dataclass(frozen=True)
class Config:
    """Every SPEC §11 setting. Secrets are hidden from ``repr``."""

    llm_provider: str
    openai_api_key: str | None = field(repr=False)
    google_api_key: str | None = field(repr=False)
    groq_api_key: str | None = field(repr=False)
    anthropic_api_key: str | None = field(repr=False)
    openai_model: str
    gemini_model: str
    groq_model: str
    anthropic_model: str
    llm_timeout_seconds: int
    max_retries_per_node: int
    llm_temperature: float
    llm_max_tokens: int
    llm_max_transcript_chars: int
    whisper_model_size: str
    whisper_device: str
    whisper_beam_size: int
    long_segment_seconds: float
    confidence_threshold: float
    low_confidence_halt_ratio: float
    db_path: Path
    db_encryption_key: str | None = field(repr=False)
    temp_file_max: int
    temp_file_grace_seconds: int
    daily_call_cap: int
    langchain_tracing_v2: bool
    langchain_api_key: str | None = field(repr=False)
    langchain_project: str
    langsmith_ui_url: str
    show_progress_tab: bool
    hf_space_id: str | None
    session_id_salt: str | None = field(repr=False)
    app_env: str
    max_file_size_mb: int
    rate_limit_per_min: int
    rate_limit_global_per_min: int
    gradio_cache_clean_seconds: int
    app_version: str | None
    git_sha: str | None
    progress_file: Path

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * _BYTES_PER_MB


def _merged_env(env: Mapping[str, str] | None, use_dotenv: bool) -> Mapping[str, str]:
    """Real env (or the given mapping) over dotenv values; the real env always wins."""
    real: Mapping[str, str] = os.environ if env is None else env
    if not use_dotenv:
        return real
    from_file = {k: v for k, v in dotenv_values(DOTENV_PATH).items() if v is not None}
    return {**from_file, **real}


def load_config(env: Mapping[str, str] | None = None, *, dotenv: bool = True) -> Config:
    """Build a validated ``Config``. Raises ``ConfigError`` on the first invalid value."""
    e = _merged_env(env, dotenv)
    app_env = _app_env(e)
    config = Config(
        llm_provider=_choice(e, "LLM_PROVIDER", _PROVIDERS, "gemini"),
        openai_api_key=_optional(e, "OPENAI_API_KEY"),
        google_api_key=_optional(e, "GOOGLE_API_KEY"),
        groq_api_key=_optional(e, "GROQ_API_KEY"),
        anthropic_api_key=_optional(e, "ANTHROPIC_API_KEY"),
        openai_model=_text(e, "OPENAI_MODEL", "gpt-4o"),
        gemini_model=_text(e, "GEMINI_MODEL", GEMINI_MODEL_DEFAULT),
        groq_model=_text(e, "GROQ_MODEL", GROQ_MODEL_DEFAULT),
        anthropic_model=_text(e, "ANTHROPIC_MODEL", ANTHROPIC_MODEL_DEFAULT),
        llm_timeout_seconds=_int(e, "LLM_TIMEOUT_SECONDS", 60),
        max_retries_per_node=_int(e, "MAX_RETRIES_PER_NODE", 3, minimum=0),
        llm_temperature=_float(e, "LLM_TEMPERATURE", 0.0, low=0.0, high=2.0),
        llm_max_tokens=_int(e, "LLM_MAX_TOKENS", 2048),
        llm_max_transcript_chars=_int(e, "LLM_MAX_TRANSCRIPT_CHARS", 60000),
        whisper_model_size=_choice(e, "WHISPER_MODEL_SIZE", _WHISPER_SIZES, "tiny"),
        whisper_device=_choice(e, "WHISPER_DEVICE", _WHISPER_DEVICES, "auto"),
        whisper_beam_size=_int(e, "WHISPER_BEAM_SIZE", 1),
        long_segment_seconds=_float(
            e, "LONG_SEGMENT_SECONDS", 4.0, low=0.0, high=float("inf"), low_open=True
        ),
        confidence_threshold=_float(e, "CONFIDENCE_THRESHOLD", 0.6, low=0.0, high=1.0),
        low_confidence_halt_ratio=_float(e, "LOW_CONFIDENCE_HALT_RATIO", 0.5, low=0.0, high=1.0),
        db_path=Path(_text(e, "DB_PATH", SPACE_DB_PATH if app_env == "space" else DEFAULT_DB_PATH)),
        db_encryption_key=_optional(e, "DB_ENCRYPTION_KEY"),
        temp_file_max=_int(e, "TEMP_FILE_MAX", 50),
        temp_file_grace_seconds=_int(e, "TEMP_FILE_GRACE_SECONDS", 600, minimum=0),
        daily_call_cap=_int(e, "DAILY_CALL_CAP", 100),
        langchain_tracing_v2=_bool(e, "LANGCHAIN_TRACING_V2", False),
        langchain_api_key=_optional(e, "LANGCHAIN_API_KEY"),
        langchain_project=_text(e, "LANGCHAIN_PROJECT", "callintelligence"),
        langsmith_ui_url=_text(e, "LANGSMITH_UI_URL", "https://smith.langchain.com"),
        show_progress_tab=_bool(e, "SHOW_PROGRESS_TAB", False),
        hf_space_id=_optional(e, "HF_SPACE_ID"),
        session_id_salt=_session_salt(e, app_env),
        app_env=app_env,
        max_file_size_mb=_file_size_mb(e),
        rate_limit_per_min=_int(e, "RATE_LIMIT_PER_MIN", 10),
        rate_limit_global_per_min=_int(e, "RATE_LIMIT_GLOBAL_PER_MIN", 30),
        gradio_cache_clean_seconds=_int(e, "GRADIO_CACHE_CLEAN_SECONDS", 3600),
        app_version=_optional(e, "APP_VERSION"),
        git_sha=_optional(e, "GIT_SHA"),
        progress_file=Path(_text(e, "PROGRESS_FILE", str(DEFAULT_PROGRESS_FILE))),
    )
    logger.info("config loaded (app_env=%s, llm_provider=%s)", config.app_env, config.llm_provider)
    return config
