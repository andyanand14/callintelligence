"""UJ2 / P1: no raw PII reaches the LLM, in either call (M4 S5).

Whisper is mocked with segments carrying an SSN, a 16-digit card, an email, a phone, spoken
digits, and a card split across two segments. A recording fake LLM captures every message.
"""

from pathlib import Path

import pytest

import src.agents.transcription as tr
from src.graph.workflow import compile_workflow
from src.services.pipeline import process_call
from src.utils.config import load_config
from tests.conftest import RecordingFactory
from tests.unit.test_transcription import fake_model, seg

MP3 = Path(__file__).resolve().parents[2] / "data" / "samples" / "01_normal.mp3"
PLANTED = ["123-45-6789", "4111 1111 1111 1111", "jane.doe@example.com", "555-123-4567"]
SPOKEN_CARD = "four one one one one one one one one one one one one one one one"
SEGMENTS = [
    "Thanks for calling, how can I help?",
    f"my social security number is {PLANTED[0]}",
    f"the card is {PLANTED[1]} and my email is {PLANTED[2]}",
    f"you can call me on {PLANTED[3]}",
    "my other card is 5500 0000 0000",
    "0004 thanks",
    f"read it out: {SPOKEN_CARD}",
]


def _run(monkeypatch: pytest.MonkeyPatch, db_engine, factory: RecordingFactory, temp_dir: Path):
    model = fake_model([seg(t, i * 3.0, i * 3.0 + 2) for i, t in enumerate(SEGMENTS)])
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)
    config = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    workflow = compile_workflow(config, db_engine, llm_factory=factory)  # P1 through the graph
    return process_call(MP3, workflow=workflow, config=config, db_engine=db_engine)


def test_no_planted_value_reaches_either_llm_call(
    monkeypatch: pytest.MonkeyPatch, db_engine, llm_factory: RecordingFactory, tmp_path: Path
) -> None:
    view = _run(monkeypatch, db_engine, llm_factory, tmp_path)
    assert view.status != "failed", view.reason
    assert len(llm_factory.sent) == 2  # summary, then QA
    for messages in llm_factory.sent:
        text = "\n".join(str(m.content) for m in messages)
        for value in PLANTED:
            assert value not in text
        assert "5500 0000 0000" not in text
        assert SPOKEN_CARD not in text
        assert "[REDACTED_SSN]" in text
        assert "[REDACTED_EMAIL]" in text
        assert "[REDACTED_PHONE]" in text
        assert "[REDACTED_CREDIT_CARD]" in text


def test_the_view_shows_only_redacted_text(
    monkeypatch: pytest.MonkeyPatch, db_engine, llm_factory: RecordingFactory, tmp_path: Path
) -> None:
    view = _run(monkeypatch, db_engine, llm_factory, tmp_path)
    surface = "\n".join([view.transcript_text, view.summary_md, view.qa_md, repr(view)])
    for value in PLANTED:
        assert value not in surface


def test_downloads_and_stored_record_hold_only_redacted_text(
    monkeypatch: pytest.MonkeyPatch, db_engine, llm_factory: RecordingFactory, tmp_path: Path
) -> None:
    """P11 through the graph: the PDF, the JSON and the call_records row carry no planted value."""
    from sqlalchemy import select

    from src.database.connection import session_scope
    from src.database.models import CallRecord

    view = _run(monkeypatch, db_engine, llm_factory, tmp_path)
    assert view.pdf_path and view.json_path
    with session_scope(db_engine) as s:
        record = s.scalars(select(CallRecord)).one()
        stored = " ".join(
            str(v) for v in (record.transcript_text, record.summary_json, record.report_json)
        )
    surface = "\n".join(
        [
            Path(view.pdf_path).read_bytes().decode("latin-1"),
            Path(view.json_path).read_text(encoding="utf-8"),
            stored,
        ]
    )
    for value in PLANTED:
        assert value not in surface
    assert "[REDACTED_SSN]" in stored
