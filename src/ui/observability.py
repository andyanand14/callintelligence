"""Observability tab (placeholder until M6). Wiring only."""

import gradio as gr


def build_observability_tab() -> gr.Tab:
    with gr.Tab("Observability") as tab:
        gr.Markdown("The observability dashboard arrives in M6.")
    return tab
