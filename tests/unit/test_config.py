"""Config loading (SPEC §11, P9): defaults, validation, dotenv merge, one env gateway in src/."""

import ast
import dataclasses
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from src.utils import config as config_module
from src.utils.config import (
    DEFAULT_PROGRESS_FILE,
    GEMINI_MODEL_DEFAULT,
    Config,
    ConfigError,
    load_config,
)

ROOT = Path(__file__).resolve().parents[2]

# Every SPEC §11 variable (the table, expanded) -> Config field name.
SPEC_VARS: dict[str, str] = {
    "LLM_PROVIDER": "llm_provider",
    "OPENAI_API_KEY": "openai_api_key",
    "GOOGLE_API_KEY": "google_api_key",
    "GROQ_API_KEY": "groq_api_key",
    "ANTHROPIC_API_KEY": "anthropic_api_key",
    "OPENAI_MODEL": "openai_model",
    "GEMINI_MODEL": "gemini_model",
    "GROQ_MODEL": "groq_model",
    "ANTHROPIC_MODEL": "anthropic_model",
    "LLM_TIMEOUT_SECONDS": "llm_timeout_seconds",
    "MAX_RETRIES_PER_NODE": "max_retries_per_node",
    "LLM_TEMPERATURE": "llm_temperature",
    "LLM_MAX_TOKENS": "llm_max_tokens",
    "LLM_MAX_TRANSCRIPT_CHARS": "llm_max_transcript_chars",
    "WHISPER_MODEL_SIZE": "whisper_model_size",
    "WHISPER_DEVICE": "whisper_device",
    "WHISPER_BEAM_SIZE": "whisper_beam_size",
    "LONG_SEGMENT_SECONDS": "long_segment_seconds",
    "CONFIDENCE_THRESHOLD": "confidence_threshold",
    "LOW_CONFIDENCE_HALT_RATIO": "low_confidence_halt_ratio",
    "DB_PATH": "db_path",
    "DB_ENCRYPTION_KEY": "db_encryption_key",
    "TEMP_FILE_MAX": "temp_file_max",
    "TEMP_FILE_GRACE_SECONDS": "temp_file_grace_seconds",
    "DAILY_CALL_CAP": "daily_call_cap",
    "LANGCHAIN_TRACING_V2": "langchain_tracing_v2",
    "LANGCHAIN_API_KEY": "langchain_api_key",
    "LANGCHAIN_PROJECT": "langchain_project",
    "LANGSMITH_UI_URL": "langsmith_ui_url",
    "SHOW_PROGRESS_TAB": "show_progress_tab",
    "HF_SPACE_ID": "hf_space_id",
    "SESSION_ID_SALT": "session_id_salt",
    "APP_ENV": "app_env",
    "MAX_FILE_SIZE_MB": "max_file_size_mb",
    "RATE_LIMIT_PER_MIN": "rate_limit_per_min",
    "RATE_LIMIT_GLOBAL_PER_MIN": "rate_limit_global_per_min",
    "GRADIO_CACHE_CLEAN_SECONDS": "gradio_cache_clean_seconds",
    "APP_VERSION": "app_version",
    "GIT_SHA": "git_sha",
    "PROGRESS_FILE": "progress_file",
}

_SECRET_VARS = (
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "ANTHROPIC_API_KEY",
    "LANGCHAIN_API_KEY",
    "DB_ENCRYPTION_KEY",
    "SESSION_ID_SALT",
)
# Built at runtime so no key-shaped literal sits in the source (gitleaks).
SECRETS = {name: f"fake{i}-{name.lower()}-zzq" for i, name in enumerate(_SECRET_VARS)}


def _load(env: dict[str, str] | None = None) -> Config:
    return load_config(env or {}, dotenv=False)


def test_every_spec_var_is_a_field() -> None:
    fields = {f.name for f in dataclasses.fields(Config)}
    assert fields == set(SPEC_VARS.values())


