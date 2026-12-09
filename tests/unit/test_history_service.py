"""History service: viewer-scoped list and detail (REQ-UI-02, REQ-SEC-06, P8, P11)."""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from src.database.connection import session_scope
from src.database.models import CallRecord
from src.graph.state import (
    ActionItem,
    AudioProperties,
    CallReport,
    ComplianceFlag,
    IntakeResult,
    PIIScanResult,
    QADimensionScore,
    QAScoreResult,
    ResolutionStatus,
    SummaryResult,
    TranscriptionResult,
    TranscriptionSegment,
)
from src.services import history
from src.services.history import CallDetail, get_call_detail, list_calls, viewer_filter
from src.utils.config import Config, load_config

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
HASH = "ab" * 32


def _uid(name: str) -> str:
    """A deterministic UUID4-shaped call id for a readable test name."""
    return str(uuid.UUID(bytes=hashlib.md5(name.encode()).digest(), version=4))


def _cfg(app_env: str = "local", **extra: str) -> Config:
    env = {"APP_ENV": app_env, "LLM_PROVIDER": "mock", **extra}
    if app_env == "space":
        env["SESSION_ID_SALT"] = "s" * 32
    return load_config(env, dotenv=False)


def _report(
    call_id: str,
    status: str = "completed",
    flags: int = 0,
    flag_text: str = "No ID check",
    **over: Any,
) -> CallReport:
    call_id = _uid(call_id)
    dim = QADimensionScore(score=4, justification="Clear at 00:05.")
    seg = TranscriptionSegment(
        start=0.0, end=2.0, speaker="Customer", text="hello", confidence=0.9, low_confidence=False
    )
    failed = status == "failed"
    base: dict[str, Any] = {
        "call_id": call_id,
        "status": status,
        "intake": IntakeResult(
            call_id=call_id,
            validation_passed=True,
            audio_path="/x.wav",
            audio_hash=HASH,
            properties=AudioProperties(
                duration_seconds=10.0, sample_rate=16000, channels=1, format="wav"
            ),
            pii_scan=PIIScanResult(pii_detected=False, fields=[]),
        ),
        "transcription": None
        if failed
        else TranscriptionResult(
            call_id=call_id,
            audio_hash=HASH,
            segments=[seg],
            full_text="hello [REDACTED_SSN]",
            language="en",
            duration=10.0,
            avg_confidence=0.9,
            low_quality=False,
            cached=False,
        ),
        "summary": None
        if failed
        else SummaryResult(
            call_id=call_id,
            call_purpose="Billing question",
            key_discussion_points=["a", "b", "c"],
            action_items=[ActionItem(description="Refund", owner="Agent")],
            resolution_status=ResolutionStatus.RESOLVED,
            sentiment_trajectory="Better",
            entities=[],
        ),
        "qa": None
        if failed
        else QAScoreResult(
            call_id=call_id,
            professionalism=dim,
            empathy=dim,
            problem_resolution=dim,
            compliance=dim,
            communication_clarity=dim,
            compliance_flags=[
                ComplianceFlag(description=flag_text, severity="high", timestamp_ref="00:05")
                for _ in range(flags)
            ],
            overall_score=4.0,
        ),
        "error": "boom" if failed else None,
        "processing_seconds": 1.0,
        "created_at": NOW,
    }
    return CallReport(**{**base, **over})


def _add(
    engine: Engine,
    call_id: str,
    *,
    session_id: str | None = None,
    status: str = "completed",
    minutes: int = 0,
    filename: str | None = "call.wav",
    flags: int = 0,
    raw_json: str | None = "auto",
    transcript: str | None = "hello [REDACTED_SSN]",
    flag_text: str = "No ID check",
) -> None:
    report = _report(call_id, status, flags, flag_text)
    with session_scope(engine) as s:
        s.add(
            CallRecord(
                call_id=_uid(call_id),
                session_id=session_id,
                status=status,
                audio_filename=filename,
                transcript_text=transcript,
                summary_json=report.summary.model_dump_json() if report.summary else None,
                qa_scores_json=report.qa.model_dump_json() if report.qa else None,
                report_json=report.model_dump_json() if raw_json == "auto" else raw_json,
                processed_at=NOW + timedelta(minutes=minutes),
            )
        )


