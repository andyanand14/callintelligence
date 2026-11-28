"""Shared pytest fixtures (REQ-TST-02).

- No network: pytest-socket is on globally via `--disable-socket` in pyproject.toml.
- `time.sleep` is patched for every test; the recorded calls come from `sleep_calls`.
- Gradio analytics are off for every test, as in app.py (P11).
- `tmp_db_url` gives each test its own SQLite file under `tmp_path`.

Mock policy: value objects are real Pydantic models, never mocks. Any stubbed collaborator
uses `create_autospec` / `spec=`. Simple failure-injection monkeypatches replace a single
function.
"""

import io
import os
import tempfile
import time
import wave
from collections.abc import Iterator

import pytest

# P11: same default as app.py. Tests that build the Gradio demo must not attempt analytics calls
# (pytest-socket would block them, but the attempt itself is the leak we guard against).
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")


@pytest.fixture(autouse=True)
def sleep_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Replace `time.sleep` with a recorder so backoff and retry tests never wait."""
    calls: list[float] = []
    monkeypatch.setattr(time, "sleep", calls.append)
    yield calls


@pytest.fixture(autouse=True)
def isolated_tempdir(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """Point `tempfile.gettempdir()` at a per-test dir, so intake temp files and the P10 sweep
    never touch the real system temp dir."""
    path = tmp_path_factory.mktemp("systmp")
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


@pytest.fixture
def tmp_db_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Per-test SQLite URL under `tmp_path`, also exported as DATABASE_URL."""
    url = f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def make_wav_bytes(
    seconds: float = 1.0, rate: int = 16000, channels: int = 1, sampwidth: int = 2
) -> bytes:
    """A silent, valid WAV built with the stdlib `wave` module."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(rate)
        w.writeframes(b"\x00" * (int(seconds * rate) * channels * sampwidth))
    return buf.getvalue()
