"""Audio format detection and validation (REQ-AUD-01..03, P4).

Format comes from magic bytes (the first 12 bytes), never from the filename.
Gate order (P4): empty; WAV duration from the header before size; size; then format
(an oversize file of unknown type reports the size, per the [MF] M1 self-check).
MP3 is detected by an ID3 tag or the course's sync rule (0xFF then 0xE0 sync bits). AAC
ADTS (0xFF 0xF1/0xF9) also matches; it is rejected later by `extract_audio_properties`.
Error messages never contain file bytes or the filename (P11).

Properties (REQ-AUD-04) come from container headers only: stdlib `wave` for WAV and
mutagen for MP3/FLAC/M4A. Audio frames are never decoded.
"""

import io
import logging
import struct
import wave
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import mutagen
from mutagen.flac import FLAC
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from pydantic import ValidationError

from src.graph.state import AudioProperties

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 52_428_800
MAX_DURATION_SECONDS = 3600
SUPPORTED_FORMATS: tuple[str, ...] = ("wav", "mp3", "flac", "m4a")
_BYTES_PER_MB = 1024 * 1024
_HEADER_LEN = 12

PROPERTIES_ERROR = "Could not read audio properties (corrupt or unreadable file)."

UNSUPPORTED_MESSAGE = (
    "Unsupported audio format. Supported formats: "
    + ", ".join(f.upper() for f in SUPPORTED_FORMATS)
    + "."
)


class AudioValidationError(Exception):
    """Raised when audio bytes are corrupt or cannot be read."""


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of `validate_audio_file`."""

    is_valid: bool
    format: str | None = None
    error: str | None = None


def _is_mpeg_sync(head: bytes) -> bool:
    """The course's MP3 sync rule: 0xFF followed by a byte with the 0xE0 sync bits set.

    AAC ADTS (0xFF 0xF1/0xF9) also matches; such a file is rejected safely by
    `extract_audio_properties` (mutagen MP3 fails -> AudioValidationError).
    """
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def size_error(max_bytes: int) -> str:
    """The user-facing message for a file over `max_bytes`."""
    return f"File size exceeds maximum of {max_bytes // _BYTES_PER_MB} MB."


def detect_audio_format(data: bytes) -> str | None:
    """Return wav, mp3, flac or m4a from the first 12 bytes, else None."""
    head = data[:_HEADER_LEN]
    if head[0:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[0:3] == b"ID3" or _is_mpeg_sync(head):
        return "mp3"
    if head[0:4] == b"fLaC":
        return "flac"
    if head[4:8] == b"ftyp":
        return "m4a"
    return None


def _wav_duration(data: bytes) -> float | None:
    """Duration in seconds from the WAV header, or None if the header is unreadable."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            rate = w.getframerate()
            return w.getnframes() / rate if rate > 0 else None
    except (wave.Error, EOFError):
        return None


def _fail(message: str) -> ValidationResult:
    return ValidationResult(is_valid=False, error=message)


def validate_audio_file(
    data: bytes, filename: str, *, max_bytes: int = MAX_FILE_SIZE_BYTES
) -> ValidationResult:
    """Validate audio bytes. `filename` is accepted for the caller's API but never used."""
    del filename  # never consulted and never echoed (P4, P11)
    if not data:
        return _fail("File is empty.")
    fmt = detect_audio_format(data)
    oversize = _fail(size_error(max_bytes))
    if fmt is None:
        # [MF] M1 line 4: an oversize file of unknown type reports the size, not the format.
        return oversize if len(data) > max_bytes else _fail(UNSUPPORTED_MESSAGE)
    if fmt == "wav":
        duration = _wav_duration(data)
        if duration is None:
            return _fail("Could not read WAV header.")
        if duration > MAX_DURATION_SECONDS:
            return _fail(f"Audio exceeds maximum duration of {MAX_DURATION_SECONDS // 60} minutes.")
    if len(data) > max_bytes:
        return oversize
    logger.debug("audio accepted: format=%s size=%d", fmt, len(data))
    return ValidationResult(is_valid=True, format=fmt)


def _wav_properties(stream: io.BytesIO) -> tuple[float, int | None, int | None]:
    with wave.open(stream) as w:
        rate = w.getframerate()
        return w.getnframes() / rate, rate, w.getnchannels()


def _mutagen_properties(
    stream: io.BytesIO, reader: Callable[[io.BytesIO], Any]
) -> tuple[float, int | None, int | None]:
    info = reader(stream).info
    return info.length, info.sample_rate, info.channels


_MUTAGEN_READERS: dict[str, Callable[[io.BytesIO], Any]] = {
    "mp3": lambda f: MP3(f),
    "flac": lambda f: FLAC(f),
    "m4a": lambda f: MP4(f),
}


def extract_audio_properties(data: bytes, fmt: str) -> AudioProperties:
    """Duration, sample rate and channels of `data`, read from headers (never decoded).

    Raises `AudioValidationError` for an unsupported `fmt` or corrupt input. The message
    carries no bytes, filename or parser text (P11), and the cause is not chained.
    """
    if fmt not in SUPPORTED_FORMATS:
        raise AudioValidationError(UNSUPPORTED_MESSAGE)
    stream = io.BytesIO(data)
    try:
        if fmt == "wav":
            duration, rate, channels = _wav_properties(stream)
        else:
            duration, rate, channels = _mutagen_properties(stream, _MUTAGEN_READERS[fmt])
        if not rate or not channels:
            raise ValueError("missing sample rate or channels")
        return AudioProperties.model_validate(
            {"duration_seconds": duration, "sample_rate": rate, "channels": channels, "format": fmt}
        )
    except (
        wave.Error,
        EOFError,
        struct.error,
        mutagen.MutagenError,
        ValueError,  # includes pydantic.ValidationError
        ZeroDivisionError,
        ValidationError,
    ):
        logger.debug("audio properties unreadable: format=%s size=%d", fmt, len(data))
        raise AudioValidationError(PROPERTIES_ERROR) from None
