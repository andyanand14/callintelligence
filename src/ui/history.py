"""All MP3 History tab: master table plus detail view (REQ-UI-02). Wiring only.

The table shows five columns; the full rows (with the call id last) live in a `gr.State`, and the
selected row index picks the call. Handlers delegate to `services.history`; the viewer's session
id comes from `services.demo_limits.viewer_session_id` (the UI never hashes, P11).
"""

from typing import Any

import gradio as gr
from gradio.events import Dependency
from sqlalchemy import Engine

from src.services import history
from src.services.demo_limits import viewer_session_id
from src.services.views import HISTORY_EMPTY_HINT, empty_table_hint
from src.utils.config import Config


def build_history_tab(config: Config, db_engine: Engine, analyzed: Dependency) -> gr.Tab:
    def sid(request: gr.Request | None) -> str | None:
        return viewer_session_id(config, request.session_hash if request else None)

    def refresh(request: gr.Request | None = None) -> tuple[list[list[Any]], list[list[Any]]]:
        return history.history_refresh(db_engine, sid(request), config=config)

    def open_row(
        rows: list[list[Any]], evt: gr.SelectData, request: gr.Request | None = None
    ) -> tuple[str, str, str, str | None, str | None]:
        return history.open_call(
            db_engine, rows, evt.index[0], sid(request), config=config, row_value=evt.row_value
        )

    with gr.Tab("All MP3 History") as tab:
        banner = history.banner_for(config)
        if banner:
            gr.Markdown(banner)
        refresh_button = gr.Button("Refresh history")
        table = gr.Dataframe(
            headers=history.HISTORY_HEADERS,
            row_count=1,  # int, not Gradio's tuple default (deprecated in Gradio 6; same behaviour)
            label="Past calls",
            interactive=False,
            wrap=True,
            type="array",
        )
        empty = gr.Markdown(HISTORY_EMPTY_HINT, elem_id="history-empty")
        rows_state = gr.State([])
        transcript = gr.Textbox(
            label="Transcript (PII redacted, selected call)",
            lines=15,
            show_copy_button=True,
            interactive=False,
        )
        with gr.Row():
            summary = gr.Markdown()
            qa = gr.Markdown()
        with gr.Row():
            pdf_file = gr.File(label="PDF report (selected call)", interactive=False)
            json_file = gr.File(label="JSON report (selected call)", interactive=False)
        detail = [transcript, summary, qa, pdf_file, json_file]
        table.change(
            lambda rows: empty_table_hint(rows, HISTORY_EMPTY_HINT),
            inputs=table,
            outputs=empty,
            api_name=False,
        )
        table.select(open_row, inputs=rows_state, outputs=detail, api_name=False)
        tab.select(refresh, outputs=[table, rows_state], api_name=False)
        # Named for smoke: the service filters per viewer session (REQ-SEC-06), redacted data only.
        refresh_button.click(refresh, outputs=[table, rows_state], api_name="history")
        analyzed.then(refresh, outputs=[table, rows_state], api_name=False)
    return tab
