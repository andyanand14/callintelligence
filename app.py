"""EveryCall entrypoint (S2a: hello world). Host/port come from GRADIO_SERVER_* env vars."""

import logging
import os

# P11: no third-party usage analytics unless enabled; set before gradio loads.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

import gradio as gr  # noqa: E402

from src.utils.build_info import BuildInfo, get_build_info  # noqa: E402

logger = logging.getLogger(__name__)


def build_demo(info: BuildInfo | None = None) -> gr.Blocks:
    info = info or get_build_info()
    with gr.Blocks(title="EveryCall") as demo:
        gr.Markdown("# EveryCall — hello world")
        gr.Markdown(f"EveryCall · {info.label}", elem_id="build-footer")
    return demo


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    build_demo().launch()
