"""Transcription agent (REQ-STT-01…07, P5, P10, P11).

A module-level Whisper singleton (loaded once, under a lock), device detection, the graded
`transcribe` kwargs, artifact cleaning, per-segment confidence, heuristic Agent/Customer
labels, the SHA-256 transcription cache and the low-quality flag, plus the three M3 graph
steps (`transcribe_step`, `injection_check_step`, `pii_redact_step`). The cache is read by
`transcribe_step` and written only by `pii_redact_step`, with a redacted result (P11, ADR-002 §4).

Logs carry counts, durations and model settings only, never transcript text or paths (P11).
"""

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from faster_whisper import WhisperModel
from pydantic import ValidationError
from sqlalchemy import Engine, delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from src.database.connection import session_scope
from src.database.models import TranscriptionCache
from src.graph.state import (
    IntakeResult,
    PipelineState,
    TranscriptionResult,
    TranscriptionSegment,
)
from src.security.audit import log_best_effort
from src.security.injection_detector import detect_injection
from src.security.pii_redactor import (
    REDACTOR_VERSION,
    count_placeholders,
    redact_pii,
    redact_transcript,
)
from src.utils.config import Config, load_config

logger = logging.getLogger(__name__)

LANGUAGE = "en"

# P5, graded defaults. beam_size is overridden from config at call time (WHISPER_BEAM_SIZE).
TRANSCRIBE_KWARGS: Mapping[str, Any] = MappingProxyType(
    {
        "beam_size": 1,
        "language": LANGUAGE,
        "vad_filter": True,
        "vad_parameters": {"min_silence_duration_ms": 300},
        "condition_on_previous_text": False,
        "word_timestamps": True,
    }
)

_CPU = ("cpu", "int8")
_CUDA = ("cuda", "float16")

# Singleton state (REQ-STT-01). Guarded by `_model_lock`.
_model: WhisperModel | None = None
_model_size: str | None = None
_model_lock = threading.Lock()


def _detect_device(config: Config) -> tuple[str, str]:
    """(device, compute_type). `WHISPER_DEVICE` wins; `auto` asks torch, then ctranslate2.

    torch is not a dependency, so without it faster-whisper's own runtime decides (ADR-013).
    MPS is not supported by ctranslate2, so it maps to CPU int8.
    """
    if config.whisper_device == "cpu":
        return _CPU
    if config.whisper_device == "cuda":
        return _CUDA
    try:
        import torch  # noqa: PLC0415 - optional, probed lazily

        return _CUDA if torch.cuda.is_available() else _CPU
    except ImportError:
        pass
    try:
        import ctranslate2  # noqa: PLC0415

        return _CUDA if ctranslate2.get_cuda_device_count() > 0 else _CPU
    except ImportError:
        return _CPU


def _get_whisper_model(config: Config | None = None) -> WhisperModel:
    """The shared Whisper model; loaded once, reloaded only when the size changes."""
    global _model, _model_size  # noqa: PLW0603 - the singleton is the point (REQ-STT-01)
    cfg = config or load_config()
    with _model_lock:
        if _model is None or _model_size != cfg.whisper_model_size:
            device, compute_type = _detect_device(cfg)
            started = time.perf_counter()
            _model = WhisperModel(cfg.whisper_model_size, device=device, compute_type=compute_type)
            _model_size = cfg.whisper_model_size
            logger.info(
                "whisper model loaded: size=%s device=%s compute_type=%s seconds=%.1f",
                cfg.whisper_model_size,
                device,
                compute_type,
                time.perf_counter() - started,
            )
        return _model


# --- cleaning (REQ-STT-04) ---

