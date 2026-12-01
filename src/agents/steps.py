"""Bind the node steps to a config, engine and LLM factory (SPEC §6, ADR-020 item 10).

`make_steps` returns plain closures that expose only `(state)`. `functools.partial` is not used:
LangGraph inspects the callable's signature and warns about a `config` parameter that is not
typed as `RunnableConfig`. No module-level state: every call builds independent closures.

The one `on_retry` hook (`llm_retry` audit rows) lives inside `summarize_and_qa_step`, which
falls back to it when no hook is given, so nothing extra is bound here.
"""

import functools
from collections.abc import Callable
from typing import Any

from langsmith import traceable, tracing_context
from sqlalchemy import Engine

from src.agents.intake import intake_step
from src.agents.report import error_step, report_step, supervisor_step
from src.agents.summarization import summarize_and_qa_step
from src.agents.transcription import injection_check_step, pii_redact_step, transcribe_step
from src.graph.state import PipelineState
from src.utils.config import Config

Step = Callable[[PipelineState], PipelineState]

# Tracing boundary (P11, REQ-SEC-05): `graph.workflow.run_workflow` switches tracing off around
# the whole graph.
# Only the nodes after `pii_redact_step` switch it back on, and only when the config says so
# (an environment variable alone never does), with the inputs and outputs cut down to the
# fields below. `intake`, `transcribe`, `injection_check`, `pii_redact` and `error` are never
# traced: their inputs hold the raw upload, caller ID, filename and unredacted transcript.
_TRACED_NODES = ("summarize_and_qa_step", "report_step", "supervisor_step")


def _redacted_view(state: object) -> dict[str, Any]:
    """The fields of a pipeline state that are safe to send to LangSmith.

    The call id, status and fixed error message; the transcript text only once `redacted` is
    set (so it holds placeholders, not PII); the summary and QA scores. Never the audio bytes,
    caller ID, department, filename, audio path or session id.
    """
    if not isinstance(state, dict):
        return {}
    view: dict[str, Any] = {}
    if (intake := state.get("intake")) is not None:
        view["call_id"] = intake.call_id
    for key in ("status", "error", "redacted"):
        if state.get(key) is not None:
            view[key] = state[key]
    if state.get("redacted") and (transcript := state.get("transcription")) is not None:
        view["transcript"] = transcript.full_text
    if (summary := state.get("summary")) is not None:
        view["summary"] = summary.model_dump(mode="json")
    if (qa := state.get("qa_scores")) is not None:
        view["qa"] = qa.model_dump(mode="json")
    return view


def _redacted_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    """`traceable(process_inputs=...)`: keep only the redacted view of the `state` argument."""
    return _redacted_view(inputs.get("state"))


def _redacted_outputs(outputs: Any) -> dict[str, Any]:
    """`traceable(process_outputs=...)`: the same redacted view of the returned state."""
    return _redacted_view(outputs)


def _traced(name: str, step: Step, config: Config) -> Step:
    """Wrap a post-redaction step: traced with redacted fields only, when config enables it."""
    traced = traceable(
        name=name,
        run_type="chain",
        process_inputs=_redacted_inputs,
        process_outputs=_redacted_outputs,
    )(step)

    @functools.wraps(step)  # `__wrapped__` is the raw closure, so tests can inspect it (ADR-020)
    def run(state: PipelineState) -> PipelineState:
        with tracing_context(enabled=config.langchain_tracing_v2):
            return traced(state)

    return run


def make_steps(
    config: Config,
    db_engine: Engine | None,
    llm_factory: Callable[..., Any] | None = None,
) -> dict[str, Step]:
    """The eight node steps keyed by graph node name, each taking only the state.

    Without `llm_factory` the summarise/QA step binds `get_llm` to this `config` itself, so
    provider and keys match the config given here.
    """

    def intake(state: PipelineState) -> PipelineState:
        return intake_step(state, config=config, db_engine=db_engine)

    def transcribe(state: PipelineState) -> PipelineState:
        return transcribe_step(state, config=config, db_engine=db_engine)

    def injection_check(state: PipelineState) -> PipelineState:
        return injection_check_step(state, config=config, db_engine=db_engine)

    def pii_redact(state: PipelineState) -> PipelineState:
        return pii_redact_step(state, config=config, db_engine=db_engine)

    def summarize_and_qa(state: PipelineState) -> PipelineState:
        return summarize_and_qa_step(
            state, config=config, db_engine=db_engine, llm_factory=llm_factory
        )

    def report(state: PipelineState) -> PipelineState:
        return report_step(state, config=config, db_engine=db_engine)

    def supervisor(state: PipelineState) -> PipelineState:
        return supervisor_step(state, config=config, db_engine=db_engine)

    def error(state: PipelineState) -> PipelineState:
        return error_step(state, config=config, db_engine=db_engine)

    steps: dict[str, Step] = {
        "intake_step": intake,
        "transcribe_step": transcribe,
        "injection_check_step": injection_check,
        "pii_redact_step": pii_redact,
        "summarize_and_qa_step": summarize_and_qa,
        "report_step": report,
        "supervisor_step": supervisor,
        "error_step": error,
    }
    for name in _TRACED_NODES:
        steps[name] = _traced(name, steps[name], config)
    return steps
