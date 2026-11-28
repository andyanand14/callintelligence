"""Analyze tab (M2 view: intake result). Wiring only."""

import gradio as gr

from src.services import pipeline
from src.utils.config import Config


def build_analyze_tab(config: Config) -> gr.Tab:
    samples = pipeline.list_samples(pipeline.SAMPLES_DIR)

    def analyze(
        audio_path: str | None, caller_id: str | None = None, department: str | None = None
    ) -> str:
        view = pipeline.analyze_intake(audio_path, caller_id, department, config=config)
        return pipeline.format_intake_view(view)

    with gr.Tab("Analyze") as tab:
        audio = gr.Audio(type="filepath", sources=["upload", "microphone"], label="Call audio")
        picker = gr.Dropdown(
            choices=samples, label="Or pick a sample call", value=None, visible=bool(samples)
        )
        caller = gr.Textbox(label="Caller ID (optional)", value=None)
        dept = gr.Textbox(label="Department (optional)", value=None)
        button = gr.Button("Analyze Call", variant="primary")
        result = gr.Markdown()
        picker.change(lambda path: path, inputs=picker, outputs=audio, api_name=False)
        button.click(analyze, inputs=[audio, caller, dept], outputs=result, api_name="analyze")
    return tab
