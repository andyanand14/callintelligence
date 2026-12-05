"""The pipeline StateGraph (SPEC §4.2): nodes, conditional edges, compile.

Wiring only: the steps come from `agents.steps.make_steps`, the routing from `graph.edges`.
Compiled once at startup, with no checkpointer.

Tracing (P11): `run_workflow` runs the graph under `tracing_context(enabled=False)`;
`make_steps` re-enables it only for the nodes after `pii_redact_step`, with redacted inputs.
`error_step` is never traced. `run_workflow` is the one entry point: a single run of the
compiled graph (equivalent to `workflow.invoke(state)`, streamed so the UI can time each stage),
wrapped with tracing off. Callers do not run the compiled graph any other way, because the graph
and node runs would otherwise carry the raw upload and transcript whenever tracing is on.
"""

from collections.abc import Callable, Iterable
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context
from sqlalchemy import Engine

from src.agents.steps import make_steps
from src.graph.edges import (
    route_after_injection,
    route_after_intake,
    route_after_pii,
    route_after_qa,
    route_after_transcription,
)
from src.graph.state import PipelineState
from src.utils.config import Config


def compile_workflow(
    config: Config,
    db_engine: Engine | None,
    llm_factory: Callable[..., Any] | None = None,
) -> CompiledStateGraph:
    """Build and compile the eight-node graph; the steps are bound by `make_steps`.

    Without `llm_factory` the summarise/QA step binds `get_llm` to `config` itself.
    """
    steps = make_steps(config, db_engine, llm_factory)
    graph = StateGraph(PipelineState)
    for name, step in steps.items():
        graph.add_node(name, step)
    graph.add_edge(START, "intake_step")
    graph.add_conditional_edges(
        "intake_step",
        route_after_intake,
        {"transcribe": "transcribe_step", "error": "error_step"},
    )
    graph.add_conditional_edges(
        "transcribe_step",
        route_after_transcription,
        {"injection_check": "injection_check_step", "error": "error_step"},
    )
    graph.add_conditional_edges(
        "injection_check_step",
        route_after_injection,
        {"pii_redact": "pii_redact_step", "error": "error_step"},
    )
    graph.add_conditional_edges(
        "pii_redact_step",
        route_after_pii,
        {"summarize_qa": "summarize_and_qa_step", "error": "error_step"},
    )
    graph.add_conditional_edges(
        "summarize_and_qa_step",
        route_after_qa,
        {
            "report": "report_step",
            "supervisor_review": "supervisor_step",
            "error": "error_step",
        },
    )
    for terminal in ("report_step", "supervisor_step", "error_step"):
        graph.add_edge(terminal, END)
    return graph.compile()


def run_workflow(
    workflow: CompiledStateGraph,
    state: PipelineState,
    *,
    on_update: Callable[[Iterable[str]], None] | None = None,
) -> PipelineState:
    """Run the compiled graph with tracing off (P11) and return the final state.

    `state` is updated in place after every node, so if a node raises, the caller's `state`
    still holds the last good state. `on_update(node_names)` is called each time one or more
    nodes finish (used for per-stage timing). The result is what `invoke` would return.
    """
    with tracing_context(enabled=False):
        for mode, chunk in workflow.stream(dict(state), stream_mode=["updates", "values"]):
            if mode == "values":
                state.update(chunk)
            elif on_update is not None:
                on_update(list(chunk))
    return state
