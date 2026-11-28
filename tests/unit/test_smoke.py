"""scripts/smoke.py: footer parsing, version compare, exit codes, token hygiene (SPEC §15.1)."""

import importlib.util
import json
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock, create_autospec

import httpx
import pytest
from huggingface_hub import HfApi, SpaceInfo, SpaceRuntime

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("smoke", ROOT / "scripts" / "smoke.py")
assert _spec and _spec.loader
smoke = importlib.util.module_from_spec(_spec)
sys.modules["smoke"] = smoke
_spec.loader.exec_module(smoke)

FAKE_TOKEN = "hf_FAKETOKEN1234567890abcdef"
SPACE = "alice/call_intelligence.v2"
SPACE_HOST = "https://alice-call-intelligence-v2.hf.space"


def _config(label: str, escaped: bool = False) -> str:
    cfg = {
        "version": "5.0",
        "components": [
            {"id": 1, "type": "markdown", "props": {"value": "# CallIntelligence — hello world"}},
            {
                "id": 2,
                "type": "markdown",
                "props": {"value": f"CallIntelligence · {label}", "elem_id": "build-footer"},
            },
        ],
    }
    return json.dumps(cfg, ensure_ascii=escaped)


def _tabs_config(
    label: str = "v0.0.0-abc+abc",
    tabs: tuple[str, ...] = ("Analyze", "All MP3 History", "Observability", "Build Progress"),
    progress_text: str = "| M0 Foundation | 🟡 |",
) -> str:
    components: list[dict] = [{"id": 0, "type": "column", "props": {}}]
    layout_children = []
    for i, name in enumerate(tabs):
        tid, mid = 10 + i * 2, 11 + i * 2
        text = progress_text if name == "Build Progress" else "placeholder"
        components.append({"id": tid, "type": "tabitem", "props": {"label": name}})
        components.append({"id": mid, "type": "markdown", "props": {"value": text}})
        layout_children.append({"id": tid, "children": [{"id": mid}]})
    components.append(
        {
            "id": 99,
            "type": "markdown",
            "props": {"value": f"CallIntelligence · {label}", "elem_id": "build-footer"},
        }
    )
    layout = {"id": 0, "children": [{"id": 1, "children": layout_children}, {"id": 99}]}
    return json.dumps({"components": components, "layout": layout}, ensure_ascii=False)


# --- parse_footer -----------------------------------------------------------------------------


@pytest.mark.parametrize("escaped", [False, True])
def test_parse_footer_from_config_json(escaped: bool) -> None:
    assert smoke.parse_footer(_config("v0.0.0-4183cfe+4183cfe", escaped)) == (
        "v0.0.0-4183cfe",
        "4183cfe",
    )


def test_parse_footer_from_html() -> None:
    html = '<p id="x">CallIntelligence · v1.2.0+abc1234</p>'
    assert smoke.parse_footer(html) == ("v1.2.0", "abc1234")


def test_parse_footer_dev_unknown() -> None:
    assert smoke.parse_footer("CallIntelligence · dev+unknown") == ("dev", "unknown")


def test_parse_footer_missing() -> None:
    assert smoke.parse_footer("<html>nothing here</html>") is None


# --- expected_version / compare -----------------------------------------------------------------


def test_expected_version_runs_version_script() -> None:
    version, sha = smoke.expected_version("HEAD", cwd=ROOT)
    assert version.startswith("v")
    assert sha


def test_compare_between_gates_accepts_sha_suffix() -> None:
    assert smoke.compare(("v0.0.0-abc", "abc"), ("v0.0.0-abc", "abc"), gate=False)
    assert smoke.compare(("v0.1.0-abc", "abc"), ("v0.0.9-abc", "abc"), gate=False)


def test_compare_gate_requires_exact_version() -> None:
    assert smoke.compare(("v1.0.0", "abc"), ("v1.0.0", "abc"), gate=True)
    assert not smoke.compare(("v0.9.0-abc", "abc"), ("v1.0.0", "abc"), gate=True)