def test_list_calls_newest_first(db_engine: Engine) -> None:
    _add(db_engine, "old", minutes=0)
    _add(db_engine, "new", minutes=5, status="flagged_for_review", flags=2)
    rows = list_calls(db_engine, None, config=_cfg())
    assert [r[1] for r in rows] == ["call.wav", "call.wav"]
    assert rows[0][2] == "flagged_for_review"
    assert rows[0][3] == "4.00" and rows[0][4] == 2
    assert rows[1][3] == "4.00" and rows[1][4] == 0
    assert rows[0][0] > rows[1][0]
    # call_id is the 6th field: the UI opens the detail from it (SPEC §12.2 shows the first five)
    assert [len(r) for r in rows] == [6, 6] and [r[5] for r in rows] == [_uid("new"), _uid("old")]


def test_list_calls_failed_and_unparseable_rows(db_engine: Engine) -> None:
    _add(db_engine, "f", status="failed", minutes=2)
    _add(db_engine, "bad", minutes=1, raw_json="{not json", filename=None)
    _add(db_engine, "nojson", minutes=0, raw_json=None)
    rows = list_calls(db_engine, None, config=_cfg())
    assert [r[2] for r in rows] == ["failed", "completed", "completed"]
    assert rows[0][3] == "-" and rows[0][4] == 0
    assert rows[1][1] == "-" and rows[1][3] == "-" and rows[1][4] == 0
    assert rows[2][3] == "-"


def test_detail_has_downloads_for_completed(db_engine: Engine) -> None:
    _add(db_engine, "c1", flags=1)
    detail = get_call_detail(db_engine, _uid("c1"), None, config=_cfg())
    assert isinstance(detail, CallDetail)
    assert detail.status == "completed"
    assert detail.transcript_text == "[00:00] Customer: hello"  # speaker-labelled (UX-6)
    assert "Billing question" in (detail.summary_md or "")
    assert "Overall score" in (detail.qa_md or "")
    assert detail.pdf_path and Path(detail.pdf_path).read_bytes().startswith(b"%PDF")
    assert detail.json_path
    assert json.loads(Path(detail.json_path).read_text())["call_id"] == _uid("c1")
    # Same names as the Analyze downloads, so a saved file says which call it is.
    assert detail.pdf_path.endswith(f"_call_{_uid('c1')}.pdf")
    assert detail.json_path.endswith(f"_call_{_uid('c1')}.json")


def test_detail_masks_raw_pii_in_summary_and_qa_flags(db_engine: Engine) -> None:
    _add(db_engine, "p1", flags=1, flag_text="Agent read back 123-45-6789 aloud")
    detail = get_call_detail(db_engine, _uid("p1"), None, config=_cfg())
    assert detail is not None
    assert "123-45-6789" not in (detail.summary_md or "") + (detail.qa_md or "")
    assert "[REDACTED_SSN]" in (detail.qa_md or "")


def test_detail_failed_no_downloads(db_engine: Engine) -> None:
    _add(db_engine, "f1", status="failed", transcript=None)
    detail = get_call_detail(db_engine, _uid("f1"), None, config=_cfg())
    assert detail is not None
    assert detail.pdf_path is None and detail.json_path is None
    assert detail.summary_md == "❌ **Failed:** boom"  # the stored reason, not a blank pane
    assert detail.qa_md is None
    assert detail.transcript_text == ""


def test_detail_unknown_or_unparseable(db_engine: Engine) -> None:
    _add(db_engine, "bad", raw_json="{nope")
    assert get_call_detail(db_engine, _uid("missing"), None, config=_cfg()) is None
    detail = get_call_detail(db_engine, _uid("bad"), None, config=_cfg())
    assert detail is not None and detail.pdf_path is None and detail.summary_md is None


def test_detail_without_report_json(db_engine: Engine) -> None:
    _add(db_engine, "nj", raw_json=None)
    detail = get_call_detail(db_engine, _uid("nj"), None, config=_cfg())
    assert detail is not None and detail.pdf_path is None
    assert detail.transcript_text == "hello [REDACTED_SSN]"  # no segments: the stored text


def test_detail_transcript_falls_back_when_segments_are_empty(db_engine: Engine) -> None:
    report = _report("noseg")
    assert report.transcription is not None
    report = report.model_copy(
        update={"transcription": report.transcription.model_copy(update={"segments": []})}
    )
    _add(db_engine, "noseg", raw_json=report.model_dump_json())
    detail = get_call_detail(db_engine, _uid("noseg"), None, config=_cfg())
    assert detail is not None and detail.transcript_text == "hello [REDACTED_SSN]"


