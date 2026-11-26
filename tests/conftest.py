"""Shared pytest fixtures (REQ-TST-02).

- No network: pytest-socket is on globally via `--disable-socket` in pyproject.toml.
- `time.sleep` is patched for every test; the recorded calls come from `sleep_calls`.
- `tmp_db_url` gives each test its own SQLite file under `tmp_path`.
"""

import time
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def sleep_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Replace `time.sleep` with a recorder so backoff and retry tests never wait."""
    calls: list[float] = []
    monkeypatch.setattr(time, "sleep", calls.append)
    yield calls


@pytest.fixture
def tmp_db_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Per-test SQLite URL under `tmp_path`, also exported as DATABASE_URL."""
    url = f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    return url
