"""REQ-SEC-06: the daily cap through `process_call` (fake non-mock provider, cap=1)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.workflow import compile_workflow
from src.services import demo_limits, pipeline
from src.services.demo_limits import CAP_MESSAGE
from src.services.pipeline import process_call
from src.utils.config import load_config
from tests.conftest import RecordingFactory
from tests.helpers import SALT, SAMPLES, _whisper

MP3 = SAMPLES / "01_normal.mp3"


def _run(engine: Engine, factory, session_hash: str, **env: str):
    config = load_config(
        {
            "LLM_PROVIDER": "groq",
            "GROQ_API_KEY": "k",
            "APP_ENV": "space",
            "SESSION_ID_SALT": SALT,
            **env,
        },
        dotenv=False,
    )
    workflow = compile_workflow(config, engine, llm_factory=factory)
    return process_call(
        MP3, session_hash=session_hash, workflow=workflow, config=config, db_engine=engine
    )


def test_daily_cap(monkeypatch: pytest.MonkeyPatch, db_engine: Engine, llm_factory) -> None:
    _whisper(monkeypatch)
    start = datetime.now(UTC)  # "today" fixed at the start: no flake across 00:00 UTC
    monkeypatch.setattr(demo_limits, "_utcnow", lambda: start)
    demo_limits.reset_rate_windows()
    first = _run(db_engine, llm_factory, "viewer-1", DAILY_CALL_CAP="1")
    assert first.status in {"completed", "flagged_for_review"}, first.reason
    calls_after_first = len(llm_factory.calls)
    assert calls_after_first == 1

    second = _run(db_engine, llm_factory, "viewer-2", DAILY_CALL_CAP="1")
    assert second.error == CAP_MESSAGE and second.status == "failed"
    assert len(llm_factory.calls) == calls_after_first  # the graph never ran (no LLM factory call)
    assert second.call_id is None  # no intake either
    with session_scope(db_engine) as s:
        capped = s.scalars(select(AuditLogEntry).where(AuditLogEntry.action == "cap_reached")).all()
        records = s.scalars(select(CallRecord)).all()
    assert len(capped) == 1 and len(records) == 1


def test_rate_limit_refuses_before_the_graph(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, llm_factory: RecordingFactory
) -> None:
    _whisper(monkeypatch)
    demo_limits.reset_rate_windows()
    first = _run(db_engine, llm_factory, "v", RATE_LIMIT_PER_MIN="1", DAILY_CALL_CAP="50")
    assert first.error is None
    second = _run(db_engine, llm_factory, "v", RATE_LIMIT_PER_MIN="1", DAILY_CALL_CAP="50")
    assert second.error == demo_limits.RATE_LIMIT_MESSAGE
    assert len(llm_factory.calls) == 1


def test_limits_do_not_run_for_rejected_uploads(db_engine: Engine) -> None:
    """The precheck comes first, so a missing file never consumes a rate-limit slot."""
    demo_limits.reset_rate_windows()
    config = load_config(
        {"LLM_PROVIDER": "mock", "APP_ENV": "space", "SESSION_ID_SALT": SALT}, dotenv=False
    )
    result = process_call(
        Path("/nonexistent.mp3"),
        session_hash="v",
        workflow=compile_workflow(config, db_engine),
        config=config,
        db_engine=db_engine,
    )
    assert result.error == pipeline.UNREADABLE_ERROR
    assert demo_limits._rate_windows == {}


def test_global_rate_limit_refuses_rotating_sessions(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, llm_factory: RecordingFactory
) -> None:
    """`session_hash` is client-chosen: a new one per call still meets the global window."""
    _whisper(monkeypatch)
    env = {"RATE_LIMIT_GLOBAL_PER_MIN": "1", "DAILY_CALL_CAP": "50"}
    first = _run(db_engine, llm_factory, "rotate-1", **env)
    assert first.error is None
    second = _run(db_engine, llm_factory, "rotate-2", **env)
    assert second.error == demo_limits.RATE_LIMIT_MESSAGE and second.call_id is None
    assert len(llm_factory.calls) == 1  # the refused call never reached the graph