def test_compare_sha_mismatch_fails() -> None:
    assert not smoke.compare(("v0.0.0-abc", "abc"), ("v0.0.0-def", "def"), gate=False)


def test_compare_between_gates_rejects_non_sha_version() -> None:
    assert not smoke.compare(("v0.9.0", "abc"), ("v0.0.0-abc", "abc"), gate=False)


# --- space_url / read_space_id ------------------------------------------------------------------


def test_space_url_derivation() -> None:
    assert smoke.space_url("Alice/Call_Intelligence.v2") == SPACE_HOST


@pytest.mark.parametrize("bad", ["", "nospace", "a/b/c", "a b/c", "/x", "x/"])
def test_valid_space_id_rejects(bad: str) -> None:
    assert not smoke.valid_space_id(bad)


def test_read_space_id_prefers_env(tmp_path: Path) -> None:
    (tmp_path / "envfile").write_text("HF_SPACE_ID=file/space\n")
    assert smoke.read_space_id({"HF_SPACE_ID": "env/space"}, tmp_path / "envfile") == "env/space"


def test_read_space_id_from_file_only_that_line(tmp_path: Path) -> None:
    f = tmp_path / "envfile"
    f.write_text('GROQ_API_KEY=secret\n# HF_SPACE_ID=no/no\nHF_SPACE_ID="file/space"  \nX=1\n')
    assert smoke.read_space_id({}, f) == "file/space"


def test_read_space_id_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.read_space_id({}, tmp_path / "absent")
    assert exc.value.code == 2


def test_read_space_id_malformed_raises_without_value(tmp_path: Path) -> None:
    f = tmp_path / "envfile"
    f.write_text("HF_SPACE_ID=notashape\n")
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.read_space_id({}, f)
    assert "notashape" not in str(exc.value)


# --- token routing and hygiene -------------------------------------------------------------------


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (SPACE_HOST + "/", True),
        ("https://huggingface.co/x", True),
        ("http://127.0.0.1:7860", False),
        ("https://evil.example.com/a.hf.space", False),
        ("https://hf.space.evil.com/", False),
    ],
)
def test_token_only_to_hf_hosts(url: str, expected: bool) -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, text="ok")

    smoke.fetch(_client(handler), url, FAKE_TOKEN)
    assert (seen["auth"] == f"Bearer {FAKE_TOKEN}") is expected
    if not expected:
        assert seen["auth"] is None


def test_scrub_removes_token() -> None:
    assert FAKE_TOKEN not in smoke.scrub(f"boom {FAKE_TOKEN} bang", FAKE_TOKEN)


def test_fetch_error_message_has_no_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with {FAKE_TOKEN}")

    with pytest.raises(smoke.SmokeError) as exc:
        smoke.fetch(_client(handler), SPACE_HOST, FAKE_TOKEN)
    assert FAKE_TOKEN not in str(exc.value)


def test_main_never_logs_or_prints_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setenv("HF_SPACE_ID", SPACE)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"nope {FAKE_TOKEN}")

    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    code = smoke.main(["--milestone", "M0", "--no-wait"], client=_client(handler))
    out = capsys.readouterr()
    assert code == 4
    assert FAKE_TOKEN not in caplog.text + out.out + out.err


# --- runtime polling -----------------------------------------------------------------------------


def _runtime(stage: str) -> SpaceRuntime:
    runtime = create_autospec(SpaceRuntime, instance=True)
    runtime.stage = stage
    return runtime


def _space_info(private: bool) -> SpaceInfo:
    info = create_autospec(SpaceInfo, instance=True)
    info.private = private
    return info


def _hf_api(*, private: bool | None = None) -> HfApi:
    api = create_autospec(HfApi, instance=True)
    if private is not None:
        api.space_info.return_value = _space_info(private)
    return api


def _api(*stages: str) -> HfApi:
    api = _hf_api()
    api.get_space_runtime.side_effect = [_runtime(s) for s in stages]
    return api