_NON_SPEECH_WORDS = (
    "music|applause|laughter|laughs|laughing|silence|noise|background noise|inaudible|"
    "cough|coughs|coughing|sigh|sighs|static|beep|ringing|crosstalk"
)
_BLANK_RE = re.compile(r"\[\s*BLANK_AUDIO\s*\]", re.IGNORECASE)
_DOTS_RE = re.compile(r"\.{4,}")
_LABEL_RE = re.compile(rf"[\[(]\s*(?:{_NON_SPEECH_WORDS})\s*[\])]", re.IGNORECASE)
_NOTE_RE = re.compile("[♪♫]")
_FOOTER_RE = re.compile(
    r"\b(?:thanks|thank you) for (?:watching|listening to this video)\b[^.!?\n]*[.!?]?"
    r"|\bplease (?:like and )?subscribe\b[^.!?\n]*[.!?]?"
    r"|\bsubscribe to (?:the|my|our) channel\b[^.!?\n]*[.!?]?",
    re.IGNORECASE,
)
# A 1-4 word phrase repeated 3+ times in a row collapses to one; two repeats stay.
_REPEAT_RE = re.compile(r"\b((?:[\w']+[ ,]+){0,3}[\w']+)(?:[ ,]+\1\b){2,}", re.IGNORECASE)
# P1: cleaning runs before redaction, so numbers must reach the redactor intact.
# "4111 1111 1111 1111" or "one one one one" must never collapse to a shorter run.
_NUMERIC_RE = re.compile(r"\d|\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b", re.I)
_SPACE_RE = re.compile(r"\s+")


def preload_whisper_model(config: Config | None = None) -> None:
    """Load the shared Whisper model now (startup warm-up); a load failure propagates."""
    _get_whisper_model(config)


def _collapse_repeat(match: re.Match[str]) -> str:
    """Collapse a runaway repeat, unless the phrase is numeric (P1)."""
    phrase = match.group(1)
    return match.group(0) if _NUMERIC_RE.search(phrase) else phrase


def _clean_transcript_text(text: str) -> str:
    """Remove Whisper artifacts, collapse runaway repeats, normalise whitespace."""
    for pattern in (_BLANK_RE, _DOTS_RE, _LABEL_RE, _NOTE_RE, _FOOTER_RE):
        text = pattern.sub(" ", text)
    text = _REPEAT_RE.sub(_collapse_repeat, text)
    return _SPACE_RE.sub(" ", text).strip()


# --- confidence (REQ-STT-05) ---


def _clamp(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _segment_confidence(avg_logprob: float, no_speech_prob: float) -> float:
    """0.7 * clamp(1 + avg_logprob) + 0.3 * (1 - no_speech_prob), rounded to 4 places."""
    return round(0.7 * _clamp(1 + avg_logprob) + 0.3 * _clamp(1 - no_speech_prob), 4)


# --- diarization (REQ-STT-05) ---

GAP_SWITCH_SECONDS = 1.2
DEFAULT_LONG_SEGMENT_SECONDS = 4.0
_SHORT_REPLY_MAX_WORDS = 3

_AGENT_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bthank(?:s| you) for calling\b",
        r"\bhow can i (?:help|assist)\b",
        r"\bis there anything else\b",
        r"\bmy name is\b.*\bhow may i\b",
        r"\bhow may i (?:help|assist)\b",
        r"\blet me (?:look|check|pull)\b",
    )
)
_CUSTOMER_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bi'?m calling (?:about|because|to)\b",
        r"\bi am calling (?:about|because|to)\b",
        r"\bmy account\b",
        r"\bi (?:was|got) charged\b",
        r"\bi (?:have|got) a (?:problem|question|issue)\b",
    )
)


def _other(speaker: str) -> str:
    return "Customer" if speaker == "Agent" else "Agent"


