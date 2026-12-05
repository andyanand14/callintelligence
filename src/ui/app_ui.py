"""Assemble the Gradio Blocks app: tabs plus one build footer. Wiring only."""

import gradio as gr
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from src.services.views import intro_markdown
from src.ui.analyze import build_analyze_tab
from src.ui.history import build_history_tab
from src.ui.observability import build_observability_tab
from src.ui.progress import build_progress_tab
from src.utils.build_info import BuildInfo, get_build_info
from src.utils.config import Config, load_config

QUEUE_CONCURRENCY = 1  # the pipeline is CPU-bound: one analysis at a time
QUEUE_MAX_SIZE = 20  # bounded waiting room protects the free Space from pile-ups


# Gradio's `/gradio_api/component_server` route parses `request.form()` with no size limit and
# serves only components with server functions, which this app has none of. Its JSON bodies are
# tiny, so anything larger (or of unknown length) is refused before Gradio reads it.
COMPONENT_SERVER_PATH = "/gradio_api/component_server"
MAX_COMPONENT_BODY_BYTES = 64 * 1024
# Every other POST except the upload route carries small JSON (queue join, run, cancel). The upload
# route is capped by `max_file_size` (launch option), so it is exempt here (SPEC §17, M6).
UPLOAD_PATH = "/gradio_api/upload"
MAX_POST_BODY_BYTES = 1024 * 1024


class RequestBodyLimit:
    """ASGI middleware: 413 for a POST whose `Content-Length` is missing or over its route's cap.

    64 KB for the component server, 1 MB for every other route, none for the upload route.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            path = scope["path"].rstrip("/")
            if not path.endswith(UPLOAD_PATH):
                cap = (
                    MAX_COMPONENT_BODY_BYTES
                    if path.endswith(COMPONENT_SERVER_PATH)
                    else MAX_POST_BODY_BYTES
                )
                length = Headers(scope=scope).get("content-length", "")
                if not length.isdigit() or int(length) > cap:
                    response = PlainTextResponse("Request body too large.", status_code=413)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def launch_options(config: Config) -> dict[str, object]:
    """Server-side launch limits. Host and port come from GRADIO_SERVER_* env vars (Gradio)."""
    return {
        "max_file_size": f"{config.max_file_size_mb}mb",
        "show_error": False,
        "app_kwargs": {"middleware": [Middleware(RequestBodyLimit)]},
    }


def harden_app(app: object) -> None:
    """Turn off Starlette's debug tracebacks on the served app (security).

    Gradio builds its app with `debug=True`, so an unhandled route error would return a
    plain-text traceback with server paths. Starlette reads `debug` only when it builds the
    middleware stack, and the stack already exists after launch, so it is dropped to be rebuilt
    on the next request.
    """
    app.debug = False  # type: ignore[attr-defined]
    app.middleware_stack = None  # type: ignore[attr-defined]


def queue_options(config: Config) -> dict[str, int]:
    """Queue limits (UI wiring, not env config)."""
    del config
    return {"default_concurrency_limit": QUEUE_CONCURRENCY, "max_size": QUEUE_MAX_SIZE}


# Markdown tables (the QA scorecard) must not break header words such as "Weight" mid-word.
# (A <style> block in gr.HTML: Gradio 5.50 deprecates the Blocks `css` and `head` arguments.)
_TABLE_STYLE = "<style>.prose table th { white-space: nowrap; }</style>"


def build_demo(
    info: BuildInfo | None = None,
    config: Config | None = None,
    *,
    workflow: CompiledStateGraph,
    db_engine: Engine,
) -> gr.Blocks:
    """The Blocks app. `workflow` and `db_engine` are built once at startup by `app.py`."""
    config = config or load_config()
    info = info or get_build_info(
        env={"APP_VERSION": config.app_version or "", "GIT_SHA": config.git_sha or ""}
    )
    # Gradio copies every upload into its cache; this deletes files older than the age, checked
    # at the same interval (P10, P11). One env setting drives both numbers.
    clean = config.gradio_cache_clean_seconds
    with gr.Blocks(title="CallIntelligence", delete_cache=(clean, clean)) as demo:
        gr.HTML(_TABLE_STYLE, elem_id="table-style", padding=False)
        gr.Markdown(intro_markdown(config), elem_id="intro")
        with gr.Tabs():
            _, analyzed = build_analyze_tab(config, workflow, db_engine)
            build_history_tab(config, db_engine, analyzed)
            build_observability_tab(config, db_engine)
            if config.show_progress_tab:
                build_progress_tab(config.progress_file)
        gr.Markdown(f"CallIntelligence · {info.label}", elem_id="build-footer")
    return demo