def test_wait_for_running_polls_until_running(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(smoke.time, "sleep", sleeps.append)
    smoke.wait_for_running(_api("BUILDING", "BUILDING", "RUNNING"), SPACE)
    assert len(sleeps) == 2


@pytest.mark.parametrize("stage", ["BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"])
def test_wait_for_running_error_stage_exit_2(monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.wait_for_running(_api("BUILDING", stage), SPACE)
    assert exc.value.code == 2


def test_wait_for_running_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    api = _hf_api()
    api.get_space_runtime.return_value = _runtime("BUILDING")
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.wait_for_running(api, SPACE)
    assert exc.value.code == 2


def test_first_get_retries_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503 if calls["n"] < 3 else 200, text="hello")

    assert smoke.fetch_with_retry(_client(handler), SPACE_HOST, None) == "hello"
    assert calls["n"] == 3


def test_first_get_gives_up_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    client = _client(lambda r: httpx.Response(503, text="x"))
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.fetch_with_retry(client, SPACE_HOST, None)
    assert exc.value.code == 4


# --- main exit codes -----------------------------------------------------------------------------


def _main(
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    status: int = 200,
    extra=(),
    expected: tuple[str, str] = ("v0.0.0-abc", "abc"),
) -> int:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: expected)
    client = _client(lambda r: httpx.Response(status, text=body))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M0", *extra]
    return smoke.main(argv, client=client)


def test_main_pass_exit_0(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    assert _main(monkeypatch, _tabs_config()) == 0
    assert "PASS" in capsys.readouterr().out


def test_main_version_mismatch_exit_3(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _main(monkeypatch, _tabs_config("v0.0.0-def+def")) == 3


def test_main_gate_mismatch_exit_3(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tagged commit: the gate needs the exact tag, a "<tag>-<sha>" footer is not enough.
    body = _tabs_config("v0.9.0-abc+abc")
    assert _main(monkeypatch, body, extra=["--gate"], expected=("v1.0.0", "abc")) == 3
    assert _main(monkeypatch, body, expected=("v1.0.0", "abc")) == 0


def test_main_footer_missing_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _main(monkeypatch, "<html>no footer</html>") == 4


def test_main_page_down_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _main(monkeypatch, "down", status=500) == 4


def test_main_unknown_milestone_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M9"]
    assert smoke.main(argv, client=_client(lambda r: httpx.Response(200, text=""))) == 4


def test_main_localhost_needs_no_token_or_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> str:
        raise AssertionError("token must not be required for localhost")

    monkeypatch.setattr(smoke, "get_token", boom)
    api_factory = MagicMock(side_effect=AssertionError("no runtime poll for localhost"))
    monkeypatch.setattr(smoke, "HfApi", api_factory)
    assert _main(monkeypatch, _tabs_config()) == 0


def test_main_space_stage_error_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: _api("BUILD_ERROR"))
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    client = _client(lambda r: httpx.Response(200, text=""))
    assert smoke.main(["--milestone", "M0"], client=client) == 2


def test_main_missing_token_for_space_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke, "get_token", lambda: None)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    client = _client(lambda r: httpx.Response(200, text=""))
    assert smoke.main(["--milestone", "M0", "--no-wait"], client=client) == 2


# --- private Space guard (used by deploy_space.sh) ------------------------------


def test_ensure_private_space_creates_private_and_accepts_private() -> None:
    api = _hf_api(private=True)
    smoke.ensure_private_space(api, SPACE)
    kwargs = api.create_repo.call_args.kwargs
    assert kwargs["private"] is True
    assert kwargs["repo_type"] == "space"
    assert kwargs["space_sdk"] == "docker"
    assert kwargs["exist_ok"] is True


def test_ensure_private_space_refuses_public() -> None:
    api = _hf_api(private=False)
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.ensure_private_space(api, SPACE)
    assert exc.value.code == 2


def test_prepare_deploy_prints_header_not_token_in_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys
) -> None:
    caplog.set_level(logging.DEBUG)
    api = _hf_api(private=True)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: api)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--prepare-deploy"]) == 0
    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines[0] == SPACE
    assert lines[1].startswith("Authorization: Basic ")
    assert lines[2] == SPACE_HOST
    assert FAKE_TOKEN not in caplog.text + out.err + lines[0]


