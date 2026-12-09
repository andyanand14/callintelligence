"""UI text helpers in `services/views.py`: header, alerts, injection message, empty states (M7)."""

import pytest

from src.services import views
from src.services.views import PipelineResult, empty_table_hint, format_call_view, intro_markdown
from src.utils.audio import MAX_DURATION_SECONDS, SUPPORTED_FORMATS
from src.utils.config import load_config

SALT = "s" * 32


# ---- UX-3: header says what the demo does and its limits, from config ----


def test_intro_names_the_product_outputs_and_upload_limits() -> None:
    text = intro_markdown(load_config({}, dotenv=False))
    assert text.startswith("## CallIntelligence\n")
    for word in ("transcript", "summary", "QA score", "PDF/JSON"):
        assert word in text
    for fmt in SUPPORTED_FORMATS:
        assert fmt.upper() in text
    assert "up to 50 MB" in text
    assert f"up to {MAX_DURATION_SECONDS // 60} min" in text
    assert "per session" not in text  # no quotas without a session salt (local, docker)


def test_intro_limits_follow_config_values() -> None:
    cfg = load_config(
        {
            "MAX_FILE_SIZE_MB": "12",
            "SESSION_ID_SALT": SALT,
            "RATE_LIMIT_PER_MIN": "4",
            "DAILY_CALL_CAP": "77",
        },
        dotenv=False,
    )
    text = intro_markdown(cfg)
    assert "up to 12 MB" in text and "50 MB" not in text
    assert "4 analyses per minute per session" in text
    assert "77 AI analyses per day" in text


# ---- UX-4: plain-language injection refusal that still names the patterns ----


def test_injection_refusal_is_plain_language_with_readable_pattern_names() -> None:
    view = PipelineResult(
        call_id="c1",
        status="failed",
        reason="injection_detected: ['ignore_previous', 'prompt_leak']",
        injection_patterns=["ignore_previous", "prompt_leak"],
        audit_actions=["injection_detected", "pipeline_failed"],
    )
    text = format_call_view(view)
    assert text.startswith(f"❌ **Error: call blocked.** {views.INJECTION_NOTE}\n\n")
    assert "['" not in text and "injection_detected:" not in text
    assert "- **Injection patterns:** `ignore_previous`, `prompt_leak`" in text
    assert "- **Call ID:** c1" in text
    assert "- **Audit:** injection_detected, pipeline_failed" in text


def test_injection_refusal_without_call_id() -> None:
    view = PipelineResult(status="failed", reason="x", injection_patterns=["role_override"])
    text = format_call_view(view)
    assert "Call ID" not in text
    assert text.endswith("- **Injection patterns:** `role_override`")


# ---- UX-5: alerts are their own first paragraphs, not folded into the score bullet ----


def test_critical_flag_is_the_first_line_and_its_own_paragraph() -> None:
    view = PipelineResult(call_id="c", status="flagged_for_review", overall_score=2.45,
                          critical_flag=True)  # fmt: skip
    text = format_call_view(view)
    first, blank, *_ = text.split("\n")
    assert first == f"🔴 **{views.CRITICAL_NOTE}**"
    assert blank == ""
    assert text.rstrip().endswith("- **Overall QA score:** 2.45 / 5")


def test_low_quality_alert_comes_after_the_critical_flag_before_the_list() -> None:
    view = PipelineResult(call_id="c", status="flagged_for_review", critical_flag=True,
                          low_quality=True)  # fmt: skip
    lines = format_call_view(view).split("\n")
    assert lines[0].startswith("🔴")
    assert lines[1] == ""
    assert lines[2].startswith("⚠️ **Low-quality transcript:**")
    assert lines[3] == ""
    assert lines[4] == "- **Call ID:** c"


def test_no_alerts_starts_with_the_call_id() -> None:
    assert format_call_view(PipelineResult(call_id="c", status="completed")).startswith(
        "- **Call ID:** c"
    )


# ---- UX-8: empty-state hints ----


@pytest.mark.parametrize("rows", [None, [], [["", "", ""]], [[None, ""]]])
def test_empty_table_hint_for_no_or_blank_rows(rows: list[list[object]] | None) -> None:
    assert empty_table_hint(rows, views.HISTORY_EMPTY_HINT) == views.HISTORY_EMPTY_HINT


@pytest.mark.parametrize("rows", [[["2026-01-01", "a.wav"]], [["", ""], ["", 0]]])
def test_empty_table_hint_hidden_once_a_row_has_data(rows: list[list[object]]) -> None:
    assert empty_table_hint(rows, views.EVENTS_EMPTY_HINT) == ""


def test_empty_hints_point_to_the_analyze_tab() -> None:
    for hint in (views.HISTORY_EMPTY_HINT, views.EVENTS_EMPTY_HINT):
        assert "Analyze Call tab" in hint
