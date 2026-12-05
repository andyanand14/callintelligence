"""Engine, sessionmaker and session_scope (SPEC §6, REQ-RPT-05, P8)."""

import logging
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from src.database import connection
from src.database.connection import (
    clear_caches,
    get_engine,
    get_session,
    init_db,
    session_scope,
)
from src.database.models import CallRecord


@pytest.fixture(autouse=True)
def _fresh_caches():
    clear_caches()
    yield
    clear_caches()


def test_get_engine_cached_by_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = get_engine(tmp_path / "a.db")
    assert get_engine(tmp_path / "a.db") is a
    monkeypatch.chdir(tmp_path)
    assert get_engine(Path("a.db")) is a  # same resolved path
    assert get_engine(tmp_path / "b.db") is not a
    a.dispose()


def test_get_engine_creates_parent_dir(tmp_path: Path) -> None:
    target = tmp_path / "deep" / "er" / "calls.db"
    engine = get_engine(target)
    assert target.parent.is_dir()
    init_db(engine)
    assert target.exists()
    engine.dispose()


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    engine = get_engine(tmp_path / "x.db")
    init_db(engine)
    init_db(engine)
    assert len(inspect(engine).get_table_names()) == 3
    engine.dispose()


def test_sessionmaker_cached_per_engine(tmp_path: Path) -> None:
    e1, e2 = get_engine(tmp_path / "1.db"), get_engine(tmp_path / "2.db")
    f1 = get_session(e1)
    assert isinstance(f1, sessionmaker)
    assert get_session(e1) is f1
    assert get_session(e2) is not f1
    e1.dispose()
    e2.dispose()


def test_session_scope_commits(db_engine: Engine) -> None:
    with session_scope(db_engine) as s:
        s.add(CallRecord(call_id="c1", status="completed"))
    with session_scope(db_engine) as s:
        assert s.scalars(select(CallRecord.call_id)).all() == ["c1"]


def test_session_scope_rolls_back_and_closes(db_engine: Engine) -> None:
    seen: list[Session] = []
    with pytest.raises(RuntimeError, match="boom"), session_scope(db_engine) as s:
        seen.append(s)
        s.add(CallRecord(call_id="c1", status="completed"))
        s.flush()
        raise RuntimeError("boom")
    with session_scope(db_engine) as s:
        assert s.scalars(select(CallRecord)).all() == []
    assert not seen[0].in_transaction()  # closed: no open transaction left
    assert len(seen[0].new) == 0


def test_session_scope_closes_on_success(db_engine: Engine) -> None:
    with session_scope(db_engine) as s:
        s.execute(text("select 1"))
    assert not s.in_transaction()


def test_no_key_attaches_no_pragma_listener(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=connection.logger.name):
        engine = get_engine(tmp_path / "plain.db")
        init_db(engine)
    assert caplog.records == []
    engine.dispose()


def test_encryption_key_without_sqlcipher_warns_and_key_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "s3cr3t-key-value"
    with caplog.at_level(logging.DEBUG):
        engine = get_engine(tmp_path / "enc.db", secret)
        init_db(engine)
        with session_scope(engine) as s:
            s.add(CallRecord(call_id="c", status="completed"))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "SQLCipher" in warnings[0].getMessage()
    assert secret not in caplog.text
    assert secret not in repr(engine.url)
    engine.dispose()


def test_encryption_key_with_sqlcipher_sets_pragma(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a SQLCipher build the listener issues PRAGMA key (quoted) on each new connection."""
    monkeypatch.setattr(connection, "_sqlcipher_available", lambda: True)
    issued: list[str] = []

    class FakeCursor:
        def execute(self, sql: str) -> None:
            issued.append(sql)

        def close(self) -> None:
            issued.append("closed")

    class FakeConn:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

    connection._set_sqlcipher_key(FakeConn(), "it's")  # type: ignore[arg-type]
    assert issued == ["PRAGMA key = 'it''s'", "closed"]
    engine = get_engine(tmp_path / "ok.db", "k")  # no warning path, listener registered
    engine.dispose()


def test_sqlcipher_available_false_in_plain_sqlite() -> None:
    assert connection._sqlcipher_available() is False


def test_wal_and_busy_timeout_applied_on_connect(tmp_path: Path) -> None:
    """M7 D1: readers do not block the pipeline's writes, and a locked DB waits, not fails."""
    engine = get_engine(tmp_path / "wal.db")
    init_db(engine)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000
    assert connection.BUSY_TIMEOUT_MS == 5000
    engine.dispose()


def test_sqlcipher_key_is_set_before_the_journal_pragmas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRAGMA key must be the first statement on an encrypted connection."""
    order: list[str] = []
    monkeypatch.setattr(connection, "_sqlcipher_available", lambda: True)
    monkeypatch.setattr(connection, "_set_sqlcipher_key", lambda _c, _k: order.append("key"))
    real = connection._set_sqlite_pragmas
    monkeypatch.setattr(
        connection, "_set_sqlite_pragmas", lambda c: (order.append("pragmas"), real(c))
    )
    engine = get_engine(tmp_path / "order.db", "k")
    with engine.connect():
        pass
    assert order == ["key", "pragmas"]
    engine.dispose()


def test_sqlcipher_available_true_when_module_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    monkeypatch.setitem(sys.modules, "sqlcipher3", types.ModuleType("sqlcipher3"))
    assert connection._sqlcipher_available() is True
