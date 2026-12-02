"""Demo seeding for the public Space (REQ-SEC-06, SPEC §6, §13).

On `APP_ENV=space` with an empty `call_records`, the six bundled samples run through
`run_workflow` with the mock LLM (no `llm_call_made` rows, so the daily cap never sees them)
and `session_id=None`, so every viewer sees them. Seeding has no back door: the rows are
real pipeline output, with the same redaction and audit path (P1, P11).
"""

import logging
import threading
import time
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, func, select

from src.database.connection import session_scope
from src.database.models import CallRecord
from src.graph.state import AudioInput, PipelineState
from src.graph.workflow import compile_workflow, run_workflow
from src.services.pipeline import PIPELINE_LOCK, new_run_id
from src.utils.config import Config
from src.utils.llm_factory import get_llm

logger = logging.getLogger(__name__)


def _is_empty(engine: Engine) -> bool:
    with session_scope(engine) as session:
        return not session.scalar(select(func.count()).select_from(CallRecord))


@dataclass(frozen=True)
class SeedCounts:
    """Seeding outcome: `ok` runs ended completed or flagged, `failed` runs ended in the error
    node (still stored as a record). A sample that raised counts in neither (it is warned)."""

    ok: int = 0
    failed: int = 0

    @property
    def seeded(self) -> int:
        """Runs that stored a call record."""
        return self.ok + self.failed


def seed_demo_data(config: Config, engine: Engine, samples_dir: Path) -> SeedCounts:
    """Run each sample (sorted) through the mock graph; return the runs counted by outcome."""
    if config.app_env != "space":
        return SeedCounts()
    if not _is_empty(engine):
        logger.info("demo seeding skipped: call_records not empty")
        return SeedCounts()
    mock_config = replace(config, llm_provider="mock", session_id_salt=None)
    workflow = compile_workflow(mock_config, engine, llm_factory=partial(get_llm, provider="mock"))
    ok = failed = 0
    for sample in sorted(
        samples_dir.glob("*.mp3")
    ):  # the six bundled calls; fixtures are not seeded
        try:
            state: PipelineState = {
                "audio_input": AudioInput(audio_data=sample.read_bytes(), filename=sample.name),
                "status": "processing",
                "started_at": time.monotonic(),  # honest processing_seconds (ADR-020 #4)
                "session_id": None,
                "run_id": new_run_id(),  # seeded log lines carry a real id, not "-"
            }
            with PIPELINE_LOCK:  # one sample at a time: a visitor waits behind at most one
                final = run_workflow(workflow, state)
            if final.get("status") == "failed":
                failed += 1
            else:
                ok += 1
        except Exception as exc:  # noqa: BLE001 - never fatal; class name only (P11)
            logger.warning("seed sample failed: %s", type(exc).__name__)
    counts = SeedCounts(ok=ok, failed=failed)
    logger.info(
        "seeded %d demo calls (%d completed or flagged, %d failed)", counts.seeded, ok, failed
    )
    return counts


def start_seeding(config: Config, engine: Engine, samples_dir: Path) -> threading.Thread | None:
    """Start seeding in a daemon thread (after the server binds); `None` off the Space."""
    if config.app_env != "space":
        return None
    thread = threading.Thread(
        target=seed_demo_data, args=(config, engine, samples_dir), name="seed", daemon=True
    )
    thread.start()
    return thread