def test_defaults_with_empty_env() -> None:
    c = _load()
    assert c.llm_provider == "gemini"
    assert c.openai_model == "gpt-4o"
    assert c.gemini_model == GEMINI_MODEL_DEFAULT == "gemini-3.5-flash-lite"
    assert c.groq_model == "openai/gpt-oss-120b"
    assert c.anthropic_model == "claude-haiku-5-5"
    assert (c.llm_timeout_seconds, c.max_retries_per_node) == (60, 3)
    assert (c.llm_temperature, c.llm_max_tokens, c.llm_max_transcript_chars) == (0.0, 2048, 60000)
    assert (c.whisper_model_size, c.whisper_device, c.whisper_beam_size) == ("tiny", "auto", 1)
    assert (c.long_segment_seconds, c.confidence_threshold) == (4.0, 0.6)
    assert c.low_confidence_halt_ratio == 0.5
    assert c.db_path == Path("data/calls.db")
    assert (c.temp_file_max, c.daily_call_cap, c.rate_limit_per_min) == (50, 100, 10)
    assert c.temp_file_grace_seconds == 600
    assert c.rate_limit_global_per_min == 30  # above the smoke run's <= 10 analyses a minute
    assert c.langchain_tracing_v2 is False
    assert c.langchain_project == "callintelligence"
    assert c.langsmith_ui_url == "https://smith.langchain.com"
    assert c.show_progress_tab is False
    assert c.app_env == "local"
    assert c.max_file_size_mb == 50
    assert c.max_file_size_bytes == 52_428_800
    assert c.progress_file == DEFAULT_PROGRESS_FILE
    for name in (
        "openai_api_key",
        "google_api_key",
        "groq_api_key",
        "anthropic_api_key",
        "db_encryption_key",
        "langchain_api_key",
        "hf_space_id",
        "session_id_salt",
        "app_version",
        "git_sha",
    ):
        assert getattr(c, name) is None


def test_valid_overrides_are_parsed() -> None:
    c = _load(
        {
            "LLM_PROVIDER": "mock",
            "LLM_TEMPERATURE": "1.5",
            "MAX_RETRIES_PER_NODE": "0",
            "WHISPER_MODEL_SIZE": "large-v3",
            "WHISPER_DEVICE": "cuda",
            "CONFIDENCE_THRESHOLD": "1",
            "MAX_FILE_SIZE_MB": "10",
            "LANGCHAIN_TRACING_V2": "YES",
            "DB_PATH": "/tmp/calls.db",
            "PROGRESS_FILE": "x/p.json",
            "APP_ENV": "docker",
            "GEMINI_MODEL": "gemini-x",
            "  HF_SPACE_ID": "ignored-because-key-has-spaces",
            "APP_VERSION": " v1 ",
            "TEMP_FILE_GRACE_SECONDS": "0",
        }
    )
    assert (c.llm_provider, c.llm_temperature, c.max_retries_per_node) == ("mock", 1.5, 0)
    assert (c.whisper_model_size, c.whisper_device) == ("large-v3", "cuda")
    assert c.confidence_threshold == 1.0
    assert c.max_file_size_bytes == 10 * 1_048_576
    assert c.langchain_tracing_v2 is True
    assert c.db_path == Path("/tmp/calls.db")
    assert c.progress_file == Path("x/p.json")
    assert (c.app_env, c.gemini_model, c.app_version) == ("docker", "gemini-x", "v1")
    assert c.hf_space_id is None
    assert c.temp_file_grace_seconds == 0  # 0 is allowed: no grace period


def test_blank_value_counts_as_unset() -> None:
    c = _load({"LLM_PROVIDER": "  ", "GROQ_API_KEY": "", "MAX_FILE_SIZE_MB": ""})
    assert c.llm_provider == "gemini"
    assert c.groq_api_key is None
    assert c.max_file_size_mb == 50


def test_show_progress_defaults_to_false() -> None:
    assert _load({}).show_progress_tab is False


@pytest.mark.parametrize("raw", ["true", "TRUE", "1", "yes", "Yes", " true "])
def test_show_progress_truthy(raw: str) -> None:
    assert _load({"SHOW_PROGRESS_TAB": raw}).show_progress_tab is True


@pytest.mark.parametrize("raw", ["false", "False", "0", "no", "NO", " false "])
def test_show_progress_falsy(raw: str) -> None:
    assert _load({"SHOW_PROGRESS_TAB": raw}).show_progress_tab is False


