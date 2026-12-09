"""Analyze Call tab (M5: transcript, status line, summary and QA, PDF and JSON downloads).

Wiring only: the compiled workflow and the engine arrive from `app.py` and go straight to
`process_call`; the Gradio session hash is passed on and hashed there (P11).
"""

from typing import Any

import gradio as gr
from gradio.events import Dependency
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine

from src.services import demo_limits, pipeline, views
from src.utils.config import Config


def build_analyze_tab(
    config: Config, workflow: CompiledStateGraph, db_engine: Engine
) -> tuple[gr.Tab, Dependency]:
    """The tab and its Analyze event, so History can refresh with `.then` once it completes."""
    samples = views.list_samples(views.SAMPLES_DIR)

    def analyze(
        audio_path: str | None,
        caller_id: str | None = None,
        department: str | None = None,
        request: gr.Request | None = None,
    ) -> tuple[str, str, str, str, str | None, str | None]:
        result = pipeline.process_call(
            audio_path,
            caller_id,
            department,
            request.session_hash if request is not None else None,
            workflow=workflow,
            config=config,
            db_engine=db_engine,
        )
        return (
            result.transcript_text,
            views.format_call_view(result),
            result.summary_md,
            result.qa_md,
            result.pdf_path,
            result.json_path,
        )

    def show(audio_path: str | None) -> dict[str, Any]:
        return gr.update(value=pipeline.processing_message(audio_path), visible=True)

    def hide() -> dict[str, Any]:
        return gr.update(visible=False)

    with gr.Tab("Analyze Call") as tab:
        banner = demo_limits.demo_banner(config)
        if banner:
            gr.Markdown(banner)
        audio = gr.Audio(type="filepath", sources=["upload", "microphone"], label="Call audio")
        picker = gr.Dropdown(
            choices=samples, label="Or pick a sample call", value=None, visible=bool(samples)
        )
        caller = gr.Textbox(label="Caller ID (optional)", value=None)
        dept = gr.Textbox(label="Department (optional)", value=None)
        button = gr.Button("Analyze Call", variant="primary")
        processing = gr.Markdown(visible=False, elem_id="processing-status")
        transcript = gr.Textbox(
            label="Transcript (PII redacted)", lines=15, show_copy_button=True, interactive=False
        )
        status = gr.Markdown()
        with gr.Row():
            summary = gr.Markdown()
            qa = gr.Markdown()
        with gr.Row():
            pdf_file = gr.File(label="PDF report", interactive=False)
            json_file = gr.File(label="JSON report", interactive=False)
        picker.change(lambda path: path, inputs=picker, outputs=audio, api_name=False)
        analyzed = (
            button.click(show, inputs=audio, outputs=processing, api_name=False)
            .then(
                analyze,
                inputs=[audio, caller, dept],
                outputs=[transcript, status, summary, qa, pdf_file, json_file],
                api_name="analyze",
            )
            .then(hide, outputs=processing, api_name=False)
        )
    return tab, analyzed
