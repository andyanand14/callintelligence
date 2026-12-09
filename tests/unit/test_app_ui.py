"""build_demo wiring: four tabs, Build Progress only when enabled, one footer (SPEC §12)."""

from pathlib import Path
from unittest.mock import create_autospec

import pytest
from sqlalchemy import create_engine

from src.database.connection import init_db
from src.graph.workflow import compile_workflow
from src.ui import app_ui
from src.utils import config as config_module
from src.utils.build_info import BuildInfo
from src.utils.config import Config, load_config

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
INFO = BuildInfo(version="v9.9.9", sha="abc1234")


def build_demo(info: BuildInfo | None = None, config: Config | None = None):
    """`app_ui.build_demo` with the startup objects `app.py` would pass (compiled once)."""
    engine = create_engine("sqlite://")
    init_db(engine)
    workflow = compile_workflow(config or load_config(), engine)
    return app_ui.build_demo(info, config, workflow=workflow, db_engine=engine)


def _cfg(show: bool, **extra: str) -> Config:
    return load_config({"SHOW_PROGRESS_TAB": str(show).lower(), **extra}, dotenv=False)


def _tab_labels(demo) -> list[str]:
    return [b.label for b in demo.blocks.values() if type(b).__name__ == "Tab"]


def _footers(demo) -> list[object]:
    return [b for b in demo.blocks.values() if getattr(b, "elem_id", None) == "build-footer"]


def test_delete_cache_is_set_from_config() -> None:
    assert build_demo(INFO, _cfg(True)).delete_cache == (3600, 3600)
    demo = build_demo(INFO, _cfg(True, GRADIO_CACHE_CLEAN_SECONDS="120"))
    assert demo.delete_cache == (120, 120)


def test_all_four_tabs_when_progress_shown() -> None:
    demo = build_demo(INFO, _cfg(True))
    labels = ["Analyze Call", "All MP3 History", "Observability", "Build Progress"]
    assert _tab_labels(demo) == labels


def test_progress_tab_hidden_when_disabled() -> None:
    demo = build_demo(INFO, _cfg(False))
    assert "Build Progress" not in _tab_labels(demo)
    assert _tab_labels(demo) == ["Analyze Call", "All MP3 History", "Observability"]


@pytest.mark.parametrize("show", [True, False])
def test_single_footer_with_label(show: bool) -> None:
    footers = _footers(build_demo(INFO, _cfg(show)))
    assert len(footers) == 1
    assert "v9.9.9+abc1234" in str(footers[0].value)


def test_product_name_in_title_and_footer() -> None:
    demo = build_demo(INFO, _cfg(False))
    assert demo.title == "CallIntelligence"
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")


def test_defaults_load_config_and_resolve_build_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dot = tmp_path / "dot"  # never the real local env file
    dot.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_module, "DOTENV_PATH", dot)
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    demo = build_demo()
    assert "Build Progress" not in _tab_labels(demo)
    assert len(_footers(demo)) == 1
    assert str(_footers(demo)[0].value).startswith("CallIntelligence · ")


def test_progress_tab_reads_progress_file_from_config(tmp_path: Path) -> None:
    path = tmp_path / "custom.json"
    path.write_text(
        '{"milestones": [{"id": "MX", "name": "From config", "status": "done"}]}',
        encoding="utf-8",
    )
    demo = build_demo(INFO, _cfg(True, PROGRESS_FILE=str(path)))
    texts = [str(getattr(b, "value", "")) for b in demo.blocks.values()]
    assert any("From config" in t for t in texts)


def _analyze_dep(demo):
    return next(d for d in demo.config["dependencies"] if d.get("api_name") == "analyze")


def _analyze_demo(**env: str):
    return build_demo(INFO, _cfg(False, **env))


