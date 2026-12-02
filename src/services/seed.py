"""Demo seeding for the public Space (REQ-SEC-06, SPEC §6, §13).

On `APP_ENV=space` with an empty `call_records`, the six bundled samples run through
`run_workflow` with the mock LLM (no `llm_call_made` rows, so the daily cap never sees them)
and `session_id=None`, so every viewer sees them. Seeding has no back door: the rows are
real pipeline output, with the same redaction and audit path (P1, P11).
"""

import logging
import threading
import time
from dataclasses import replace
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, func, select

from src.database.connection import session_scope
from src.database.models import CallRecord
from src.graph.state import AudioInput, PipelineState
from src.graph.workflow import compile_workflow, run_workflow
from src.services.pipeline import PIPELINE_LOCK
from src.utils.config import Config
from src.utils.llm_factory import get_llm

logger = logging.getLogger(__name__)


def _is_empty(engine: Engine) -> bool:
    with session_scope(engine) as session:
        return not session.scalar(select(func.count()).select_from(CallRecord))


def seed_demo_data(config: Config, engine: Engine, samples_dir: Path) -> int:
    """Run each sample (sorted) through the mock graph; return how many were seeded."""
    if config.app_env != "space" or not _is_empty(engine):
        return 0
    mock_config = replace(config, llm_provider="mock", session_id_salt=None)
    workflow = compile_workflow(mock_config, engine, llm_factory=partial(get_llm, provider="mock"))
    seeded = 0
    for sample in sorted(
        samples_dir.glob("*.mp3")
    ):  # the six bundled calls; fixtures are not seeded
        try:
            state: PipelineState = {
                "audio_input": AudioInput(audio_data=sample.read_bytes(), filename=sample.name),
                "status": "processing",
                "started_at": time.monotonic(),  # honest processing_seconds (ADR-020 #4)
                "session_id": None,
            }
            with PIPELINE_LOCK:  # one sample at a time: a visitor waits behind at most one
                run_workflow(workflow, state)
            seeded += 1
        except Exception as exc:  # noqa: BLE001 - never fatal; class name only (P11)
            logger.warning("seed sample failed: %s", type(exc).__name__)
    logger.info("seeded %d demo calls", seeded)
    return seeded


def start_seeding(config: Config, engine: Engine, samples_dir: Path) -> threading.Thread | None:
    """Start seeding in a daemon thread (after the server binds); `None` off the Space."""
    if config.app_env != "space":
        return None
    thread = threading.Thread(
        target=seed_demo_data, args=(config, engine, samples_dir), name="seed", daemon=True
    )
    thread.start()
    return thread
