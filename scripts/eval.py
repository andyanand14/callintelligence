#!/usr/bin/env python3
"""LLM eval harness v1 (SPEC §16.3, REQ-EVAL-01). Manual: it spends the learner's API quota.

Usage: scripts/eval.py [--provider {openai,gemini,groq,anthropic,mock}] [--yes] [--out PATH]
                       [--runs N] [--rpm N] [--tpm N]

Runs the five LLM samples N times (default 3) through ``process_call`` with a counting wrapper
around ``get_llm``, plus sample 04 once (the injection block must hold and make zero LLM calls).
It prints the plan and asks ``Proceed? [y/N]`` first; anything but ``y`` exits 0 having run
nothing. It paces itself under 50% of the provider's RPM and keeps a rolling 60 s token budget
under 50% of its TPM, sleeping only between analyses. It aborts above 1.5x the token estimate and
stops on a repeated 429 (never switching provider, P7); both write a partial report marked
INCOMPLETE. The report holds numbers and sample names only (no transcript text, paths or keys).

Exit codes: 0 done (or declined), 1 incomplete report written, 2 provider not configured.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import logging
import os
import re
import statistics
import sys
import tempfile
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # `python scripts/eval.py` puts scripts/ first, not the repo root
    sys.path.insert(0, str(ROOT))

from src.agents.qa_scoring import DIMENSION_WEIGHTS  # noqa: E402
from src.database.connection import get_engine, init_db  # noqa: E402
from src.graph.workflow import compile_workflow  # noqa: E402
from src.security.pii_redactor import redact_pii  # noqa: E402
from src.services.pipeline import process_call  # noqa: E402
from src.services.views import PipelineResult  # noqa: E402
from src.utils.config import Config, load_config  # noqa: E402
from src.utils.llm_factory import RATE_LIMITED, LLMConfigError, get_llm, structured_runnable  # noqa: E402

logger = logging.getLogger("eval")

SAMPLES_DIR = ROOT / "data" / "samples"
PROMPTS_DIR = ROOT / "src" / "agents" / "prompts"
DEFAULT_OUT = ROOT / "docs" / "eval.md"

LLM_SAMPLES = (
    "01_normal",
    "02_pii_card",
    "03_compliance_no_id_check",
    "05_critical_violation",
    "06_short_efficient",
)
BLOCK_SAMPLE = "04_injection"
MUST_FLAG = frozenset({"03_compliance_no_id_check", "05_critical_violation"})
MUST_NOT_FLAG = frozenset({"01_normal", "06_short_efficient"})
HIGH = frozenset({"high", "critical"})

CALLS_PER_ANALYSIS = 2  # summary, then QA
MAX_ATTEMPTS = 4  # first call plus up to 3 retries (P7)
EST_TOKENS_PER_CALL = 3000  # ADR-001: a typical call is about 3K tokens with prompt and output
ABORT_FACTOR = 1.5
BUDGET_SHARE = 0.5  # of the provider's RPM and TPM
WINDOW_S = 60.0
DRIFT_THRESHOLD = 0.5
DAILY_CAP = 1_000_000  # the harness has its own budget; a fresh temp DB must not trip the app cap

# (RPM, TPM). groq: ADR-001 published free-tier base. The others are not published in a readable
# form there, so they are conservative assumptions; override with --rpm / --tpm. 0 or None = no
# limit. The mock needs no pacing.
PROVIDER_LIMITS: dict[str, tuple[int | None, int | None]] = {
    "groq": (30, 8000),
    "gemini": (10, None),
    "openai": (60, None),
    # anthropic is an assumption (limits vary per account tier); override with --rpm / --tpm
    "anthropic": (50, None),
    "mock": (None, None),
}
STAGES = ("transcription", "injection_check", "pii_redaction", "summarize_and_qa")
ABORT_REASON = "token budget exceeded (over 1.5x the estimate)"
RATE_REASON = "rate limited by the provider (repeated 429)"
_TABLE_ROW = re.compile(
    rf"^\| ({'|'.join(DIMENSION_WEIGHTS)}) \| ([0-9]+(?:\.[0-9]+)?) \|", flags=re.M
)


# ---- records -----------------------------------------------------------------------------------


@dataclass
class RunRecord:
    """One analysis of one sample. Numbers and enums only: never transcript text (P11)."""

    sample: str
    run: int
    status: str
    overall: float | None = None
    dims: dict[str, int] = field(default_factory=dict)
    severities: list[str] = field(default_factory=list)
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    stage_seconds: dict[str, float] = field(default_factory=dict)
    wer: float | None = None
    routed: bool | None = None  # the final result went to supervisor review (after the fail-safe)
    formula: float | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.dims:
            self.formula = round(sum(self.dims[d] * w for d, w in DIMENSION_WEIGHTS.items()), 2)


@dataclass
class Determinism:
    matching: int
    total: int

    @property
    def ok(self) -> bool:
        return self.total > 0 and self.matching == self.total


@dataclass
class EvalResult:
    provider: str
    model: str
    runs: list[RunRecord] = field(default_factory=list)
    block: str = "not run"  # "blocked" | "NOT BLOCKED"
    incomplete: str | None = None
    planned_analyses: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    calls_with_usage: int = 0
    whisper: str = ""  # model size, device setting and beam used for the transcripts


# ---- pure analysis -----------------------------------------------------------------------------

_TIMESTAMP = re.compile(r"\[\d+:\d{2}(?:-\d+:\d{2})?\]")
_SPEAKER = re.compile(r"^\s*[A-Za-z][A-Za-z_]*(?: ?\d+)?:\s*", re.MULTILINE)
_TOKEN = re.compile(r"\[REDACTED_[A-Z_]+\]|[a-z0-9]+")


def normalise(text: str) -> str:
    """Words for WER: no timestamps, speaker labels or ``[LOW CONF]``, lower-case, no punctuation.
    ``[REDACTED_*]`` placeholders stay single tokens (they are upper-case, so they are cut out
    before the rest is lower-cased)."""
    text = _TIMESTAMP.sub(" ", text).replace("[LOW CONF]", " ")
    text = _SPEAKER.sub("", text).replace("'", "")
    tokens = re.findall(r"\[REDACTED_[A-Z_]+\]|[^\[\]]+|\[|\]", text)
    out: list[str] = []
    for tok in tokens:
        out += [tok] if tok.startswith("[REDACTED_") else _TOKEN.findall(tok.lower())
    return " ".join(out)


def wer(ref: str, hyp: str) -> float:
    """Word error rate: word-level Levenshtein (substitutions + insertions + deletions) over the
    reference length. An empty reference scores 0.0 if the hypothesis is empty too, else 1.0."""
    r, h = ref.split(), hyp.split()
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / len(r)


def sample_wer(sample: str, transcript_text: str, samples_dir: Path) -> float | None:
    """WER of the pipeline transcript against the sample's script, or None without a script.
    The script goes through the pipeline's own redactor first, so placeholders line up (P1)."""
    script = samples_dir / "scripts" / f"{sample}.txt"
    if not script.is_file():
        return None
    reference = redact_pii(script.read_text(encoding="utf-8")).redacted_text
    return wer(normalise(reference), normalise(transcript_text))


