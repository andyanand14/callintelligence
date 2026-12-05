"""summarize_and_qa_step: P1/P2 guards, audit rows, error isolation (M4 S5; P1, P6, P7, P11).

LLMs are the S2 mock (via the `llm_factory` fixture) or scripted fakes built with
`create_autospec(BaseChatModel)`; sleep is patched by conftest.
"""

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from langchain_core.exceptions import ModelAuthenticationError, ModelRateLimitError
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable
from sqlalchemy import Engine, select

import src.agents.summarization as summ
from src.agents.qa_scoring import QALLMOutput
from src.agents.summarization import (
    GENERIC_ANALYSIS_ERROR,
    NOT_REDACTED_ERROR,
    SummaryLLMOutput,
    summarize_and_qa_step,
)
from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.graph.state import (
    AudioProperties,
    IntakeResult,
    PIIScanResult,
    PipelineState,
    QAScoreResult,
    SummaryResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from src.security.audit import AuditLogger
from src.utils.config import Config, load_config
from src.utils.llm_factory import RATE_LIMITED, LLMConfigError
from tests.conftest import RecordingFactory
from tests.helpers import MOCK_FIXTURES

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = json.loads((MOCK_FIXTURES / "01_normal.json").read_text(encoding="utf-8"))
CALL_ID = "6f1c2b9e-5d3a-4c8e-9b7a-1e2d3c4b5a69"
HASH = "ab" * 32
SECRET_TEXT = "my card is 4111 1111 1111 1111 SECRET-MESSAGE-TEXT"


def _cfg(**env: str) -> Config:
    return load_config({"LLM_PROVIDER": "mock", **env}, dotenv=False)


def _transcript() -> TranscriptionResult:
    segs = [
        TranscriptionSegment(
            start=float(i * 2),
            end=float(i * 2 + 1),
            speaker=who,
            text=text,
            confidence=0.9,
            low_confidence=False,
        )
        for i, (who, text) in enumerate(
            [("Agent", "Thanks for calling."), ("Customer", "I was charged twice.")]
        )
    ]
    return TranscriptionResult(
        call_id=CALL_ID,
        audio_hash=HASH,
        segments=segs,
        full_text=" ".join(s.text for s in segs),
        language="en",
        duration=10.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )


def _state(**over: Any) -> PipelineState:
    redacted = _transcript()
    base: PipelineState = {
        "intake": IntakeResult(
            call_id=CALL_ID,
            validation_passed=True,
            audio_path=None,
            audio_hash=HASH,
            properties=AudioProperties(
                duration_seconds=10.0, sample_rate=16000, channels=1, format="wav"
            ),
            pii_scan=PIIScanResult(pii_detected=False, fields=[]),
        ),
        "transcription": redacted,
        "redacted": True,
        "injection_matches": [],
    }
    return {**base, **over}  # type: ignore[typeddict-item]


def _rows(engine: Engine) -> list[AuditLogEntry]:
    with session_scope(engine) as session:
        rows = list(session.scalars(select(AuditLogEntry).order_by(AuditLogEntry.id)))
        session.expunge_all()
    return rows


def _actions(engine: Engine) -> list[str]:
    return [r.action for r in _rows(engine)]


def _ok(parsed: Any) -> dict[str, Any]:
    raw = AIMessage(
        content="", usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    )
    return {"raw": raw, "parsed": parsed, "parsing_error": None}


def _scripted(summary: list[object], qa: list[object]) -> tuple[Any, MagicMock, MagicMock]:
    """A fake chat model whose runnable depends on the schema it is asked for."""
    llm = create_autospec(BaseChatModel, instance=True)
    runnables = {
        SummaryLLMOutput.__name__: create_autospec(Runnable, instance=True),
        QALLMOutput.__name__: create_autospec(Runnable, instance=True),
    }
    runnables[SummaryLLMOutput.__name__].invoke.side_effect = summary
    runnables[QALLMOutput.__name__].invoke.side_effect = qa
    llm.with_structured_output.side_effect = lambda schema, **kw: runnables[schema.__name__]
    return llm, runnables[SummaryLLMOutput.__name__], runnables[QALLMOutput.__name__]


def _good_summary() -> dict[str, Any]:
    return _ok(SummaryLLMOutput.model_validate(FIXTURE["SummaryLLMOutput"]))


def _good_qa() -> dict[str, Any]:
    return _ok(QALLMOutput.model_validate(FIXTURE["QALLMOutput"]))


# --- happy path and short-circuits --------------------------------------------------------


def test_happy_path_mock_fixtures(db_engine: Engine, llm_factory: RecordingFactory) -> None:
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=llm_factory
    )
    assert not out.get("error")
    assert isinstance(out["summary"], SummaryResult)
    assert isinstance(out["qa_scores"], QAScoreResult)
    assert out["summary"].call_id == out["qa_scores"].call_id == CALL_ID
    assert llm_factory.calls == [{"fixture_key": HASH}]
    assert _actions(db_engine) == ["summary_completed", "qa_completed"]
    first, second = (json.loads(r.details) for r in _rows(db_engine))
    assert set(first) == {"action_items", "resolution"}
    assert set(second) == {"overall", "flags", "critical"}
    assert second["overall"] == out["qa_scores"].overall_score
    assert len(llm_factory.sent) == 2


