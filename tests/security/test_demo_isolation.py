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
from src.services import demo_limits as limits
from src.services.demo_limits import (
    CAP_MESSAGE,
    RATE_LIMIT_MESSAGE,
    SESSION_REQUIRED_MESSAGE,
    demo_limits,
)
from src.utils.config import Config, load_config

SALT = "unit-test-salt-not-a-secret-" + "0" * 12


def _config(**extra: str) -> Config:
    env = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "APP_ENV": "space", "SESSION_ID_SALT": SALT}
    return load_config({**env, **extra}, dotenv=False)


@pytest.fixture(autouse=True)
def utc_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """The cap's "today" is fixed when the test starts, so a run across 00:00 UTC cannot flake:
    rows written later are never before that day's midnight."""
    now = datetime.now(UTC)
    monkeypatch.setattr(limits, "_utcnow", lambda: now)
    return now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A patchable monotonic clock (`now[0]`), and an empty rate window for each test."""
    now = [1000.0]
    monkeypatch.setattr(limits, "_clock", lambda: now[0])
    limits.reset_rate_windows()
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
    assert set(limits._rate_windows) == {"gone", "recent", "other"}  # nothing expired yet
    clock[0] += 31  # "gone" and "recent" are now 61 s old, "other" is 31 s old
    assert demo_limits(db_engine, config, "other") is None
    assert set(limits._rate_windows) == {"other"}


def test_daily_cap(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="2")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq", "model": "m"})
    assert demo_limits(db_engine, config, "sess-a") is None
    _log(db_engine, "llm_call_made", "sess-b", details={"provider": "groq", "model": "m"})
    assert demo_limits(db_engine, config, "sess-a") == CAP_MESSAGE  # the cap is global
    rows = _rows(db_engine, "cap_reached")
    assert len(rows) == 1 and rows[0].session_id == "sess-a"
    assert json.loads(rows[0].details or "{}") == {"cap": 2, "count": 2}


def test_session_refusal_rows_are_throttled_to_one_per_window(
    db_engine: Engine, clock: list[float]
) -> None:
    config = _config(RATE_LIMIT_PER_MIN="1", DAILY_CALL_CAP="1000")
    assert demo_limits(db_engine, config, "sess-a") is None
    refusals = [demo_limits(db_engine, config, "sess-a") for _ in range(50)]
    assert refusals == [RATE_LIMIT_MESSAGE] * 50  # every refusal still answers
    assert len(_rows(db_engine, "rate_limited")) == 1
    # another session gets its own row
    assert demo_limits(db_engine, config, "sess-b") is None
    assert demo_limits(db_engine, config, "sess-b") == RATE_LIMIT_MESSAGE
    assert len(_rows(db_engine, "rate_limited")) == 2
    clock[0] += 61  # a new window: one more row for sess-a
    assert demo_limits(db_engine, config, "sess-a") is None
    assert demo_limits(db_engine, config, "sess-a") == RATE_LIMIT_MESSAGE
    assert demo_limits(db_engine, config, "sess-a") == RATE_LIMIT_MESSAGE
    assert len(_rows(db_engine, "rate_limited")) == 3


def test_global_refusal_rows_are_throttled_to_one_per_window(
    db_engine: Engine, clock: list[float]
) -> None:
    config = _config(RATE_LIMIT_PER_MIN="100", RATE_LIMIT_GLOBAL_PER_MIN="2", DAILY_CALL_CAP="1000")
    assert demo_limits(db_engine, config, "s1") is None
    assert demo_limits(db_engine, config, "s2") is None
    refusals = [demo_limits(db_engine, config, f"s{i}") for i in range(3, 33)]  # rotating sessions
    assert refusals == [RATE_LIMIT_MESSAGE] * 30
    rows = _rows(db_engine, "rate_limited")
    assert len(rows) == 1 and json.loads(rows[0].details or "{}") == {"global_limit_per_min": 2}
    clock[0] += 61
    assert demo_limits(db_engine, config, "s40") is None
    assert demo_limits(db_engine, config, "s41") is None
    assert demo_limits(db_engine, config, "s42") == RATE_LIMIT_MESSAGE
    assert len(_rows(db_engine, "rate_limited")) == 2


def test_cap_ignores_seeded_and_mock_rows(db_engine: Engine) -> None:
    config = _config(DAILY_CALL_CAP="1")
    _log(db_engine, "llm_call_made", None, details={"provider": "groq", "model": "m"})  # seeded
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "mock", "model": "m"})
    _log(db_engine, "completed", "sess-a")  # other actions never count
    assert demo_limits(db_engine, config, "sess-b") is None
    assert _rows(db_engine, "cap_reached") == []


def test_cap_counts_the_current_utc_day_only(db_engine: Engine, utc_now: datetime) -> None:
    config = _config(DAILY_CALL_CAP="1")
    old = utc_now - timedelta(days=1, hours=1)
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


@pytest.mark.parametrize("session_hash", [None, ""])
def test_space_without_session_hash_is_refused_not_unlimited(
    db_engine: Engine, session_hash: str | None
) -> None:
    """M7 F6: on the Space a missing or empty `session_hash` is refused (defence in depth),
    never treated as "no limits", even for the mock provider and with quota to spare."""
    for config in (_config(), _config(LLM_PROVIDER="mock")):
        session_id = limits.viewer_session_id(config, session_hash)
        assert session_id is None
        assert demo_limits(db_engine, config, session_id) == SESSION_REQUIRED_MESSAGE
    assert _rows(db_engine, "cap_reached") == [] and _rows(db_engine, "rate_limited") == []


def test_refusal_without_session_does_not_touch_the_rate_windows(db_engine: Engine) -> None:
    config = _config(RATE_LIMIT_PER_MIN="1", RATE_LIMIT_GLOBAL_PER_MIN="1", DAILY_CALL_CAP="1000")
    for _ in range(3):
        assert demo_limits(db_engine, config, None) == SESSION_REQUIRED_MESSAGE
    assert demo_limits(db_engine, config, "sess-a") is None  # the global window is still empty


@pytest.mark.parametrize("app_env", ["local", "docker"])
def test_limits_off_without_session_id_off_the_space(db_engine: Engine, app_env: str) -> None:
    config = _config(APP_ENV=app_env, DAILY_CALL_CAP="1", RATE_LIMIT_PER_MIN="1")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq"})
    assert [demo_limits(db_engine, config, None) for _ in range(3)] == [None] * 3
    assert _rows(db_engine, "cap_reached") == [] and _rows(db_engine, "rate_limited") == []


def test_limits_off_without_salt(db_engine: Engine) -> None:
    """Local or docker has no salt, so `session_id` is None and nothing is limited (SPEC §11)."""
    config = load_config({"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "DAILY_CALL_CAP": "1"},
                         dotenv=False)  # fmt: skip
    assert limits.viewer_session_id(config, "hash") is None
    assert demo_limits(db_engine, config, limits.viewer_session_id(config, "hash")) is None


def test_cap_skipped_for_the_mock_provider(db_engine: Engine) -> None:
    """No LLM call can happen with the mock, so the cap never blocks it."""
    config = _config(LLM_PROVIDER="mock", DAILY_CALL_CAP="1")
    _log(db_engine, "llm_call_made", "sess-a", details={"provider": "groq"})
    assert demo_limits(db_engine, config, "sess-b") is None


def test_cap_message_has_no_traceback() -> None:
    for message in (CAP_MESSAGE, RATE_LIMIT_MESSAGE):
        assert "Traceback" not in message and "Error" not in message
    assert CAP_MESSAGE == "Demo quota reached, try tomorrow"


# --- M6 gate: global per-minute limit (session_hash is client-chosen) ------------------------


def test_global_rate_limit_refuses_rotating_sessions(db_engine: Engine, clock: list[float]) -> None:
    config = _config(RATE_LIMIT_PER_MIN="10", RATE_LIMIT_GLOBAL_PER_MIN="3", DAILY_CALL_CAP="1000")
    assert [demo_limits(db_engine, config, f"rot-{i}") for i in range(3)] == [None] * 3
    assert demo_limits(db_engine, config, "rot-new") == RATE_LIMIT_MESSAGE
    rows = _rows(db_engine, "rate_limited")
    assert len(rows) == 1 and rows[0].session_id == "rot-new"
    assert json.loads(rows[0].details or "{}") == {"global_limit_per_min": 3}  # counts only
    clock[0] += 61  # the global window slides on
    assert demo_limits(db_engine, config, "rot-later") is None


def test_global_refusal_does_not_use_a_session_slot(db_engine: Engine, clock: list[float]) -> None:
    """A globally refused attempt is not recorded in either window."""
    config = _config(RATE_LIMIT_PER_MIN="2", RATE_LIMIT_GLOBAL_PER_MIN="1", DAILY_CALL_CAP="1000")
    assert demo_limits(db_engine, config, "a") is None
    assert demo_limits(db_engine, config, "b") == RATE_LIMIT_MESSAGE
    assert "b" not in limits._rate_windows
    clock[0] += 61
    assert demo_limits(db_engine, config, "b") is None


def test_global_limit_off_without_session_id_off_the_space(db_engine: Engine) -> None:
    config = _config(APP_ENV="docker", RATE_LIMIT_GLOBAL_PER_MIN="1", DAILY_CALL_CAP="1000")
    assert [demo_limits(db_engine, config, None) for _ in range(3)] == [None] * 3
    assert _rows(db_engine, "rate_limited") == []


# --- M6 gate: the UTC-day boundary of the cap, and the exact provider match ------------------


def _llm_row(engine: Engine, when: datetime, provider: str = "groq", model: str = "m") -> None:
    with session_scope(engine) as s:
        s.add(
            AuditLogEntry(
                call_id="c-0",
                session_id="sess-a",
                action="llm_call_made",
                timestamp=when,
                details=json.dumps({"provider": provider, "model": model}),
            )
        )


def test_cap_day_starts_at_midnight_utc(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "_utcnow", lambda: datetime(2026, 12, 2, 10, 0, tzinfo=UTC))
    config = _config(DAILY_CALL_CAP="1")
    _llm_row(db_engine, datetime(2026, 12, 1, 23, 59, tzinfo=UTC))  # yesterday: not counted
    assert limits._real_calls_today(db_engine) == 0
    assert demo_limits(db_engine, config, "sess-b") is None
    _llm_row(db_engine, datetime(2026, 12, 2, 0, 0, tzinfo=UTC))  # 00:00 today: counted
    assert limits._real_calls_today(db_engine) == 1
    assert demo_limits(db_engine, config, "sess-b") == CAP_MESSAGE


def test_cap_matches_the_provider_exactly(db_engine: Engine, utc_now: datetime) -> None:
    """A real provider whose model name contains "mock" still counts; only provider=mock is out."""
    _llm_row(db_engine, utc_now, provider="groq", model='my-"mock"-model')
    _llm_row(db_engine, utc_now, provider="openai", model="mock")
    _llm_row(db_engine, utc_now, provider="mock", model="m")
    assert limits._real_calls_today(db_engine) == 2
