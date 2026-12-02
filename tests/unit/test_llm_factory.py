"""Provider factory for REQ-LLM-05 (P7, P9, P11). Clients are built offline with fake keys."""

import ast
import logging
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from src.utils import llm_factory
from src.utils.config import Config, load_config
from src.utils.llm_factory import LLMConfigError, get_llm

KEYS = {
    "OPENAI_API_KEY": "fake-openai-key-0001",
    "GOOGLE_API_KEY": "fake-google-key-0002",
    "GROQ_API_KEY": "fake-groq-key-0003",
    "ANTHROPIC_API_KEY": "fake-anthropic-key-0004",
}
# provider -> (class path to patch, key env var, model attr, output-cap kwarg)
PROVIDERS = {
    "openai": ("langchain_openai.ChatOpenAI", "OPENAI_API_KEY", "openai_model", "max_tokens"),
    "gemini": (
        "langchain_google_genai.ChatGoogleGenerativeAI",
        "GOOGLE_API_KEY",
        "gemini_model",
        "max_output_tokens",
    ),
    "groq": ("langchain_groq.ChatGroq", "GROQ_API_KEY", "groq_model", "max_tokens"),
    "anthropic": (
        "langchain_anthropic.ChatAnthropic",
        "ANTHROPIC_API_KEY",
        "anthropic_model",
        "max_tokens",
    ),
}


@pytest.fixture(autouse=True)
def _no_socket_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """langchain-openai probes TCP keepalive support by opening a socket at construction, which
    pytest-socket reports as a warning. Turning keepalive off skips the probe (no network)."""
    monkeypatch.setenv("LANGCHAIN_OPENAI_TCP_KEEPALIVE", "0")


def _cfg(**extra: str) -> Config:
    """Config from a dict env only (never the real environment or a dotenv file)."""
    return load_config({**KEYS, **extra}, dotenv=False)


def test_mf_1_provider_class_openai() -> None:
    assert isinstance(get_llm("openai", config=_cfg()), ChatOpenAI)


def test_mf_2_provider_class_gemini() -> None:
    assert isinstance(get_llm("gemini", config=_cfg()), ChatGoogleGenerativeAI)


def test_mf_3_provider_class_groq() -> None:
    assert isinstance(get_llm("groq", config=_cfg()), ChatGroq)


def test_mf_4_provider_class_anthropic() -> None:
    assert isinstance(get_llm("anthropic", config=_cfg()), ChatAnthropic)


def test_anthropic_real_client_gets_our_settings() -> None:
    """The real class accepts our kwargs under its aliases; building it makes no network call."""
    cfg = _cfg(LLM_TIMEOUT_SECONDS="42", LLM_TEMPERATURE="0.3", LLM_MAX_TOKENS="777")
    client = get_llm("anthropic", config=cfg)
    assert isinstance(client, ChatAnthropic)
    assert client.model == cfg.anthropic_model
    assert client.max_tokens == 777
    assert client.max_retries == 0  # P7
    assert client.default_request_timeout == 42
    assert client.temperature is None  # no sampling parameter for Claude (ADR-019)
    assert KEYS["ANTHROPIC_API_KEY"] not in repr(client)


def test_unknown_provider_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        get_llm("anthropic-ish", config=_cfg())


def test_mock_provider_returns_mock_model() -> None:
    assert type(get_llm("mock", config=_cfg())).__name__ == "MockChatModel"


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_missing_key_names_var_not_value(provider: str) -> None:
    var = PROVIDERS[provider][1]
    planted = "planted-key-value-never-shown"
    others = {k: planted for k in KEYS if k != var}
    cfg = load_config(others, dotenv=False)
    with pytest.raises(LLMConfigError) as info:
        get_llm(provider, config=cfg)
    assert str(info.value) == f"{var} is not set"
    assert planted not in str(info.value)


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_constructor_kwargs(provider: str) -> None:
    target, var, model_attr, cap_kwarg = PROVIDERS[provider]
    cfg = _cfg(LLM_TIMEOUT_SECONDS="42", LLM_TEMPERATURE="0.3", LLM_MAX_TOKENS="777")
    with patch(target, autospec=True) as client:
        get_llm(provider, config=cfg)
    kwargs = client.call_args.kwargs
    assert kwargs["model"] == getattr(cfg, model_attr)
    assert kwargs["api_key"] == KEYS[var]
    assert kwargs["timeout"] == 42
    if provider == "anthropic":
        # Claude 5.x models reject any sampling parameter (400), so none is sent (ADR-019).
        assert "temperature" not in kwargs
    else:
        assert kwargs["temperature"] == 0.3
    assert kwargs[cap_kwarg] == 777
    assert kwargs["max_retries"] == 0  # P7: our loop is the only retry layer


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_explicit_model_and_timeout_override(provider: str) -> None:
    target = PROVIDERS[provider][0]
    with patch(target, autospec=True) as client:
        get_llm(provider, model="custom-model", timeout=5, config=_cfg())
    assert client.call_args.kwargs["model"] == "custom-model"
    assert client.call_args.kwargs["timeout"] == 5


def test_fixture_key_ignored_by_real_providers() -> None:
    assert isinstance(get_llm("groq", fixture_key="whatever", config=_cfg()), ChatGroq)


def test_default_provider_from_config() -> None:
    cfg = _cfg(LLM_PROVIDER="gemini")
    assert isinstance(get_llm(config=cfg), ChatGoogleGenerativeAI)


def test_config_loaded_when_not_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_factory, "load_config", lambda: _cfg(LLM_PROVIDER="openai"))
    assert isinstance(get_llm(), ChatOpenAI)


def test_model_defaults_follow_adr_018() -> None:
    cfg = load_config({}, dotenv=False)
    assert (cfg.openai_model, cfg.gemini_model, cfg.groq_model, cfg.anthropic_model) == (
        "gpt-4o",
        "gemini-3.5-flash-lite",
        "openai/gpt-oss-120b",
        "claude-haiku-5-5",
    )


def test_no_hardcoded_model_names() -> None:
    """P9: model names come from config, never from a literal in the factory."""
    source = Path(llm_factory.__file__).read_text()
    pattern = re.compile(
        r"gpt-|gemini-|llama|gpt-oss|qwen|flash|claude|haiku|sonnet|opus", re.IGNORECASE
    )
    literals = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert [s for s in literals if pattern.search(s)] == []


def test_anthropic_key_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        get_llm("anthropic", config=_cfg())
    assert "anthropic" in caplog.text and _cfg().anthropic_model in caplog.text
    for key in KEYS.values():
        assert key not in caplog.text


def test_key_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        get_llm("groq", config=_cfg())
    assert "groq" in caplog.text and _cfg().groq_model in caplog.text
    for key in KEYS.values():
        assert key not in caplog.text
