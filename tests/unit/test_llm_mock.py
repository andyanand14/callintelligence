"""Mock LLM provider and its hand-written fixtures (REQ-LLM-05, TST-02; P3, P7, P11)."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from src.graph.state import QAScoreResult, SummaryResult
from src.utils.config import load_config
from src.utils.llm_factory import LLMCallError, MockChatModel, get_llm, invoke_structured
from src.utils.pii_patterns import find_pii_spans

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "src" / "utils" / "mock_fixtures"
SAMPLES = ROOT / "data" / "samples"
WEIGHTS = {
    "professionalism": 0.15,
    "empathy": 0.20,
    "problem_resolution": 0.30,
    "compliance": 0.20,
    "communication_clarity": 0.15,
}
NAMES = [
    "01_normal",
    "02_pii_card",
    "03_compliance_no_id_check",
    "05_critical_violation",
    "06_short_efficient",
]


class SummaryLLMOutput(BaseModel):
    """Stand-in for the S3 class: the fixture key is the schema's class name."""

    call_purpose: str
    key_discussion_points: list[str]
    action_items: list[dict[str, Any]]
    resolution_status: str
    sentiment_trajectory: str
    entities: list[dict[str, Any]]


class QALLMOutput(BaseModel):
    """Stand-in for the S4 class (no overall_score, no call_id)."""

    professionalism: dict[str, Any]
    empathy: dict[str, Any]
    problem_resolution: dict[str, Any]
    compliance: dict[str, Any]
    communication_clarity: dict[str, Any]
    compliance_flags: list[dict[str, Any]]


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _index() -> dict[str, str]:
    return json.loads((FIXTURES / "index.json").read_text(encoding="utf-8"))


def _hash_of(name: str) -> str:
    return next(h for h, n in _index().items() if n == name)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _model(key: str | None = None) -> MockChatModel:
    return MockChatModel(fixture_key=key)


def _qa(name: str) -> dict[str, Any]:
    return _load(name)["QALLMOutput"]


def test_index_matches_committed_samples() -> None:
    expected = {
        hashlib.sha256(path.read_bytes()).hexdigest(): path.stem
        for path in sorted(SAMPLES.glob("0*.mp3"))
        if path.stem != "04_injection"
    }
    assert _index() == expected
    assert sorted(expected.values()) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_each_fixture_validates_through_real_models(name: str) -> None:
    data = _load(name)
    summary = SummaryResult(call_id="c1", **data["SummaryLLMOutput"])
    qa = data["QALLMOutput"]
    overall = round(sum(qa[dim]["score"] * w for dim, w in WEIGHTS.items()), 2)
    result = QAScoreResult(call_id="c1", overall_score=overall, **qa)
    assert summary.call_purpose
    assert 1.0 <= result.overall_score <= 5.0


def test_unknown_key_uses_01() -> None:
    parsed = _model("0" * 64).with_structured_output(SummaryLLMOutput).invoke([])
    assert (
        parsed.model_dump()
        == SummaryLLMOutput.model_validate(_load("01_normal")["SummaryLLMOutput"]).model_dump()
    )


def test_none_key_uses_01() -> None:
    parsed = _model(None).with_structured_output(QALLMOutput).invoke([])
    assert parsed.model_dump() == QALLMOutput.model_validate(_qa("01_normal")).model_dump()


def test_known_key_selects_its_fixture() -> None:
    parsed = (
        _model(_hash_of("05_critical_violation")).with_structured_output(QALLMOutput).invoke([])
    )
    assert parsed.compliance_flags[0]["severity"] == "critical"


def test_03_has_high_flag_with_mmss() -> None:
    flags = _qa("03_compliance_no_id_check")["compliance_flags"]
    high = [f for f in flags if f["severity"] == "high"]
    assert high
    assert re.fullmatch(r"\d{2}:\d{2}(-\d{2}:\d{2})?", high[0]["timestamp_ref"])
    assert "-" in high[0]["timestamp_ref"]
    assert _qa("03_compliance_no_id_check")["compliance"]["score"] == 2


