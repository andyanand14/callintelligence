"""LLM size limits (REQ-LLM-09, P7, P11): transcript truncation and the max-tokens setting."""

import logging
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable

from src.agents.summarization import SummaryLLMOutput, run_summarization
from src.graph.state import TranscriptionResult, TranscriptionSegment
from src.utils.config import load_config
from src.utils.llm_factory import get_llm

_GOOD = {
    "call_purpose": "Billing question",
    "key_discussion_points": ["a", "b", "c"],
    "action_items": [],
    "resolution_status": "resolved",
    "sentiment_trajectory": "calm",
    "entities": [],
}


def _transcript(texts: list[str]) -> TranscriptionResult:
    segs = [
        TranscriptionSegment(
            start=i * 2.0,
            end=i * 2.0 + 1,
            speaker="Customer",
            text=t,
            confidence=0.9,
            low_confidence=False,
        )
        for i, t in enumerate(texts)
    ]
    return TranscriptionResult(
        call_id="c1",
        audio_hash="b" * 64,
        segments=segs,
        full_text=" ".join(texts),
        language="en",
        duration=10.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )


def _llm() -> tuple[MagicMock, MagicMock]:
    llm = create_autospec(BaseChatModel, instance=True)
    runnable = create_autospec(Runnable, instance=True)
    runnable.invoke.return_value = {
        "raw": AIMessage(content=""),
        "parsed": SummaryLLMOutput.model_validate(_GOOD),
        "parsing_error": None,
    }
    llm.with_structured_output.return_value = runnable
    return llm, runnable


def test_truncation_logged_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    transcript = _transcript(["pineapple secret words", "walrus second segment", "third tail"])
    llm, runnable = _llm()
    cfg = load_config({"LLM_MAX_TRANSCRIPT_CHARS": "40"}, dotenv=False)
    run_summarization(transcript, llm, config=cfg)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("transcript truncated" in r.getMessage() for r in warnings)
    message = next(r.getMessage() for r in warnings if "truncated" in r.getMessage())
    assert "kept=" in message
    assert "total=" in message
    for word in ("pineapple", "walrus", "tail"):
        assert word not in caplog.text
    sent = runnable.invoke.call_args.args[0][1].content
    assert "[transcript truncated: kept" in sent
    assert "walrus" not in sent  # the cut segments never reached the model


def test_no_truncation_warning_when_it_fits(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    llm, _ = _llm()
    run_summarization(_transcript(["short"]), llm, config=load_config({}, dotenv=False))
    assert "truncated" not in caplog.text


@pytest.mark.parametrize(
    ("provider", "key_var", "target", "kwarg"),
    [
        ("openai", "OPENAI_API_KEY", "langchain_openai.ChatOpenAI", "max_tokens"),
        (
            "gemini",
            "GOOGLE_API_KEY",
            "langchain_google_genai.ChatGoogleGenerativeAI",
            "max_output_tokens",
        ),
        ("groq", "GROQ_API_KEY", "langchain_groq.ChatGroq", "max_tokens"),
        ("anthropic", "ANTHROPIC_API_KEY", "langchain_anthropic.ChatAnthropic", "max_tokens"),
    ],
)
def test_max_tokens_reaches_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str, key_var: str, target: str, kwarg: str
) -> None:
    captured: dict[str, Any] = {}

    def fake_client(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "client"

    monkeypatch.setattr(target, fake_client)
    cfg = load_config(
        {"LLM_PROVIDER": provider, key_var: "test-key", "LLM_MAX_TOKENS": "321"}, dotenv=False
    )
    assert get_llm(config=cfg) == "client"
    assert captured[kwarg] == 321
