"""Bind the node steps to a config, engine and LLM factory (SPEC §6, ADR-020 item 10).

`make_steps` returns plain closures that expose only `(state)`. `functools.partial` is not used:
LangGraph inspects the callable's signature and warns about a `config` parameter that is not
typed as `RunnableConfig`. No module-level state: every call builds independent closures.

The one `on_retry` hook (`llm_retry` audit rows) lives inside `summarize_and_qa_step`, which
falls back to it when no hook is given, so nothing extra is bound here.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine

from src.agents.intake import intake_step
from src.agents.report import error_step, report_step, supervisor_step
from src.agents.summarization import summarize_and_qa_step
from src.agents.transcription import injection_check_step, pii_redact_step, transcribe_step
from src.graph.state import PipelineState
from src.utils.config import Config
from src.utils.llm_factory import get_llm

Step = Callable[[PipelineState], PipelineState]


def make_steps(
    config: Config,
    db_engine: Engine | None,
    llm_factory: Callable[..., Any] | None = None,
) -> dict[str, Step]:
    """The eight node steps keyed by graph node name, each taking only the state.

    `get_llm` (the `compile_workflow` default) is passed on as "no factory": the step then
    binds it to this `config` itself, so provider and keys match the config given here.
    """
    factory = None if llm_factory is get_llm else llm_factory

    def intake(state: PipelineState) -> PipelineState:
        return intake_step(state, config=config, db_engine=db_engine)

    def transcribe(state: PipelineState) -> PipelineState:
        return transcribe_step(state, config=config, db_engine=db_engine)

    def injection_check(state: PipelineState) -> PipelineState:
        return injection_check_step(state, config=config, db_engine=db_engine)

    def pii_redact(state: PipelineState) -> PipelineState:
        return pii_redact_step(state, config=config, db_engine=db_engine)

    def summarize_and_qa(state: PipelineState) -> PipelineState:
        return summarize_and_qa_step(state, config=config, db_engine=db_engine, llm_factory=factory)

    def report(state: PipelineState) -> PipelineState:
        return report_step(state, config=config, db_engine=db_engine)

    def supervisor(state: PipelineState) -> PipelineState:
        return supervisor_step(state, config=config, db_engine=db_engine)

    def error(state: PipelineState) -> PipelineState:
        return error_step(state, config=config, db_engine=db_engine)

    return {
        "intake_step": intake,
        "transcribe_step": transcribe,
        "injection_check_step": injection_check,
        "pii_redact_step": pii_redact,
        "summarize_and_qa_step": summarize_and_qa,
        "report_step": report,
        "supervisor_step": supervisor,
        "error_step": error,
    }
