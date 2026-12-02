"""REQ-SEC-06 public-demo limits: the per-session rate limit and the daily cap (`demo_limits`).

Active only with a `session_id` (Space + salt). Counts only in audit details (P11). The clock is
patched, never slept on. Break-checks: dropping `IS NOT NULL` fails the seeded-rows test.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.security.audit import AuditLogger
from src.services import pipeline
from src.services.pipeline import CAP_MESSAGE, RATE_LIMIT_MESSAGE, demo_limits
from src.utils.config import Config, load_config

SALT = "unit-test-salt-not-a-secret-" + "0" * 12


def _config(**extra: str) -> Config:
    env = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "APP_ENV": "space", "SESSION_ID_SALT": SALT}
    return load_config({**env, **extra}, dotenv=False)


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A patchable monotonic clock (`now[0]`), and an empty rate window for each test."""
    now = [1000.0]
    monkeypatch.setattr(pipeline, "_clock", lambda: now[0])
    pipeline._rate_windows.clear()
    return now


def _log(engine: Engine, action: str, session_id: str | None, **kw) -> None:
    AuditLogger(engine).log("c-1", action, details=kw.get("details"), session_id=session_id)


def _rows(engine: Engine, action: str) -> list[AuditLogEntry]:
    with session_scope(engine) as s:
        rows = list(s.scalars(select(AuditLogEntry).where(AuditLogEntry.action == action)))
        s.expunge_all()
    return rows


def test_rate_limit(db_engine: Engine, clock: list[float]) -> None:
    config = _config(RATE_LIMIT_PER_MIN="10", DAILY_CALL_CAP="1000")
    assert [demo_limits(db_engine, config, "sess-a") for _ in range(10)] == [None] * 10
    assert demo_limits(db_engine, config, "sess-a") == RATE_LIMIT_MESSAGE  # the 11th
    rows = _rows(db_engine, "rate_limited")
    assert len(rows) == 1 and rows[0].session_id == "sess-a"
    assert json.loads(rows[0].details or "{}") == {"limit_per_min": 10}
    assert demo_limits(db_engine, config, "sess-b") is None  # another session is unaffected
    clock[0] += 61  # the window slides on
    assert demo_limits(db_engine, config, "sess-a") is None


def test_refused_attempts_do_not_extend_the_window(db_engine: Engine, clock: list[float]) -> None:
    config = _config(RATE_LIMIT_PER_MIN="1", DAILY_CALL_CAP="1000")
    assert demo_limits(db_engine, config, "s") is None
    clock[0] += 30
    assert demo_limits(db_engine, config, "s") == RATE_LIMIT_MESSAGE
    clock[0] += 31  # 61 s after the one accepted call
    assert demo_limits(db_engine, config, "s") is None


def test_expired_session_windows_are_pruned(db_engine: Engine, clock: list[float]) -> None:
    """A session that never returns must not keep an entry (memory bound for a long-lived Space)."""
    config = _config(RATE_LIMIT_PER_MIN="10", DAILY_CALL_CAP="1000")
    assert demo_limits(db_engine, config, "gone") is None
    assert demo_limits(db_engine, config, "recent") is None
    clock[0] += 30
    assert demo_limits(db_engine, config, "other") is None
    assert set(pipeline._rate_windows) == {"gone", "recent", "other"}  # nothing expired yet
    clock[0] += 31  # "gone" and "recent" are now 61 s old, "other" is 31 s old
    assert demo_limits(db_engine, config, "other") is None
    assert set(pipeline._rate_windows) == {"other"}


def test_daily_cap(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="2")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq", "model": "m"})
    assert demo_limits(db_engine, config, "sess-a") is None
    _log(db_engine, "llm_call_made", "sess-b", details={"provider": "groq", "model": "m"})
    assert demo_limits(db_engine, config, "sess-a") == CAP_MESSAGE  # the cap is global
    rows = _rows(db_engine, "cap_reached")
    assert len(rows) == 1 and rows[0].session_id == "sess-a"
    assert json.loads(rows[0].details or "{}") == {"cap": 2, "count": 2}


def test_cap_ignores_seeded_and_mock_rows(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="1")
    _log(db_engine, "llm_call_made", None, details={"provider": "groq", "model": "m"})  # seeded
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "mock", "model": "m"})
    _log(db_engine, "completed", "sess-a")  # other actions never count
    assert demo_limits(db_engine, config, "sess-b") is None
    assert _rows(db_engine, "cap_reached") == []


def test_cap_counts_the_current_utc_day_only(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="1")
    old = datetime.now(UTC) - timedelta(days=1, hours=1)
    with session_scope(db_engine) as s:
        s.add(
            AuditLogEntry(
                call_id="c-0",
                session_id="sess-a",
                action="llm_call_made",
                timestamp=old,
                details='{"provider": "groq"}',
            )
        )
    assert demo_limits(db_engine, config, "sess-b") is None


def test_limits_off_without_session_id(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="1", RATE_LIMIT_PER_MIN="1")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq"})
    assert [demo_limits(db_engine, config, None) for _ in range(3)] == [None] * 3
    assert _rows(db_engine, "cap_reached") == [] and _rows(db_engine, "rate_limited") == []


def test_limits_off_without_salt(db_engine: Engine) -> None:
    """Local or docker has no salt, so `session_id` is None and nothing is limited (SPEC §11)."""
    config = load_config({"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "DAILY_CALL_CAP": "1"},
                         dotenv=False)  # fmt: skip
    assert pipeline.viewer_session_id(config, "hash") is None
    assert demo_limits(db_engine, config, pipeline.viewer_session_id(config, "hash")) is None


def test_cap_skipped_for_the_mock_provider(db_engine: Engine) -> None:
    """No LLM call can happen with the mock, so the cap never blocks it."""
    config = _config(LLM_PROVIDER="mock", DAILY_CALL_CAP="1")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq"})
    assert demo_limits(db_engine, config, "sess-b") is None


def test_cap_message_has_no_traceback() -> None:
    for message in (CAP_MESSAGE, RATE_LIMIT_MESSAGE):
        assert "Traceback" not in message and "Error" not in message
    assert CAP_MESSAGE == "Demo quota reached, try tomorrow"