def test_returns_unchanged_on_error(db_engine: Engine, llm_factory: RecordingFactory) -> None:
    state = _state(error="earlier failure")
    out = summarize_and_qa_step(state, config=_cfg(), db_engine=db_engine, llm_factory=llm_factory)
    assert out == state
    assert llm_factory.calls == []
    assert _rows(db_engine) == []


@pytest.mark.parametrize("missing", ["absent", "false"])
def test_refuses_without_redaction(
    db_engine: Engine, llm_factory: RecordingFactory, missing: str
) -> None:
    state = _state()
    if missing == "absent":
        del state["redacted"]  # type: ignore[misc]
    else:
        state["redacted"] = False
    out = summarize_and_qa_step(state, config=_cfg(), db_engine=db_engine, llm_factory=llm_factory)
    assert (
        out["error"] == NOT_REDACTED_ERROR == "Analysis skipped: the transcript was not redacted."
    )
    assert llm_factory.calls == []  # the factory is never even called
    assert "summary" not in out
    assert _rows(db_engine) == []


def test_refuses_with_injection_matches(db_engine: Engine, llm_factory: RecordingFactory) -> None:
    state = _state(injection_matches=["ignore_previous"])
    out = summarize_and_qa_step(state, config=_cfg(), db_engine=db_engine, llm_factory=llm_factory)
    assert out["error"]
    assert "ignore_previous" not in out["error"]
    assert llm_factory.calls == []
    assert _rows(db_engine) == []