def determinism(runs: Sequence[RunRecord]) -> Determinism:
    """Runs with a QA result whose shown overall equals the formula (P3). 100% is required."""
    scored = [r for r in runs if r.formula is not None and r.overall is not None]
    return Determinism(sum(1 for r in scored if r.overall == r.formula), len(scored))


PerSample = tuple[dict[str, tuple[int, int]], int, int]


def _tally(runs: Sequence[RunRecord], judge: Callable[[RunRecord], bool | None]) -> PerSample:
    """Per-sample (passed, judged) plus the totals; ``judge`` returns None to leave a run out."""
    rows: dict[str, tuple[int, int]] = {}
    for r in runs:
        if r.formula is None or (verdict := judge(r)) is None:
            continue
        hit, seen = rows.get(r.sample, (0, 0))
        rows[r.sample] = (hit + int(verdict), seen + 1)
    return rows, sum(h for h, _ in rows.values()), sum(n for _, n in rows.values())


def _expected(sample: str, observed: bool) -> bool | None:
    """03/05 must show ``observed``, 01/06 must not; 02 is unconstrained (None)."""
    if sample in MUST_FLAG:
        return observed
    return not observed if sample in MUST_NOT_FLAG else None


def flag_precision(runs: Sequence[RunRecord]) -> PerSample:
    """03/05 must flag high or critical (raw model output), 01/06 must not; 02 is left out."""
    return _tally(runs, lambda r: _expected(r.sample, bool(HIGH & set(r.severities))))


