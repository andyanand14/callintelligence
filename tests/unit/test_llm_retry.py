"""Shared structured-output retry loop and error classifier (REQ-LLM-06, P7, P11).

The LLM is a scripted fake built with `create_autospec(BaseChatModel)`; sleep is patched.
"""

import logging
from typing import Any
from unittest.mock import MagicMock, create_autospec

import anthropic
import httpx
import pytest
from langchain_core.exceptions import (
    ContextOverflowError,
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelInvalidRequestError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelTimeoutError,
    OutputParserException,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ValidationError

from src.utils.config import load_config
from src.utils.llm_factory import (
    EXHAUSTED,
    RATE_LIMITED,
    LLMCallError,
    _is_rate_limit,
    _is_retryable,
    invoke_structured,
    structured_runnable,
)


class Out(BaseModel):
    score: int
    label: str


class FakeCallError(LLMCallError):
    """Stands in for SummarizationError / QAScoringError."""


class StatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__("provider said no")
        self.status_code = status


class CodeError(Exception):
    def __init__(self, code: object) -> None:
        super().__init__("provider said no")
        self.code = code


class APITimeoutError(Exception):  # same class name as the OpenAI SDK's
    pass


GOOD = Out(score=4, label="ok")
MESSAGES = [HumanMessage(content="rate this call")]


def ok(parsed: Out | None = GOOD, **raw_kwargs: Any) -> dict[str, Any]:
    return {"raw": AIMessage(content="", **raw_kwargs), "parsed": parsed, "parsing_error": None}


def scripted(*outcomes: object) -> tuple[Any, MagicMock]:
    """A fake chat model whose structured runnable replays `outcomes` (exceptions raise)."""
    llm = create_autospec(BaseChatModel, instance=True)
    runnable = create_autospec(Runnable, instance=True)
    runnable.invoke.side_effect = list(outcomes)
    llm.with_structured_output.return_value = runnable
    return llm, runnable


def run(llm: Any, **kwargs: Any) -> tuple[Out, dict[str, Any]]:
    kwargs.setdefault("max_retries", 3)
    return invoke_structured(llm, Out, MESSAGES, error_cls=FakeCallError, **kwargs)


def test_structured_output_uses_json_schema_for_anthropic() -> None:
    """Claude 5.x rejects forced tool calls, so Anthropic uses native structured output."""
    from langchain_anthropic import ChatAnthropic

    llm = create_autospec(ChatAnthropic, instance=True)
    runnable = create_autospec(Runnable, instance=True)
    runnable.invoke.return_value = {"parsed": Out(score=1, label="ok"), "raw": AIMessage("")}
    llm.with_structured_output.return_value = runnable
    run(llm)
    assert llm.with_structured_output.call_args.kwargs["method"] == "json_schema"


def test_structured_output_default_method_for_other_providers() -> None:
    llm, runnable = scripted({"parsed": Out(score=1, label="ok"), "raw": AIMessage("")})
    run(llm)
    assert "method" not in llm.with_structured_output.call_args.kwargs


def test_structured_runnable_helper_matches() -> None:
    from langchain_anthropic import ChatAnthropic

    llm = create_autospec(ChatAnthropic, instance=True)
    structured_runnable(llm, Out)
    assert llm.with_structured_output.call_args.kwargs == {"method": "json_schema"}


def validation_error() -> ValidationError:
    try:
        Out.model_validate({"score": "SSN 123-45-6789", "label": "ok"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


# --- classifier --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        ModelRateLimitError("x"),
        ModelTimeoutError("x"),
        ModelConnectionError("x"),
        ModelAPIError("x"),
        StatusError(429),
        StatusError(500),
        StatusError(503),
        CodeError(503),
        TimeoutError(),
        APITimeoutError(),
        OutputParserException("bad"),
        validation_error(),
    ],
)
def test_retryable(exc: Exception) -> None:
    assert _is_retryable(exc) is True


@pytest.mark.parametrize(
    "exc",
    [
        ModelAuthenticationError("x"),
        ModelPermissionDeniedError("x"),
        ModelInvalidRequestError("x"),
        ModelNotFoundError("x"),
        ContextOverflowError("x"),
        StatusError(401),
        StatusError(403),
        StatusError(400),
        StatusError(404),
        CodeError("invalid_api_key"),
        Exception("unclassified"),
        KeyError("bug"),
    ],
)
def test_not_retryable(exc: Exception) -> None:
    assert _is_retryable(exc) is False


def _anthropic_status(cls: type[anthropic.APIStatusError], status: int) -> Exception:
    """A real Anthropic SDK status error, built offline from a synthetic httpx response."""
    request = httpx.Request("POST", "https://anthropic.invalid/v1/messages")
    response = httpx.Response(status, request=request)
    return cls("provider said no", response=response, body=None)


def _anthropic_timeout() -> Exception:
    return anthropic.APITimeoutError(request=httpx.Request("POST", "https://anthropic.invalid"))


@pytest.mark.parametrize(
    "exc",
    [
        _anthropic_status(anthropic.RateLimitError, 429),
        _anthropic_status(anthropic.InternalServerError, 500),
        _anthropic_status(anthropic.InternalServerError, 503),
        _anthropic_status(anthropic.InternalServerError, 529),  # overloaded
        _anthropic_timeout(),
        anthropic.APIConnectionError(request=httpx.Request("POST", "https://anthropic.invalid")),
    ],
)
def test_anthropic_errors_retryable(exc: Exception) -> None:
    assert _is_retryable(exc) is True


@pytest.mark.parametrize(
    "exc",
    [
        _anthropic_status(anthropic.AuthenticationError, 401),
        _anthropic_status(anthropic.PermissionDeniedError, 403),
        _anthropic_status(anthropic.BadRequestError, 400),
        _anthropic_status(anthropic.NotFoundError, 404),
    ],
)
def test_anthropic_errors_not_retryable(exc: Exception) -> None:
    assert _is_retryable(exc) is False


def test_anthropic_429_is_rate_limit_and_others_are_not() -> None:
    assert _is_rate_limit(_anthropic_status(anthropic.RateLimitError, 429))
    assert not _is_rate_limit(_anthropic_status(anthropic.InternalServerError, 529))
    assert not _is_rate_limit(_anthropic_status(anthropic.AuthenticationError, 401))


def test_anthropic_401_fails_fast_without_sleeping(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(_anthropic_status(anthropic.AuthenticationError, 401), ok())
    with pytest.raises(FakeCallError):
        run(llm)
    assert runnable.invoke.call_count == 1
    assert sleep_calls == []


def test_anthropic_529_then_success(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(_anthropic_status(anthropic.InternalServerError, 529), ok())
    parsed, meta = run(llm)
    assert parsed == GOOD and meta["attempts"] == 2
    assert sleep_calls == [1]


def test_anthropic_repeated_429_says_rate_limited(sleep_calls: list[float]) -> None:
    llm, _ = scripted(*[_anthropic_status(anthropic.RateLimitError, 429)] * 4)
    with pytest.raises(FakeCallError) as info:
        run(llm)
    assert str(info.value) == RATE_LIMITED
    assert info.value.rate_limited is True


def test_rate_limit_family() -> None:
    assert _is_rate_limit(ModelRateLimitError("x"))
    assert _is_rate_limit(StatusError(429))
    assert not _is_rate_limit(StatusError(503))
    assert not _is_rate_limit(ModelTimeoutError("x"))


# --- retry branches ----------------------------------------------------------------------------


def test_success_first_try_makes_one_call(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(ok())
    parsed, meta = run(llm)
    assert parsed == GOOD
    assert runnable.invoke.call_count == 1
    assert meta["attempts"] == 1
    assert sleep_calls == []
    llm.with_structured_output.assert_called_once_with(Out, include_raw=True)


def test_429_then_success(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(ModelRateLimitError("slow down"), ok())
    parsed, meta = run(llm)
    assert parsed == GOOD
    assert runnable.invoke.call_count == 2
    assert sleep_calls == [1]
    assert meta["attempts"] == 2


def test_5xx_three_times_then_success(sleep_calls: list[float]) -> None:
    llm, _ = scripted(StatusError(500), StatusError(502), ModelAPIError("x"), ok())
    parsed, meta = run(llm)
    assert parsed == GOOD
    assert sleep_calls == [1, 2, 4]
    assert meta["attempts"] == 4


def test_timeout_retried(sleep_calls: list[float]) -> None:
    llm, _ = scripted(ModelTimeoutError("t"), ok())
    assert run(llm)[0] == GOOD
    assert sleep_calls == [1]


def test_connection_error_retried(sleep_calls: list[float]) -> None:
    llm, _ = scripted(ModelConnectionError("c"), ok())
    assert run(llm)[0] == GOOD
    assert sleep_calls == [1]


def test_output_parser_exception_retried(sleep_calls: list[float]) -> None:
    llm, _ = scripted(OutputParserException("bad json"), ok())
    assert run(llm)[0] == GOOD
    assert sleep_calls == [1]


def test_parsing_error_in_result_retried(sleep_calls: list[float]) -> None:
    bad = {
        "raw": AIMessage(content=""),
        "parsed": None,
        "parsing_error": OutputParserException("x"),
    }
    llm, _ = scripted(bad, ok())
    assert run(llm)[0] == GOOD
    assert sleep_calls == [1]


def test_none_parse_retried(sleep_calls: list[float]) -> None:
    llm, _ = scripted(ok(parsed=None), ok())
    assert run(llm)[0] == GOOD
    assert sleep_calls == [1]


def test_validation_error_feeds_field_not_input(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(validation_error(), ok())
    run(llm)
    first, second = (c.args[0] for c in runnable.invoke.call_args_list)
    assert first == MESSAGES
    assert len(second) == len(MESSAGES) + 1
    feedback = second[-1]
    assert isinstance(feedback, HumanMessage)
    assert "score" in feedback.content
    assert "123-45-6789" not in feedback.content  # P11: rejected input never echoed
    assert "123-45-6789" not in "".join(m.content for m in second)


def test_repeated_validation_errors_keep_only_latest_feedback(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(validation_error(), validation_error(), ok())
    run(llm)
    third = runnable.invoke.call_args_list[2].args[0]
    assert len(third) == len(MESSAGES) + 1  # the prompt does not grow across retries
    assert third[: len(MESSAGES)] == MESSAGES


def test_validation_error_as_parsing_error_cause(sleep_calls: list[float]) -> None:
    wrapped = OutputParserException("wrapper")
    wrapped.__cause__ = validation_error()
    bad = {"raw": AIMessage(content=""), "parsed": None, "parsing_error": wrapped}
    llm, runnable = scripted(bad, ok())
    run(llm)
    assert "score" in runnable.invoke.call_args_list[1].args[0][-1].content


def test_backoff_caps_at_10(sleep_calls: list[float]) -> None:
    llm, _ = scripted(*[StatusError(503)] * 6)
    with pytest.raises(FakeCallError):
        run(llm, max_retries=5)
    assert sleep_calls == [1, 2, 4, 8, 10]


def test_explicit_sleep_used() -> None:
    waits: list[float] = []
    llm, _ = scripted(StatusError(503), ok())
    run(llm, sleep=waits.append)
    assert waits == [1]


# --- fail fast ---------------------------------------------------------------------------------


def test_auth_401_fails_fast(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(ModelAuthenticationError("key sk-secret-999"), ok())
    with pytest.raises(FakeCallError) as info:
        run(llm)
    assert runnable.invoke.call_count == 1
    assert sleep_calls == []
    assert "sk-secret-999" not in str(info.value)
    assert info.value.attempts == 1 and info.value.rate_limited is False


def test_bad_request_400_fails_fast(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(StatusError(400), ok())
    with pytest.raises(FakeCallError):
        run(llm)
    assert runnable.invoke.call_count == 1
    assert sleep_calls == []


def test_unclassified_exception_fails_fast(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(Exception("who knows"), ok())
    with pytest.raises(FakeCallError):
        run(llm)
    assert runnable.invoke.call_count == 1
    assert sleep_calls == []


# --- exhaustion --------------------------------------------------------------------------------


def test_exhausted_raises_error_cls_after_1_plus_n_calls(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(*[StatusError(503)] * 10)
    with pytest.raises(FakeCallError) as info:
        run(llm, max_retries=3)
    assert runnable.invoke.call_count == 4
    assert str(info.value) == EXHAUSTED
    assert info.value.rate_limited is False
    assert info.value.attempts == 4
    assert sleep_calls == [1, 2, 4]


def test_mf_5_three_attempts_then_error() -> None:
    """Maps the course self-check ("three attempts, then the node's error") onto REQ-LLM-06.

    Spec reading: with a retryable failure and two retries allowed, the model is called three
    times in total and then the agent's error class is raised. A bare `Exception` is not
    retryable, so it is covered by the fail-fast test instead.
    """
    llm, runnable = scripted(*[ModelTimeoutError("t")] * 5)
    with pytest.raises(FakeCallError):
        run(llm, max_retries=2)
    assert runnable.invoke.call_count == 3


def test_max_retries_from_config_default() -> None:
    retries = load_config({}, dotenv=False).max_retries_per_node
    llm, runnable = scripted(*[ModelTimeoutError("t")] * 10)
    with pytest.raises(FakeCallError):
        run(llm, max_retries=retries)
    assert retries == 3
    assert runnable.invoke.call_count == 4


def test_repeated_429_says_rate_limited() -> None:
    llm, _ = scripted(*[ModelRateLimitError("x")] * 4)
    with pytest.raises(FakeCallError) as info:
        run(llm)
    assert str(info.value) == RATE_LIMITED
    assert info.value.rate_limited is True
    assert "rate limit" in RATE_LIMITED.lower()


def test_last_failure_decides_rate_limited() -> None:
    llm, _ = scripted(ModelRateLimitError("x"), StatusError(503))
    with pytest.raises(FakeCallError) as info:
        run(llm, max_retries=1)
    assert str(info.value) == EXHAUSTED
    llm, _ = scripted(StatusError(503), StatusError(429))
    with pytest.raises(FakeCallError) as info:
        run(llm, max_retries=1)
    assert info.value.rate_limited is True


def test_zero_retries_makes_one_call(sleep_calls: list[float]) -> None:
    llm, runnable = scripted(StatusError(503))
    with pytest.raises(FakeCallError):
        run(llm, max_retries=0)
    assert runnable.invoke.call_count == 1
    assert sleep_calls == []


# --- hooks, meta, logging ----------------------------------------------------------------------


def test_on_retry_called_once_per_retry() -> None:
    seen: list[tuple[int, str]] = []
    llm, _ = scripted(ModelRateLimitError("x"), ModelTimeoutError("t"), ok())
    run(llm, on_retry=lambda attempt, name: seen.append((attempt, name)))
    assert seen == [(1, "ModelRateLimitError"), (2, "ModelTimeoutError")]


def test_on_retry_not_called_on_fail_fast_or_final_failure() -> None:
    seen: list[int] = []
    llm, _ = scripted(StatusError(503), StatusError(503))
    with pytest.raises(FakeCallError):
        run(llm, max_retries=1, on_retry=lambda attempt, name: seen.append(attempt))
    assert seen == [1]  # one retry happened; the last failure is not a retry


def test_meta_has_tokens_and_latency() -> None:
    usage = {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}
    llm, _ = scripted(ok(usage_metadata=usage))
    _, meta = run(llm)
    assert (meta["input_tokens"], meta["output_tokens"]) == (11, 7)
    assert meta["latency_s"] >= 0


def test_meta_tokens_none_without_usage() -> None:
    llm, _ = scripted(ok())
    _, meta = run(llm)
    assert meta["input_tokens"] is None and meta["output_tokens"] is None


def test_retry_log_has_class_names_only(caplog: pytest.LogCaptureFixture) -> None:
    secret = "CUSTOMER SAID: my card is 4111 1111 1111 1111"
    llm, _ = scripted(ModelTimeoutError(secret), ok())
    with caplog.at_level(logging.DEBUG):
        run(llm)
    assert "llm_retry run_id=- attempt=1 error=ModelTimeoutError wait=1s" in caplog.text
    # Full planted values, not a bare "4111": short substrings collide with timings and ids (#49).
    assert "4111 1111 1111 1111" not in caplog.text and "CUSTOMER SAID" not in caplog.text


def test_raised_message_never_contains_provider_text() -> None:
    secret = "CUSTOMER SAID: my ssn is 123-45-6789"
    llm, _ = scripted(*[StatusError(503)] * 4)
    llm2, _ = scripted(ModelInvalidRequestError(secret))
    with pytest.raises(FakeCallError) as exhausted:
        run(llm)
    with pytest.raises(FakeCallError) as fast:
        run(llm2)
    assert "123-45-6789" not in str(fast.value)
    assert fast.value.__cause__ is None and fast.value.__suppress_context__
    assert str(exhausted.value) == EXHAUSTED


def test_retry_log_carries_the_run_id(caplog: pytest.LogCaptureFixture) -> None:
    """REQ-OBS-04 (M6 gate): the retry line correlates with the run's other lines."""
    llm, _ = scripted(ModelTimeoutError("x"), ok())
    with caplog.at_level(logging.WARNING):
        run(llm, run_id="a1b2c3d4e5f6")
    assert "llm_retry run_id=a1b2c3d4e5f6 attempt=1 error=ModelTimeoutError wait=1s" in caplog.text


def test_retry_log_without_a_run_id_uses_a_dash(caplog: pytest.LogCaptureFixture) -> None:
    llm, _ = scripted(ModelTimeoutError("x"), ok())
    with caplog.at_level(logging.WARNING):
        run(llm)
    assert "llm_retry run_id=- attempt=1" in caplog.text
