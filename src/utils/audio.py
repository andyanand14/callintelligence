"""Audio format detection and validation (REQ-AUD-01..03, P4).

Format comes from magic bytes (the first 12 bytes), never from the filename.
Gate order (P4): empty; format from magic bytes (an unknown type reports the size when it is
oversize, per the course's M1 self-check, else "unsupported"); for WAV, the header duration
before the size; then size.
MP3 is detected by an ID3 tag or the course's sync rule (0xFF then 0xE0 sync bits). AAC
ADTS (0xFF 0xF1/0xF9) also matches; it is rejected later by `extract_audio_properties`.
Error messages never contain file bytes or the filename (P11).

Properties (REQ-AUD-04) come from container headers only: the RIFF `fmt `/`data` chunks for
WAV (any codec: PCM, mu-law, A-law, IEEE float, extensible) and mutagen for MP3/FLAC/M4A.
Audio frames are never decoded. Every format is held to the same 60-minute limit: WAV here,
before the size gate; the others in intake, once their properties are read.
"""

import io
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import mutagen
import numpy as np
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

DURATION_ERROR = f"Audio exceeds maximum duration of {MAX_DURATION_SECONDS // 60} minutes."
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


_CHUNK_HEAD = struct.Struct("<4sI")  # chunk id, little-endian body size
_STREAMED_SIZES = (0, 0xFFFFFFFF)  # what a streamed writer (ffmpeg to a pipe) leaves as data size
_WAV_FMT = struct.Struct("<HHIIHH")  # codec, channels, sample rate, byte rate, align, bits


def _wav_header(data: bytes) -> tuple[float, int, int] | None:
    """(duration, sample rate, channels) from the RIFF `fmt ` and `data` chunks, else None.

    Codec-agnostic (PCM, mu-law, A-law, IEEE float, extensible): duration is the data size
    divided by the byte rate. The declared data size is used, so a header that claims more
    audio than the file holds is judged on its claim (P4); only a streamed writer's placeholder
    size (0 or 0xFFFFFFFF) is replaced by the bytes actually present. Chunks are word-aligned.
    """
    if data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    fmt: tuple[int, ...] | None = None
    offset = _HEADER_LEN
    while offset + _CHUNK_HEAD.size <= len(data):
        chunk_id, size = _CHUNK_HEAD.unpack_from(data, offset)
        body = offset + _CHUNK_HEAD.size
        if chunk_id == b"fmt ":
            if size < _WAV_FMT.size or body + _WAV_FMT.size > len(data):
                return None
            fmt = _WAV_FMT.unpack_from(data, body)
        elif chunk_id == b"data":
            if fmt is None:
                return None
            _, channels, rate, byte_rate, _, _ = fmt
            if not (channels and rate and byte_rate):
                return None
            if size in _STREAMED_SIZES:
                size = len(data) - body
            return size / byte_rate, rate, channels
        offset = body + size + (size & 1)
    return None


def _fail(message: str) -> ValidationResult:
    return ValidationResult(is_valid=False, error=message)


def validate_audio_file(
    data: bytes, filename: str, *, max_bytes: int = MAX_FILE_SIZE_BYTES
) -> ValidationResult:
    """Validate audio bytes. `filename` is accepted for the caller's API but never used."""
    del filename  # never consulted and never echoed (P4, P11)
    if not data:
        return _fail("Empty file.")
    fmt = detect_audio_format(data)
    oversize = _fail(size_error(max_bytes))
    if fmt is None:
        # [MF] M1 line 4: an oversize file of unknown type reports the size, not the format.
        return oversize if len(data) > max_bytes else _fail(UNSUPPORTED_MESSAGE)
    if fmt == "wav":
        header = _wav_header(data)
        if header is None:
            return _fail("Could not read WAV header.")
        if header[0] > MAX_DURATION_SECONDS:
            return _fail(DURATION_ERROR)
    if len(data) > max_bytes:
        return oversize
    logger.debug("audio accepted: format=%s size=%d", fmt, len(data))
    return ValidationResult(is_valid=True, format=fmt)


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
            header = _wav_header(data)
            if header is None:
                raise ValueError("unreadable WAV header")
            duration, rate, channels = header
        else:
            duration, rate, channels = _mutagen_properties(stream, _MUTAGEN_READERS[fmt])
        if not rate or not channels:
            raise ValueError("missing sample rate or channels")
        return AudioProperties.model_validate(
            {"duration_seconds": duration, "sample_rate": rate, "channels": channels, "format": fmt}
        )
    except (
        EOFError,
        struct.error,
        mutagen.MutagenError,
        ValueError,  # includes pydantic.ValidationError
        ZeroDivisionError,
        ValidationError,
    ):
        logger.debug("audio properties unreadable: format=%s size=%d", fmt, len(data))
        raise AudioValidationError(PROPERTIES_ERROR) from None


# --- voice pitch (diarization signal, REQ-STT-06) ---

PITCH_MIN_HZ = 70.0
PITCH_MAX_HZ = 400.0
_PITCH_FRAME_SECONDS = 0.04
_PITCH_MAX_FRAMES = 60  # evenly spaced voiced frames per segment: bounded cost on long segments
_PITCH_MIN_FRAMES = 3
_PITCH_PEAK_RATIO = 0.3  # autocorrelation peak / energy: below this a frame is unvoiced
_PITCH_RMS_FLOOR = 0.005


def median_pitch(samples: Any, sample_rate: int) -> float | None:
    """Median fundamental frequency (Hz) of the voiced frames in `samples`, or None.

    Autocorrelation per 40 ms frame (via FFT), searched between 70 and 400 Hz. Frames quieter
    than 30% of the loudest frame are skipped, and at most 60 evenly spaced voiced frames are
    used, so the cost per segment is bounded. Needs 3 voiced frames, else None.
    """
    x = np.asarray(samples, dtype=np.float32)
    frame = int(sample_rate * _PITCH_FRAME_SECONDS)
    if frame <= 0 or len(x) < frame:
        return None
    starts = np.arange(0, len(x) - frame + 1, frame // 2)
    rms = np.array([np.sqrt(np.mean(np.square(x[i : i + frame]))) for i in starts])
    floor = max(_PITCH_RMS_FLOOR, _PITCH_PEAK_RATIO * float(rms.max()))
    voiced = starts[rms >= floor]
    if len(voiced) > _PITCH_MAX_FRAMES:
        voiced = voiced[np.linspace(0, len(voiced) - 1, _PITCH_MAX_FRAMES).astype(int)]
    lo = int(sample_rate / PITCH_MAX_HZ)
    hi = int(sample_rate / PITCH_MIN_HZ)
    n_fft = 1 << (2 * frame - 1).bit_length()
    found: list[float] = []
    for i in voiced:
        w = x[i : i + frame] - float(np.mean(x[i : i + frame]))
        spec = np.fft.rfft(w, n_fft)
        ac = np.fft.irfft(spec * np.conj(spec), n_fft)[:frame]
        if ac[0] <= 0:
            continue
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] >= _PITCH_PEAK_RATIO * ac[0]:
            found.append(sample_rate / lag)
    return float(np.median(found)) if len(found) >= _PITCH_MIN_FRAMES else None