class SpeakerDiarizer:
    """Heuristic Agent/Customer labels. Priority per segment: content pattern, gap, question,
    short affirmation after a long segment, else the same speaker. The first is Agent unless
    it matches a customer pattern."""

    def __init__(self, long_segment_seconds: float = DEFAULT_LONG_SEGMENT_SECONDS) -> None:
        self.long_segment_seconds = long_segment_seconds

    @staticmethod
    def _content_speaker(text: str) -> str | None:
        if any(p.search(text) for p in _AGENT_PATTERNS):
            return "Agent"
        if any(p.search(text) for p in _CUSTOMER_PATTERNS):
            return "Customer"
        return None

    def _next_speaker(
        self, prev: TranscriptionSegment, prev_speaker: str, cur: TranscriptionSegment
    ) -> str:
        content = self._content_speaker(cur.text)
        if content is not None:
            return content
        if round(cur.start - prev.end, 6) > GAP_SWITCH_SECONDS:
            return _other(prev_speaker)
        if prev.text.rstrip().endswith("?"):
            return _other(prev_speaker)
        if (
            len(cur.text.split()) <= _SHORT_REPLY_MAX_WORDS
            and prev.end - prev.start >= self.long_segment_seconds
        ):
            return _other(prev_speaker)
        return prev_speaker

    def assign(self, segments: list[TranscriptionSegment]) -> list[TranscriptionSegment]:
        """New segments with `speaker` set; the input list is not modified."""
        out: list[TranscriptionSegment] = []
        for i, cur in enumerate(segments):
            if i == 0:
                speaker = self._content_speaker(cur.text) or "Agent"
            else:
                speaker = self._next_speaker(segments[i - 1], out[-1].speaker, cur)
            out.append(cur.model_copy(update={"speaker": speaker}))
        return out


# --- cache (REQ-STT-07, ADR-002 §4) ---

_HASH_CHUNK = 8192


