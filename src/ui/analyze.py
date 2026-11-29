"""Analyze tab (M4 view: transcript, status line, summary and QA side by side). Wiring only."""

import gradio as gr

from src.services import pipeline
from src.utils.config import Config


def build_analyze_tab(config: Config) -> gr.Tab:
    samples = pipeline.list_samples(pipeline.SAMPLES_DIR)

    def analyze(
        audio_path: str | None, caller_id: str | None = None, department: str | None = None
    ) -> tuple[str, str, str, str]:
        view = pipeline.analyze_call(audio_path, caller_id, department, config=config)
        return (
            view.transcript_text,
            pipeline.format_call_view(view),
            view.summary_md,
            view.qa_md,
        )

    with gr.Tab("Analyze") as tab:
        audio = gr.Audio(type="filepath", sources=["upload", "microphone"], label="Call audio")
        picker = gr.Dropdown(
            choices=samples, label="Or pick a sample call", value=None, visible=bool(samples)
        )
        caller = gr.Textbox(label="Caller ID (optional)", value=None)
        dept = gr.Textbox(label="Department (optional)", value=None)
        button = gr.Button("Analyze Call", variant="primary")
        transcript = gr.Textbox(
            label="Transcript (PII redacted)", lines=15, show_copy_button=True, interactive=False
        )
        status = gr.Markdown()
        with gr.Row():
            summary = gr.Markdown()
            qa = gr.Markdown()
        picker.change(lambda path: path, inputs=picker, outputs=audio, api_name=False)
        button.click(
            analyze,
            inputs=[audio, caller, dept],
            outputs=[transcript, status, summary, qa],
            api_name="analyze",
        )
    return tab