def test_analyze_tab_components() -> None:
    demo = _analyze_demo()
    audios = [b for b in demo.blocks.values() if type(b).__name__ == "Audio"]
    assert len(audios) == 1
    assert audios[0].type == "filepath"
    assert list(audios[0].sources) == ["upload", "microphone"]
    buttons = [b for b in demo.blocks.values() if type(b).__name__ == "Button"]
    assert [(b.value, b.variant) for b in buttons][0] == ("Analyze Call", "primary")
    boxes = [b for b in demo.blocks.values() if type(b).__name__ == "Textbox"][:3]
    assert [b.label for b in boxes] == [
        "Caller ID (optional)",
        "Department (optional)",
        "Transcript (PII redacted)",
    ]
    transcript = boxes[2]
    assert transcript.lines == 15
    assert transcript.show_copy_button is True
    assert _analyze_dep(demo)["inputs"] == [audios[0]._id, boxes[0]._id, boxes[1]._id]
    outputs = _analyze_dep(demo)["outputs"]
    assert outputs[0] == transcript._id
    assert len(outputs) == 6
    assert [type(demo.blocks[i]).__name__ for i in outputs[1:]] == ["Markdown"] * 3 + ["File"] * 2
    summary, qa = demo.blocks[outputs[2]], demo.blocks[outputs[3]]
    files = [demo.blocks[i] for i in outputs[4:]]
    assert [f.label for f in files] == ["PDF report", "JSON report"]
    assert all(f.interactive is False for f in files)
    rows = [b for b in demo.blocks.values() if type(b).__name__ == "Row"]
    row = next(r for r in rows if {summary._id, qa._id} <= {c._id for c in r.children})
    assert [c._id for c in row.children] == [summary._id, qa._id]  # side by side


def test_analyze_endpoint_is_single_and_named() -> None:
    demo = _analyze_demo()
    names = [d["api_name"] for d in demo.config["dependencies"] if d.get("api_name")]
    assert "analyze" in names and names.count("analyze") == 1


def test_sample_dropdown_visible_with_samples() -> None:
    dds = [b for b in _analyze_demo().blocks.values() if type(b).__name__ == "Dropdown"]
    assert len(dds) == 1
    assert dds[0].visible is True
    assert any(label == "01_normal.mp3" for label, _ in dds[0].choices)


