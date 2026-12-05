"""REQ-SEC-06: viewer A never sees viewer B's calls; seeded rows (NULL session) show to both."""

import pytest
from sqlalchemy import Engine

from src.graph.workflow import compile_workflow
from src.services import demo_limits, history
from src.services.pipeline import process_call
from src.utils.config import load_config
from tests.helpers import SALT, SAMPLES, _whisper


def test_session_scope(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    _whisper(monkeypatch)
    demo_limits.reset_rate_windows()
    config = load_config(
        {"LLM_PROVIDER": "mock", "APP_ENV": "space", "SESSION_ID_SALT": SALT}, dotenv=False
    )
    workflow = compile_workflow(config, db_engine)
    # a seeded row: no session id (as `seed.py` writes it). On the Space a call without a
    # session hash is refused (M7 F6), so this row is written with an off-Space config.
    local = load_config({"LLM_PROVIDER": "mock", "APP_ENV": "docker"}, dotenv=False)
    seeded = process_call(
        SAMPLES / "01_normal.mp3",
        workflow=compile_workflow(local, db_engine),
        config=local,
        db_engine=db_engine,
    )
    mine = process_call(
        SAMPLES / "02_pii_card.mp3",
        session_hash="A",
        workflow=workflow,
        config=config,
        db_engine=db_engine,
    )
    theirs = process_call(
        SAMPLES / "03_compliance_no_id_check.mp3",
        session_hash="B",
        workflow=workflow,
        config=config,
        db_engine=db_engine,
    )
    ids = {seeded.call_id, mine.call_id, theirs.call_id}
    assert None not in ids

    def seen(session_hash: str) -> set[str]:
        sid = demo_limits.viewer_session_id(config, session_hash)
        return {r[-1] for r in history.list_calls(db_engine, sid, config=config)}

    assert mine.call_id in seen("A") and theirs.call_id not in seen("A")
    assert theirs.call_id in seen("B") and mine.call_id not in seen("B")
    assert seeded.call_id in seen("A") and seeded.call_id in seen("B")