def _compute_audio_hash(path: str) -> str:
    """SHA-256 of the file, read in 8 KB chunks (equals `intake`'s hash of the same bytes)."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


_VERSION_KEY = "cache_version"


def cache_version(config: Config) -> str:
    """Version tag stored inside each cached result (ADR-017); any change makes old rows stale.

    Built from the redactor version, the Whisper model size and the beam size, so a row made by
    an older redactor or a different model is never served.
    """
    return f"r{REDACTOR_VERSION}-{config.whisper_model_size}-b{config.whisper_beam_size}"


def _purge_stale(engine: Engine, audio_hash: str) -> None:
    """Delete one stale cache row. The cache table is not the audit log (P8 does not apply)."""
    with session_scope(engine) as session:
        session.execute(
            delete(TranscriptionCache).where(TranscriptionCache.audio_hash == audio_hash)
        )


def _check_cache(
    engine: Engine, audio_hash: str, call_id: str, version: str
) -> TranscriptionResult | None:
    """The stored (redacted) result for this audio, re-labelled with `call_id`, or None.

    A row whose stored `cache_version` is missing or differs from `version` is a miss and is
    deleted, so the fresh result can be saved after the re-transcription. An unreadable row (bad
    JSON or failed validation) is purged too, or insert-or-ignore could never replace it. Any DB
    error while reading or purging degrades to a miss, logged by class name only (P11, ADR-017).
    """
    try:
        return _read_cache(engine, audio_hash, call_id, version)
    except SQLAlchemyError as exc:
        logger.warning("transcription cache unavailable, miss: %s", type(exc).__name__)
        return None


def _read_cache(
    engine: Engine, audio_hash: str, call_id: str, version: str
) -> TranscriptionResult | None:
    with session_scope(engine) as session:
        stored = session.scalar(
            select(TranscriptionCache.transcription_json).where(
                TranscriptionCache.audio_hash == audio_hash
            )
        )
    if stored is None:
        return None
    try:
        data = json.loads(stored)
        stored_version = data.pop(_VERSION_KEY, None) if isinstance(data, dict) else None
        if stored_version != version:
            _purge_stale(engine, audio_hash)
            logger.info("transcription cache entry stale, purged: hash=%s", audio_hash[:12])
            return None
        result = TranscriptionResult.model_validate(data)
    except (ValueError, ValidationError):  # JSON errors are ValueErrors
        _purge_stale(engine, audio_hash)
        logger.warning("transcription cache entry unreadable, purged: hash=%s", audio_hash[:12])
        return None
    logger.info("transcription cache hit: call_id=%s", call_id)
    return result.model_copy(update={"call_id": call_id, "cached": True})


def _save_cache(engine: Engine, result: TranscriptionResult, version: str) -> None:
    """Insert-or-ignore on `audio_hash`. Callers must pass a REDACTED result only (P11).

    The version lives inside the JSON, so the table columns stay as SPEC §10 fixes them.
    """
    data = json.loads(result.model_copy(update={"cached": False}).model_dump_json())
    data[_VERSION_KEY] = version
    with session_scope(engine) as session:
        session.execute(
            sqlite_insert(TranscriptionCache)
            .values(
                audio_hash=result.audio_hash,
                transcription_json=json.dumps(data, separators=(",", ":")),
            )
            .on_conflict_do_nothing(index_elements=["audio_hash"])
        )
    logger.info("transcription cache saved: call_id=%s", result.call_id)


def _is_low_quality(segments: list[TranscriptionSegment], halt_ratio: float) -> bool:
    """True when the share of low-confidence segments is above `halt_ratio`."""
    if not segments:
        return False
    return sum(s.low_confidence for s in segments) / len(segments) > halt_ratio


def run_transcription(
    intake: IntakeResult, db_engine: Engine | None, *, config: Config | None = None
) -> TranscriptionResult:
    """Transcribe the validated audio: cache lookup first, then Whisper, labels, quality flag.

    A cache hit (needs `db_engine` and an `audio_hash`) never calls `transcribe`.
    """
    cfg = config or load_config()
    if not intake.audio_path:
        raise ValueError("intake has no audio_path to transcribe")
    if db_engine is not None and intake.audio_hash:
        cached = _check_cache(db_engine, intake.audio_hash, intake.call_id, cache_version(cfg))
        if cached is not None:
            return cached
    model = _get_whisper_model(cfg)
    kwargs = {**TRANSCRIBE_KWARGS, "beam_size": cfg.whisper_beam_size}
    started = time.perf_counter()
    raw_segments, info = model.transcribe(intake.audio_path, **kwargs)
    segments: list[TranscriptionSegment] = []
    for raw in raw_segments:
        text = _clean_transcript_text(raw.text)
        if not text:
            continue
        confidence = _segment_confidence(raw.avg_logprob, raw.no_speech_prob)
        segments.append(
            TranscriptionSegment(
                start=raw.start,
                end=raw.end,
                speaker="Agent",  # relabelled by SpeakerDiarizer below
                text=text,
                confidence=confidence,
                low_confidence=confidence < cfg.confidence_threshold,
            )
        )
    segments = SpeakerDiarizer(cfg.long_segment_seconds).assign(segments)
    low_quality = _is_low_quality(segments, cfg.low_confidence_halt_ratio)
    avg = round(sum(s.confidence for s in segments) / len(segments), 4) if segments else 0.0
    logger.info(
        "transcription done: segments=%d low_confidence=%d low_quality=%s "
        "audio_seconds=%.1f seconds=%.1f",
        len(segments),
        sum(s.low_confidence for s in segments),
        low_quality,
        info.duration,
        time.perf_counter() - started,
    )
    return TranscriptionResult(
        call_id=intake.call_id,
        audio_hash=intake.audio_hash or "",
        segments=segments,
        full_text=" ".join(s.text for s in segments),
        language=info.language,
        duration=info.duration,
        avg_confidence=avg,
        low_quality=low_quality,
        cached=False,
    )


# --- graph steps (SPEC §4.2, §6; REQ-SEC-01/03, STT-05/07) ---

NO_SPEECH_ERROR = "No speech detected in the audio."
TRANSCRIPTION_FAILED_ERROR = "Transcription failed. Please try another file."


def transcribe_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Transcribe (cache read first) and audit the outcome; an error leaves state unchanged."""
    if state.get("error"):
        return state
    intake = state["intake"]
    try:
        result = run_transcription(intake, db_engine, config=config)
    except Exception as exc:  # noqa: BLE001 - per-node isolation (P6); class name only (P11)
        logger.error("transcribe_step failed: %s", type(exc).__name__)
        return {**state, "error": TRANSCRIPTION_FAILED_ERROR}
    if not result.segments:
        return {**state, "error": NO_SPEECH_ERROR}
    segments = len(result.segments)
    sid = state.get("session_id")
    if result.cached:
        log_best_effort(db_engine, intake.call_id, "cache_hit", {"segments": segments}, sid)
    else:
        log_best_effort(
            db_engine,
            intake.call_id,
            "transcription_completed",
            {
                "segments": segments,
                "duration_seconds": result.duration,
                "avg_confidence": result.avg_confidence,
            },
            sid,
        )
    if result.low_quality:
        weak = sum(s.low_confidence for s in result.segments)
        log_best_effort(
            db_engine,
            intake.call_id,
            "low_quality_transcript",
            {"segments": segments, "low_confidence_segments": weak},
            sid,
        )
    return {**state, "transcription": result}


