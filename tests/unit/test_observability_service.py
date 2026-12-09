"""Observability service: metrics, 20 audit events, LangSmith status (REQ-OBS-01..03, SEC-06)."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph.state import ComplianceFlag, QADimensionScore, QAScoreResult
from src.services import observability
from src.services.observability import get_observability_dashboard
from src.utils.config import Config, load_config

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _cfg(app_env: str = "local", **extra: str) -> Config:
    env = {"APP_ENV": app_env, "LLM_PROVIDER": "mock", **extra}
    if app_env == "space":
        env["SESSION_ID_SALT"] = "s" * 32
    return load_config(env, dotenv=False)


def _qa_json(overall: float, flags: int) -> str:
    dim = QADimensionScore(score=4, justification="Clear at 00:05.")
    return QAScoreResult(
        call_id="c",
        professionalism=dim,
        empathy=dim,
        problem_resolution=dim,
        compliance=dim,
        communication_clarity=dim,
        compliance_flags=[
            ComplianceFlag(description="x", severity="low", timestamp_ref="00:01")
            for _ in range(flags)
        ],
        overall_score=overall,
    ).model_dump_json()


def _call(
    engine: Engine,
    n: int,
    status: str,
    *,
    overall: float | None = None,
    flags: int = 0,
    session_id: str | None = None,
    qa_json: str | None = "auto",
) -> None:
    if qa_json == "auto":
        qa_json = _qa_json(overall, flags) if overall is not None else None
    with session_scope(engine) as s:
        s.add(
            CallRecord(
                call_id=f"call-{n}",
                session_id=session_id,
                status=status,
                qa_scores_json=qa_json,
                processed_at=NOW,
            )
        )


def _audit(
    engine: Engine,
    n: int,
    *,
    action: str = "completed",
    session_id: str | None = None,
    details: str | None = "{}",
) -> None:
    with session_scope(engine) as s:
        s.add(
            AuditLogEntry(
                call_id=f"call-{n}",
                session_id=session_id,
                action=action,
                details=details,
                timestamp=NOW + timedelta(seconds=n),
            )
        )


def test_metrics(db_engine: Engine) -> None:
    _call(db_engine, 1, "completed", overall=4.0, flags=1)
    _call(db_engine, 2, "completed", overall=3.0)
    _call(db_engine, 3, "flagged_for_review", overall=2.0, flags=2)
    _call(db_engine, 4, "failed")
    _audit(db_engine, 1)
    _audit(db_engine, 2)
    metrics, _, _ = get_observability_dashboard(db_engine, None, config=_cfg())
    assert "**Total calls:** 4" in metrics
    assert "**Completed:** 2" in metrics
    assert "**Failed:** 1" in metrics
    assert "**Flagged for review:** 1" in metrics
    assert "**Success rate:** 75.0%" in metrics
    assert "**Average QA score (completed):** 3.50" in metrics
    assert "**Compliance flags:** 3" in metrics
    assert "**Audit events:** 2" in metrics


def test_metrics_empty_db(db_engine: Engine) -> None:
    metrics, langsmith, rows = get_observability_dashboard(db_engine, None, config=_cfg())
    assert "**Total calls:** 0" in metrics
    assert "**Success rate:** n/a" in metrics
    assert "**Average QA score (completed):** n/a" in metrics
    assert "**Compliance flags:** 0" in metrics
    assert "**Audit events:** 0" in metrics
    assert rows == []
    assert langsmith == "LangSmith tracing: disabled"


def test_metrics_ignore_unreadable_qa(db_engine: Engine) -> None:
    _call(db_engine, 1, "completed", qa_json=None)
    _call(db_engine, 2, "completed", qa_json="{broken")
    _call(db_engine, 3, "flagged_for_review", overall=2.0, flags=1)
    metrics, _, _ = get_observability_dashboard(db_engine, None, config=_cfg())
    assert "**Average QA score (completed):** n/a" in metrics
    assert "**Compliance flags:** 1" in metrics


def test_event_headers_match_spec() -> None:
    from src.ui.observability import EVENT_HEADERS

    assert EVENT_HEADERS == ["Timestamp", "Call ID", "Action", "Details"]  # REQ-OBS-02


def test_recent_20(db_engine: Engine) -> None:
    for n in range(25):
        _audit(db_engine, n, action="completed", details=json.dumps({"n": n}))
    _, _, rows = get_observability_dashboard(db_engine, None, config=_cfg())
    assert len(rows) == 20
    assert [r[1] for r in rows] == [f"call-{n}" for n in range(24, 4, -1)]
    assert rows[0][2] == "completed" and rows[0][3] == '{"n": 24}'
    assert rows[0][0] > rows[1][0]


def test_recent_rows_handle_missing_details(db_engine: Engine) -> None:
    _audit(db_engine, 1, details=None)
    _, _, rows = get_observability_dashboard(db_engine, None, config=_cfg())
    assert rows[0][3] == ""


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "LangSmith tracing: disabled"),
        (
            {"LANGCHAIN_TRACING_V2": "true", "LANGCHAIN_PROJECT": "demo"},
            "LangSmith tracing: enabled — project [`demo`](https://smith.langchain.com/projects)",
        ),
        (
            {
                "LANGCHAIN_TRACING_V2": "true",
                "LANGSMITH_UI_URL": "https://ls.example/",
            },
            "LangSmith tracing: enabled — project "
            "[`callintelligence`](https://ls.example/projects)",
        ),
    ],
)
def test_langsmith_status(db_engine: Engine, env: dict[str, str], expected: str) -> None:
    _, langsmith, _ = get_observability_dashboard(db_engine, None, config=_cfg(**env))
    assert langsmith == expected


def test_one_session_scope(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    _call(db_engine, 1, "completed", overall=4.0)
    _audit(db_engine, 1)
    entered: list[int] = []

    @contextmanager
    def counting(engine: Engine) -> Iterator[Session]:
        entered.append(1)
        with session_scope(engine) as session:
            yield session

    monkeypatch.setattr(observability, "session_scope", counting)
    get_observability_dashboard(db_engine, None, config=_cfg())
    assert entered == [1]


@pytest.mark.parametrize(
    ("app_env", "viewer", "calls", "events"),
    [
        ("space", "A", 2, 2),
        ("space", None, 1, 1),
        ("local", "A", 3, 3),
    ],
)
def test_viewer_filter_applies_to_counts_and_events(
    db_engine: Engine, app_env: str, viewer: str | None, calls: int, events: int
) -> None:
    for n, sid in enumerate([None, "A", "B"]):
        _call(db_engine, n, "completed", overall=4.0, session_id=sid)
        _audit(db_engine, n, session_id=sid)
    metrics, _, rows = get_observability_dashboard(db_engine, viewer, config=_cfg(app_env))
    assert f"**Total calls:** {calls}" in metrics
    assert f"**Audit events:** {events}" in metrics
    assert len(rows) == events


def test_no_raw_pii_in_dashboard_or_history(db_engine: Engine) -> None:
    _audit(db_engine, 1, details=json.dumps({"note": "jane.doe@example.com 123-45-6789"}))
    metrics, langsmith, rows = get_observability_dashboard(db_engine, None, config=_cfg())
    blob: Any = metrics + langsmith + json.dumps(rows)
    assert "jane.doe@example.com" not in blob and "123-45-6789" not in blob
    assert "[REDACTED_" in blob


def test_space_metrics_say_the_seeded_rows_are_mock(db_engine: Engine) -> None:
    space, _, _ = get_observability_dashboard(db_engine, "A", config=_cfg("space"))
    local, _, _ = get_observability_dashboard(db_engine, None, config=_cfg())
    assert "pre-loaded sample rows use canned demo answers (mock LLM)" in space
    assert "mock LLM" not in local


def test_event_times_are_labelled_utc(db_engine: Engine) -> None:
    _audit(db_engine, 1)
    _, _, rows = get_observability_dashboard(db_engine, None, config=_cfg())
    assert rows[0][0].endswith(" UTC")


def test_space_note_says_metrics_are_per_session(db_engine: Engine) -> None:
    space, _, _ = get_observability_dashboard(db_engine, "A", config=_cfg("space"))
    assert "only the calls analysed in this browser session" in space
