"""scripts/smoke.py: footer parsing, version compare, exit codes, token hygiene (SPEC §15.1)."""

import importlib.util
import json
import logging
import shutil
import sys
from pathlib import Path
from unittest.mock import MagicMock, create_autospec

import httpx
import pytest
from gradio_client import Client as GradioClient
from huggingface_hub import HfApi, SpaceInfo, SpaceRuntime

from src.agents.qa_scoring import DIMENSION_WEIGHTS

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
    tabs: tuple[str, ...] = ("Analyze Call", "All MP3 History", "Observability", "Build Progress"),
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
    if not (ROOT / ".git").exists() or shutil.which("git") is None:
        pytest.skip("needs git metadata (a clean export has no .git)")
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
        ("http://x.hf.space/", False),  # never in clear text, even to an HF host
        ("http://huggingface.co/x", False),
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
    tab: str = "true",
) -> int:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", tab)  # _tabs_config() carries the Build Progress tab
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
    assert "ALLOW_PUBLIC_SPACE=1" in str(exc.value)


def test_ensure_private_space_allows_public_only_with_opt_in(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    api = _hf_api(private=False)
    smoke.ensure_private_space(api, SPACE, allow_public=True)
    assert api.create_repo.call_args.kwargs["private"] is True  # a missing Space is still private
    assert "public Space" in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("", False), ("0", False), ("true", False), ("yes", False), ("1", True),
     (" 1 ", True)],
)  # fmt: skip
def test_allow_public_space_needs_exactly_1(value: str | None, expected: bool) -> None:
    env = {} if value is None else {"ALLOW_PUBLIC_SPACE": value}
    assert smoke.allow_public_space(env) is expected


def test_upload_deploy_is_one_upload_folder_commit_without_token_echo(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys, tmp_path: Path
) -> None:
    caplog.set_level(logging.DEBUG)
    api = _hf_api(private=True)
    made: dict[str, str | None] = {}

    def make(token: str | None = None) -> HfApi:
        made["token"] = token
        return api

    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", make)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--upload-deploy", str(tmp_path), "--message", "deploy v1"]) == 0
    out = capsys.readouterr()
    assert made["token"] == FAKE_TOKEN  # the library authenticates; the token is never an argv/echo
    api.upload_folder.assert_called_once()
    kwargs = api.upload_folder.call_args.kwargs
    assert kwargs["repo_id"] == SPACE and kwargs["repo_type"] == "space"
    assert kwargs["folder_path"] == str(tmp_path)
    assert kwargs["delete_patterns"] == "*"
    assert kwargs["commit_message"] == "deploy v1"
    assert out.out.splitlines() == [SPACE_HOST]
    assert FAKE_TOKEN not in caplog.text + out.err + out.out


def test_upload_deploy_refuses_public_exit_2_and_uploads_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = _hf_api(private=False)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: api)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    monkeypatch.delenv("ALLOW_PUBLIC_SPACE", raising=False)
    assert smoke.main(["--upload-deploy", str(tmp_path), "--message", "m"]) == 2
    api.upload_folder.assert_not_called()
    assert capsys.readouterr().out == ""


def test_upload_deploy_to_public_space_with_opt_in_uploads(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = _hf_api(private=False)
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: api)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    monkeypatch.setenv("ALLOW_PUBLIC_SPACE", "1")
    assert smoke.main(["--upload-deploy", str(tmp_path), "--message", "m"]) == 0
    api.upload_folder.assert_called_once()
    assert capsys.readouterr().out.splitlines() == [SPACE_HOST]


def test_upload_deploy_without_token_exit_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(smoke, "get_token", lambda: None)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--upload-deploy", str(tmp_path), "--message", "m"]) == 2


def test_upload_deploy_failure_never_leaks_the_token(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = _hf_api(private=True)
    api.upload_folder.side_effect = RuntimeError(f"bad {FAKE_TOKEN}")
    monkeypatch.setattr(smoke, "get_token", lambda: FAKE_TOKEN)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: api)
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    assert smoke.main(["--upload-deploy", str(tmp_path), "--message", "m"]) == 2
    out = capsys.readouterr()
    assert FAKE_TOKEN not in out.out + out.err and "RuntimeError" in out.err


# --- tabs (M0 S4) --------------------------------------------------------------------------------


def test_tabs_all_present_pass_exit_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    assert _main(monkeypatch, _tabs_config()) == 0


def test_progress_tab_expected_defaults_to_absent_like_the_app() -> None:
    assert smoke.progress_tab_expected({}) is False
    assert smoke.progress_tab_expected({"SHOW_PROGRESS_TAB": "true"}) is True


def test_missing_core_tab_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    body = _tabs_config(tabs=("Analyze Call", "Observability", "Build Progress"))
    assert _main(monkeypatch, body) == 4


def test_missing_progress_tab_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    body = _tabs_config(tabs=("Analyze Call", "All MP3 History", "Observability"))
    assert _main(monkeypatch, body) == 4


def test_progress_tab_without_m0_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    assert _main(monkeypatch, _tabs_config(progress_text="No progress data yet")) == 4


