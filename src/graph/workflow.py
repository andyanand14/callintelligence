"""The pipeline StateGraph (SPEC §4.2): nodes, conditional edges, compile.

Wiring only: the steps come from `agents.steps.make_steps`, the routing from `graph.edges`.
Compiled once at startup, with no checkpointer. Tracing (P11): `process_call` runs the graph
under `tracing_context(enabled=False)`; `make_steps` re-enables it only for the nodes after
`pii_redact_step`, with redacted inputs. `error_step` is never traced.
"""

from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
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
from src.utils.llm_factory import get_llm


def compile_workflow(
    config: Config,
    db_engine: Engine | None,
    llm_factory: Callable[..., Any] | None = get_llm,
) -> CompiledStateGraph:
    """Build and compile the eight-node graph; the steps are bound by `make_steps`."""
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