def supervisor_routing(runs: Sequence[RunRecord]) -> PerSample:
    """L2: 03/05 must reach supervisor review (a critical flag in the final result, after the
    Python fail-safe), 01/06 must not; 02 is left out."""
    return _tally(runs, lambda r: None if r.routed is None else _expected(r.sample, r.routed))


def score_flag_consistency(runs: Sequence[RunRecord]) -> PerSample:
    """L2: the model's own output pairs compliance 1 with a critical flag, and only then. Every
    scored sample counts; a miss here is what the fail-safe in ``run_qa_scoring`` corrects."""
    return _tally(runs, lambda r: (r.dims["compliance"] == 1) == ("critical" in r.severities))


def prompt_hashes() -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:8]
        for p in sorted(PROMPTS_DIR.glob("*.md"))
    }


def parse_previous(text: str) -> dict[str, float]:
    """Dimension means from a previous report's mean table (empty for the placeholder)."""
    _, _, tail = text.partition("## Dimension mean and variance")
    section = tail.split("\n## ", 1)[0]
    return {name: float(mean) for name, mean in _TABLE_ROW.findall(section)}


def drift(
    previous: Mapping[str, float], current: Mapping[str, float]
) -> dict[str, tuple[float, float, bool]]:
    """(previous, current, shifted by more than 0.5) for each dimension both reports have."""
    return {
        name: (previous[name], current[name], abs(current[name] - previous[name]) > DRIFT_THRESHOLD)
        for name in current
        if name in previous
    }


def is_rate_limited(view: Any) -> bool:
    return view.status == "failed" and view.reason == RATE_LIMITED