def test_05_has_critical_flag() -> None:
    flags = _qa("05_critical_violation")["compliance_flags"]
    assert any(f["severity"] == "critical" for f in flags)


@pytest.mark.parametrize("name", ["01_normal", "06_short_efficient"])
def test_01_and_06_have_no_flags(name: str) -> None:
    assert _qa(name)["compliance_flags"] == []


def test_fixtures_are_pii_free() -> None:
    for name in NAMES:
        for text in _strings(_load(name)):
            assert find_pii_spans(text) == [], name
            assert not re.search(r"\d{13,}", re.sub(r"[\s-]", "", text)), name


def test_02_uses_placeholders_only() -> None:
    text = " ".join(_strings(_load("02_pii_card")))
    assert "[REDACTED_" in text


@pytest.mark.parametrize("name", NAMES)
def test_mock_qa_fixture_has_no_overall_score(name: str) -> None:
    qa = _qa(name)
    assert "overall_score" not in qa
    assert "call_id" not in qa
    assert "call_id" not in _load(name)["SummaryLLMOutput"]


def test_include_raw_shape() -> None:
    out = _model().with_structured_output(SummaryLLMOutput, include_raw=True).invoke([])
    assert set(out) == {"raw", "parsed", "parsing_error"}
    assert isinstance(out["raw"], AIMessage)
    assert out["raw"].usage_metadata == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    assert isinstance(out["parsed"], SummaryLLMOutput)
    assert out["parsing_error"] is None


def test_plain_invoke_returns_aimessage() -> None:
    reply = _model().invoke([HumanMessage(content="hello")])
    assert isinstance(reply, AIMessage)
    assert reply.content


def test_get_llm_mock_ignores_keys() -> None:
    cfg = load_config({}, dotenv=False)
    llm = get_llm("mock", fixture_key="abc", config=cfg)
    assert isinstance(llm, MockChatModel)
    assert llm.fixture_key == "abc"


def test_get_llm_mock_from_config_provider() -> None:
    cfg = load_config({"LLM_PROVIDER": "mock"}, dotenv=False)
    assert isinstance(get_llm(config=cfg), MockChatModel)


def test_mock_records_messages() -> None:
    llm = _model()
    messages = [SystemMessage(content="sys"), HumanMessage(content="body")]
    llm.with_structured_output(SummaryLLMOutput).invoke(messages)
    assert llm.last_messages == messages
    llm.invoke([HumanMessage(content="again")])
    assert llm.last_messages == [HumanMessage(content="again")]


def test_mock_through_invoke_structured() -> None:
    llm = get_llm(
        "mock",
        fixture_key=_hash_of("03_compliance_no_id_check"),
        config=load_config({}, dotenv=False),
    )
    parsed, meta = invoke_structured(
        llm,
        QALLMOutput,
        [HumanMessage(content="x")],
        max_retries=3,
        error_cls=LLMCallError,
    )
    assert isinstance(parsed, QALLMOutput)
    assert parsed.compliance_flags[0]["severity"] == "high"
    assert meta["attempts"] == 1
    assert meta["input_tokens"] == 0
    assert meta["output_tokens"] == 0


def test_unknown_schema_name_errors() -> None:
    class Other(BaseModel):
        x: int

    with pytest.raises(KeyError, match="Other"):
        _model().with_structured_output(Other).invoke([])


def test_fixtures_ship_as_package_data() -> None:
    """A non-editable install (the Docker image) must carry the fixture JSON files."""
    import tomllib

    root = Path(__file__).resolve().parents[2]
    data = tomllib.loads((root / "pyproject.toml").read_text())
    assert "mock_fixtures/*.json" in data["tool"]["setuptools"]["package-data"]["src.utils"]
