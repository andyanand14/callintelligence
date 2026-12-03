"""Observability tab: metrics, LangSmith status, recent audit events (REQ-UI-03). Wiring only.

Refreshes when the tab is selected and on the Refresh button; the viewer's session id comes from
`services.demo_limits.viewer_session_id` (the UI never hashes, P11).
"""

from typing import Any

import gradio as gr
from sqlalchemy import Engine

from src.services.demo_limits import viewer_session_id
from src.services.observability import get_observability_dashboard
from src.utils.config import Config

EVENT_HEADERS = ["Time", "Call", "Action", "Details"]


def build_observability_tab(config: Config, db_engine: Engine) -> gr.Tab:
    def refresh(request: gr.Request | None = None) -> tuple[str, str, list[list[Any]]]:
        session_id = viewer_session_id(config, request.session_hash if request else None)
        return get_observability_dashboard(db_engine, session_id, config=config)

    with gr.Tab("Observability") as tab:
        button = gr.Button("Refresh dashboard")
        metrics = gr.Markdown()
        langsmith = gr.Markdown()
        events = gr.Dataframe(
            headers=EVENT_HEADERS,
            row_count=1,  # int, not Gradio's tuple default (deprecated in Gradio 6; same behaviour)
            label="Recent audit events",
            interactive=False,
            wrap=True,
        )
        outputs = [metrics, langsmith, events]
        tab.select(refresh, outputs=outputs, api_name=False)
        # Named for smoke: the service filters per viewer session (REQ-SEC-06), redacted data only.
        button.click(refresh, outputs=outputs, api_name="observability")
    return tab