INVALID: list[tuple[str, str]] = [
    ("LLM_PROVIDER", "mistral"),
    ("WHISPER_MODEL_SIZE", "huge"),
    ("WHISPER_DEVICE", "tpu"),
    ("APP_ENV", "prod"),
    ("LLM_TEMPERATURE", "2.5"),
    ("LLM_TEMPERATURE", "-0.1"),
    ("LLM_TEMPERATURE", "hot"),
    ("LLM_TEMPERATURE", "nan"),
    ("CONFIDENCE_THRESHOLD", "1.1"),
    ("LOW_CONFIDENCE_HALT_RATIO", "-1"),
    ("LONG_SEGMENT_SECONDS", "0"),
    ("LONG_SEGMENT_SECONDS", "abc"),
    ("LLM_TIMEOUT_SECONDS", "6.5"),
    ("LLM_MAX_TOKENS", "0"),
    ("LLM_MAX_TRANSCRIPT_CHARS", "-5"),
    ("WHISPER_BEAM_SIZE", "0"),
    ("TEMP_FILE_MAX", "ten"),
    ("TEMP_FILE_GRACE_SECONDS", "-1"),
    ("TEMP_FILE_GRACE_SECONDS", "soon"),
    ("DAILY_CALL_CAP", "0"),
    ("RATE_LIMIT_PER_MIN", "-1"),
    ("RATE_LIMIT_GLOBAL_PER_MIN", "0"),
    ("GRADIO_CACHE_CLEAN_SECONDS", "0"),
    ("MAX_RETRIES_PER_NODE", "-1"),
    ("MAX_RETRIES_PER_NODE", "x"),
    ("MAX_FILE_SIZE_MB", "60"),
    ("MAX_FILE_SIZE_MB", "0"),
    ("MAX_FILE_SIZE_MB", "big"),
    ("SHOW_PROGRESS_TAB", "maybe"),
    ("LANGCHAIN_TRACING_V2", "2"),
]


@pytest.mark.parametrize(("name", "value"), INVALID)
def test_invalid_value_raises_naming_variable(name: str, value: str) -> None:
    with pytest.raises(ConfigError, match=name) as exc:
        _load({name: value})
    assert isinstance(exc.value, ValueError)
    if len(value) >= 3:  # short values collide with the range text in the message
        assert value not in str(exc.value)  # values are never echoed


def test_secret_values_never_in_message_or_repr() -> None:
    c = _load({**SECRETS, "LLM_PROVIDER": "mock"})
    text = repr(c) + str(c)
    for secret in SECRETS.values():
        assert secret not in text
    assert c.groq_api_key == SECRETS["GROQ_API_KEY"]  # still readable by code
    assert c.anthropic_api_key == SECRETS["ANTHROPIC_API_KEY"]
    with pytest.raises(ConfigError) as exc:
        _load({**SECRETS, "LLM_PROVIDER": "nope"})
    for secret in SECRETS.values():
        assert secret not in str(exc.value)


def test_anthropic_provider_and_model_accepted() -> None:
    c = _load({"LLM_PROVIDER": "anthropic", "ANTHROPIC_MODEL": "claude-other"})
    assert (c.llm_provider, c.anthropic_model) == ("anthropic", "claude-other")


def test_frozen() -> None:
    c = _load()
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.llm_provider = "mock"  # type: ignore[misc]


SALT = {"SESSION_ID_SALT": "test-salt-" + "x" * 30}  # required on a Space from M5


def test_space_id_selects_space_env() -> None:
    assert _load({"SPACE_ID": "owner/space", **SALT}).app_env == "space"


def test_space_requires_the_session_salt_and_never_echoes_it() -> None:
    for env in (
        {"APP_ENV": "space"},
        {"SPACE_ID": "owner/space"},
        {"APP_ENV": "space", "SESSION_ID_SALT": " "},
    ):
        with pytest.raises(ConfigError, match="SESSION_ID_SALT"):
            _load(env)
    assert _load({"APP_ENV": "space", **SALT}).session_id_salt == SALT["SESSION_ID_SALT"]
    assert SALT["SESSION_ID_SALT"] not in repr(_load({"APP_ENV": "space", **SALT}))
    assert _load({"APP_ENV": "docker"}).session_id_salt is None  # only a Space needs it


def test_space_salt_needs_32_characters_and_the_error_never_shows_it() -> None:
    short = "s3cret-" + "a" * 24  # 31 characters
    assert len(short) == 31
    with pytest.raises(ConfigError, match=r"SESSION_ID_SALT.*32") as caught:
        _load({"APP_ENV": "space", "SESSION_ID_SALT": f"  {short}  "})  # strip first
    assert short not in str(caught.value)
    ok = _load({"APP_ENV": "space", "SESSION_ID_SALT": " " + "a" * 32 + " "})
    assert ok.session_id_salt == "a" * 32
    # Outside a Space any non-empty salt is accepted.
    assert _load({"APP_ENV": "docker", "SESSION_ID_SALT": "short"}).session_id_salt == "short"


def test_space_db_path_default() -> None:
    assert _load({"SPACE_ID": "owner/space", **SALT}).db_path == Path("/tmp/calls.db")
    assert _load({"APP_ENV": "space", **SALT}).db_path == Path("/tmp/calls.db")
    assert _load({"APP_ENV": "local"}).db_path == Path("data/calls.db")
    assert _load({"APP_ENV": "docker"}).db_path == Path("data/calls.db")