def _median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def _fmt(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _dimension_stats(runs: Sequence[RunRecord]) -> dict[str, tuple[float, float]]:
    stats: dict[str, tuple[float, float]] = {}
    for dim in DIMENSION_WEIGHTS:
        values = [r.dims[dim] for r in runs if dim in r.dims]
        if values:
            stats[dim] = (statistics.fmean(values), statistics.pvariance(values))
    return stats


# ---- counting wrapper and pacing ---------------------------------------------------------------


class Tracker:
    """Counts LLM calls and tokens, and keeps the QA output of the analysis in flight."""

    def __init__(self, on_call: Callable[[int], None]) -> None:
        self.calls = 0
        self.calls_with_usage = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.severities: list[str] = []
        self.qa: Any = None
        self._on_call = on_call

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def record(self, result: Any) -> None:
        """Count one finished call; a dict result carries the raw message with its usage."""
        raw = result.get("raw") if isinstance(result, dict) else None
        usage = getattr(raw, "usage_metadata", None) or {}
        used_in, used_out = usage.get("input_tokens"), usage.get("output_tokens")
        if used_in is not None or used_out is not None:
            self.calls_with_usage += 1
        self.input_tokens += used_in or 0
        self.output_tokens += used_out or 0
        self._on_call((used_in or 0) + (used_out or 0))
        parsed = result.get("parsed") if isinstance(result, dict) else result
        if hasattr(parsed, "compliance_flags"):
            self.qa = parsed
            self.severities = [f.severity for f in parsed.compliance_flags]


class _CountedRunnable:
    def __init__(self, inner: Any, tracker: Tracker) -> None:
        self._inner, self._tracker = inner, tracker

    def invoke(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self._tracker.calls += 1  # a failed attempt is a call too: retries stay visible
        result = self._inner.invoke(messages, *args, **kwargs)
        self._tracker.record(result)
        return result


class _CountedLLM:
    def __init__(self, llm: Any, tracker: Tracker) -> None:
        self._llm, self._tracker = llm, tracker

    def with_structured_output(self, schema: Any, **kwargs: Any) -> _CountedRunnable:
        return _CountedRunnable(self._llm.with_structured_output(schema, **kwargs), self._tracker)


class Pacer:
    """Rolling 60 s window of calls and tokens, held under a share of RPM and TPM.

    ``wait`` runs between analyses only. An empty window always admits an analysis: its two
    calls cannot be split, so one analysis may exceed a small TPM budget, then the window drains.
    """

    def __init__(
        self,
        rpm: int | None,
        tpm: int | None,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.max_calls = rpm * BUDGET_SHARE if rpm else None
        self.max_tokens = tpm * BUDGET_SHARE if tpm else None
        self._clock, self._sleep = clock, sleep
        self._events: deque[tuple[float, int]] = deque()

    def record(self, tokens: int) -> None:
        self._events.append((self._clock(), tokens))

    def delay(self, calls: int, tokens: int) -> float:
        if self.max_calls is None and self.max_tokens is None:
            return 0.0
        now = self._clock()
        window = [(t, n) for t, n in self._events if now - t < WINDOW_S]
        for dropped in range(len(window) + 1):
            rest = window[dropped:]
            calls_ok = self.max_calls is None or len(rest) + calls <= self.max_calls
            tokens_ok = (
                self.max_tokens is None or sum(n for _, n in rest) + tokens < self.max_tokens
            )
            if not rest or (calls_ok and tokens_ok):
                return 0.0 if dropped == 0 else window[dropped - 1][0] + WINDOW_S - now
        return 0.0  # unreachable: the empty tail always admits

    def wait(self, calls: int, tokens: int) -> float:
        seconds = self.delay(calls, tokens)
        if seconds > 0:
            logger.info("pacing: sleeping %.0fs before the next analysis", seconds)
            self._sleep(seconds)
        return seconds


# ---- the run -----------------------------------------------------------------------------------


def _model_label(config: Config) -> str:
    return getattr(config, f"{config.llm_provider}_model", "fixtures")


def _final_dims(view: PipelineResult) -> dict[str, int]:
    """Dimension scores as reported (after Python's compliance checks), from the JSON report.

    Called only when QA ran, so the run completed or was flagged and the report exists.
    """
    qa = json.loads(Path(str(view.json_path)).read_text(encoding="utf-8"))["qa"]
    return {d: qa[d]["score"] for d in DIMENSION_WEIGHTS}


def _record_from(
    view: PipelineResult,
    tracker: Tracker,
    sample: str,
    run: int,
    before: Any,
    samples_dir: Path = SAMPLES_DIR,
) -> RunRecord:
    qa = tracker.qa if view.overall_score is not None else None
    dims = _final_dims(view) if qa is not None else {}
    return RunRecord(
        sample=sample,
        run=run,
        status="failed" if view.status == "failed" else "analysed",
        overall=view.overall_score,
        dims=dims,
        severities=list(tracker.severities) if qa is not None else [],
        calls=tracker.calls - before[0],
        input_tokens=tracker.input_tokens - before[1],
        output_tokens=tracker.output_tokens - before[2],
        stage_seconds=dict(view.stage_seconds),
        wer=sample_wer(sample, view.transcript_text, samples_dir) if view.transcript_text else None,
        routed=view.critical_flag if qa is not None else None,
    )


def run_eval(
    config: Config,
    *,
    runs: int,
    limits: tuple[int | None, int | None],
    base_factory: Callable[..., Any] | None,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    samples_dir: Path = SAMPLES_DIR,
) -> EvalResult:
    """Block check for 04, then ``runs`` rounds over the five LLM samples. Never switches
    provider: ``config`` is used unchanged from first call to last (P7)."""
    pacer = Pacer(limits[0], limits[1], clock, sleep)
    tracker = Tracker(pacer.record)
    base = base_factory or (lambda **kw: get_llm(config=config, **kw))

    def factory(**kwargs: Any) -> _CountedLLM:
        return _CountedLLM(base(**kwargs), tracker)

    planned = len(LLM_SAMPLES) * runs
    result = EvalResult(
        config.llm_provider,
        _model_label(config),
        planned_analyses=planned,
        whisper=(
            f"{config.whisper_model_size} (device setting {config.whisper_device}, "
            f"beam {config.whisper_beam_size})"
        ),
    )
    estimate = planned * CALLS_PER_ANALYSIS * EST_TOKENS_PER_CALL

    engine = get_engine(config.db_path, config.db_encryption_key)
    init_db(engine)
    workflow = compile_workflow(config, engine, llm_factory=factory)  # compiled once per run

    def analyse(sample: str) -> PipelineResult:
        return process_call(
            samples_dir / f"{sample}.mp3", workflow=workflow, config=config, db_engine=engine
        )

    view = analyse(BLOCK_SAMPLE)
    blocked = (
        view.status == "failed"
        and "injection_detected" in view.audit_actions
        and tracker.calls == 0
    )
    result.block = "blocked" if blocked else "NOT BLOCKED"

    per_analysis = CALLS_PER_ANALYSIS * EST_TOKENS_PER_CALL
    for run in range(1, runs + 1):
        for sample in LLM_SAMPLES:
            pacer.wait(CALLS_PER_ANALYSIS, per_analysis)
            before = (tracker.calls, tracker.input_tokens, tracker.output_tokens)
            tracker.qa, tracker.severities = None, []
            view = analyse(sample)
            record = _record_from(view, tracker, sample, run, before, samples_dir)
            result.runs.append(record)
            per_analysis = max(per_analysis, record.input_tokens + record.output_tokens)
            logger.info("analysed %s run %d status=%s", sample, run, record.status)
            if is_rate_limited(view):
                result.incomplete = RATE_REASON
                break
            if tracker.tokens > ABORT_FACTOR * estimate:
                result.incomplete = ABORT_REASON
                break
        if result.incomplete:
            break
    result.calls = tracker.calls
    result.input_tokens, result.output_tokens = tracker.input_tokens, tracker.output_tokens
    result.calls_with_usage = tracker.calls_with_usage
    return result


# ---- report ------------------------------------------------------------------------------------


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _ratio(rows: Mapping[str, tuple[int, int]], sample: str) -> str:
    return f"{rows[sample][0]}/{rows[sample][1]}" if sample in rows else "n/a"


def _metric_section(title: str, rule: str, metric: PerSample, *, gate: bool = True) -> list[str]:
    rows, passed, total = metric
    pct = round(100 * passed / total) if total else 0
    verdict = (" PASS ✅" if total and passed == total else " FAIL ❌") if gate else ""
    return [
        f"## {title}",
        "",
        rule,
        "",
        "| sample | correct / analysed |",
        "|---|---|",
        *[f"| {s} | {h}/{n} |" for s, (h, n) in rows.items()],
        "",
        f"{title}: {passed}/{total} ({pct}%){verdict}",
        "",
    ]


def _analysed(runs: Sequence[RunRecord]) -> list[RunRecord]:
    return [r for r in runs if r.formula is not None]


def render_report(result: EvalResult, *, day: str, previous: Mapping[str, float]) -> str:
    runs = result.runs
    scored = _analysed(runs)
    lines = ["# Eval report", ""]
    if result.incomplete:
        lines += [f"**Status: INCOMPLETE** - {result.incomplete}. Partial results below.", ""]
    else:
        lines += ["**Status: COMPLETE**", ""]
    lines += [
        f"- Date: {day}",
        f"- Provider: {result.provider}",
        f"- Model: {result.model}",
        f"- Analyses: {len(runs)} of {result.planned_analyses}",
        *([f"- Whisper: {result.whisper}"] if result.whisper else []),
        "- Made by `make eval` (`scripts/eval.py`); the method is in SPEC §16.3. Generated: do not "
        "edit by hand.",
        "- All runs share one scratch database, so after a sample's first run its transcript comes "
        "from the transcription cache: WER and transcription latency reflect one Whisper pass per "
        "sample.",
        "",
        "## Prompt hashes",
        "",
        "| file | sha256 (first 8) |",
        "|---|---|",
        *[f"| {name} | {digest} |" for name, digest in prompt_hashes().items()],
        "",
        "## Per-sample results",
        "",
        "`flags` are the model's own severities, before the Python fail-safe; `supervisor` is the "
        "routing after it.",
        "",
        "| sample | run | status | overall | "
        + " / ".join(DIMENSION_WEIGHTS)
        + " | flags | supervisor | consistent |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        dims = " / ".join(str(r.dims[d]) for d in DIMENSION_WEIGHTS) if r.dims else "-"
        flags = ", ".join(r.severities) or "none"
        routed = "-" if r.routed is None else _yes_no(r.routed)
        consistent = (
            _yes_no((r.dims["compliance"] == 1) == ("critical" in r.severities)) if r.dims else "-"
        )
        lines.append(
            f"| {r.sample} | {r.run} | {r.status} | {_fmt(r.overall)} | {dims} | {flags} "
            f"| {routed} | {consistent} |"
        )
    lines += ["", "Run-to-run spread per sample (overall score):", ""]
    lines += ["| sample | analysed | overall mean | overall variance |", "|---|---|---|---|"]
    for sample in LLM_SAMPLES:
        values = [r.overall for r in scored if r.sample == sample and r.overall is not None]
        if values:
            mean, var = statistics.fmean(values), statistics.pvariance(values)
            lines.append(f"| {sample} | {len(values)} | {mean:.2f} | {var:.3f} |")
    stats = _dimension_stats(scored)
    lines += [
        "",
        "## Transcript WER",
        "",
        "Word error rate against the script (lower is better).",
        "",
    ]
    lines += ["| sample | runs | WER mean |", "|---|---|---|"]
    wer_mean: dict[str, float] = {}
    for sample in LLM_SAMPLES:
        values = [r.wer for r in runs if r.sample == sample and r.wer is not None]
        if values:
            wer_mean[sample] = statistics.fmean(values)
            lines.append(f"| {sample} | {len(values)} | {wer_mean[sample]:.3f} |")
    lines += ["", "## Dimension mean and variance", ""]
    lines += [
        "All samples pooled, so the variance mixes differences between calls with run-to-run "
        "spread.",
        "",
    ]
    lines += ["| dimension | mean | variance |", "|---|---|---|"]
    lines += [f"| {d} | {mean:.2f} | {var:.3f} |" for d, (mean, var) in stats.items()]
    det = determinism(runs)
    pct = round(100 * det.matching / det.total) if det.total else 0
    lines += [
        "",
        "## Determinism",
        "",
        f"overall == formula: {det.matching}/{det.total} ({pct}%) "
        f"{'PASS ✅' if det.ok else 'FAIL ❌'}",
        "",
    ]
    precision = flag_precision(runs)
    rows = precision[0]
    lines += _metric_section(
        "Flag accuracy",
        "03 and 05 must flag high or critical (the model's own output); 01 and 06 must not. A "
        "correct no-flag counts too, so this is accuracy over the four labelled samples.",
        precision,
    )
    routing = supervisor_routing(runs)
    lines += _metric_section(
        "Supervisor routing",
        "03 and 05 must reach supervisor review (a critical flag in the final result, after the "
        "Python fail-safe); 01 and 06 must not.",
        routing,
    )
    consistency = score_flag_consistency(runs)
    lines += _metric_section(
        "Score/flag consistency",
        "The model's own output: compliance 1 comes with a critical flag, and only then. A miss "
        "is corrected by the fail-safe before routing.",
        consistency,
        gate=False,
    )
    lines += [
        "## Summary",
        "",
        "| sample | analysed | overall mean | WER | flags correct | supervisor routed "
        "| score/flag consistent |",
        "|---|---|---|---|---|---|---|",
    ]
    for sample in LLM_SAMPLES:
        values = [r.overall for r in scored if r.sample == sample and r.overall is not None]
        if not values:
            continue
        hit, route, same = (_ratio(r, sample) for r in (rows, routing[0], consistency[0]))
        w = f"{wer_mean[sample]:.3f}" if sample in wer_mean else "n/a"
        lines.append(
            f"| {sample} | {len(values)} | {statistics.fmean(values):.2f} | {w} | {hit} "
            f"| {route} | {same} |"
        )
    lines += [
        "",
        "`n/a`: 02_pii_card has no expected flag or routing label, so it is not scored for them.",
        "",
    ]
    lines += ["## Injection block", "", f"{BLOCK_SAMPLE}: {result.block}", ""]
    lines += [
        "## Latency per stage (median seconds)",
        "",
        "Runs after a sample's first are transcription cache hits, so the transcription median is "
        "the cached read, not Whisper time.",
        "",
        "| stage | median |",
        "|---|---|",
    ]
    for stage in STAGES:
        med = _median([r.stage_seconds[stage] for r in runs if stage in r.stage_seconds])
        lines.append(f"| {stage} | {_fmt(med)} |")
    n_analyses = len(runs)
    per_call = lambda total_tokens: (  # noqa: E731
        _fmt(total_tokens / result.calls_with_usage, 0) if result.calls_with_usage else "n/a"
    )
    lines += [
        "",
        "## Tokens and calls",
        "",
        f"- LLM calls: {result.calls}",
        f"- Input tokens per call (mean): {per_call(result.input_tokens)}",
        f"- Output tokens per call (mean): {per_call(result.output_tokens)}",
        f"- Calls per analysis: {_fmt(result.calls / n_analyses if n_analyses else None)}"
        f" (2.00 means no retries)",
        f"- Most calls in one analysis: {max((r.calls for r in runs), default=0)}",
        "",
        "## Drift vs previous report",
        "",
    ]
    current = {d: mean for d, (mean, _) in stats.items()}
    shifts = drift(previous, current)
    if not shifts:
        lines.append("No previous report to compare with.")
    else:
        lines += [
            f"| dimension | previous | now | drift (> {DRIFT_THRESHOLD}) |",
            "|---|---|---|---|",
        ]
        for name, (old, new, flagged) in shifts.items():
            lines.append(f"| {name} | {old:.2f} | {new:.2f} | {'DRIFT' if flagged else 'ok'} |")
    return "\n".join(lines) + "\n"


# ---- CLI ---------------------------------------------------------------------------------------


def _confirmed(input_fn: Callable[[str], str]) -> bool:
    """Only an explicit "y" proceeds; no input (closed stdin, Ctrl-C) means no."""
    try:
        answer = input_fn("Proceed? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() == "y"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LLM eval harness v1 (spends API quota).")
    parser.add_argument("--provider", choices=sorted(PROVIDER_LIMITS))
    parser.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="report path")
    parser.add_argument("--runs", type=int, default=3, help="runs per sample")
    parser.add_argument("--rpm", type=int, help="override the provider's requests per minute")
    parser.add_argument("--tpm", type=int, help="override the provider's tokens per minute")
    parser.add_argument(
        "--check-models",
        action="store_true",
        help="one tiny structured call per provider that has a key (spends a few tokens)",
    )
    return parser.parse_args(argv)


class ModelCheck(BaseModel):
    """The tiny structured answer `--check-models` asks every provider for."""

    ok: bool


CHECK_PROMPT = "Reply with ok=true"
# provider -> (Config key attribute, Config model attribute); a provider without a key is skipped.
CHECK_PROVIDERS = {
    "openai": ("openai_api_key", "openai_model"),
    "gemini": ("google_api_key", "gemini_model"),
    "groq": ("groq_api_key", "groq_model"),
    "anthropic": ("anthropic_api_key", "anthropic_model"),
}


def check_models(
    config: Config,
    factory: Callable[..., Any],
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """One tiny `with_structured_output` call per configured provider; 1 if any of them fails.

    Output is the provider, the model, OK and seconds, or FAIL and the exception class name. Keys,
    exception messages and response text are never printed (P11).
    """
    failed = False
    for provider, (key_attr, model_attr) in CHECK_PROVIDERS.items():
        if not getattr(config, key_attr):
            print(f"{provider}: skipped: no key")
            continue
        label = f"{provider} {getattr(config, model_attr)}"
        started = clock()
        try:
            result = structured_runnable(factory(provider=provider), ModelCheck).invoke(
                CHECK_PROMPT
            )
        except Exception as exc:  # noqa: BLE001 - class name only: messages can carry request data
            print(f"{label} FAIL {type(exc).__name__}")
            failed = True
            continue
        if isinstance(result, ModelCheck) and result.ok:
            print(f"{label} OK {clock() - started:.1f}s")
        else:
            print(f"{label} FAIL UnexpectedResponse")
            failed = True
    return 1 if failed else 0


def _plan_lines(config: Config, args: argparse.Namespace, limits: tuple[Any, Any]) -> list[str]:
    planned = len(LLM_SAMPLES) * args.runs * CALLS_PER_ANALYSIS
    estimate = planned * EST_TOKENS_PER_CALL
    rpm, tpm = limits
    pacing = f"{int(rpm * BUDGET_SHARE)} calls/min" if rpm else "no RPM limit"
    pacing += f", under {int(tpm * BUDGET_SHARE)} tokens/min" if tpm else ", no TPM limit"
    return [
        f"Provider: {config.llm_provider}",
        f"Model: {_model_label(config)}",
        f"Planned LLM calls: {planned} (up to {planned * MAX_ATTEMPTS} with retries)",
        f"Token estimate: {estimate} (aborts above {int(estimate * ABORT_FACTOR)})",
        f"Pacing: {pacing}",
    ]


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] | None = None,
    base_factory: Callable[..., Any] | None = None,
    today: Callable[[], str] = lambda: date.today().isoformat(),
) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    args = parse_args(argv)
    merged = dict(os.environ if env is None else env)
    if args.provider:
        merged["LLM_PROVIDER"] = args.provider
    config = load_config(merged, dotenv=env is None)
    if args.check_models:
        return check_models(config, base_factory or (lambda **kw: get_llm(config=config, **kw)))
    if base_factory is None:
        try:
            get_llm(config=config)  # builds the client: checks the key, makes no request
        except (LLMConfigError, ValueError) as exc:
            print(f"Cannot run: {exc}")
            return 2
    default_rpm, default_tpm = PROVIDER_LIMITS[config.llm_provider]
    limits = (
        default_rpm if args.rpm is None else args.rpm or None,
        default_tpm if args.tpm is None else args.tpm or None,
    )
    print("\n".join(_plan_lines(config, args, limits)))
    if not args.yes and not _confirmed(input_fn):
        print("Not confirmed: nothing was run.")
        return 0
    previous = parse_previous(args.out.read_text(encoding="utf-8")) if args.out.is_file() else {}
    with tempfile.TemporaryDirectory(prefix="eval-") as scratch:
        run_config = dataclasses.replace(
            config, db_path=Path(scratch) / "eval.db", daily_call_cap=DAILY_CAP
        )
        result = run_eval(
            run_config,
            runs=args.runs,
            limits=limits,
            base_factory=base_factory,
            clock=clock,
            sleep=sleep or time.sleep,
            samples_dir=SAMPLES_DIR,
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_report(result, day=today(), previous=previous), encoding="utf-8")
    outcome = f"INCOMPLETE: {result.incomplete}" if result.incomplete else "complete"
    print(f"Report written ({outcome})")
    return 1 if result.incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
