"""Proves the global test guards from tests/conftest.py (REQ-TST-02)."""

import os
import socket
import time
from pathlib import Path

import pytest
from pytest_socket import SocketBlockedError
from sqlalchemy import Engine, inspect


def test_socket_connect_is_blocked() -> None:
    # pytest-socket also warns on the blocked getaddrinfo; expect it so the run stays warning-free.
    with pytest.warns(UserWarning, match="socket"), pytest.raises(SocketBlockedError):
        socket.create_connection(("127.0.0.1", 9), timeout=1)


def test_sleep_is_patched_and_recorded(sleep_calls: list[float]) -> None:
    start = time.monotonic()
    time.sleep(5)
    time.sleep(0.5)
    assert sleep_calls == [5, 0.5]
    assert time.monotonic() - start < 1


def test_tmp_db_url_points_into_tmp_path(tmp_db_url: str, tmp_path: Path) -> None:
    assert tmp_db_url == f"sqlite:///{tmp_path / 'test.db'}"
    assert os.environ["DB_PATH"] == str(tmp_path / "test.db")
    assert "DATABASE_URL" not in os.environ


def test_tmp_db_url_creates_a_real_sqlite_file_in_tmp_path(tmp_db_url: str, tmp_path: Path) -> None:
    import sqlite3

    db_file = Path(tmp_db_url.removeprefix("sqlite:///"))
    with sqlite3.connect(db_file) as conn:
        conn.execute("create table t (x int)")
    assert db_file.parent == tmp_path and db_file.exists()


def test_db_engine_is_a_real_sqlite_engine_with_the_three_tables(
    db_engine: Engine, tmp_path: Path
) -> None:
    assert db_engine.dialect.name == "sqlite"
    assert db_engine.url.database == str(tmp_path / "test.db")
    assert set(inspect(db_engine).get_table_names()) == {
        "call_records",
        "audit_log",
        "transcription_cache",
    }
