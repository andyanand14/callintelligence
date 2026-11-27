"""All MP3 History tab (placeholder until M6). Wiring only."""

import gradio as gr


def build_history_tab() -> gr.Tab:
    with gr.Tab("All MP3 History") as tab:
        gr.Markdown("Call history arrives in M6.")
    return tab
