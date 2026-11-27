"""Audio format detection and validation (REQ-AUD-01..03, P4).

Format comes from magic bytes (the first 12 bytes), never from the filename.
Gate order (P4): empty; WAV duration from the header before size; size; then format
(an oversize file of unknown type reports the size, per the [MF] M1 self-check).
Error messages never contain file bytes or the filename (P11).
"""

import io
import logging
import wave
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 52_428_800
MAX_DURATION_SECONDS = 3600
SUPPORTED_FORMATS: tuple[str, ...] = ("wav", "mp3", "flac", "m4a")
_BYTES_PER_MB = 1024 * 1024
_HEADER_LEN = 12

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


def detect_audio_format(data: bytes) -> str | None:
    """Return wav, mp3, flac or m4a from the first 12 bytes, else None."""
    head = data[:_HEADER_LEN]
    if head[0:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[0:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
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
    oversize = _fail(f"File size exceeds maximum of {max_bytes // _BYTES_PER_MB} MB.")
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