INJECTION_CHECK_FAILED_ERROR = "Security check failed. Please try again."
PII_REDACTION_FAILED_ERROR = "Transcript redaction failed. Please try again."


def injection_check_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Scan the full transcript for injection before any redaction or LLM call (P2).

    Runs on cache hits too. Records pattern names only; on a match it also sets `error` to
    `injection_detected: [names]`, which `error_step` reports. An unexpected failure sets a
    fixed error (P6, P11): no exception text.
    """
    if state.get("error"):
        return state
    try:
        transcript = state["transcription"]
        segments = [segment.text for segment in transcript.segments]
        names = detect_injection(transcript.full_text, segments).matched_patterns
    except Exception as exc:  # noqa: BLE001 - per-node isolation (P6); class name only (P11)
        logger.error("injection_check_step failed: %s", type(exc).__name__)
        return {**state, "error": INJECTION_CHECK_FAILED_ERROR}
    if names:
        log_best_effort(
            db_engine,
            state["intake"].call_id,
            "injection_detected",
            {"patterns": names},
            state.get("session_id"),
        )
        # P6: the reason travels in `error` (pattern names only, P11); routing also checks matches.
        return {**state, "injection_matches": names, "error": f"injection_detected: {names}"}
    return {**state, "injection_matches": names}


def pii_redact_step(
    state: PipelineState, *, config: Config, db_engine: Engine | None = None, **_: object
) -> PipelineState:
    """Redact `full_text` and every segment (P1), then cache the REDACTED result (REQ-STT-07).

    The cache write happens only here and only when the result did not come from the cache,
    and it is best-effort (a failure is logged by class name; redaction already succeeded).
    The `pii_redacted` counts come from one pass over the RAW text; a cache hit holds text that
    is already redacted, so its counts come from the placeholders in it (the same numbers).
    A redaction failure sets a fixed error (P6, P11).
    """
    if state.get("error"):
        return state
    raw = state["transcription"]
    call_id = state["intake"].call_id
    try:
        redacted = redact_transcript(raw)
        counts = (
            count_placeholders(raw.full_text) if raw.cached else redact_pii(raw.full_text).counts
        )
    except Exception as exc:  # noqa: BLE001 - per-node isolation (P6); class name only (P11)
        logger.error("pii_redact_step failed: %s", type(exc).__name__)
        return {**state, "error": PII_REDACTION_FAILED_ERROR}
    log_best_effort(db_engine, call_id, "pii_redacted", {"counts": counts}, state.get("session_id"))
    if db_engine is not None and not raw.cached:
        try:
            _save_cache(db_engine, redacted, cache_version(config))
        except Exception as exc:  # noqa: BLE001 - best-effort cache write (P6); class name only
            logger.warning("transcription cache save failed: %s", type(exc).__name__)
    return {**state, "transcription": redacted, "redacted": True}
