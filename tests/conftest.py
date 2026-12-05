"""Shared pytest fixtures (REQ-TST-02).

- No network: pytest-socket is on globally via `--disable-socket` in pyproject.toml.
- `time.sleep` is patched for every test; the recorded calls come from `sleep_calls`.
- Gradio analytics are off for every test, as in app.py (P11).
- `tmp_db_url` gives each test its own SQLite file under `tmp_path` (exported as DB_PATH);
  `db_engine` is a real engine on it with the schema created.

Mock policy: value objects are real Pydantic models, never mocks. Any stubbed collaborator
uses `create_autospec` / `spec=`. Simple failure-injection monkeypatches replace a single
function.
"""

import io
import os
import sys
import tempfile
import time
import wave
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from src.utils.llm_factory import MockChatModel

pytest_plugins = ("pytester",)  # test_warning_filters runs a tiny inner session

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
def fresh_rate_windows() -> Iterator[None]:
    """The demo rate windows are module state; start and end every test with them empty, so no
    test's accepted calls count against another's global limit."""
    limits = sys.modules.get("src.services.demo_limits")  # only if some test imported it
    if limits is not None:
        limits.reset_rate_windows()
    yield
    limits = sys.modules.get("src.services.demo_limits")
    if limits is not None:
        limits.reset_rate_windows()


@pytest.fixture(autouse=True)
def isolated_tempdir(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """Point `tempfile.gettempdir()` at a per-test dir, so intake temp files and the P10 sweep
    never touch the real system temp dir."""
    path = tmp_path_factory.mktemp("systmp")
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


@pytest.fixture(autouse=True)
def short_decoded_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whisper is mocked and most tests pass a fake audio path, so the pre-transcribe decode
    check (`_decoded_seconds`, REQ-AUD-03 defence) reports 1 s by default. Its own tests call
    the real function, captured at import, or patch it to a long value."""
    import src.agents.transcription as tr  # noqa: PLC0415 - patch target, imported lazily

    monkeypatch.setattr(tr, "_decoded_seconds", lambda path, limit: 1.0)
    # Pitch-based diarization decodes the audio; fake paths have none, so text rules apply.
    monkeypatch.setattr(tr, "_segment_pitches", lambda path, segments: None)


@pytest.fixture
def tmp_db_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Per-test SQLite URL under `tmp_path`; the file path is also exported as DB_PATH."""
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    return f"sqlite:///{db_file}"


@pytest.fixture
def db_engine(tmp_db_url: str) -> Iterator[Engine]:
    """A real SQLite engine under `tmp_path` with the three tables created."""
    from src.database.connection import clear_caches, get_engine, init_db

    engine = get_engine(Path(tmp_db_url.removeprefix("sqlite:///")))
    init_db(engine)
    yield engine
    engine.dispose()
    clear_caches()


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


class RecordingLLM(MockChatModel):
    """The deterministic mock model that also records every message list it is sent.

    `sent` holds one entry per structured call (summary, then QA). `on_invoke`, when set, is
    called with the messages first, so a test can put the call into a shared order log.
    """

    sent: list[list[BaseMessage]] = Field(default_factory=list)
    on_invoke: Any = None

    def with_structured_output(  # type: ignore[override]
        self, schema: type[BaseModel], *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[Any, Any]:
        inner = super().with_structured_output(schema, include_raw=include_raw, **kwargs)

        def run(messages: Any) -> Any:
            self.sent.append(list(messages))
            if self.on_invoke is not None:
                self.on_invoke(messages)
            return inner.invoke(messages)

        return RunnableLambda(run)


class RecordingFactory:
    """An `llm_factory` for tests: builds one `RecordingLLM` per call and remembers the kwargs."""

    def __init__(self, on_invoke: Callable[[Any], None] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.llms: list[RecordingLLM] = []
        self._on_invoke = on_invoke

    def __call__(self, **kwargs: Any) -> RecordingLLM:
        self.calls.append(kwargs)
        llm = RecordingLLM(fixture_key=kwargs.get("fixture_key"), on_invoke=self._on_invoke)
        self.llms.append(llm)
        return llm

    @property
    def sent(self) -> list[list[BaseMessage]]:
        return [messages for llm in self.llms for messages in llm.sent]


@pytest.fixture
def llm_factory() -> RecordingFactory:
    """A recording factory around the S2 mock provider (no network, no key)."""
    return RecordingFactory()
