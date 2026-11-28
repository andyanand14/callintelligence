"""LLM provider factory and the one shared structured-output retry loop (SPEC §6, REQ-LLM-05/06).

- ``get_llm`` builds a chat client for openai, gemini or groq. Every client gets
  ``max_retries=0`` so ``invoke_structured`` is the only retry layer (P7).
- ``_is_retryable`` / ``_is_rate_limit`` classify provider errors.
- ``invoke_structured`` retries with ``min(2**attempt, 10)`` s backoff on retryable errors only.

P11: errors raised to callers use fixed messages. Provider exception text can echo the prompt
(and so the transcript), so it is never copied into a message or a log line; logs carry class
names only. Keys are never logged and error messages name the env var only.
"""

import logging
import time
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
    OutputParserException,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from pydantic import BaseModel, ValidationError

from src.utils.config import Config, load_config

logger = logging.getLogger(__name__)

RATE_LIMITED = "The LLM provider is rate limiting requests. Please try again in a minute."
EXHAUSTED = "The LLM did not return a usable result after several attempts. Please try again."
_NON_RETRYABLE = "The LLM request failed and cannot be retried ({name})."
_BACKOFF_CAP_S = 10
# SDK exception class names (matched on the MRO) so we need not import openai / httpx.
_TRANSIENT_NAMES = frozenset(
    {"APITimeoutError", "APIConnectionError", "TimeoutException", "ConnectError", "ReadError"}
)
_RETRYABLE_TYPES = (
    ModelRateLimitError,
    ModelTimeoutError,
    ModelConnectionError,
    ModelAPIError,
    TimeoutError,
    OutputParserException,
    ValidationError,
)
# provider -> (Config key attr, env var name, Config model attr)
_PROVIDERS = {
    "openai": ("openai_api_key", "OPENAI_API_KEY", "openai_model"),
    "gemini": ("google_api_key", "GOOGLE_API_KEY", "gemini_model"),
    "groq": ("groq_api_key", "GROQ_API_KEY", "groq_model"),
}


class LLMConfigError(Exception):
    """A provider cannot be built (for example a missing key). Names the env var, never a value."""


class LLMCallError(Exception):
    """Base for agent-level LLM failures. ``rate_limited`` and ``attempts`` are set by the loop."""

    rate_limited: bool = False
    attempts: int = 0


class _EmptyStructuredOutput(Exception):
    """The model returned no parsed object."""


def get_llm(
    provider: str | None = None,
    model: str | None = None,
    timeout: int | None = None,
    fixture_key: str | None = None,
    *,
    config: Config | None = None,
) -> BaseChatModel:
    """Build a chat client. ``fixture_key`` is for the mock provider only and ignored here."""
    cfg = config or load_config()
    name = provider or cfg.llm_provider
    if name == "mock":
        raise NotImplementedError("The mock provider is added in M4 S2")
    if name not in _PROVIDERS:
        raise ValueError(f"Unknown LLM provider: {name!r}. Use openai, gemini, groq or mock")
    key_attr, key_var, model_attr = _PROVIDERS[name]
    api_key = getattr(cfg, key_attr)
    if not api_key:
        raise LLMConfigError(f"{key_var} is not set")
    model_name = model or getattr(cfg, model_attr)
    seconds = cfg.llm_timeout_seconds if timeout is None else timeout
    common: dict[str, Any] = {
        "model": model_name,
        "api_key": api_key,
        "timeout": seconds,
        "temperature": cfg.llm_temperature,
        "max_retries": 0,  # P7: invoke_structured is the only retry layer
    }
    logger.info("llm client provider=%s model=%s", name, model_name)
    if name == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(**common, max_tokens=cfg.llm_max_tokens)
    if name == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(**common, max_output_tokens=cfg.llm_max_tokens)
    from langchain_groq import ChatGroq

    return ChatGroq(**common, max_tokens=cfg.llm_max_tokens)


