"""Summarization agent (SPEC §6, REQ-LLM-01, REQ-LLM-06/08/09; P1, P7, P9, P11).

``run_summarization`` turns a redacted transcript into a ``SummaryResult`` with one structured
LLM call. The transcript goes to the model only inside the delimited untrusted-data block, in the
human message; the system prompt comes from ``prompts/summarization.md``. ``call_id`` is set here
in Python, never by the model. ``summarize_and_qa_step`` wraps it and the QA agent for the
pipeline: it refuses unredacted input (P1) or an injection match (P2) before any LLM factory call,
writes the LLM audit rows (counts and class names only) and isolates failures (P6).

P11: logs carry counts, token numbers and class names only, never transcript text.
"""

import functools
import logging
from collections.abc import Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langsmith import tracing_context
from pydantic import create_model
from sqlalchemy import Engine

# allowed direction (SPEC §4.2): summarization → qa_scoring, the only agent-to-agent import
from src.agents.qa_scoring import load_prompt, run_qa_scoring
from src.graph.state import PipelineState, SummaryResult, TranscriptionResult
from src.security.audit import log_best_effort
from src.utils.config import Config, load_config
from src.utils.formatters import format_llm_transcript
from src.utils.llm_factory import RATE_LIMITED, LLMCallError, get_llm, invoke_structured

logger = logging.getLogger(__name__)

# The LLM-facing schema: SummaryResult without call_id. Reusing the field objects keeps every
# constraint identical. The mock fixtures are keyed by this class name, so it must not change.
SummaryLLMOutput = create_model(  # type: ignore[call-overload]
    "SummaryLLMOutput",
    __doc__="What the model returns for a summary; Python adds call_id.",
    **{
        name: (info.annotation, info)
        for name, info in SummaryResult.model_fields.items()
        if name != "call_id"
    },
)


class SummarizationError(LLMCallError):
    """The summary could not be produced (retries used up, or a non-retryable failure)."""


def run_summarization(
    transcript: TranscriptionResult,
    llm: BaseChatModel | None = None,
    max_retries: int | None = None,
    on_retry: Callable[[int, str], None] | None = None,
    *,
    config: Config | None = None,
    run_id: str | None = None,
) -> SummaryResult:
    """Summarize a (redacted) transcript. Raises ``SummarizationError`` on failure."""
    cfg = config or load_config()
    block, kept, total = format_llm_transcript(transcript.segments, cfg.llm_max_transcript_chars)
    if kept < total:
        logger.warning("transcript truncated kept=%d total=%d", kept, total)
    messages = [SystemMessage(content=load_prompt("summarization")), HumanMessage(content=block)]
    parsed, meta = invoke_structured(
        llm or get_llm(config=cfg),
        SummaryLLMOutput,
        messages,
        max_retries=cfg.max_retries_per_node if max_retries is None else max_retries,
        error_cls=SummarizationError,
        on_retry=on_retry,
        run_id=run_id,
    )
    logger.info(
        "summary done attempts=%d in_tokens=%s out_tokens=%s seconds=%.1f",
        meta["attempts"],
        meta["input_tokens"],
        meta["output_tokens"],
        meta["latency_s"],
    )
    return SummaryResult(call_id=transcript.call_id, **parsed.model_dump())


NOT_REDACTED_ERROR = "Analysis skipped: the transcript was not redacted."
INJECTION_SKIPPED_ERROR = "Analysis skipped: the transcript was flagged by the injection check."
GENERIC_ANALYSIS_ERROR = "Analysis failed. Please try again."
NODE_NAME = "summarize_and_qa"


def _model_name(config: Config) -> str:
    return str(getattr(config, f"{config.llm_provider}_model", ""))


def summarize_and_qa_step(
    state: PipelineState,
    *,
    config: Config,
    db_engine: Engine | None = None,
    llm_factory: Callable[..., BaseChatModel] | None = None,
    on_retry: Callable[[int, str], None] | None = None,
    **_: object,
) -> PipelineState:
    """Summarize, then QA-score, the redacted transcript (SPEC §4.2, §6).

    Guards come first and never touch the LLM factory: an earlier error returns the state
    unchanged; no redacted transcript (P1, truthiness only, ADR-015) or any injection match (P2)
    sets a fixed error. One `llm_call_made` row (provider and model) is written before the first
    call when the provider is not the mock, so failed analyses still count toward the cap.
    Failures set a fixed message (P6, P11): never the exception's own text. If only QA fails,
    the summary stays in the returned state.
    """
    if state.get("error"):
        return state
    if not state.get("redacted"):
        return {**state, "error": NOT_REDACTED_ERROR}
    if state.get("injection_matches"):
        return {**state, "error": INJECTION_SKIPPED_ERROR}
    intake = state.get("intake")
    if intake is None:  # called without intake: a fixed error, never a KeyError (P6)
        return {**state, "error": GENERIC_ANALYSIS_ERROR}
    call_id = intake.call_id
    out: PipelineState = {**state}

    sid = state.get("session_id")
    run_id = state.get("run_id", "-")

    def record_retry(attempt: int, error_name: str) -> None:
        log_best_effort(
            db_engine,
            call_id,
            "llm_retry",
            {"node": NODE_NAME, "attempt": attempt, "error": error_name},
            sid,
        )

    hook = on_retry or record_retry
    try:
        # The default factory is bound to this step's config, so provider and keys match it.
        factory = llm_factory or functools.partial(get_llm, config=config)
        llm = factory(fixture_key=intake.audio_hash)
        if config.llm_provider != "mock":
            log_best_effort(
                db_engine,
                call_id,
                "llm_call_made",
                {"provider": config.llm_provider, "model": _model_name(config)},
                sid,
            )
        redacted = state["transcription"]  # pii_redact_step replaced it with the redacted copy
        # An environment variable alone must not switch LangSmith tracing on (OQ6, P11).
        with tracing_context(enabled=config.langchain_tracing_v2):
            summary = run_summarization(redacted, llm, on_retry=hook, config=config, run_id=run_id)
            out["summary"] = summary
            log_best_effort(
                db_engine,
                call_id,
                "summary_completed",
                {
                    "action_items": len(summary.action_items),
                    "resolution": summary.resolution_status.value,
                },
                sid,
            )
            qa = run_qa_scoring(redacted, summary, llm, on_retry=hook, config=config, run_id=run_id)
        out["qa_scores"] = qa
        log_best_effort(
            db_engine,
            call_id,
            "qa_completed",
            {
                "overall": qa.overall_score,
                "flags": len(qa.compliance_flags),
                "critical": any(f.severity == "critical" for f in qa.compliance_flags),
            },
            sid,
        )
    except LLMCallError as exc:
        logger.error(
            "summarize_and_qa failed: run_id=%s %s rate_limited=%s",
            run_id,
            type(exc).__name__,
            exc.rate_limited,
        )
        out["error"] = RATE_LIMITED if exc.rate_limited else str(exc)
    except Exception as exc:  # noqa: BLE001 - per-node isolation (P6); class name only (P11)
        logger.error("summarize_and_qa failed: run_id=%s %s", run_id, type(exc).__name__)
        out["error"] = GENERIC_ANALYSIS_ERROR
    return out
