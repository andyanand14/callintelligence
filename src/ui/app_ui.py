"""Assemble the Gradio Blocks app: tabs plus one build footer. Wiring only."""

import gradio as gr

from src.ui.analyze import build_analyze_tab
from src.ui.history import build_history_tab
from src.ui.observability import build_observability_tab
from src.ui.progress import build_progress_tab
from src.utils.build_info import BuildInfo, get_build_info
from src.utils.config import Config, load_config

QUEUE_CONCURRENCY = 1  # the pipeline is CPU-bound: one analysis at a time
QUEUE_MAX_SIZE = 20  # bounded waiting room protects the free Space from pile-ups


def launch_options(config: Config) -> dict[str, object]:
    """Server-side launch limits. Host and port come from GRADIO_SERVER_* env vars (Gradio)."""
    return {"max_file_size": f"{config.max_file_size_mb}mb", "show_error": False}


def queue_options(config: Config) -> dict[str, int]:
    """Queue limits (UI wiring, not env config)."""
    del config
    return {"default_concurrency_limit": QUEUE_CONCURRENCY, "max_size": QUEUE_MAX_SIZE}


def build_demo(info: BuildInfo | None = None, config: Config | None = None) -> gr.Blocks:
    config = config or load_config()
    info = info or get_build_info(
        env={"APP_VERSION": config.app_version or "", "GIT_SHA": config.git_sha or ""}
    )
    with gr.Blocks(title="CallIntelligence") as demo:
        with gr.Tabs():
            build_analyze_tab(config)
            build_history_tab()
            build_observability_tab()
            if config.show_progress_tab:
                build_progress_tab(config.progress_file)
        gr.Markdown(f"CallIntelligence · {info.label}", elem_id="build-footer")
    return demo
