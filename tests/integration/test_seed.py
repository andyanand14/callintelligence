"""M6 S4: seeding the Space demo data through `run_workflow` (REQ-SEC-06, SPEC §6, §13)."""

import re
import threading
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry, CallRecord
from src.graph import workflow as workflow_module
from src.services import pipeline, seed
from src.utils.config import load_config
from tests.helpers import SALT, SAMPLES, _whisper

SPACE = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "APP_ENV": "space", "SESSION_ID_SALT": SALT}


def _space_config(**env: str):
    return load_config({**SPACE, **env}, dotenv=False)


def _whisper_every_run(monkeypatch: pytest.MonkeyPatch):
    """The shared fake yields its segments once; seeding runs six samples, so replay them."""
    model = _whisper(monkeypatch)
    once = model.transcribe.return_value
    segments = list(once[0])
    model.transcribe.side_effect = lambda *a, **k: (iter(segments), once[1])
    return model


def _records(engine: Engine) -> list[CallRecord]:
    with session_scope(engine) as s:
        return list(s.scalars(select(CallRecord)).all())


def test_seed_runs_six_samples_through_run_workflow(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    _whisper_every_run(monkeypatch)
    seen: list[str] = []
    real = workflow_module.run_workflow

    def spy(workflow, state, **kw):
        seen.append(state["audio_input"].filename)
        return real(workflow, state, **kw)

    monkeypatch.setattr(seed, "run_workflow", spy)
    assert seed.seed_demo_data(_space_config(), db_engine, SAMPLES) == seed.SeedCounts(ok=6)
    assert seen == sorted(seen) and len(seen) == 6
    assert len(_records(db_engine)) == 6


def test_seed_rows_have_null_session(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    _whisper_every_run(monkeypatch)
    seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert {r.session_id for r in _records(db_engine)} == {None}
    with session_scope(db_engine) as s:
        assert {a.session_id for a in s.scalars(select(AuditLogEntry)).all()} == {None}


def test_seed_skips_when_records_exist(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    _whisper_every_run(monkeypatch)
    cfg = _space_config()
    assert seed.seed_demo_data(cfg, db_engine, SAMPLES).seeded == 6
    assert seed.seed_demo_data(cfg, db_engine, SAMPLES).seeded == 0
    assert len(_records(db_engine)) == 6


@pytest.mark.parametrize("app_env", ["local", "docker"])
def test_seed_only_on_space(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, app_env: str
) -> None:
    _whisper_every_run(monkeypatch)
    cfg = load_config({"LLM_PROVIDER": "mock", "APP_ENV": app_env}, dotenv=False)
    assert seed.seed_demo_data(cfg, db_engine, SAMPLES) == seed.SeedCounts()
    assert _records(db_engine) == []
    assert seed.start_seeding(cfg, db_engine, SAMPLES) is None


def test_seed_writes_no_llm_call_made(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    """Cap break-check: a real-provider config must still seed with the mock (no cap rows)."""
    _whisper_every_run(monkeypatch)
    seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    with session_scope(db_engine) as s:
        actions = set(s.scalars(select(AuditLogEntry.action)).all())
    assert "llm_call_made" not in actions


def test_seed_failure_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    _whisper_every_run(monkeypatch)
    real = workflow_module.run_workflow
    calls = {"n": 0}

    def flaky(workflow, state, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom secret-pii-123")
        return real(workflow, state, **kw)

    monkeypatch.setattr(seed, "run_workflow", flaky)
    with caplog.at_level("WARNING"):
        counts = seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert (
        counts == seed.SeedCounts(ok=5, failed=0) and counts.seeded == 5
    )  # the raise counts in neither
    assert "RuntimeError" in caplog.text and "secret-pii-123" not in caplog.text


def test_seed_missing_samples_dir_is_zero(db_engine: Engine, tmp_path: Path) -> None:
    assert seed.seed_demo_data(_space_config(), db_engine, tmp_path / "nope").seeded == 0


def test_seed_holds_the_pipeline_lock_per_sample(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    _whisper_every_run(monkeypatch)
    held: list[bool] = []
    real = workflow_module.run_workflow

    def spy(workflow, state, **kw):
        held.append(pipeline.PIPELINE_LOCK.locked())
        return real(workflow, state, **kw)

    monkeypatch.setattr(seed, "run_workflow", spy)
    seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert held == [True] * 6


def test_process_call_holds_the_pipeline_lock(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    _whisper_every_run(monkeypatch)
    held: list[bool] = []
    real = pipeline.run_workflow

    def spy(workflow, state, **kw):
        held.append(pipeline.PIPELINE_LOCK.locked())
        return real(workflow, state, **kw)

    monkeypatch.setattr(pipeline, "run_workflow", spy)
    cfg = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    wf = pipeline.compile_workflow(cfg, db_engine)
    pipeline.process_call(SAMPLES / "01_normal.mp3", workflow=wf, config=cfg, db_engine=db_engine)
    assert held == [True]


def test_seed_thread_is_daemon_and_after_launch(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    started = threading.Event()
    monkeypatch.setattr(seed, "seed_demo_data", lambda *a, **k: started.set() or seed.SeedCounts())
    thread = seed.start_seeding(_space_config(), db_engine, SAMPLES)
    assert thread is not None and thread.daemon is True
    assert started.wait(timeout=5), "seed thread never started seed_demo_data within 5 s"
    thread.join(5)
    assert not thread.is_alive(), "seed thread still running after the patched seeding returned"


def test_seed_states_carry_started_at_and_rows_are_real_results(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    """Seeded rows must look like real calls: a start time for `processing_seconds`, and a
    finished pipeline (not the error node) for a benign transcript."""
    model = _whisper(monkeypatch)
    once = model.transcribe.return_value  # the shared fake yields its segments only once
    segments = list(once[0])
    model.transcribe.side_effect = lambda *a, **k: (iter(segments), once[1])
    starts: list[object] = []
    real = workflow_module.run_workflow

    def spy(workflow, state, **kw):
        starts.append(state.get("started_at"))
        return real(workflow, state, **kw)

    monkeypatch.setattr(seed, "run_workflow", spy)
    seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert len(starts) == 6 and all(isinstance(s, float) for s in starts)
    assert {r.status for r in _records(db_engine)} <= {"completed", "flagged_for_review"}


def test_seeded_runs_log_a_real_run_id(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-OBS-04: each seeded sample gets its own id, so its log lines never say run_id=-."""
    _whisper_every_run(monkeypatch)
    with caplog.at_level("INFO"):
        seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    ids = set(re.findall(r"run_id=([0-9a-f]{12})\b", caplog.text))
    assert len(ids) == 6, caplog.text
    assert "run_id=-" not in caplog.text


def test_seed_completion_is_logged_with_a_count_only(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-OBS-04: the seeding pipeline event is logged (count only, no file names)."""
    _whisper_every_run(monkeypatch)
    with caplog.at_level("INFO", logger="src.services.seed"):
        seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert "seeded 6 demo calls (6 completed or flagged, 0 failed)" in caplog.text
    assert "01_normal" not in caplog.text


def test_seed_counts_runs_by_outcome(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """A run that ends `failed` (e.g. 04_injection) is stored but not counted as completed."""
    _whisper_every_run(monkeypatch)
    real = workflow_module.run_workflow

    def failing_injection(workflow, state, **kw):
        out = real(workflow, state, **kw)
        if state["audio_input"].filename.startswith("04_"):
            out["status"] = "failed"
        return out

    monkeypatch.setattr(seed, "run_workflow", failing_injection)
    with caplog.at_level("INFO", logger="src.services.seed"):
        counts = seed.seed_demo_data(_space_config(), db_engine, SAMPLES)
    assert counts == seed.SeedCounts(ok=5, failed=1) and counts.seeded == 6
    assert "seeded 6 demo calls (5 completed or flagged, 1 failed)" in caplog.text


def test_seed_logs_a_skip_line_when_records_exist(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """The CI restart check waits for this line and requires exactly one "seeded" line."""
    _whisper_every_run(monkeypatch)
    cfg = _space_config()
    seed.seed_demo_data(cfg, db_engine, SAMPLES)
    caplog.clear()
    with caplog.at_level("INFO", logger="src.services.seed"):
        assert seed.seed_demo_data(cfg, db_engine, SAMPLES).seeded == 0
    assert "demo seeding skipped: call_records not empty" in caplog.text
    assert "seeded " not in caplog.text