def test_default_factory_is_get_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_get_llm(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return RecordingFactory()(**kwargs)

    monkeypatch.setattr(summ, "get_llm", fake_get_llm)
    out = summarize_and_qa_step(_state(), config=_cfg())
    assert not out.get("error")
    assert seen == [{"fixture_key": HASH, "config": _cfg()}]


# --- llm_call_made ------------------------------------------------------------------------


def test_llm_call_made_only_for_real_provider(
    db_engine: Engine, llm_factory: RecordingFactory
) -> None:
    summarize_and_qa_step(_state(), config=_cfg(), db_engine=db_engine, llm_factory=llm_factory)
    assert "llm_call_made" not in _actions(db_engine)

    cfg = _cfg(LLM_PROVIDER="groq", GROQ_MODEL="some-model")
    out = summarize_and_qa_step(_state(), config=cfg, db_engine=db_engine, llm_factory=llm_factory)
    assert not out.get("error")
    rows = [r for r in _rows(db_engine) if r.action == "llm_call_made"]
    assert len(rows) == 1
    assert json.loads(rows[0].details) == {"provider": "groq", "model": "some-model"}
    assert _actions(db_engine)[-3:] == ["llm_call_made", "summary_completed", "qa_completed"]


def test_llm_call_made_counted_even_when_qa_fails(db_engine: Engine) -> None:
    llm, _, _ = _scripted([_good_summary()], [ValueError("bad")])
    cfg = _cfg(LLM_PROVIDER="openai")
    out = summarize_and_qa_step(
        _state(), config=cfg, db_engine=db_engine, llm_factory=lambda **kw: llm
    )
    assert out["error"]
    assert _actions(db_engine).count("llm_call_made") == 1


def test_llm_call_made_written_before_the_first_call(db_engine: Engine) -> None:
    seen: list[list[str]] = []
    llm = create_autospec(BaseChatModel, instance=True)

    def boom(schema: Any, **kw: Any) -> Any:
        seen.append(_actions(db_engine))
        raise RuntimeError("provider down")

    llm.with_structured_output.side_effect = boom
    summarize_and_qa_step(
        _state(),
        config=_cfg(LLM_PROVIDER="gemini"),
        db_engine=db_engine,
        llm_factory=lambda **kw: llm,
    )
    assert seen == [["llm_call_made"]]


def test_factory_failure_gives_generic_error_and_no_rows(db_engine: Engine) -> None:
    def factory(**kw: Any) -> Any:
        raise LLMConfigError("GROQ_API_KEY is not set")

    out = summarize_and_qa_step(
        _state(), config=_cfg(LLM_PROVIDER="groq"), db_engine=db_engine, llm_factory=factory
    )
    assert out["error"] == GENERIC_ANALYSIS_ERROR
    assert _rows(db_engine) == []


# --- retries and failures -----------------------------------------------------------------


def test_llm_retry_audit_row_per_retry(db_engine: Engine) -> None:
    rate = ModelRateLimitError("429 secret text 123-45-6789")
    llm, _, _ = _scripted([rate, rate, _good_summary()], [_good_qa()])
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=lambda **kw: llm
    )
    assert not out.get("error")
    retries = [r for r in _rows(db_engine) if r.action == "llm_retry"]
    assert [json.loads(r.details) for r in retries] == [
        {"node": "summarize_and_qa", "attempt": 1, "error": "ModelRateLimitError"},
        {"node": "summarize_and_qa", "attempt": 2, "error": "ModelRateLimitError"},
    ]
    assert all("secret" not in (r.details or "") for r in retries)


def test_custom_on_retry_replaces_default(db_engine: Engine) -> None:
    rate = ModelRateLimitError("429")
    llm, _, _ = _scripted([rate, _good_summary()], [_good_qa()])
    calls: list[tuple[int, str]] = []
    summarize_and_qa_step(
        _state(),
        config=_cfg(),
        db_engine=db_engine,
        llm_factory=lambda **kw: llm,
        on_retry=lambda n, name: calls.append((n, name)),
    )
    assert calls == [(1, "ModelRateLimitError")]
    assert "llm_retry" not in _actions(db_engine)


def test_rate_limited_message(db_engine: Engine) -> None:
    rate = ModelRateLimitError("429 please slow down")
    llm, _, _ = _scripted([rate] * 4, [])
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=lambda **kw: llm
    )
    assert out["error"] == RATE_LIMITED
    assert "summary" not in out


def test_qa_failure_keeps_summary(db_engine: Engine) -> None:
    llm, _, _ = _scripted([_good_summary()], [ModelAuthenticationError("bad key sk-secret")])
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=lambda **kw: llm
    )
    assert out["error"]
    assert isinstance(out["summary"], SummaryResult)
    assert "qa_scores" not in out
    assert _actions(db_engine) == ["summary_completed"]


def test_summary_failure_has_no_summary(db_engine: Engine) -> None:
    llm, _, _ = _scripted([ModelAuthenticationError("nope")], [])
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=lambda **kw: llm
    )
    assert out["error"]
    assert "summary" not in out
    assert _actions(db_engine) == []