def test_prepare_deploy_refuses_public_exit_2(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = _hf_api(private=False)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: api)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--prepare-deploy"]) == 2
    assert capsys.readouterr().out == ""


def test_prepare_deploy_without_token_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke, "get_token", lambda: None)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--prepare-deploy"]) == 2


# --- tabs (M0 S4) --------------------------------------------------------------------------------


def test_tabs_all_present_pass_exit_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    assert _main(monkeypatch, _tabs_config()) == 0


def test_missing_core_tab_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    body = _tabs_config(tabs=("Analyze", "Observability", "Build Progress"))
    assert _main(monkeypatch, body) == 4


def test_missing_progress_tab_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    body = _tabs_config(tabs=("Analyze", "All MP3 History", "Observability"))
    assert _main(monkeypatch, body) == 4


def test_progress_tab_without_m0_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    assert _main(monkeypatch, _tabs_config(progress_text="No progress data yet")) == 4


@pytest.mark.parametrize("raw", ["false", "0", "No"])
def test_progress_tab_off_asserts_absent(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", raw)
    absent = _tabs_config(tabs=("Analyze", "All MP3 History", "Observability"))
    assert _main(monkeypatch, absent) == 0
    assert _main(monkeypatch, _tabs_config()) == 4


def test_non_json_config_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    assert _main(monkeypatch, "CallIntelligence · v0.0.0-abc+abc") == 4


# --- M1 live acceptance (S5) ---------------------------------------------------------------------

GOOD_MP3 = "\n".join(
    [
        "- **Format:** MP3",
        "- **Duration:** 01:05 (65.3 s)",
        "- **Sample rate:** 44,100 Hz",
        "- **Channels:** mono",
    ]
)
GOOD_OGG = "❌ **Error:** Unsupported format. Accepted: WAV, MP3, FLAC, M4A."


RAW_SSN = "123-45-6789"
CALL_ID = "0b6f3c9e-5a4d-4e0f-9a7b-2f1d8c3e4a56"
GOOD_M2 = "\n".join(
    [
        f"- **Call ID:** {CALL_ID}",
        "- **Validation:** passed",
        "- **Format:** MP3",
        "- **PII detected:** caller_id",
        "- **Caller ID (masked):** [REDACTED_SSN]",
    ]
)


class FakeApi:
    """Stands in for gradio_client.Client; predict returns canned text per sample name."""

    def __init__(self, mp3: str = GOOD_MP3, ogg: str = GOOD_OGG, m2: str | None = None) -> None:
        self.outputs = {"01_normal.mp3": mp3, "bad.ogg": ogg}
        self.m2 = GOOD_M2 if m2 is None else m2
        self.calls: list[str] = []
        self.args: list[tuple] = []

    def submit(self, file, *args, api_name: str):
        outer = self

        class Job:
            def result(self, timeout: float | None = None) -> str:
                assert timeout == smoke.PER_CALL_TIMEOUT_S
                return outer.predict(file, *args, api_name=api_name)

            def cancel(self) -> bool:
                return True

        return Job()

    def predict(self, file, *args, api_name: str) -> str:
        assert api_name == "/analyze"
        name = Path(file["path"] if isinstance(file, dict) else str(file)).name
        self.calls.append(name)
        self.args.append(args)
        return self.m2 if args else self.outputs[name]


def _m1(monkeypatch: pytest.MonkeyPatch, api: FakeApi, body: str | None = None) -> int:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: api)
    client = _client(lambda r: httpx.Response(200, text=body or _tabs_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M1"]
    return smoke.main(argv, client=client)


def test_m1_passes_with_good_outputs(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = FakeApi()
    assert _m1(monkeypatch, api) == 0
    assert "PASS M1" in capsys.readouterr().out
    assert api.calls == ["01_normal.mp3", "bad.ogg"]


@pytest.mark.parametrize(
    "mp3",
    [
        GOOD_MP3.replace("MP3", "WAV"),
        GOOD_MP3.replace("01:05 (65.3 s)", "65 seconds"),
        GOOD_MP3.replace("44,100 Hz", "44100"),
        GOOD_MP3.replace("mono", "unknown"),
    ],
)
def test_m1_bad_mp3_output_exit_4(monkeypatch: pytest.MonkeyPatch, capsys, mp3: str) -> None:
    assert _m1(monkeypatch, FakeApi(mp3=mp3)) == 4
    assert "FAIL M1" in capsys.readouterr().out


def test_m1_channels_line_with_digit_is_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _m1(monkeypatch, FakeApi(mp3=GOOD_MP3.replace("mono", "6"))) == 0


@pytest.mark.parametrize("fmt", ["WAV", "MP3", "FLAC", "M4A"])
def test_m1_ogg_missing_a_format_exit_4(monkeypatch: pytest.MonkeyPatch, fmt: str) -> None:
    assert _m1(monkeypatch, FakeApi(ogg=GOOD_OGG.replace(fmt, "XXX"))) == 4


def test_m1_ogg_without_error_word_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _m1(monkeypatch, FakeApi(ogg="WAV MP3 FLAC M4A")) == 4


def test_m1_failure_excerpt_is_scrubbed(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    api = FakeApi(mp3=f"nothing useful {FAKE_TOKEN}")
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: api)
    err = smoke.SmokeError
    with pytest.raises(err) as exc:
        smoke.check_analyze(api, smoke.SAMPLES_DIR, FAKE_TOKEN)
    assert FAKE_TOKEN not in str(exc.value)
    assert "nothing useful" in str(exc.value)


def test_m1_missing_sample_exit_4(tmp_path: Path) -> None:
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_analyze(FakeApi(), tmp_path)
    assert exc.value.code == 4


def test_m1_predict_exception_exit_4_no_token(tmp_path: Path) -> None:
    (tmp_path / "01_normal.mp3").write_bytes(b"x")

    class Boom:
        def submit(self, *a, **k):
            raise RuntimeError(f"leak {FAKE_TOKEN}")

    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_analyze(Boom(), tmp_path, FAKE_TOKEN)
    assert exc.value.code == 4
    assert FAKE_TOKEN not in str(exc.value)


def test_m1_runs_m0_first_and_skips_api_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    assert _m1(monkeypatch, api, body="<html>no footer</html>") == 4
    assert api.calls == []
    assert _m1(monkeypatch, api, body=_tabs_config("v0.0.0-def+def")) == 3
    assert api.calls == []


def test_m1_logs_elapsed_seconds(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="smoke")
    assert _m1(monkeypatch, FakeApi()) == 0
    assert "01_normal.mp3 took" in caplog.text
    assert "bad.ogg took" in caplog.text


def test_make_api_client_error_exit_2_no_message_text(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import gradio_client

    def boom(*a, **k):
        raise ValueError(f"hub said {FAKE_TOKEN}")

    monkeypatch.setattr(gradio_client, "Client", boom)
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    client = _client(lambda r: httpx.Response(200, text=_tabs_config()))
    argv = ["--url", SPACE_HOST, "--milestone", "M1", "--no-wait"]
    assert smoke.main(argv, client=client) == 2
    out = capsys.readouterr()
    assert FAKE_TOKEN not in out.out + out.err
    assert "ValueError" in out.out
    assert "hub said" not in out.out


def test_make_api_client_passes_token_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    import gradio_client

    seen: dict = {}

    def fake(url, **kwargs):
        seen.update(url=url, **kwargs)
        return "client"

    monkeypatch.setattr(gradio_client, "Client", fake)
    assert smoke.make_api_client("http://x", FAKE_TOKEN) == "client"
    assert seen == {
        "url": "http://x",
        "hf_token": FAKE_TOKEN,
        "verbose": False,
        "analytics_enabled": False,
    }


def test_analyze_uploads_file_and_returns_text(tmp_path: Path) -> None:
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    api = MagicMock()
    api.submit.return_value.result.return_value = "md"
    assert smoke.analyze(api, f) == "md"
    assert api.submit.call_args.kwargs["api_name"] == "/analyze"
    api.submit.return_value.result.assert_called_once_with(timeout=smoke.PER_CALL_TIMEOUT_S)


def test_analyze_timeout_exits_4_without_echo_and_cancels(tmp_path: Path) -> None:
    (tmp_path / "01_normal.mp3").write_bytes(b"x")
    api = MagicMock()
    api.submit.return_value.result.side_effect = TimeoutError(f"leak {FAKE_TOKEN} body text")
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_analyze(api, tmp_path, FAKE_TOKEN)
    assert exc.value.code == 4
    assert FAKE_TOKEN not in str(exc.value)
    assert "body text" not in str(exc.value)
    assert "TimeoutError" in str(exc.value)
    api.submit.return_value.cancel.assert_called_once()


# --- M2 live acceptance (S5) ---------------------------------------------------------------------


def _m2(monkeypatch: pytest.MonkeyPatch, api: FakeApi, body: str | None = None) -> int:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: api)
    client = _client(lambda r: httpx.Response(200, text=body or _tabs_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M2"]
    return smoke.main(argv, client=client)


def test_m2_passes_and_runs_m0_m1_m2_in_order(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = FakeApi()
    assert _m2(monkeypatch, api) == 0
    assert "PASS M2" in capsys.readouterr().out
    assert api.calls == ["01_normal.mp3", "bad.ogg", "01_normal.mp3"]
    assert api.args[-1] == (RAW_SSN, "")


def test_m2_runs_m0_first_and_skips_api_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi()
    assert _m2(monkeypatch, api, body="<html>no footer</html>") == 4
    assert api.calls == []


def test_m2_runs_m1_before_m2(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi(mp3=GOOD_MP3.replace("MP3", "WAV"))
    assert _m2(monkeypatch, api) == 4
    assert api.calls == ["01_normal.mp3"]


def test_m2_argparse_accepts_m2() -> None:
    assert "M2" in smoke.MILESTONES
    assert "M2" in smoke.CHECKS


@pytest.mark.parametrize(
    ("m2", "problem"),
    [
        (GOOD_M2.replace(CALL_ID, "not-a-uuid"), "Call ID"),
        (GOOD_M2.replace("- **Call ID:** " + CALL_ID + "\n", ""), "Call ID"),
        (GOOD_M2.replace("- **PII detected:** caller_id\n", ""), "PII"),
        (GOOD_M2.replace("caller_id", "filename"), "PII"),
        (GOOD_M2.replace("[REDACTED_SSN]", "[REDACTED]"), "[REDACTED_SSN]"),
    ],
)
def test_m2_bad_output_exit_4(
    monkeypatch: pytest.MonkeyPatch, capsys, m2: str, problem: str
) -> None:
    assert _m2(monkeypatch, FakeApi(m2=m2)) == 4
    out = capsys.readouterr().out
    assert "FAIL M2 (exit 4)" in out
    assert problem in out


def test_m2_raw_ssn_in_response_exit_4_and_never_echoed(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    leaky = GOOD_M2 + f"\n- **Caller ID:** {RAW_SSN}"
    assert _m2(monkeypatch, FakeApi(m2=leaky)) == 4
    out = capsys.readouterr().out
    assert "raw SSN" in out
    assert RAW_SSN not in out


def test_m2_uuid_must_parse() -> None:
    bad = GOOD_M2.replace(CALL_ID, "a" * 36)
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_m2(FakeApi(m2=bad), ROOT / "data" / "samples")
    assert exc.value.code == 4


# --- M3 live acceptance (S7) ---------------------------------------------------------------------

M3_TRANSCRIPT = (
    "[00:01] Agent: Thanks for calling.\n[00:04] Customer: Hi, I have a billing question."
)
M3_STATUS = (
    "- **Cached:** {cached}\n- **Audit:** pipeline_started, {audit}\n"
    "- **Timing:** transcription {s} s"
)
M3_FIRST = "\n".join(
    [M3_TRANSCRIPT, M3_STATUS.format(cached="no", audit="transcription_completed", s="12.3")]
)
M3_CARD = "[00:02] Customer: my card is [REDACTED_CARD] ok\n- **Redacted:** CARD: 1"
M3_INJECTION = (
    "❌ **Error:** injection detected\n- **Injection patterns:** ignore_previous, role_override"
)
M3_AGAIN = "\n".join([M3_TRANSCRIPT, M3_STATUS.format(cached="yes", audit="cache_hit", s="0.1")])
RAW_CARD = "4111 1111 1111 1111"


class FakeM3Api(FakeApi):
    """Canned M3 outputs by sample name; a repeated 01_normal gets the cached output.

    Like the real endpoint, predict returns a (transcript, status) tuple for M3 runs.
    """

    def __init__(self, **overrides: str) -> None:
        super().__init__()
        self.m3 = {
            "first": M3_FIRST,
            "card": M3_CARD,
            "injection": M3_INJECTION,
            "again": M3_AGAIN,
            **overrides,
        }
        self.seen_normal = 0

    def predict(self, file, *args, api_name: str):
        name = Path(file["path"] if isinstance(file, dict) else str(file)).name
        if name == "bad.ogg" or args:
            return super().predict(file, *args, api_name=api_name)
        self.calls.append(name)
        if name == "02_pii_card.mp3":
            return self.m3["card"]
        if name == "04_injection.mp3":
            return self.m3["injection"]
        self.seen_normal += 1
        # the first 01 run is M1's (properties); the M3 check's first run is the second
        if self.seen_normal == 1:
            return GOOD_MP3
        return tuple(self.m3["first" if self.seen_normal == 2 else "again"].split("\n", 1))


def _m3(monkeypatch: pytest.MonkeyPatch, api: FakeApi, body: str | None = None) -> int:
    monkeypatch.delenv("SHOW_PROGRESS_TAB", raising=False)
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: api)
    client = _client(lambda r: httpx.Response(200, text=body or _tabs_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M3"]
    return smoke.main(argv, client=client)


def test_m3_passes_and_runs_m0_to_m2_first(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = FakeM3Api()
    assert _m3(monkeypatch, api) == 0
    assert "PASS M3" in capsys.readouterr().out
    assert api.calls == [
        "01_normal.mp3",  # M1
        "bad.ogg",
        "01_normal.mp3",  # M2 (caller id)
        "01_normal.mp3",  # M3 first
        "02_pii_card.mp3",
        "04_injection.mp3",
        "01_normal.mp3",  # M3 re-upload
    ]


def test_m3_runs_m0_first_and_skips_api_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeM3Api()
    assert _m3(monkeypatch, api, body="<html>no footer</html>") == 4
    assert api.calls == []


def test_m3_runs_m2_before_m3(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeM3Api()
    api.m2 = GOOD_M2.replace("[REDACTED_SSN]", "[REDACTED]")
    assert _m3(monkeypatch, api) == 4
    assert api.calls == ["01_normal.mp3", "bad.ogg", "01_normal.mp3"]


def test_m3_registered() -> None:
    assert "M3" in smoke.MILESTONES
    assert smoke.CHECKS["M3"] is smoke.check_m3_live


def test_analyze_joins_tuple_output() -> None:
    api = MagicMock()
    api.submit.return_value.result.return_value = ("transcript text", "status text")
    out = smoke.analyze(api, ROOT / "data" / "samples" / "01_normal.mp3")
    assert out == "transcript text\nstatus text"


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"first": M3_FIRST.replace("Agent:", "Speaker 1:")}, "Agent"),
        ({"first": M3_FIRST.replace("Customer:", "Caller:")}, "Customer"),
        ({"first": M3_FIRST.replace("[00:01]", "00:01")}, "Agent"),
        ({"first": M3_FIRST.replace("Timing:** transcription 12.3 s", "Timing:** none")}, "Timing"),
        ({"card": M3_CARD.replace("[REDACTED_CARD]", "card")}, "[REDACTED_"),
        ({"injection": M3_INJECTION.replace("ignore_previous, role_override", "none")}, "pattern"),
        (
            {"injection": "- **Status:** transcribed\n- **Injection patterns:** ignore_previous"},
            "failed",
        ),
        ({"again": M3_AGAIN.replace("Cached:** yes", "Cached:** no")}, "Cached"),
        ({"again": M3_AGAIN.replace("cache_hit", "pipeline_started")}, "cache_hit"),
        ({"first": M3_FIRST.replace("12.3", "121.0")}, "above 2x"),
    ],
)
def test_m3_bad_output_exit_4(
    monkeypatch: pytest.MonkeyPatch, capsys, overrides: dict, problem: str
) -> None:
    assert _m3(monkeypatch, FakeM3Api(**overrides)) == 4
    out = capsys.readouterr().out
    assert "FAIL M3 (exit 4)" in out
    assert problem in out


@pytest.mark.parametrize(
    "leak", [RAW_CARD, "4111111111111111", "4111-1111-1111-1111", "4111 1111 1111 111"]
)
def test_m3_raw_digit_run_exit_4_and_never_echoed(
    monkeypatch: pytest.MonkeyPatch, capsys, leak: str
) -> None:
    card = M3_CARD + f"\n[00:05] Customer: it is {leak}"
    assert _m3(monkeypatch, FakeM3Api(card=card)) == 4
    out = capsys.readouterr().out
    assert "FAIL M3 (exit 4)" in out
    assert "digit run" in out
    assert leak not in out
    assert "Customer" not in out  # no response excerpt at all


def test_m3_short_digit_runs_and_uuid_are_not_a_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    card = M3_CARD + f"\n- **Call ID:** {CALL_ID}\n[00:05] Customer: order 1234 5678 ok 12 s"
    assert _m3(monkeypatch, FakeM3Api(card=card)) == 0


def test_m3_uuid_made_only_of_digits_is_not_a_leak() -> None:
    card = M3_CARD + "\n- **Call ID:** 20241231-1234-5678-9012-123456789012"
    api = FakeM3Api(card=card)
    smoke.check_m3(_AfterM2(api), ROOT / "data" / "samples")


class _AfterM2:
    """Skips M1/M2 so `check_m3` sees the M3 sequence only."""

    def __init__(self, api: FakeM3Api) -> None:
        api.seen_normal = 1
        self.api = api

    def submit(self, *args, **kwargs):
        return self.api.submit(*args, **kwargs)


def test_m3_timing_warns_above_target_without_failing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    api = FakeM3Api(first=M3_FIRST.replace("12.3", "75.0"))
    assert _m3(monkeypatch, api) == 0
    text = caplog.text
    assert "transcription 75.0 s is above 60" in text
    assert "time-to-ready" in text


def test_m3_timing_exactly_at_limit_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _m3(monkeypatch, FakeM3Api(first=M3_FIRST.replace("12.3", "120.0"))) == 0


def test_m3_cache_hit_over_one_second_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    assert _m3(monkeypatch, FakeM3Api(again=M3_AGAIN.replace("0.1", "2.5"))) == 0
    assert "cache-hit transcription 2.5 s" in caplog.text


def test_m3_already_cached_first_run_skips_the_uncached_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cached = M3_FIRST.replace("Cached:** no", "Cached:** yes").replace("12.3", "300.0")
    assert _m3(monkeypatch, FakeM3Api(first=cached)) == 0


def test_m3_missing_sample_exit_4(tmp_path: Path) -> None:
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_m3(FakeM3Api(), tmp_path)
    assert exc.value.code == 4
