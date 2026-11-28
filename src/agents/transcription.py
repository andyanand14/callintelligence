"""Transcription agent, part 1 (REQ-STT-01…05, P5, P10, P11).

A module-level Whisper singleton (loaded once, under a lock), device detection, the graded
`transcribe` kwargs, artifact cleaning and per-segment confidence. Diarization, the cache and
the graph steps arrive in M3 S5/S6; until then every segment is labelled "Agent".

Logs carry counts, durations and model settings only, never transcript text or paths (P11).
"""

import logging
import re
import threading
import time
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from faster_whisper import WhisperModel
from sqlalchemy import Engine

from src.graph.state import IntakeResult, TranscriptionResult, TranscriptionSegment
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
_SPACE_RE = re.compile(r"\s+")


def _clean_transcript_text(text: str) -> str:
    """Remove Whisper artifacts, collapse runaway repeats, normalise whitespace."""
    for pattern in (_BLANK_RE, _DOTS_RE, _LABEL_RE, _NOTE_RE, _FOOTER_RE):
        text = pattern.sub(" ", text)
    text = _REPEAT_RE.sub(r"\1", text)
    return _SPACE_RE.sub(" ", text).strip()


# --- confidence (REQ-STT-05) ---


def _clamp(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _segment_confidence(avg_logprob: float, no_speech_prob: float) -> float:
    """0.7 * clamp(1 + avg_logprob) + 0.3 * (1 - no_speech_prob), rounded to 4 places."""
    return round(0.7 * _clamp(1 + avg_logprob) + 0.3 * _clamp(1 - no_speech_prob), 4)


def run_transcription(
    intake: IntakeResult, db_engine: Engine | None, *, config: Config | None = None
) -> TranscriptionResult:
    """Transcribe the validated audio. No cache and no diarization yet (M3 S5).

    `db_engine` keeps the SPEC §6 positional contract for the S5 cache; it is unused here.
    """
    cfg = config or load_config()
    if not intake.audio_path:
        raise ValueError("intake has no audio_path to transcribe")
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
                speaker="Agent",  # placeholder until diarization (S5)
                text=text,
                confidence=confidence,
                low_confidence=confidence < cfg.confidence_threshold,
            )
        )
    avg = round(sum(s.confidence for s in segments) / len(segments), 4) if segments else 0.0
    logger.info(
        "transcription done: segments=%d low_confidence=%d audio_seconds=%.1f seconds=%.1f",
        len(segments),
        sum(s.low_confidence for s in segments),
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
        low_quality=False,
        cached=False,
    )