def _status(exc: BaseException) -> int | None:
    """HTTP status carried by an SDK exception (``status_code`` or an int ``code``)."""
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _is_rate_limit(exc: BaseException) -> bool:
    """True for the 429 family."""
    return isinstance(exc, ModelRateLimitError) or _status(exc) == 429


def _is_retryable(exc: BaseException) -> bool:
    """429, 5xx, timeout, connection errors and invalid structured output retry. Auth (401/403),
    400, 404, context overflow and anything unclassified fail fast."""
    if isinstance(exc, (*_RETRYABLE_TYPES, _EmptyStructuredOutput)):
        return True
    if _TRANSIENT_NAMES & {cls.__name__ for cls in type(exc).__mro__}:
        return True
    status = _status(exc)
    return status is not None and (status == 429 or status >= 500)


def _validation_error(exc: BaseException) -> ValidationError | None:
    for candidate in (exc, exc.__cause__):
        if isinstance(candidate, ValidationError):
            return candidate
    return None


def _feedback(error: ValidationError) -> HumanMessage:
    """Field locations and messages only: the rejected input is never echoed (P11)."""
    lines = [
        f"- {'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return HumanMessage(
        content="Your previous answer failed validation. Fix these fields and answer again:\n"
        + "\n".join(lines)
    )


def _unwrap(result: dict[str, Any]) -> BaseModel:
    """Parsed object from an ``include_raw=True`` result, or raise the failure."""
    if result.get("parsing_error") is not None:
        raise result["parsing_error"]
    parsed = result.get("parsed")
    if parsed is None:
        raise _EmptyStructuredOutput
    return parsed


def invoke_structured(
    llm: BaseChatModel,
    schema: type[BaseModel],
    messages: Sequence[BaseMessage],
    *,
    max_retries: int,
    error_cls: type[LLMCallError],
    on_retry: Callable[[int, str], None] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[BaseModel, dict[str, Any]]:
    """Call ``llm.with_structured_output(schema)`` with up to ``max_retries`` retries (P7).

    Returns ``(parsed, meta)``. Raises ``error_cls`` with a fixed message: immediately for a
    non-retryable error, or once the retries are used up. ``sleep`` defaults to ``time.sleep``,
    looked up at call time.
    """
    runnable = llm.with_structured_output(schema, include_raw=True)
    pause = sleep or time.sleep
    base = list(messages)
    convo = base
    started = time.perf_counter()
    rate_limited = False
    attempt = 0
    while True:  # runs at most max_retries + 1 times: the last failure breaks out below
        try:
            result = runnable.invoke(convo)
            parsed = _unwrap(result)
        except Exception as exc:
            if not _is_retryable(exc):
                raise _failure(
                    error_cls, _NON_RETRYABLE.format(name=type(exc).__name__), attempt + 1
                ) from None
            rate_limited = _is_rate_limit(exc)
            if attempt == max_retries:
                break
            wait = min(2**attempt, _BACKOFF_CAP_S)
            if on_retry is not None:
                on_retry(attempt + 1, type(exc).__name__)
            logger.warning(
                "llm_retry attempt=%d error=%s wait=%ds", attempt + 1, type(exc).__name__, wait
            )
            if (invalid := _validation_error(exc)) is not None:
                convo = [*base, _feedback(invalid)]  # latest feedback only; prompt never grows
            pause(wait)
            attempt += 1
            continue
        usage = getattr(result.get("raw"), "usage_metadata", None) or {}
        meta = {
            "attempts": attempt + 1,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "latency_s": time.perf_counter() - started,
        }
        return parsed, meta
    raise _failure(
        error_cls, RATE_LIMITED if rate_limited else EXHAUSTED, max_retries + 1, rate_limited
    ) from None


def _failure(
    error_cls: type[LLMCallError], message: str, attempts: int, rate_limited: bool = False
) -> LLMCallError:
    error = error_cls(message)
    error.attempts = attempts
    error.rate_limited = rate_limited
    return error