def test_error_text_has_no_exception_message(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    llm, _, _ = _scripted([RuntimeError(SECRET_TEXT)], [])
    with caplog.at_level(logging.DEBUG):
        out = summarize_and_qa_step(
            _state(), config=_cfg(), db_engine=db_engine, llm_factory=lambda **kw: llm
        )
    assert out["error"]
    assert "SECRET-MESSAGE-TEXT" not in out["error"]
    assert "SECRET-MESSAGE-TEXT" not in caplog.text
    assert "4111" not in caplog.text


def test_unexpected_exception_is_generic_and_logs_class_only(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    def factory(**kw: Any) -> Any:
        raise KeyError(SECRET_TEXT)

    with caplog.at_level(logging.DEBUG):
        out = summarize_and_qa_step(
            _state(), config=_cfg(), db_engine=db_engine, llm_factory=factory
        )
    assert out["error"] == GENERIC_ANALYSIS_ERROR == "Analysis failed. Please try again."
    assert "KeyError" in caplog.text
    assert "SECRET-MESSAGE-TEXT" not in caplog.text


def test_audit_write_failure_does_not_fail_the_step(
    db_engine: Engine, llm_factory: RecordingFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: AuditLogger, *a: Any, **kw: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(AuditLogger, "log", broken)
    out = summarize_and_qa_step(
        _state(), config=_cfg(), db_engine=db_engine, llm_factory=llm_factory
    )
    assert not out.get("error")
    assert "qa_scores" in out


def test_no_engine_means_no_audit_but_still_runs(llm_factory: RecordingFactory) -> None:
    out = summarize_and_qa_step(_state(), config=_cfg(LLM_PROVIDER="groq"), llm_factory=llm_factory)
    assert "qa_scores" in out


# --- tracing and the prompt --------------------------------------------------------------


@pytest.mark.parametrize("flag", ["true", "false"])
def test_tracing_context_follows_config_not_the_environment(
    monkeypatch: pytest.MonkeyPatch, llm_factory: RecordingFactory, flag: str
) -> None:
    seen: list[bool] = []

    class Ctx:
        def __init__(self, enabled: bool) -> None:
            seen.append(enabled)

        def __enter__(self) -> None:
            return None

        def __exit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(summ, "tracing_context", Ctx)
    summarize_and_qa_step(_state(), config=_cfg(LANGCHAIN_TRACING_V2=flag), llm_factory=llm_factory)
    assert seen == [flag == "true"]


def test_llm_receives_the_transcription_in_state_which_is_the_redacted_copy(
    llm_factory: RecordingFactory,
) -> None:
    # ADR-020: pii_redact_step replaced state["transcription"], so that is what the LLM sees.
    redacted = _transcript()
    summarize_and_qa_step(_state(transcription=redacted), config=_cfg(), llm_factory=llm_factory)
    sent = "\n".join(str(m.content) for call in llm_factory.sent for m in call)
    assert "Thanks for calling." in sent


def test_retry_and_failure_lines_carry_the_run_id(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-OBS-04 (M6 gate): retry and failure lines name the run; no transcript text (P11)."""
    rate = ModelRateLimitError("429 " + SECRET_TEXT)
    llm, _, _ = _scripted([rate, ValueError(SECRET_TEXT)], [_good_qa()])
    with caplog.at_level(logging.INFO):
        out = summarize_and_qa_step(
            _state(run_id="feedc0ffee12"),
            config=_cfg(MAX_RETRIES_PER_NODE="1"),
            db_engine=db_engine,
            llm_factory=lambda **kw: llm,
        )
    assert out.get("error")
    assert "llm_retry run_id=feedc0ffee12 attempt=1" in caplog.text
    assert "summarize_and_qa failed: run_id=feedc0ffee12" in caplog.text
    assert "SECRET-MESSAGE-TEXT" not in caplog.text and "4111" not in caplog.text