def test_detail_transcript_segments_are_masked_again(db_engine: Engine) -> None:
    """Defence in depth (P11): segment text goes through the PII patterns like the flat text."""
    report = _report("segpii")
    assert report.transcription is not None
    seg = report.transcription.segments[0].model_copy(update={"text": "ssn 123-45-6789"})
    report = report.model_copy(
        update={"transcription": report.transcription.model_copy(update={"segments": [seg]})}
    )
    _add(db_engine, "segpii", raw_json=report.model_dump_json())
    detail = get_call_detail(db_engine, _uid("segpii"), None, config=_cfg())
    assert detail is not None
    assert detail.transcript_text == "[00:00] Customer: ssn [REDACTED_SSN]"


def test_detail_sweeps_temp_dir(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    swept: list[tuple[int, float]] = []

    def spy(_dir: object, max_files: int, *, min_age_seconds: float) -> int:
        swept.append((max_files, min_age_seconds))
        return 0

    monkeypatch.setattr(history, "cleanup_rolling", spy)
    _add(db_engine, "c1")
    config = _cfg(TEMP_FILE_MAX="7", TEMP_FILE_GRACE_SECONDS="45")
    get_call_detail(db_engine, _uid("c1"), None, config=config)
    assert swept == [(7, 45)]  # the grace period spares in-flight uploads (M7 F5)


@pytest.mark.parametrize(
    ("app_env", "viewer", "expected"),
    [
        ("space", "A", {"seed", "a"}),
        ("space", None, {"seed"}),
        ("local", "A", {"seed", "a", "b"}),
        ("local", None, {"seed", "a", "b"}),
    ],
)
def test_viewer_filter(
    db_engine: Engine, app_env: str, viewer: str | None, expected: set[str]
) -> None:
    _add(db_engine, "seed", session_id=None)
    _add(db_engine, "a", session_id="A")
    _add(db_engine, "b", session_id="B")
    with session_scope(db_engine) as s:
        stmt = select(CallRecord.call_id).where(
            *viewer_filter(CallRecord.session_id, viewer, app_env)
        )
        assert set(s.scalars(stmt)) == {_uid(n) for n in expected}


def test_list_calls_uses_filter_on_space(db_engine: Engine) -> None:
    _add(db_engine, "seed", session_id=None, minutes=0)
    _add(db_engine, "b", session_id="B", minutes=1)
    cfg = _cfg("space")
    assert len(list_calls(db_engine, "A", config=cfg)) == 1
    assert len(list_calls(db_engine, "B", config=cfg)) == 2


def test_detail_of_other_session_is_none(db_engine: Engine) -> None:
    _add(db_engine, "b-call", session_id="B")
    _add(db_engine, "seeded", session_id=None)
    cfg = _cfg("space")
    assert get_call_detail(db_engine, _uid("b-call"), "A", config=cfg) is None
    assert get_call_detail(db_engine, _uid("b-call"), None, config=cfg) is None
    assert get_call_detail(db_engine, _uid("b-call"), "B", config=cfg) is not None
    assert get_call_detail(db_engine, _uid("seeded"), "A", config=cfg) is not None


def test_no_raw_pii_in_dashboard_or_history(db_engine: Engine) -> None:
    pii = "jane.doe@example.com 123-45-6789"
    _add(db_engine, "p1", filename=f"{pii}.wav", transcript=f"call {pii}")
    rows = list_calls(db_engine, None, config=_cfg())
    detail = get_call_detail(db_engine, _uid("p1"), None, config=_cfg())
    assert detail is not None
    blob = json.dumps(rows) + detail.transcript_text
    assert "jane.doe@example.com" not in blob and "123-45-6789" not in blob
    assert "[REDACTED_" in blob


def test_history_refresh_hides_call_id_column(db_engine: Engine) -> None:
    _add(db_engine, "a", minutes=1)
    table, full = history.history_refresh(db_engine, None, config=_cfg())
    assert history.HISTORY_HEADERS == ["Time", "File", "Status", "Score (/5)", "Flags"]
    assert [len(r) for r in table] == [5] and [len(r) for r in full] == [6]
    assert full[0][5] == _uid("a") and _uid("a") not in str(table)


def test_open_call_maps_row_index_to_detail(db_engine: Engine) -> None:
    _add(db_engine, "old", minutes=0)
    _add(db_engine, "new", minutes=5, flags=1)
    _, full = history.history_refresh(db_engine, None, config=_cfg())
    out = history.open_call(db_engine, full, 0, None, config=_cfg())
    assert len(out) == 5  # no separate flags output: format_qa already carries them
    transcript, summary, qa, pdf, js = out
    assert transcript == "[00:00] Customer: hello"
    assert "Billing question" in summary and "Overall score" in qa
    assert qa.count("No ID check") == 1
    assert any(icon in qa for icon in ("🔴", "⚠️", "ℹ️", "🔶"))
    assert pdf and js
    assert json.loads(Path(js).read_text())["call_id"] == _uid("new")


def test_open_call_prefers_the_shown_row_value_over_the_index(db_engine: Engine) -> None:
    """A sorted table can make the event index disagree with the stored rows; the shown
    values pick the call, the index is only the fallback."""
    _add(db_engine, "old", minutes=0)
    _add(db_engine, "new", minutes=5, flags=1)
    _, full = history.history_refresh(db_engine, None, config=_cfg())
    shown_old = full[1][:5]
    out = history.open_call(db_engine, full, 0, None, config=_cfg(), row_value=shown_old)
    assert json.loads(Path(out[4]).read_text())["call_id"] == _uid("old")
    unknown = history.open_call(db_engine, full, 0, None, config=_cfg(), row_value=["x"] * 5)
    assert json.loads(Path(unknown[4]).read_text())["call_id"] == _uid("new")


def test_open_call_bad_index_or_hidden_row(db_engine: Engine) -> None:
    _add(db_engine, "mine", session_id="s1")
    cfg = _cfg("space")
    empty = history.open_call(db_engine, [], 0, None, config=cfg)
    assert empty == ("", "", "", None, None)
    assert history.open_call(db_engine, [["t"] * 5 + [_uid("mine")]], -1, None, config=cfg) == empty
    stale = [["t"] * 5 + [_uid("mine")]]  # row from another viewer's stale state
    assert history.open_call(db_engine, stale, 0, "other", config=cfg) == empty


def test_open_call_no_flags_text(db_engine: Engine) -> None:
    _add(db_engine, "clean")
    _, full = history.history_refresh(db_engine, None, config=_cfg())
    assert (
        "No compliance issues detected."
        in history.open_call(db_engine, full, 0, None, config=_cfg())[2]
    )


def test_space_banner() -> None:
    assert history.SPACE_BANNER.startswith("Demo storage resets on restart.")
    # The seeded rows come from the mock LLM; say so, so they are not read as live results.
    assert "canned demo answers (mock LLM)" in history.SPACE_BANNER
    assert history.banner_for(_cfg("space")) == history.SPACE_BANNER
    assert history.banner_for(_cfg("local")) == ""


def test_detail_survives_a_download_write_failure(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Like the Analyze downloads: a failed write costs only the files, never the detail view."""
    _add(db_engine, "w1", flags=1)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full at /secret/path")

    monkeypatch.setattr(history, "write_temp", boom)
    detail = get_call_detail(db_engine, _uid("w1"), None, config=_cfg())
    assert detail is not None and detail.summary_md
    assert (detail.pdf_path, detail.json_path) == (None, None)
    assert "OSError" in caplog.text and "/secret/path" not in caplog.text


def test_history_times_are_labelled_utc(db_engine: Engine) -> None:
    _add(db_engine, "t1")
    _, full = history.history_refresh(db_engine, None, config=_cfg())
    assert full[0][0].endswith(" UTC")


def test_space_banner_says_history_is_per_session() -> None:
    assert "only the calls analysed in this browser session" in history.SPACE_BANNER


def test_failed_row_detail_says_why_it_failed(db_engine: Engine) -> None:
    """A failed call's detail is not blank: it shows the stored, fixed-text reason."""
    _add(db_engine, "x1", status="failed", transcript=None)  # the helper stores error "boom"
    detail = get_call_detail(db_engine, _uid("x1"), None, config=_cfg())
    assert detail is not None
    assert detail.summary_md == "❌ **Failed:** boom"
    assert (detail.pdf_path, detail.json_path) == (None, None)