@pytest.mark.parametrize("raw", ["false", "0", "No"])
def test_progress_tab_off_asserts_absent(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    absent = _tabs_config(tabs=("Analyze Call", "All MP3 History", "Observability"))
    assert _main(monkeypatch, absent, tab=raw) == 0
    assert _main(monkeypatch, _tabs_config(), tab=raw) == 4


def test_non_json_config_exit_4(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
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
        "- **Caller ID (PII-masked):** [REDACTED_SSN]",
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


def _autospec_client(fake: FakeApi) -> MagicMock:
    """The canned fake behind a `create_autospec(Client)` shell: the shell rejects any call whose
    method name or keyword the real gradio_client.Client does not have, so a drifted call fails here
    instead of live. The fake only supplies the canned replies."""
    client = create_autospec(GradioClient, instance=True)
    client.submit.side_effect = fake.submit
    client.predict.side_effect = fake.predict
    return client


def test_autospec_client_rejects_a_renamed_keyword_or_method() -> None:
    client = _autospec_client(FakeApi())
    with pytest.raises(TypeError):
        client.submit("f", api_nam="/analyze")  # a typo'd kwarg is not in Client.submit
    with pytest.raises(AttributeError):
        client.submitt("f")  # nor is a misspelled method


def _m1(monkeypatch: pytest.MonkeyPatch, api: FakeApi, body: str | None = None) -> int:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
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
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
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
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    client = _client(lambda r: httpx.Response(200, text=_tabs_config()))
    argv = ["--url", SPACE_HOST, "--milestone", "M1", "--no-wait"]
    assert smoke.main(argv, client=client) == 2
    out = capsys.readouterr()
    assert FAKE_TOKEN not in out.out + out.err
    assert "ValueError" in out.out
    assert "hub said" not in out.out


def _capture_client(monkeypatch: pytest.MonkeyPatch) -> dict:
    import gradio_client

    seen: dict = {}

    def fake(url, **kwargs):
        seen.update(url=url, **kwargs)
        return "client"

    monkeypatch.setattr(gradio_client, "Client", fake)
    return seen


def test_make_api_client_hf_space_host_gets_saved_token(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_client(monkeypatch)
    assert smoke.make_api_client("https://x.hf.space", FAKE_TOKEN) == "client"
    assert seen == {
        "url": "https://x.hf.space",
        "hf_token": FAKE_TOKEN,
        "verbose": False,
        "analytics_enabled": False,
    }


@pytest.mark.parametrize(
    ("url", "token"),
    [
        ("https://example.com", FAKE_TOKEN),
        ("https://hf.space.evil.com", FAKE_TOKEN),
        ("http://localhost:7860", None),
        ("http://127.0.0.1:7860", FAKE_TOKEN),
        ("https://x.hf.space", False),
        ("https://x.hf.space", None),
    ],
)
def test_make_api_client_other_hosts_get_token_false(
    monkeypatch: pytest.MonkeyPatch, url: str, token: object
) -> None:
    seen = _capture_client(monkeypatch)
    called: list[int] = []
    monkeypatch.setattr(smoke, "get_token", lambda: called.append(1) or FAKE_TOKEN)
    smoke.make_api_client(url, token)  # type: ignore[arg-type]
    assert seen["hf_token"] is False
    assert called == []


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
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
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
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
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


def test_analyze_ignores_the_two_m5_file_outputs() -> None:
    """M5 adds PDF and JSON outputs after the four text parts; they are paths, not text."""
    api = MagicMock()
    api.submit.return_value.result.return_value = ("t", "s", "sum", "qa", "/x/r.pdf", None)
    out = smoke.analyze(api, ROOT / "data" / "samples" / "01_normal.mp3")
    assert out == "t\ns\nsum\nqa"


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


# --- M4: summary + QA live acceptance ------------------------------------------------------------

M4_WEIGHTS = dict(DIMENSION_WEIGHTS)
M4_LABELS = {
    "professionalism": "Professionalism",
    "empathy": "Empathy",
    "problem_resolution": "Problem resolution",
    "compliance": "Compliance",
    "communication_clarity": "Communication clarity",
}


def _m4_qa(scores: dict[str, int], overall: float | None = None, flags: str = "") -> str:
    exact = round(sum(scores[k] * w for k, w in M4_WEIGHTS.items()), 2)
    shown = exact if overall is None else overall
    rows = "\n".join(
        f"| {M4_LABELS[k]} | {int(w * 100)}% | {scores[k]} | fine |" for k, w in M4_WEIGHTS.items()
    )
    return (
        f"### Overall score\n**{shown:.2f}** / 5\n\n### Scores\n"
        "| Dimension | Weight | Score | Justification |\n|---|---|---|---|\n"
        f"{rows}\n\n### Compliance flags\n{flags or 'No compliance issues detected.'}"
    )


M4_SCORES = {
    "professionalism": 4,
    "empathy": 3,
    "problem_resolution": 5,
    "compliance": 4,
    "communication_clarity": 2,
}
M4_SUMMARY = "### Call purpose\nBalance question\n\n### Resolution\nresolved"
M4_STATUS = (
    "- **Call ID:** x\n- **Status:** analysed\n- **LLM:** mock (fixtures)\n"
    "- **Overall QA score:** {overall} / 5\n- **Audit:** pipeline_started, summary_completed\n"
    "- **Timing:** transcription 0.1 s, summarize and qa {sq} s"
)
M4_FLAG = "- 🔶 **high** (00:12): identity not verified before account details"


def _m4_out(overall: float | None = None, label: str = "mock (fixtures)", sq: str = "1.0") -> tuple:
    exact = round(sum(M4_SCORES[k] * w for k, w in M4_WEIGHTS.items()), 2)
    status = M4_STATUS.format(overall=f"{exact:.2f}", sq=sq).replace("mock (fixtures)", label)
    return (M3_TRANSCRIPT, status, M4_SUMMARY, _m4_qa(M4_SCORES, overall))


def _m4_flagged() -> tuple:
    return (
        M3_TRANSCRIPT,
        M4_STATUS.format(overall="x", sq="1.0"),
        M4_SUMMARY,
        _m4_qa(M4_SCORES, None, M4_FLAG),
    )


M4_BLOCKED = (
    "",
    "❌ **Error:** injection detected\n- **Injection patterns:** ignore_previous\n"
    "- **Audit:** pipeline_started, injection_detected, pipeline_failed",
    "",
    "",
)


class FakeM4Api(FakeM3Api):
    """M3 outputs for the first seven calls; the M4 phase gets scripted outputs per sample."""

    def __init__(self, **overrides) -> None:
        super().__init__()
        self.m4 = {
            "normal": _m4_out(),
            "flag": [_m4_flagged()],
            "injection": M4_BLOCKED,
            **overrides,
        }
        self.flag_calls = 0
        self.injection_calls = 0
        self.normal_calls = 0

    def predict(self, file, *args, api_name: str):
        name = Path(file["path"] if isinstance(file, dict) else str(file)).name
        if name == "03_compliance_no_id_check.mp3":
            self.calls.append(name)
            outs = self.m4["flag"]
            out = outs[min(self.flag_calls, len(outs) - 1)]
            self.flag_calls += 1
            return out
        if name == "04_injection.mp3":
            self.injection_calls += 1
            if self.injection_calls >= 2:
                self.calls.append(name)
                return self.m4["injection"]
        if name == "01_normal.mp3" and not args:
            self.normal_calls += 1
            if self.normal_calls >= 4:
                self.calls.append(name)
                return self.m4["normal"]
        return super().predict(file, *args, api_name=api_name)


def _m4(monkeypatch: pytest.MonkeyPatch, api: FakeApi, *extra: str, body: str | None = None) -> int:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
    client = _client(lambda r: httpx.Response(200, text=body or _tabs_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M4", *extra]
    return smoke.main(argv, client=client)


def test_m4_registered() -> None:
    assert "M4" in smoke.MILESTONES
    assert smoke.CHECKS["M4"] is smoke.check_m4_live


def test_m4_passes_and_runs_m0_to_m3_first(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = FakeM4Api()
    assert _m4(monkeypatch, api) == 0
    assert "PASS M4" in capsys.readouterr().out
    assert api.calls == [
        "01_normal.mp3",
        "bad.ogg",
        "01_normal.mp3",
        "01_normal.mp3",
        "02_pii_card.mp3",
        "04_injection.mp3",
        "01_normal.mp3",
        "01_normal.mp3",  # M4
        "03_compliance_no_id_check.mp3",
        "04_injection.mp3",
    ]


def test_m4_runs_m0_first_and_skips_api_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeM4Api()
    assert _m4(monkeypatch, api, body="<html>no footer</html>") == 4
    assert api.calls == []


def test_m4_runs_m3_before_m4(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeM4Api()
    api.m3["card"] = "no label"
    assert _m4(monkeypatch, api) == 4
    assert "03_compliance_no_id_check.mp3" not in api.calls


def test_m4_overall_must_equal_the_formula(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Break-check P3 (live side): a formatter showing the LLM's own number fails here."""
    api = FakeM4Api(normal=_m4_out(overall=4.9))
    assert _m4(monkeypatch, api) == 4
    out = capsys.readouterr().out
    assert "FAIL M4 (exit 4)" in out
    assert "overall" in out


def test_m4_status_overall_must_also_match(monkeypatch: pytest.MonkeyPatch) -> None:
    normal = list(_m4_out())
    normal[1] = normal[1].replace("QA score:** 3.", "QA score:** 4.")
    assert _m4(monkeypatch, FakeM4Api(normal=tuple(normal))) == 4


@pytest.mark.parametrize(
    "mutate",
    [
        lambda o: (o[0], o[1], "", o[3]),  # no summary
        lambda o: (o[0], o[1], o[2], o[3].replace("| Empathy |", "| Warmth |")),  # a row missing
        lambda o: (o[0], o[1], o[2], o[3].replace("### Overall score", "### Total")),  # no overall
        lambda o: (o[0], o[1].replace("- **LLM:** mock (fixtures)\n", ""), o[2], o[3]),
    ],
)
def test_m4_bad_normal_output_exit_4(monkeypatch: pytest.MonkeyPatch, mutate) -> None:
    assert _m4(monkeypatch, FakeM4Api(normal=mutate(_m4_out()))) == 4


def test_m4_flag_retried_once_then_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    medium = _m4_flagged()[:3] + (_m4_qa(M4_SCORES, None, "- ⚠️ **medium** (00:12): x"),)
    api = FakeM4Api(flag=[medium, _m4_flagged()])
    assert _m4(monkeypatch, api) == 0
    assert api.flag_calls == 2


def test_m4_flag_missing_twice_exit_4_without_echo(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    secret = "SECRETRESPONSETEXT"
    plain = (M3_TRANSCRIPT, "s", M4_SUMMARY, _m4_qa(M4_SCORES) + secret)
    api = FakeM4Api(flag=[plain])
    assert _m4(monkeypatch, api) == 4
    assert api.flag_calls == 2  # one retry only
    out = capsys.readouterr().out
    assert "FAIL M4 (exit 4)" in out
    assert secret not in out


def test_m4_flag_needs_a_timestamp(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = _m4_flagged()[:3] + (_m4_qa(M4_SCORES, None, "- 🔴 **critical** (unknown): x"),)
    assert _m4(monkeypatch, FakeM4Api(flag=[bad])) == 4


def test_m4_injection_sample_must_show_no_summary(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    leaked = (M4_BLOCKED[0], M4_BLOCKED[1], M4_SUMMARY, "")
    assert _m4(monkeypatch, FakeM4Api(injection=leaked)) == 4
    assert "04_injection" in capsys.readouterr().out


def test_m4_injection_needs_audit_action(monkeypatch: pytest.MonkeyPatch) -> None:
    noaudit = (*M4_BLOCKED[:1], M4_BLOCKED[1].replace("injection_detected", "x"), "", "")
    assert _m4(monkeypatch, FakeM4Api(injection=noaudit)) == 4


def test_m4_gate_rejects_mock_label(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api = FakeM4Api()
    assert _m4(monkeypatch, api, "--gate") == 4
    assert "mock" in capsys.readouterr().out


def test_m4_gate_accepts_a_real_provider_label(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeM4Api(normal=_m4_out(label="groq / some-model"))
    assert _m4(monkeypatch, api, "--gate") == 0


def test_m4_timing_warns_above_120_and_fails_above_240(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="smoke"):
        assert _m4(monkeypatch, FakeM4Api(normal=_m4_out(sq="130.0"))) == 0
    assert any("120" in r.getMessage() for r in caplog.records)
    assert _m4(monkeypatch, FakeM4Api(normal=_m4_out(sq="250.0"))) == 4


def test_m4_timing_line_is_optional_for_the_llm_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    normal = list(_m4_out())
    normal[1] = normal[1].replace("- **Timing:** transcription 0.1 s, summarize and qa 1.0 s", "")
    assert _m4(monkeypatch, FakeM4Api(normal=tuple(normal))) == 0


def test_m4_missing_sample_exit_4(tmp_path: Path) -> None:
    with pytest.raises(smoke.SmokeError) as exc:
        smoke.check_m4(FakeM4Api(), tmp_path)
    assert exc.value.code == 4


def test_m4_call_failure_exit_4_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    class Boom(FakeM4Api):
        def predict(self, file, *args, api_name: str):
            if self.normal_calls >= 3 and not args:
                raise RuntimeError("SECRETDETAIL")
            return super().predict(file, *args, api_name=api_name)

    api = Boom()
    assert _m4(monkeypatch, api) == 4


def _real_qa_markdown(overall: float) -> str:
    """The real formatter output for a QAScoreResult carrying the given overall number."""
    from src.graph.state import QADimensionScore, QAScoreResult
    from src.utils.formatters import format_qa

    dims = {
        name: QADimensionScore(score=M4_SCORES[name], justification="fine at 00:05")
        for name in M4_WEIGHTS
    }
    qa = QAScoreResult(call_id="c", **dims, compliance_flags=[], overall_score=overall)
    return format_qa(qa)


def test_m4_formula_check_accepts_the_real_formatter_and_rejects_a_foreign_overall() -> None:
    right = _real_qa_markdown(3.8)
    assert smoke._qa_problems(right) == []
    assert round(sum(M4_SCORES[k] * w for k, w in M4_WEIGHTS.items()), 2) == 3.8
    assert smoke._qa_problems(_real_qa_markdown(4.9)) == [
        "overall does not equal the weighted sum of the dimension scores (P3)"
    ]


# --- M5: full graph, downloads, flagged and failed calls ---------------------------------------

M5_FORMATS = "WAV, MP3, FLAC, M4A"
M5_STATUS = (
    "- **Call ID:** x\n- **Status:** {status}\n- **LLM:** mock (fixtures)\n- **Audit:** {audit}"
)
M5_FLAGGED_STATUS = M5_STATUS.format(status="flagged_for_review", audit="pipeline_started, flagged")
M5_FAILED = (
    "",
    f"❌ **Error:** unsupported format; accepted: {M5_FORMATS}\n"
    "- **Audit:** pipeline_started, intake_failed, pipeline_failed",
    "",
    "",
    None,
    None,
)


def _m5_normal(files: tuple, overall: float | None = None, status: str | None = None) -> tuple:
    """One 01_normal result carrying everything M1, M3, M4 and M5 assert (the run reuses it)."""
    m4 = _m4_out(overall)
    text0 = f"{M3_TRANSCRIPT}\n{GOOD_MP3}"
    state = status or "- **Cached:** no\n" + m4[1]
    return (text0, state, m4[2], m4[3], *files)


class FakeM5Api(FakeM4Api):
    """The M5 run analyses 01_normal twice (the first result is reused by M3/M4/M5) and returns
    6-tuples with file outputs."""

    def __init__(self, tmp_path: Path, **overrides) -> None:
        super().__init__()
        pdf = tmp_path / "report.pdf"
        pdf.write_bytes(b"%PDF-1.4 synthetic")
        doc = tmp_path / "report.json"
        doc.write_text(json.dumps({"call_id": "x", "summary": {"purpose": "p"}}))
        self.files = (str(pdf), str(doc))
        self.m5 = {
            "normal": _m5_normal(self.files),
            "flagged": [(M3_TRANSCRIPT, M5_FLAGGED_STATUS, M4_SUMMARY, "qa", *self.files)],
            "failed": M5_FAILED,
            **overrides,
        }
        self.flagged_calls = 0
        self.m5_normal_calls = 0

    def predict(self, file, *args, api_name: str):
        name = Path(file["path"] if isinstance(file, dict) else str(file)).name
        if name == "05_critical_violation.mp3":
            self.calls.append(name)
            outs = self.m5["flagged"]
            out = outs[min(self.flagged_calls, len(outs) - 1)]
            self.flagged_calls += 1
            return out
        if name == "text_as.wav":
            self.calls.append(name)
            return self.m5["failed"]
        if name == "01_normal.mp3" and not args:
            self.m5_normal_calls += 1
            self.calls.append(name)
            if self.m5_normal_calls == 1:
                return self.m5["normal"]
            return tuple(self.m3["again"].split("\n", 1))
        return super().predict(file, *args, api_name=api_name)


def _m5(monkeypatch: pytest.MonkeyPatch, api: FakeApi, *extra: str, body: str | None = None) -> int:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
    client = _client(lambda r: httpx.Response(200, text=body or _tabs_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M5", *extra]
    return smoke.main(argv, client=client)


def test_m5_registered() -> None:
    assert "M5" in smoke.MILESTONES
    assert smoke.CHECKS["M5"] is smoke.check_m5_live


def test_m5_passes_and_runs_m0_to_m4_first(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = FakeM5Api(tmp_path)
    assert _m5(monkeypatch, api) == 0
    assert "PASS M5" in capsys.readouterr().out
    assert api.calls[-3:] == ["04_injection.mp3", "05_critical_violation.mp3", "text_as.wav"]
    assert len(api.calls) == 10


def test_m5_runs_m4_before_m5(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    api = FakeM5Api(tmp_path)
    api.m5["normal"] = _m5_normal(api.files, overall=4.9)
    assert _m5(monkeypatch, api) == 4
    assert "05_critical_violation.mp3" not in api.calls


def test_m5_runs_m0_first_and_skips_api_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api = FakeM5Api(tmp_path)
    assert _m5(monkeypatch, api, body="<html>no footer</html>") == 4
    assert api.calls == []


def test_m5_missing_download_exit_4_without_echo(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    """Break-check: with the PDF assertion removed this passes and the test fails."""
    base = FakeM5Api(tmp_path)
    no_pdf = _m5_normal((None, base.files[1]))
    api = FakeM5Api(tmp_path, normal=no_pdf)
    assert _m5(monkeypatch, api) == 4
    out = capsys.readouterr().out
    assert "FAIL M5 (exit 4)" in out and "01_normal.mp3: no PDF download" in out
    assert "Call ID" not in out and str(tmp_path) not in out


def test_m5_missing_json_download_exit_4(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    base = FakeM5Api(tmp_path)
    only_pdf = _m5_normal((base.files[0],))
    assert _m5(monkeypatch, FakeM5Api(tmp_path, normal=only_pdf)) == 4


def test_m5_download_file_gone_exit_4(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    gone = _m5_normal((str(tmp_path / "no.pdf"), {"path": 3}))
    assert _m5(monkeypatch, FakeM5Api(tmp_path, normal=gone)) == 4


def test_m5_pdf_must_start_with_magic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    api = FakeM5Api(tmp_path)
    Path(api.files[0]).write_bytes(b"not a pdf")
    assert _m5(monkeypatch, api) == 4


@pytest.mark.parametrize(
    "content", ["{not json", "[1, 2]", json.dumps({"summary": 1}), json.dumps({"call_id": "x"})]
)
def test_m5_json_must_parse_and_hold_call_id_and_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str
) -> None:
    api = FakeM5Api(tmp_path)
    Path(api.files[1]).write_text(content)
    assert _m5(monkeypatch, api) == 4


def test_m5_accepts_gradio_file_dicts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    base = FakeM5Api(tmp_path)
    as_dicts = _m5_normal(({"path": base.files[0]}, {"path": base.files[1]}))
    assert _m5(monkeypatch, FakeM5Api(tmp_path, normal=as_dicts)) == 0


def test_m5_flag_retried_once_then_passes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    base = FakeM5Api(tmp_path)
    plain = (M3_TRANSCRIPT, M5_STATUS.format(status="completed", audit="x"), "", "", *base.files)
    api = FakeM5Api(tmp_path, flagged=[plain, base.m5["flagged"][0]])
    assert _m5(monkeypatch, api) == 0
    assert api.calls.count("05_critical_violation.mp3") == 2


def test_m5_wrong_status_twice_exit_4_without_echo(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    base = FakeM5Api(tmp_path)
    plain = (
        M3_TRANSCRIPT,
        M5_STATUS.format(status="completed", audit="SECRETAUDIT"),
        "",
        "",
        *base.files,
    )
    api = FakeM5Api(tmp_path, flagged=[plain])
    assert _m5(monkeypatch, api) == 4
    out = capsys.readouterr().out
    assert "05_critical_violation.mp3: status is not flagged_for_review" in out
    assert "SECRETAUDIT" not in out
    assert api.calls.count("05_critical_violation.mp3") == 2  # at most one retry (§15.1)
    assert "text_as.wav" not in api.calls


def test_m5_flagged_call_must_still_produce_the_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_files = (M3_TRANSCRIPT, M5_FLAGGED_STATUS, M4_SUMMARY, "qa", None, None)
    assert _m5(monkeypatch, FakeM5Api(tmp_path, flagged=[no_files])) == 4


@pytest.mark.parametrize("missing", ["WAV", "MP3", "FLAC", "M4A"])
def test_m5_failed_reason_must_list_every_format(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    failed = (M5_FAILED[0], M5_FAILED[1].replace(missing, "xxx"), "", "", None, None)
    assert _m5(monkeypatch, FakeM5Api(tmp_path, failed=failed)) == 4


def test_m5_failed_needs_intake_failed_in_audit(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    failed = (
        M5_FAILED[0],
        M5_FAILED[1].replace("intake_failed", "pipeline_failed"),
        "",
        "",
        None,
        None,
    )
    assert _m5(monkeypatch, FakeM5Api(tmp_path, failed=failed)) == 4
    assert "no intake_failed in the audit line" in capsys.readouterr().out


def test_m5_failed_status_must_be_failed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ok = (M3_TRANSCRIPT, f"{M5_FORMATS}\n- **Audit:** intake_failed", "", "", None, None)
    assert _m5(monkeypatch, FakeM5Api(tmp_path, failed=ok)) == 4


def test_m5_gate_rejects_mock_label(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert _m5(monkeypatch, FakeM5Api(tmp_path), "--gate") == 4


def test_m5_llm_budget_stays_within_the_contract() -> None:
    """SPEC §15.1: M5 adds 01 + 05 (one retry on 05) = at most 3 real-LLM calls."""
    assert smoke.M5_LLM_JOURNEYS == 2
    assert smoke.M5_LLM_JOURNEYS + smoke.M5_FLAG_RETRIES <= 3


LLM_SAMPLES = {"01_normal.mp3", "02_pii_card.mp3", "03_compliance_no_id_check.mp3"} | {
    "05_critical_violation.mp3"
}


def test_m5_live_run_analyses_each_llm_sample_once_plus_allowed_repeats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Break-check: without RunCache the run uploads 01_normal five times (not three)."""
    api = FakeM5Api(tmp_path)
    assert _m5(monkeypatch, api) == 0
    reaching_model = [c for c in api.calls if c in LLM_SAMPLES]
    assert reaching_model.count("01_normal.mp3") == 3  # M1 (reused), M2 caller id, M3 cache proof
    for name in LLM_SAMPLES - {"01_normal.mp3"}:
        assert reaching_model.count(name) == 1
    assert len(reaching_model) == smoke.M5_LIVE_ANALYSES_NOMINAL


def test_m5_live_worst_case_budget_constants_and_bound() -> None:
    """Nominal 6 analyses (12 calls); +1 retry each for 03 and 05 gives 8 (16 calls), under the
    SPEC §15.1 worst case of 32 calls."""
    assert smoke.M5_LIVE_ANALYSES_NOMINAL == 6
    assert smoke.M5_LIVE_MAX_ANALYSES == 6 + smoke.M4_FLAG_RETRIES + smoke.M5_FLAG_RETRIES == 8
    assert smoke.M5_LIVE_MAX_LLM_CALLS == 16
    assert smoke.M5_LIVE_MAX_LLM_CALLS <= 32


def test_retry_after_a_miss_uploads_again_instead_of_reusing(tmp_path: Path) -> None:
    api = smoke.RunCache(FakeM5Api(tmp_path))
    samples = ROOT / "data" / "samples"
    first = smoke._analyze_sample_outputs(api, samples, "04_injection.mp3", None)
    again = smoke._analyze_sample_outputs(api, samples, "04_injection.mp3", None)
    assert again is first and api.api.calls == ["04_injection.mp3"]
    smoke._analyze_sample_outputs(api, samples, "04_injection.mp3", None, fresh=True)
    assert api.api.calls == ["04_injection.mp3"] * 2
    smoke._analyze_sample_outputs(api, samples, "04_injection.mp3", None, caller_id="x")
    assert len(api.api.calls) == 3  # another caller id is another analysis


def test_analyze_outputs_returns_text_and_file_outputs(tmp_path: Path) -> None:
    api = FakeM5Api(tmp_path)
    text, files = smoke.analyze_outputs(api, ROOT / "data" / "samples" / "text_as.wav")
    assert "intake_failed" in text and files == [None, None]
    only, none = smoke.analyze_outputs(FakeApi(), ROOT / "data" / "samples" / "bad.ogg")
    assert "Error" in only and none == []


# --- M6 S7: all seven journeys, session isolation, cap check (SPEC §3.2, §15 M6, §15.1) ----------

BANNER = "Demo — do not upload real calls; storage resets on restart"
SEEDED = 6
JOURNEY_FILES = ("01_normal.mp3", "02_pii_card.mp3", "03_compliance_no_id_check.mp3")
M6_JOURNEYS = (*JOURNEY_FILES, "05_critical_violation.mp3")


def _space_config(banner: bool = True) -> str:
    """The tab shell with the demo banner in the Analyze Call tab."""
    cfg = json.loads(_tabs_config())
    texts = [
        c for c in cfg["components"] if c["type"] == "markdown" and "elem_id" not in c["props"]
    ]
    for comp in texts[:1]:  # Analyze
        comp["props"]["value"] = BANNER if banner else "placeholder"
    return json.dumps(cfg, ensure_ascii=False)


class World:
    """The server side of a Space: seeded rows (NULL session) plus per-session call records."""

    def __init__(self, seeded: int = SEEDED, leak: bool = False) -> None:
        self.seeded = seeded
        self.leak = leak
        self.records: dict[int, list[tuple[str, str]]] = {}  # session -> [(file, call id)]
        self.reads = 0

    def visible(self, session: int) -> list[tuple[str, str]]:
        own = list(self.records.get(session, []))
        if self.leak:
            own = [r for rows in self.records.values() for r in rows]
        seeded = [(f"seed_{i}.mp3", f"seed-{i}") for i in range(self.seeded)]
        return own + seeded


class FakeM6Api(FakeM5Api):
    """One gradio client = one session: reads History and Observability from the shared World."""

    count = 0

    def __init__(self, tmp_path: Path, world: World, **overrides) -> None:
        super().__init__(tmp_path, **overrides)
        FakeM6Api.count += 1
        self.session = FakeM6Api.count
        self.world = world
        self.history_calls = 0
        self.observability_total_shift = 0

    def predict(self, *args, api_name: str):
        if api_name == "/history":
            self.history_calls += 1
            rows = [["t", f, "completed", "4.00", 0] for f, _ in self.world.visible(self.session)]
            return {"headers": ["Time", "File", "Status", "Score (/5)", "Flags"], "data": rows}
        if api_name == "/observability":
            seen = self.world.visible(self.session)
            total = len(seen) + self.observability_total_shift
            metrics = (
                f"- **Total calls:** {total}\n- **Success rate:** 100.0%\n"
                "- **Average QA score (completed):** 4.00"
            )
            events = [["t", cid, "completed", ""] for _, cid in seen[:20]]
            return metrics, "LangSmith tracing: disabled", {"data": events}
        result = super().predict(*args, api_name=api_name)
        name = Path(args[0]["path"] if isinstance(args[0], dict) else str(args[0])).name
        if name not in M6_JOURNEYS:
            return result
        call_id = f"{self.session:08d}-0000-4000-8000-{len(self.calls):012d}"
        self.world.records.setdefault(self.session, []).append((name, call_id))
        if isinstance(result, tuple):
            return (result[0], f"{result[1]}\n- **Call ID:** {call_id}", *result[2:])
        return f"{result}\n- **Call ID:** {call_id}"


def _m6(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    world: World | None = None,
    config: str | None = None,
    env: str | None = "space",
    first: FakeM6Api | None = None,
    second: FakeM6Api | None = None,
    *extra: str,
    milestone: str = "M6",
    strip_tab: bool = True,
) -> int:
    world = world or World()
    first = first or FakeM6Api(tmp_path, world)
    second = second or FakeM6Api(tmp_path, world)
    clients = iter([_autospec_client(first), _autospec_client(second)])
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    if env:
        monkeypatch.setenv("APP_ENV", env)
    else:
        monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: next(clients))
    body = config or _space_config()
    cfg = json.loads(body)  # the shell has no Build Progress tab, matching SHOW_PROGRESS_TAB=false
    if strip_tab:
        cfg["components"] = [
            c for c in cfg["components"] if c.get("props", {}).get("label") != "Build Progress"
        ]
    client = _client(lambda r: httpx.Response(200, text=json.dumps(cfg, ensure_ascii=False)))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", milestone, *extra]
    return smoke.main(argv, client=client)


def test_m6_registered() -> None:
    assert "M6" in smoke.MILESTONES
    assert smoke.CHECKS["M6"] is smoke.check_m6_live


def test_m6_constants_match_the_product() -> None:
    from src.services import demo_limits

    assert smoke.DEMO_BANNER == demo_limits.DEMO_BANNER == BANNER
    assert smoke.CAP_MESSAGE == demo_limits.CAP_MESSAGE


def test_m6_passes_on_space_with_two_sessions(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    world = World()
    second = FakeM6Api(tmp_path, world)
    first = FakeM6Api(tmp_path, world)
    assert _m6(monkeypatch, tmp_path, world, first=first, second=second) == 0
    assert "PASS M6" in capsys.readouterr().out
    assert first.session != second.session
    assert first.history_calls >= 1 and second.history_calls >= 1
    assert second.calls == []  # the second session analysed nothing


def test_m6_adds_no_analyze_calls_so_the_demo_rate_limit_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """M6 reads History/Observability only; the cumulative run stays at M5's 10 analyses, which is
    exactly the default RATE_LIMIT_PER_MIN (10) on a Space, so one more call would be refused."""
    first = FakeM6Api(tmp_path, World())
    assert _m6(monkeypatch, tmp_path, first=first) == 0
    assert len(first.calls) == 10 <= smoke.DEFAULT_RATE_LIMIT_PER_MIN
    # the global window (all sessions, M6 gate) must leave room for the whole smoke run too
    assert len(first.calls) < smoke.DEFAULT_RATE_LIMIT_GLOBAL_PER_MIN


def test_smoke_rate_limit_constants_match_the_config_defaults() -> None:
    from src.utils.config import load_config

    config = load_config({}, dotenv=False)
    assert smoke.DEFAULT_RATE_LIMIT_PER_MIN == config.rate_limit_per_min
    assert smoke.DEFAULT_RATE_LIMIT_GLOBAL_PER_MIN == config.rate_limit_global_per_min


def test_m6_non_space_skips_banner_and_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(seeded=0, leak=True)  # nothing is filtered when not on a Space
    assert _m6(monkeypatch, tmp_path, world, config=_space_config(False), env=None) == 0


def test_m6_space_mode_also_follows_the_hf_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    assert smoke.space_mode("https://alice-x.hf.space/") is True
    assert smoke.space_mode("http://127.0.0.1:7860") is False
    monkeypatch.setenv("APP_ENV", "space")
    assert smoke.space_mode("http://127.0.0.1:7860") is True
    monkeypatch.setenv("APP_ENV", "docker")
    assert smoke.space_mode("http://127.0.0.1:7860") is False


def test_m6_missing_banner_exit_4(monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path) -> None:
    assert _m6(monkeypatch, tmp_path, config=_space_config(False)) == 4
    assert "banner" in capsys.readouterr().out


def test_m6_cross_session_leak_exit_4_without_echo(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    assert _m6(monkeypatch, tmp_path, World(leak=True)) == 4
    out = capsys.readouterr().out
    assert "FAIL M6" in out and "isolation" in out
    assert "0000-4000" not in out  # call ids are never echoed


def test_m6_no_seeded_rows_exit_4(monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(smoke.time, "sleep", sleeps.append)
    assert _m6(monkeypatch, tmp_path, World(seeded=0)) == 4
    assert "seeded" in capsys.readouterr().out


def test_m6_waits_for_the_seed_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    world = World(seeded=0)
    second = FakeM6Api(tmp_path, world)
    real = second.predict

    def late(*args, api_name: str):
        if api_name == "/history" and second.history_calls == 2:
            world.seeded = SEEDED  # the seed thread finishes on the third poll
        return real(*args, api_name=api_name)

    second.predict = late  # type: ignore[method-assign]
    assert _m6(monkeypatch, tmp_path, world, second=second) == 0
    assert second.history_calls >= 3


def test_m6_observability_count_mismatch_exit_4(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World())
    first.observability_total_shift = -3  # the dashboard undercounts the History rows
    assert _m6(monkeypatch, tmp_path, first=first) == 4
    assert "Observability" in capsys.readouterr().out


def test_m6_observability_must_show_events_and_metrics(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World())
    real = first.predict

    def empty(*args, api_name: str):
        out = real(*args, api_name=api_name)
        if api_name == "/observability":
            return "nothing here", out[1], {"data": []}
        return out

    first.predict = empty  # type: ignore[method-assign]
    assert _m6(monkeypatch, tmp_path, first=first) == 4
    assert "Total calls" in capsys.readouterr().out


def test_m6_observability_over_20_rows_exit_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World())
    real = first.predict

    def many(*args, api_name: str):
        out = real(*args, api_name=api_name)
        if api_name == "/observability":
            return out[0], out[1], {"data": [["t", "c", "completed", ""]] * 21}
        return out

    first.predict = many  # type: ignore[method-assign]
    assert _m6(monkeypatch, tmp_path, first=first) == 4


def test_m6_history_must_list_the_journey_files(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World(seeded=0, leak=True))
    real = first.predict

    def renamed(*args, api_name: str):
        out = real(*args, api_name=api_name)
        if api_name == "/history":
            return {"data": [["t", "other.mp3", "completed", "4", 0]] * len(out["data"])}
        return out

    first.predict = renamed  # type: ignore[method-assign]
    assert _m6(monkeypatch, tmp_path, World(seeded=0, leak=True), env=None, first=first) == 4
    assert "History" in capsys.readouterr().out


def test_m6_endpoint_failure_exit_4_without_text(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World())
    real = first.predict

    def boom(*args, api_name: str):
        if api_name == "/history":
            raise RuntimeError("Traceback secret detail")
        return real(*args, api_name=api_name)

    first.predict = boom  # type: ignore[method-assign]
    assert _m6(monkeypatch, tmp_path, first=first) == 4
    out = capsys.readouterr().out
    assert "RuntimeError" in out and "secret" not in out and "Traceback" not in out


def test_m6_second_session_is_a_different_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Break-check: if the second read reused the first client (same session_hash) it would see
    every call, so the isolation check could never fail; the factory must be called twice."""
    made: list[int] = []
    world = World()
    apis = [FakeM6Api(tmp_path, world), FakeM6Api(tmp_path, world)]
    clients = iter(_autospec_client(a) for a in apis)
    monkeypatch.setattr(
        smoke, "make_api_client", lambda url, token: made.append(1) or next(clients)
    )
    monkeypatch.setenv("APP_ENV", "space")
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    cfg = json.loads(_space_config())
    cfg["components"] = [
        c for c in cfg["components"] if c.get("props", {}).get("label") != "Build Progress"
    ]
    client = _client(lambda r: httpx.Response(200, text=json.dumps(cfg, ensure_ascii=False)))
    assert smoke.main(["--url", "http://127.0.0.1:7860", "--milestone", "M6"], client=client) == 0
    assert len(made) == 2


def test_m6_live_budget_le_12_calls() -> None:
    """SPEC §15.1. The gate run is M5's cumulative run (M6 adds no new analysis: UJ1-UJ3b reuse
    RunCache results); the cap check is a separate run with one real analysis (the second is
    refused before any model call)."""
    assert smoke.M6_LIVE_ANALYSES_NOMINAL == smoke.M5_LIVE_ANALYSES_NOMINAL == 6
    assert smoke.M6_LIVE_MAX_LLM_CALLS == smoke.M5_LIVE_MAX_LLM_CALLS == 16
    assert smoke.M6_CAP_CHECK_ANALYSES == 2 and smoke.M6_CAP_CHECK_LLM_CALLS == 2
    nominal = smoke.M6_LIVE_ANALYSES_NOMINAL * smoke.LLM_CALLS_PER_ANALYSIS
    assert (
        nominal == 12
        and nominal + smoke.M6_CAP_CHECK_LLM_CALLS == smoke.M6_LIVE_TOTAL_NOMINAL_CALLS
    )
    assert smoke.M6_LIVE_TOTAL_MAX_CALLS == 18 <= 32


def test_m6_live_run_analyses_each_sample_once_plus_allowed_repeats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = FakeM6Api(tmp_path, World())
    assert _m6(monkeypatch, tmp_path, first=first) == 0
    reaching_model = [c for c in first.calls if c in LLM_SAMPLES]
    assert len(reaching_model) == smoke.M6_LIVE_ANALYSES_NOMINAL


# --- --cap-check -----------------------------------------------------------------------------


class FakeCapApi(FakeM6Api):
    """Analyze 1 succeeds; analyze 2 returns the quota message; the audit view then lists it."""

    def __init__(self, tmp_path: Path, refused_from: int = 2, audit: bool = True) -> None:
        super().__init__(tmp_path, World())
        self.refused_from = refused_from
        self.audit = audit
        self.analyses = 0

    def predict(self, *args, api_name: str):
        if api_name == "/observability":
            actions = ["completed"] + (["cap_reached"] if self.audit else [])
            return "- **Total calls:** 1", "x", {"data": [["t", "c", a, ""] for a in actions]}
        self.analyses += 1
        if self.analyses >= self.refused_from:
            return ("", f"❌ **Error:** {smoke.CAP_MESSAGE}", "", "", None, None)
        return FakeM5Api.predict(self, *args, api_name=api_name)


def _cap(monkeypatch: pytest.MonkeyPatch, api: FakeApi, *extra: str) -> int:
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "false")
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: _autospec_client(api))
    cfg = json.loads(_tabs_config())
    cfg["components"] = [
        c for c in cfg["components"] if c.get("props", {}).get("label") != "Build Progress"
    ]
    client = _client(lambda r: httpx.Response(200, text=json.dumps(cfg, ensure_ascii=False)))
    return smoke.main(["--url", "http://127.0.0.1:7860", "--cap-check", *extra], client=client)


def test_cap_check_passes_with_quota_message_and_cap_reached_row(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = FakeCapApi(tmp_path)
    assert _cap(monkeypatch, api) == 0
    assert api.analyses == smoke.M6_CAP_CHECK_ANALYSES == 2
    assert "PASS cap-check" in capsys.readouterr().out


def test_cap_check_second_analysis_must_show_the_quota_message(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    assert _cap(monkeypatch, FakeCapApi(tmp_path, refused_from=99)) == 4
    assert "quota message" in capsys.readouterr().out


def test_cap_check_already_spent_cap_asks_for_a_fresh_utc_day(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    assert _cap(monkeypatch, FakeCapApi(tmp_path, refused_from=1)) == 4
    assert "fresh UTC day" in capsys.readouterr().out


def test_cap_check_needs_cap_reached_in_the_audit_view(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    assert _cap(monkeypatch, FakeCapApi(tmp_path, audit=False)) == 4
    assert "cap_reached" in capsys.readouterr().out


def test_cap_check_analyze_failure_exit_4_without_text(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    api = FakeCapApi(tmp_path)

    def boom(*args, api_name: str):
        raise RuntimeError("Traceback secret detail")

    api.predict = boom  # type: ignore[method-assign]
    assert _cap(monkeypatch, api) == 4
    out = capsys.readouterr().out
    assert "secret" not in out and "Traceback" not in out


def test_analyze_waits_out_a_rate_limit_refusal_and_retries_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On the Space the cumulative run sits at the per-session limit; a refusal happens before
    the graph (no LLM call), so smoke waits one window and retries once."""
    slept: list[float] = []
    monkeypatch.setattr(smoke.time, "sleep", slept.append)
    api = MagicMock()
    refused = (smoke.RATE_LIMITED_TEXT, "", "", "")
    api.submit.return_value.result.side_effect = [refused, ("t", "s", "sum", "qa")]
    out = smoke.analyze(api, ROOT / "data" / "samples" / "01_normal.mp3")
    assert out == "t\ns\nsum\nqa"
    assert api.submit.call_count == 2 and slept == [smoke.RATE_LIMIT_WAIT_S]


def test_analyze_gives_up_after_one_rate_limit_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    api = MagicMock()
    refused = (smoke.RATE_LIMITED_TEXT, "", "", "")
    api.submit.return_value.result.side_effect = [refused, refused]
    out = smoke.analyze(api, ROOT / "data" / "samples" / "01_normal.mp3")
    assert smoke.RATE_LIMITED_TEXT in out and api.submit.call_count == 2


def test_rate_limited_text_matches_the_service_message() -> None:
    from src.services.demo_limits import RATE_LIMIT_MESSAGE

    assert RATE_LIMIT_MESSAGE.startswith(smoke.RATE_LIMITED_TEXT)


def test_smoke_client_uses_token_kwarg(monkeypatch: pytest.MonkeyPatch) -> None:
    """make_api_client's keywords must exist on the real Client.__init__ (autospec checks them)."""
    import gradio_client

    shell = create_autospec(GradioClient, instance=True)
    factory = create_autospec(GradioClient, return_value=shell)
    monkeypatch.setattr(gradio_client, "Client", factory)
    assert smoke.make_api_client("https://x.hf.space", FAKE_TOKEN) is shell
    kwargs = factory.call_args.kwargs
    assert kwargs["hf_token"] == FAKE_TOKEN  # gradio_client 1.14: the parameter is `hf_token`
    assert kwargs["analytics_enabled"] is False


# --- M7 (S5): public mode, tab absent, anonymous ------------------------------------------------


def test_m7_registered() -> None:
    assert "M7" in smoke.MILESTONES
    assert smoke.CHECKS["M7"] is smoke.check_m7_live


def test_m7_passes_with_the_progress_tab_absent(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    assert _m6(monkeypatch, tmp_path, milestone="M7") == 0
    assert "PASS M7" in capsys.readouterr().out


def test_m7_progress_tab_present_exit_4_even_if_the_env_would_allow_it(
    monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    """M7 is the public build: the tab must be absent whatever SHOW_PROGRESS_TAB says here."""
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    assert _m6(monkeypatch, tmp_path, milestone="M7", strip_tab=False) == 4
    assert "Build Progress" in capsys.readouterr().out


def test_m7_footer_mismatch_exit_3(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = _autospec_client(FakeM6Api(tmp_path, World()))
    monkeypatch.setattr(smoke, "make_api_client", lambda url, token: fake)  # any number of calls
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v9.9.9", "zzz"))
    client = _client(lambda r: httpx.Response(200, text=_space_config()))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M7"]
    assert smoke.main(argv, client=client) == 3


def test_m7_m6_failures_still_fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert _m6(monkeypatch, tmp_path, milestone="M7", config=_space_config(False)) == 4


def test_m7_live_budget_le_8_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """SPEC §15.1: counted from the run, not the constants. Every Analyze submit across both
    clients stays within the M7 ceiling, and the LLM-reaching ones within the nominal budget."""
    world = World()
    first, second = FakeM6Api(tmp_path, world), FakeM6Api(tmp_path, world)
    assert _m6(monkeypatch, tmp_path, world, first=first, second=second, milestone="M7") == 0
    analyses = [*first.calls, *second.calls]
    no_llm = {"bad.ogg", "text_as.wav", "04_injection.mp3"}  # refused before any LLM call
    llm_analyses = [name for name in analyses if name not in no_llm]
    assert llm_analyses, "the fake run made no analyses"
    assert len(llm_analyses) <= smoke.M7_LIVE_ANALYSES_NOMINAL
    assert len(llm_analyses) * smoke.LLM_CALLS_PER_ANALYSIS <= smoke.M7_LIVE_MAX_LLM_CALLS <= 32


def test_m7_run_makes_no_more_analyses_than_m6(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World()
    first = FakeM6Api(tmp_path, world)
    assert _m6(monkeypatch, tmp_path, world, first=first, milestone="M7") == 0
    first_m6 = FakeM6Api(tmp_path, World())
    assert _m6(monkeypatch, tmp_path, World(), first=first_m6, milestone="M6") == 0
    assert len(first.calls) == len(first_m6.calls)


def test_anonymous_sends_no_token_and_never_reads_the_saved_one(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def boom() -> str:
        raise AssertionError("anonymous must not read the saved token")

    seen: list[object] = []
    monkeypatch.setattr(smoke, "get_token", boom)
    monkeypatch.setattr(smoke, "HfApi", lambda token=None: seen.append(token) or _api("RUNNING"))
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    monkeypatch.setenv("HF_SPACE_ID", SPACE)
    monkeypatch.setenv("SHOW_PROGRESS_TAB", "true")
    auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth.append(request.headers.get("authorization"))
        return httpx.Response(200, text=_tabs_config())

    code = smoke.main(["--milestone", "M0", "--anonymous"], client=_client(handler))
    assert code == 0 and "PASS M0" in capsys.readouterr().out
    assert seen == [False]  # HfApi(token=False): no implicit token either
    assert auth and set(auth) == {None}


@pytest.mark.parametrize("status", [401, 403, 404])
def test_anonymous_private_or_missing_space_exit_4_without_body(
    monkeypatch: pytest.MonkeyPatch, capsys, status: int
) -> None:
    monkeypatch.setattr(smoke.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoke, "expected_version", lambda ref, cwd=ROOT: ("v0.0.0-abc", "abc"))
    client = _client(lambda r: httpx.Response(status, text="SECRET-BODY-TEXT"))
    argv = ["--url", "http://127.0.0.1:7860", "--milestone", "M0", "--anonymous"]
    assert smoke.main(argv, client=client) == 4
    out = capsys.readouterr().out
    assert "Space is private or not found" in out and "SECRET-BODY-TEXT" not in out


def test_make_api_client_anonymous_disables_the_saved_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """gradio_client builds headers with huggingface_hub.build_hf_headers(token=hf_token): None
    means 'use the saved token', False means 'send none' (client.py:116-119)."""
    import gradio_client

    fake = MagicMock()
    monkeypatch.setattr(gradio_client, "Client", fake)
    smoke.make_api_client("http://127.0.0.1:7860", False)
    assert fake.call_args.kwargs["hf_token"] is False


def test_api_client_headers_carry_no_authorization_when_anonymous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from huggingface_hub.utils import build_hf_headers

    monkeypatch.setenv("HF_TOKEN", FAKE_TOKEN)
    assert "authorization" not in build_hf_headers(token=False)
    assert "authorization" in build_hf_headers(token=None)
