"""Summarization agent (SPEC §6, REQ-LLM-01, REQ-LLM-06/08/09; P1, P7, P9, P11).

``run_summarization`` turns a redacted transcript into a ``SummaryResult`` with one structured
LLM call. The transcript goes to the model only inside the delimited untrusted-data block, in the
human message; the system prompt comes from ``prompts/summarization.md``. ``call_id`` is set here
in Python, never by the model. The pipeline step wrapping this arrives in M4 S5.

P11: logs carry counts, token numbers and class names only, never transcript text.
"""

import functools
import logging
from collections.abc import Callable
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import create_model

from src.graph.state import SummaryResult, TranscriptionResult
from src.utils.config import Config, load_config
from src.utils.formatters import format_llm_transcript
from src.utils.llm_factory import LLMCallError, get_llm, invoke_structured

logger = logging.getLogger(__name__)

_PROMPT_DIR = Path(__file__).parent / "prompts"

# The LLM-facing schema: SummaryResult without call_id. Reusing the field objects keeps every
# constraint identical. The mock fixtures are keyed by this class name, so it must not change.
SummaryLLMOutput = create_model(  # type: ignore[call-overload]
    "SummaryLLMOutput",
    __doc__="What the model returns for a summary; Python adds call_id.",
    **{
        name: (info.annotation, info)
        for name, info in SummaryResult.model_fields.items()
        if name != "call_id"
    },
)


class SummarizationError(LLMCallError):
    """The summary could not be produced (retries used up, or a non-retryable failure)."""


@functools.cache
def load_prompt(name: str) -> str:
    """Text of ``prompts/<name>.md``, read once."""
    return (_PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def run_summarization(
    transcript: TranscriptionResult,
    llm: BaseChatModel | None = None,
    max_retries: int | None = None,
    on_retry: Callable[[int, str], None] | None = None,
    *,
    config: Config | None = None,
) -> SummaryResult:
    """Summarize a (redacted) transcript. Raises ``SummarizationError`` on failure."""
    cfg = config or load_config()
    block, kept, total = format_llm_transcript(transcript.segments, cfg.llm_max_transcript_chars)
    if kept < total:
        logger.warning("transcript truncated kept=%d total=%d", kept, total)
    messages = [SystemMessage(content=load_prompt("summarization")), HumanMessage(content=block)]
    parsed, meta = invoke_structured(
        llm or get_llm(),
        SummaryLLMOutput,
        messages,
        max_retries=cfg.max_retries_per_node if max_retries is None else max_retries,
        error_cls=SummarizationError,
        on_retry=on_retry,
    )
    logger.info(
        "summary done attempts=%d in_tokens=%s out_tokens=%s seconds=%.1f",
        meta["attempts"],
        meta["input_tokens"],
        meta["output_tokens"],
        meta["latency_s"],
    )
    return SummaryResult(call_id=transcript.call_id, **parsed.model_dump())
