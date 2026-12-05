"""Cached engine and sessionmaker factories plus ``session_scope`` (REQ-RPT-05, P8).

One engine per resolved DB path and one sessionmaker per engine, so no connection or factory
is built per request. ``session_scope`` is the unit of work: commit on success, roll back on
error, always close.

Every new connection runs in WAL mode with an explicit busy timeout (M7 D1): History and
Observability reads then never block the pipeline's commits, and a briefly locked database makes
a writer wait up to ``BUSY_TIMEOUT_MS`` instead of failing (an audit row is not dropped on
"database is locked"). The timeout is a fixed engineering constant, not a deployment setting.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from src.database.models import Base

logger = logging.getLogger(__name__)

# How long a connection waits for a lock before "database is locked" (SQLite busy_timeout, ms).
BUSY_TIMEOUT_MS = 5000


def _sqlcipher_available() -> bool:
    """True when a SQLCipher-enabled DBAPI module is importable."""
    try:
        import sqlcipher3  # type: ignore[import-not-found,unused-ignore]  # noqa: F401
    except ImportError:
        return False
    return True


def _set_sqlcipher_key(dbapi_connection: Any, key: str) -> None:
    """Issue ``PRAGMA key`` on a new connection. The key is never logged."""
    quoted = key.replace("'", "''")
    cursor = dbapi_connection.cursor()
    cursor.execute(f"PRAGMA key = '{quoted}'")
    cursor.close()


def _set_sqlite_pragmas(dbapi_connection: Any) -> None:
    """WAL journal and the busy timeout on a new connection (M7 D1)."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS:d}")
    cursor.close()


@cache
def _engine_for(resolved_path: str, encryption_key: str | None) -> Engine:
    Path(resolved_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{resolved_path}", connect_args={"check_same_thread": False})
    if encryption_key:
        if _sqlcipher_available():
            event.listen(
                engine, "connect", lambda conn, _rec: _set_sqlcipher_key(conn, encryption_key)
            )
        else:
            logger.warning("DB_ENCRYPTION_KEY is set but SQLCipher is not available; key ignored")
    # Registered after the key listener: PRAGMA key must be the first statement (SQLCipher).
    event.listen(engine, "connect", lambda conn, _rec: _set_sqlite_pragmas(conn))
    return engine


def get_engine(db_path: Path | str, encryption_key: str | None = None) -> Engine:
    """The engine for ``db_path`` (cached by resolved path); creates the parent directory."""
    return _engine_for(str(Path(db_path).resolve()), encryption_key or None)


# P8 at the database level: no UPDATE or DELETE on audit_log, whatever path issues it.
_AUDIT_TRIGGERS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS audit_log_no_{op.lower()} BEFORE {op} ON audit_log "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"
    for op in ("UPDATE", "DELETE")
) + (
    # INSERT OR REPLACE deletes the old row without firing the DELETE trigger: block it too.
    "CREATE TRIGGER IF NOT EXISTS audit_log_no_replace BEFORE INSERT ON audit_log "
    "WHEN EXISTS (SELECT 1 FROM audit_log WHERE id = NEW.id) "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END",
)


def init_db(engine: Engine) -> None:
    """Create the three tables and the audit_log append-only triggers if missing (idempotent)."""
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for ddl in _AUDIT_TRIGGERS:
            conn.execute(text(ddl))


@cache
def get_session(engine: Engine) -> sessionmaker[Session]:
    """The sessionmaker for ``engine``; the same factory object on every call."""
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """Commit on success, roll back and re-raise on error, always close."""
    session = get_session(engine)()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def clear_caches() -> None:
    """Forget cached engines and sessionmakers (tests only)."""
    _engine_for.cache_clear()
    get_session.cache_clear()
