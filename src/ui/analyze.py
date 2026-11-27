"""Analyze tab (M1 view: format and properties). Wiring only."""

import gradio as gr

from src.services import pipeline
from src.utils.config import Config


def build_analyze_tab(config: Config) -> gr.Tab:
    samples = pipeline.list_samples(pipeline.SAMPLES_DIR)
    max_bytes = config.max_file_size_bytes

    def analyze(audio_path: str | None) -> str:
        return pipeline.format_audio_view(pipeline.analyze_audio(audio_path, max_bytes=max_bytes))

    with gr.Tab("Analyze") as tab:
        audio = gr.Audio(type="filepath", sources=["upload", "microphone"], label="Call audio")
        picker = gr.Dropdown(
            choices=samples, label="Or pick a sample call", value=None, visible=bool(samples)
        )
        button = gr.Button("Analyze Call", variant="primary")
        result = gr.Markdown()
        picker.change(lambda path: path, inputs=picker, outputs=audio, api_name=False)
        button.click(analyze, inputs=audio, outputs=result, api_name="analyze")
    return tab