def test_explicit_db_path_beats_space_default() -> None:
    assert _load({"APP_ENV": "space", "DB_PATH": "x/y.db", **SALT}).db_path == Path("x/y.db")


def test_explicit_app_env_beats_space_id() -> None:
    assert _load({"SPACE_ID": "owner/space", "APP_ENV": "docker"}).app_env == "docker"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_dotenv_value_used_and_real_env_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dot = _write(tmp_path / "dot", "LLM_PROVIDER=groq\nLLM_MAX_TOKENS=999\nDAILY_CALL_CAP=7\n")
    monkeypatch.setattr(config_module, "DOTENV_PATH", dot)
    c = load_config({"LLM_PROVIDER": "mock", "LLM_MAX_TOKENS": "111"})
    assert c.llm_provider == "mock"  # real env wins
    assert c.llm_max_tokens == 111
    assert c.daily_call_cap == 7  # dotenv fills the gap


def test_dotenv_default_reads_os_environ(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "DOTENV_PATH", _write(tmp_path / "dot", "TEMP_FILE_MAX=3\n"))
    monkeypatch.setenv("TEMP_FILE_MAX", "4")
    monkeypatch.delenv("SPACE_ID", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert load_config().temp_file_max == 4


def test_dotenv_missing_file_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "DOTENV_PATH", tmp_path / "absent")
    assert load_config({}).llm_provider == "gemini"


def test_dotenv_path_is_repo_root_not_cwd() -> None:
    assert config_module.DOTENV_PATH.parent == ROOT


def test_dotenv_false_ignores_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "DOTENV_PATH", _write(tmp_path / "dot", "LLM_PROVIDER=mock"))
    assert load_config({}, dotenv=False).llm_provider == "gemini"


def test_dotenv_value_is_validated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "DOTENV_PATH", _write(tmp_path / "dot", "LLM_PROVIDER=bad"))
    with pytest.raises(ConfigError, match="LLM_PROVIDER"):
        load_config({})


def test_env_example_lists_every_variable() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    listed = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", text, flags=re.MULTILINE))
    missing = (set(SPEC_VARS) | {"GRADIO_ANALYTICS_ENABLED"}) - listed - {"APP_VERSION", "GIT_SHA"}
    assert not missing, f"missing from .env.example: {sorted(missing)}"


def test_env_example_has_no_real_secret_values() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and re.search(r"KEY|SALT|TOKEN", key) and not key.startswith("#"):
            assert value.strip() == ""


def test_env_example_loads_cleanly(tmp_path: Path) -> None:
    from dotenv import dotenv_values

    values = {k: v for k, v in dotenv_values(ROOT / ".env.example").items() if v}
    assert isinstance(load_config(values, dotenv=False), Config)


# --- P9 break-check: one env gateway ------------------------------------------------------------


def env_access(source: str) -> list[str]:
    """Names of env accesses in `source`: os.environ / os.getenv / os.putenv, and dotenv imports."""
    hits: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "os" and node.attr in {"environ", "getenv", "putenv", "environb"}:
                hits.append(f"os.{node.attr}")
        elif isinstance(node, ast.Import):
            hits += [a.name for a in node.names if a.name.split(".")[0] == "dotenv"]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "dotenv":
                hits.append(node.module)
            elif node.module == "os":
                hits += [f"os.{a.name}" for a in node.names if a.name in {"environ", "getenv"}]
    return hits


def test_env_scanner_detects_planted_access() -> None:
    scan: Callable[[str], list[str]] = env_access
    assert scan("import os\nx = os.getenv('A')") == ["os.getenv"]
    assert scan("import os\nx = os.environ['A']") == ["os.environ"]
    assert scan("from os import environ") == ["os.environ"]
    assert scan("from dotenv import load_dotenv") == ["dotenv"]
    assert scan("import dotenv") == ["dotenv"]
    assert scan("import os\nos.path.join('a')") == []


def test_p9_no_env_reads_outside_config() -> None:
    offenders = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        if path == ROOT / "src" / "utils" / "config.py":
            continue
        hits = env_access(path.read_text(encoding="utf-8"))
        if hits:
            offenders[str(path.relative_to(ROOT))] = hits
    assert offenders == {}, f"env access outside src/utils/config.py (P9): {offenders}"


def test_langsmith_ui_url_override() -> None:
    assert _load({"LANGSMITH_UI_URL": "https://eu.smith.example"}).langsmith_ui_url == (
        "https://eu.smith.example"
    )