def test_sample_dropdown_hidden_without_samples(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.services import views

    monkeypatch.setattr(views, "SAMPLES_DIR", tmp_path / "none")
    dds = [b for b in _analyze_demo().blocks.values() if type(b).__name__ == "Dropdown"]
    assert dds[0].visible is False


def _fn(demo):
    return demo.fns[_analyze_dep(demo)["id"]].fn


def test_analyze_fn_reports_four_formats_for_bad_ogg() -> None:
    transcript, status, summary, qa, pdf, js = _fn(_analyze_demo())(
        str(SAMPLES / "bad.ogg"), None, None
    )
    assert (transcript, summary, qa, pdf, js) == ("", "", "", None, None)
    for name in ("WAV", "MP3", "FLAC", "M4A"):
        assert name in status
    assert "Traceback" not in status


def test_analyze_fn_honours_config_limit(tmp_path: Path) -> None:
    from tests.conftest import make_wav_bytes

    wav = tmp_path / "big.wav"
    wav.write_bytes(make_wav_bytes(seconds=40.0))  # ~1.2 MB
    demo = _analyze_demo(MAX_FILE_SIZE_MB="1")
    assert "exceeds maximum of 1 MB" in _fn(demo)(str(wav), "", "")[1]


def test_analyze_fn_returns_transcript_status_and_downloads_from_process_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.services import pipeline, views

    result = views.PipelineResult(
        call_id="0b6f3c9e-5a4d-4e0f-9a7b-2f1d8c3e4a56",
        status="completed",
        transcript_text="[00:01] Agent: hello [REDACTED_SSN]\n[00:03] Customer: [LOW CONF] hi",
        redaction_counts={"SSN": 1},
        cached=True,
        audit_actions=["pipeline_started", "cache_hit"],
        stage_seconds={"transcription": 0.2},
        summary_md="### Call purpose\nBalance",
        qa_md="### Overall score\n**3.85** / 5",
        pdf_path="/tmp/x.pdf",
        json_path="/tmp/x.json",
    )
    fake = create_autospec(pipeline.process_call, return_value=result)
    monkeypatch.setattr(pipeline, "process_call", fake)
    demo = _analyze_demo()
    transcript, status, summary, qa, pdf, js = _fn(demo)("a.mp3", "123-45-6789", "Billing")
    assert (summary, qa) == (result.summary_md, result.qa_md)
    assert (pdf, js) == ("/tmp/x.pdf", "/tmp/x.json")
    assert transcript == result.transcript_text
    assert "[LOW CONF]" in transcript
    assert "Cached:** yes" in status
    assert "cache_hit" in status
    assert fake.call_args.args == ("a.mp3", "123-45-6789", "Billing", None)  # no request: no hash
    kwargs = fake.call_args.kwargs
    assert set(kwargs) == {"workflow", "config", "db_engine"}
    assert kwargs["config"] is not None


def test_analyze_fn_passes_the_gradio_session_hash_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from src.services import pipeline, views

    fake = create_autospec(pipeline.process_call, return_value=views.PipelineResult(error="x"))
    monkeypatch.setattr(pipeline, "process_call", fake)
    _fn(_analyze_demo())("a.mp3", None, None, SimpleNamespace(session_hash="sess-1"))
    assert fake.call_args.args[3] == "sess-1"  # hashed inside process_call, never stored raw


def test_analyze_fn_takes_a_gradio_request_by_annotation() -> None:
    """Gradio injects `gr.Request` only when the handler's annotation says so."""
    import inspect

    import gradio as gr

    demo = _analyze_demo()
    hint = inspect.signature(_fn(demo)).parameters["request"].annotation
    assert hint in (gr.Request | None, gr.Request)


def test_analyze_fn_optional_arguments_default_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services import pipeline, views

    fake = create_autospec(pipeline.process_call, return_value=views.PipelineResult(error="x"))
    monkeypatch.setattr(pipeline, "process_call", fake)
    _fn(_analyze_demo())("a.mp3")  # the one-argument M1 call shape
    assert fake.call_args.args == ("a.mp3", None, None, None)


# --- served-app hardening (security): no debug tracebacks, bounded component-server bodies ---


def _served_client(*, harden: bool, config: Config | None = None):
    """A TestClient over a Gradio app built as `launch` builds it (same `app_kwargs`)."""
    from gradio.routes import App
    from starlette.testclient import TestClient

    cfg = config or load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    demo = build_demo(INFO, cfg)
    app = App.create_app(demo, app_kwargs=dict(app_ui.launch_options(cfg)["app_kwargs"]))  # type: ignore[arg-type]
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/").status_code == 200  # builds the middleware stack, as launch does
    if harden:
        app_ui.harden_app(app)
    return client


def _crashing_post(client):
    """A multipart body with no fields: Gradio's route raises KeyError (an unhandled 500)."""
    return client.post(
        "/gradio_api/component_server",
        files={"file": ("a.txt", b"x")},
    )


def test_gradio_debug_tracebacks_are_on_until_hardened() -> None:
    """Pins the upstream behaviour the fix is for: if Gradio stops doing this, drop the fix."""
    assert "Traceback" in _crashing_post(_served_client(harden=False)).text


def test_hardened_app_returns_no_traceback_on_an_unhandled_error() -> None:
    response = _crashing_post(_served_client(harden=True))
    assert response.status_code == 500
    assert "Traceback" not in response.text
    assert "site-packages" not in response.text


def test_component_server_rejects_oversized_bodies_with_413() -> None:
    client = _served_client(harden=True)
    big = client.post(
        "/gradio_api/component_server",
        content=b"x" * 2_000_000,
        headers={"content-type": "application/json"},
    )
    assert big.status_code == 413
    assert client.post("/gradio_api/component_server/", content=b"x" * 70_000).status_code == 413


def test_component_server_rejects_a_post_without_content_length() -> None:
    client = _served_client(harden=True)

    def chunks():
        yield b'{"data": 1}'

    response = client.post(
        "/gradio_api/component_server", content=chunks(), headers={"content-type": "x/y"}
    )
    assert response.status_code == 413


def test_component_server_small_bodies_still_reach_gradio() -> None:
    response = _served_client(harden=True).post(
        "/gradio_api/component_server",
        json={"data": 1},  # malformed for Gradio: its own 400
    )
    assert response.status_code == 400


def test_body_limit_leaves_other_routes_and_methods_alone() -> None:
    client = _served_client(harden=True)
    assert client.get("/").status_code == 200
    assert client.get("/gradio_api/info").status_code == 200
    assert client.post("/gradio_api/queue/join", content=b"x" * 100_000).status_code != 413
    assert client.get("/gradio_api/component_server").status_code != 413


def test_post_body_cap_non_upload_routes() -> None:
    """M6 S5 (SPEC §17): every non-upload POST is capped at 1 MB; unknown length is refused."""
    client = _served_client(harden=True)
    over = b"x" * (1024 * 1024 + 1)
    for path in ("/gradio_api/queue/join", "/gradio_api/run/predict", "/gradio_api/cancel"):
        assert client.post(path, content=over).status_code == 413, path
        assert client.post(path, content=b"x" * 1_000_000).status_code != 413, path

    def chunks():
        yield b"{}"

    assert client.post("/gradio_api/queue/join", content=chunks()).status_code == 413


def test_upload_route_not_capped_by_generic_limit() -> None:
    """`/gradio_api/upload` keeps its own `max_file_size`; the generic cap must not touch it."""
    client = _served_client(harden=True)
    files = {"files": ("a.mp3", b"x" * (2 * 1024 * 1024), "audio/mpeg")}
    assert client.post("/gradio_api/upload", files=files).status_code != 413
    assert client.post("/gradio_api/upload/", files=files).status_code != 413


def test_component_server_keeps_its_64kb_rule_under_the_generic_cap() -> None:
    client = _served_client(harden=True)
    assert client.post("/gradio_api/component_server", content=b"x" * 70_000).status_code == 413
    assert client.post("/gradio_api/queue/join", content=b"x" * 70_000).status_code != 413


def test_body_limit_ignores_non_http_scopes() -> None:
    import asyncio

    seen: list[str] = []

    async def inner(scope, receive, send):  # noqa: ANN001, ANN202
        seen.append(scope["type"])

    asyncio.run(app_ui.RequestBodyLimit(inner)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


# --- M6 S2: History and Observability wiring (REQ-UI-02/03, SPEC §12.2/§12.3) ---


def _by_label(demo, label: str):
    return next(b for b in demo.blocks.values() if getattr(b, "label", None) == label)


def _deps(demo) -> list[dict]:
    return demo.get_config_file()["dependencies"]


def _targeting(demo, block, event: str) -> list[dict]:
    return [d for d in _deps(demo) if [block._id, event] in [list(t) for t in d["targets"]]]


def _fires_into(demo, deps: list[dict]) -> list[dict]:
    """Dependencies that run `.then` after any of `deps`."""
    ids = {d["id"] for d in deps}
    return [d for d in _deps(demo) if d.get("trigger_after") in ids]


def test_history_tab_components() -> None:
    demo = build_demo(INFO, _cfg(False))
    table = _by_label(demo, "Past calls")
    assert type(table).__name__ == "Dataframe"
    assert table.headers == ["Time", "File", "Status", "Score (/5)", "Flags"]
    assert table.interactive is False
    transcript = _by_label(demo, "Transcript (PII redacted, selected call)")
    assert transcript.lines == 15
    files = [b for b in demo.blocks.values() if type(b).__name__ == "File"]
    assert {f.label for f in files} >= {"PDF report (selected call)", "JSON report (selected call)"}
    assert any(type(b).__name__ == "State" for b in demo.blocks.values())


def test_observability_tab_select_and_refresh_wired() -> None:
    demo = build_demo(INFO, _cfg(False))
    tab = _by_label(demo, "Observability")
    events = _by_label(demo, "Recent audit events")
    button = next(
        b for b in demo.blocks.values() if getattr(b, "value", None) == "Refresh dashboard"
    )
    on_select = _targeting(demo, tab, "select")
    on_click = _targeting(demo, button, "click")
    assert len(on_select) == 1 and len(on_click) == 1
    for dep in on_select:
        assert events._id in dep["outputs"] and dep["api_name"] is False
    assert events._id in on_click[0]["outputs"] and on_click[0]["api_name"] == "observability"


def test_history_row_select_wired() -> None:
    demo = build_demo(INFO, _cfg(False))
    table = _by_label(demo, "Past calls")
    transcript = _by_label(demo, "Transcript (PII redacted, selected call)")
    (dep,) = _targeting(demo, table, "select")
    assert transcript._id in dep["outputs"] and dep["api_name"] is False
    assert len(dep["outputs"]) == 5  # flags live inside the QA Markdown; no separate flags output


def test_history_refreshes_on_tab_select_button_and_after_analyze() -> None:
    demo = build_demo(INFO, _cfg(False))
    table = _by_label(demo, "Past calls")
    tab = _by_label(demo, "All MP3 History")
    analyze = [d for d in _deps(demo) if d["api_name"] == "analyze"]
    assert len(analyze) == 1
    hide = _fires_into(demo, analyze)  # S3: `.click(show).then(analyze).then(hide)`
    assert len(hide) == 1
    after = _fires_into(demo, hide)
    assert len(after) == 1 and table._id in after[0]["outputs"]
    assert after[0]["api_name"] is False
    assert len(_targeting(demo, tab, "select")) == 1


def _markdown_values(demo) -> list[str]:
    return [str(b.value) for b in demo.blocks.values() if type(b).__name__ == "Markdown"]


def test_banner_only_on_space() -> None:
    banner = "Demo storage resets on restart."
    local = build_demo(INFO, _cfg(False))
    assert not any(banner in v for v in _markdown_values(local))
    space = build_demo(INFO, _cfg(False, APP_ENV="space", SESSION_ID_SALT="s" * 32))
    assert any(banner in v for v in _markdown_values(space))


def _processing_block(demo):
    return next(
        b
        for b in demo.blocks.values()
        if type(b).__name__ == "Markdown" and getattr(b, "elem_id", None) == "processing-status"
    )


def test_processing_status_shown_then_analyze_then_hidden() -> None:
    demo = build_demo(INFO, _cfg(False))
    status = _processing_block(demo)
    assert status.visible is False
    button = next(
        b
        for b in demo.blocks.values()
        if type(b).__name__ == "Button" and b.value == "Analyze Call"
    )
    show = _targeting(demo, button, "click")
    assert len(show) == 1 and status._id in show[0]["outputs"] and show[0]["api_name"] is False
    analyze = _fires_into(demo, show)
    assert len(analyze) == 1 and analyze[0]["api_name"] == "analyze"
    hide = _fires_into(demo, analyze)
    assert len(hide) == 1 and status._id in hide[0]["outputs"]


def test_show_and_hide_handlers_delegate() -> None:
    demo = build_demo(INFO, _cfg(False))
    status = _processing_block(demo)
    deps = [d for d in _deps(demo) if status._id in d["outputs"]]
    fns = [demo.fns[d["id"]].fn for d in deps]
    shown = fns[0](None)
    assert shown["visible"] is True and "Do not refresh" in shown["value"]
    assert fns[1]()["visible"] is False


def test_analyze_demo_banner_only_on_space() -> None:
    text = "Demo — do not upload real calls; storage resets on restart"
    assert not any(text in v for v in _markdown_values(build_demo(INFO, _cfg(False))))
    space = build_demo(INFO, _cfg(False, APP_ENV="space", SESSION_ID_SALT="s" * 32))
    assert any(text in v for v in _markdown_values(space))


def test_named_api_endpoints_are_exactly_the_intended_set() -> None:
    """Only Analyze plus the two read-only refresh handlers are public API names (M6 S7).

    Smoke reads History and Observability through them; the services filter per viewer session
    (REQ-SEC-06) and return redacted data only. Every other event stays `api_name=False`.
    """
    demo = build_demo(INFO, _cfg(True))
    named = sorted(d["api_name"] for d in _deps(demo) if d["api_name"] is not False)
    assert named == ["analyze", "history", "observability"]
    hidden = [d for d in _deps(demo) if d["api_name"] is False]
    assert hidden  # the row-select, tab-select, picker and show/hide events stay internal
    info = demo.get_api_info()["named_endpoints"]
    assert sorted(info) == ["/analyze", "/history", "/observability"]


def test_history_and_observability_endpoints_are_the_refresh_buttons() -> None:
    demo = build_demo(INFO, _cfg(False))
    for text, name in (("Refresh history", "history"), ("Refresh dashboard", "observability")):
        button = next(b for b in demo.blocks.values() if getattr(b, "value", None) == text)
        (dep,) = [d for d in _targeting(demo, button, "click") if d["api_name"] == name]
        assert dep["api_name"] == name


# --- REQ-DEP-11: the app starts with only the active provider's key; the suite needs none ------

_PROVIDER_KEYS = {
    "gemini": "GOOGLE_API_KEY",
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


@pytest.mark.parametrize("provider", sorted(_PROVIDER_KEYS))
def test_starts_with_only_active_provider_key(provider: str, tmp_path: Path) -> None:
    """`python app.py` start path with one provider key and no other: config, runtime, UI and
    the real chat client build; every other provider reports its own key as missing. No network."""
    from src.utils.llm_factory import LLMConfigError, get_llm

    env = {
        "LLM_PROVIDER": provider,
        _PROVIDER_KEYS[provider]: "test-key-not-real",
        "DB_PATH": str(tmp_path / "calls.db"),
        "SHOW_PROGRESS_TAB": "false",
    }
    config = load_config(env, dotenv=False)
    assert config.llm_provider == provider
    demo = build_demo(INFO, config)
    assert "Build Progress" not in _tab_labels(demo)
    assert get_llm(config=config) is not None
    for other, var in _PROVIDER_KEYS.items():
        if other != provider:
            with pytest.raises(LLMConfigError, match=var):
                get_llm(other, config=config)


def test_suite_needs_no_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With every *_API_KEY scrubbed from the environment, the mock provider still builds config,
    runtime and client (pytest tests/ -v passes without keys)."""
    import os

    from src.utils.llm_factory import get_llm

    for name in [n for n in os.environ if n.endswith("_API_KEY")]:
        monkeypatch.delenv(name)
    env = {**os.environ, "LLM_PROVIDER": "mock", "DB_PATH": str(tmp_path / "calls.db")}
    config = load_config(env, dotenv=False)
    assert not any(k.endswith("_API_KEY") for k in env)
    assert config.llm_provider == "mock"
    assert config.google_api_key is None and config.openai_api_key is None
    assert build_demo(INFO, config) is not None
    assert get_llm(config=config) is not None


def test_table_headers_do_not_wrap() -> None:
    """The QA scorecard's 'Weight' and 'Score' headers must not break mid-word."""
    demo = build_demo(config=_cfg(False))
    styles = [str(b.value) for b in demo.blocks.values() if type(b).__name__ == "HTML"]
    assert any("table th" in s and "white-space: nowrap" in s for s in styles)


# ---- M7 final UX: header, empty-state hints ----


def _by_elem_id(demo, elem_id: str):
    return next(b for b in demo.blocks.values() if getattr(b, "elem_id", None) == elem_id)


def test_header_says_what_the_demo_does_and_its_limits_from_config() -> None:
    from src.services.views import intro_markdown

    cfg = _cfg(False, MAX_FILE_SIZE_MB="7")
    intro = _by_elem_id(build_demo(INFO, cfg), "intro")
    assert type(intro).__name__ == "Markdown"
    assert str(intro.value) == intro_markdown(cfg)
    assert "up to 7 MB" in str(intro.value)


@pytest.mark.parametrize(
    ("table_label", "hint_id", "hint_name"),
    [
        ("Past calls", "history-empty", "HISTORY_EMPTY_HINT"),
        ("Recent audit events", "events-empty", "EVENTS_EMPTY_HINT"),
    ],
)
def test_empty_table_hint_shown_first_and_follows_table_changes(
    table_label: str, hint_id: str, hint_name: str
) -> None:
    from src.services import views

    hint_text = getattr(views, hint_name)
    demo = build_demo(INFO, _cfg(False))
    table = _by_label(demo, table_label)
    hint = _by_elem_id(demo, hint_id)
    assert table.type == "array"  # the handler gets list rows, not a DataFrame
    assert str(hint.value) == hint_text  # empty before the first refresh
    (dep,) = _targeting(demo, table, "change")
    assert dep["outputs"] == [hint._id] and dep["api_name"] is False
    fn = demo.fns[dep["id"]].fn
    assert fn([["", "", "", ""]]) == hint_text
    assert fn([["2026-01-01 00:00:00", "x", "y", "z"]]) == ""
