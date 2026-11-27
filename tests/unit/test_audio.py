"""Format detection and validation (REQ-AUD-01..03, P4)."""

import struct

import pytest

from src.utils.audio import (
    MAX_DURATION_SECONDS,
    MAX_FILE_SIZE_BYTES,
    SUPPORTED_FORMATS,
    AudioValidationError,
    ValidationResult,
    detect_audio_format,
    validate_audio_file,
)
from tests.conftest import make_wav_bytes

M4A = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 32
MP3_SYNC = b"\xff\xfb\x90\x00" + b"\x00" * 100
MP3_ID3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 50


def wav_claiming(seconds: float, rate: int = 8000, extra: int = 0) -> bytes:
    """A WAV whose header claims `seconds` of audio while the actual bytes are short."""
    frames = int(seconds * rate)
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate, 1, 8)
    return (
        b"RIFF"
        + struct.pack("<I", 36 + frames)
        + b"WAVEfmt "
        + struct.pack("<I", 16)
        + fmt
        + b"data"
        + struct.pack("<I", frames)
        + b"\x00" * extra
    )


def test_exception_type() -> None:
    assert issubclass(AudioValidationError, Exception)


# --- detection -------------------------------------------------------------------------
def test_detect_wav() -> None:
    assert detect_audio_format(make_wav_bytes()) == "wav"


def test_detect_mp3_id3() -> None:
    assert detect_audio_format(MP3_ID3) == "mp3"


def test_detect_mp3_sync() -> None:
    assert detect_audio_format(MP3_SYNC) == "mp3"


def test_detect_flac() -> None:
    assert detect_audio_format(b"fLaC" + b"\x00" * 40) == "flac"


def test_detect_m4a() -> None:
    assert detect_audio_format(M4A) == "m4a"


@pytest.mark.parametrize(
    "data",
    [
        b"OggS\x00\x02" + b"\x00" * 40,
        b"hello, this is plain text",
        bytes(range(1, 60)),
        b"",
        b"\xff",
        b"RI",
        b"\xff\x00\x00",
    ],
)
def test_detect_unknown_is_none(data: bytes) -> None:
    assert detect_audio_format(data) is None


def test_signature_after_byte_12_is_ignored() -> None:
    assert detect_audio_format(b"\x01" * 12 + b"RIFF\x00\x00\x00\x00WAVE") is None
    assert detect_audio_format(b"\x01" * 12 + b"fLaC") is None
    assert detect_audio_format(b"\x01" * 12 + b"ID3") is None
    assert detect_audio_format(b"\x01" * 12 + b"\x00\x00\x00\x20ftypM4A ") is None


def test_wav_needs_wave_tag_at_8() -> None:
    assert detect_audio_format(b"RIFF\x00\x00\x00\x00AVI LIST") is None


def test_extension_ignored_both_ways() -> None:
    assert validate_audio_file(make_wav_bytes(), "call.ogg") == ValidationResult(True, "wav", None)
    res = validate_audio_file(b"OggS" + b"\x00" * 40, "call.wav")
    assert not res.is_valid
    assert res.error is not None
    assert "Unsupported" in res.error


# --- validation ------------------------------------------------------------------------
def test_valid_wav() -> None:
    assert validate_audio_file(make_wav_bytes(), "a.wav") == ValidationResult(True, "wav", None)


def test_empty_file() -> None:
    res = validate_audio_file(b"", "empty.wav")
    assert res.is_valid is False
    assert res.error == "File is empty."


def test_oversize_non_wav() -> None:
    res = validate_audio_file(MP3_SYNC + b"\x00" * MAX_FILE_SIZE_BYTES, "big.mp3")
    assert res.is_valid is False
    assert res.error is not None
    assert "exceeds maximum" in res.error
    assert "50 MB" in res.error


def test_exactly_limit_passes() -> None:
    data = MP3_SYNC + b"\x00" * (MAX_FILE_SIZE_BYTES - len(MP3_SYNC))
    assert len(data) == MAX_FILE_SIZE_BYTES
    assert validate_audio_file(data, "x.mp3") == ValidationResult(True, "mp3", None)


def test_custom_max_bytes() -> None:
    data = MP3_SYNC
    assert validate_audio_file(data, "x.mp3", max_bytes=len(data)).is_valid
    res = validate_audio_file(data, "x.mp3", max_bytes=len(data) - 1)
    assert res.error is not None
    assert "exceeds maximum" in res.error
    big = validate_audio_file(data, "x.mp3", max_bytes=2 * 1024 * 1024 - 1)
    assert big.is_valid


def test_unsupported_message() -> None:
    res = validate_audio_file(b"not audio at all", "a.txt")
    assert res.error == "Unsupported audio format. Supported formats: WAV, MP3, FLAC, M4A."
    assert SUPPORTED_FORMATS == ("wav", "mp3", "flac", "m4a")


def test_duration_boundary() -> None:
    assert MAX_DURATION_SECONDS == 3600
    assert validate_audio_file(wav_claiming(3600), "a.wav").is_valid
    res = validate_audio_file(wav_claiming(3600.5), "a.wav")
    assert res.is_valid is False
    assert res.error is not None
    assert "exceeds maximum duration of 60 minutes" in res.error


def test_long_wav_tiny_data_gives_duration_error_not_size() -> None:
    res = validate_audio_file(wav_claiming(70 * 60), "long.wav")
    assert res.error is not None
    assert "exceeds maximum duration of 60 minutes" in res.error
    assert "File size" not in res.error


def test_duration_checked_before_size() -> None:
    data = wav_claiming(70 * 60, extra=MAX_FILE_SIZE_BYTES + 1)
    assert len(data) > MAX_FILE_SIZE_BYTES
    res = validate_audio_file(data, "both.wav")
    assert res.error is not None
    assert "duration" in res.error
    assert "File size" not in res.error


def test_oversize_short_wav_gives_size_error() -> None:
    data = wav_claiming(10, extra=MAX_FILE_SIZE_BYTES)
    res = validate_audio_file(data, "big.wav")
    assert res.error is not None
    assert "exceeds maximum of 50 MB" in res.error


def test_unreadable_wav_header() -> None:
    res = validate_audio_file(b"RIFF\x00\x00\x00\x00WAVEjunkjunkjunk", "bad.wav")
    assert res.is_valid is False
    assert res.error == "Could not read WAV header."


def test_wav_zero_framerate() -> None:
    data = bytearray(make_wav_bytes())
    data[24:28] = b"\x00\x00\x00\x00"
    res = validate_audio_file(bytes(data), "z.wav")
    assert res.error == "Could not read WAV header."


def test_filename_never_in_errors() -> None:
    name = "secret-caller-4155551234.wav"
    cases = [
        b"",
        b"garbage",
        b"RIFF\x00\x00\x00\x00WAVEjunkjunkjunk",
        wav_claiming(7200),
        MP3_SYNC + b"\x00" * MAX_FILE_SIZE_BYTES,
    ]
    for data in cases:
        res = validate_audio_file(data, name)
        assert res.error is not None
        assert "secret" not in res.error
        assert "4155551234" not in res.error
        assert ".wav" not in res.error


# --- [MF] M1 self-check lines 1-4 ---------------------------------------------------------
def test_mf_1_wav() -> None:
    assert detect_audio_format(make_wav_bytes()) == "wav"


def test_mf_2_mp3() -> None:
    assert detect_audio_format(b"\xff\xfb\x90\x00" + b"\x00" * 100) == "mp3"


def test_mf_3_empty() -> None:
    assert validate_audio_file(b"", "empty.wav").is_valid is False


def test_mf_4_big() -> None:
    res = validate_audio_file(b"\x00" * 52_428_801, "big.wav")
    assert res.error is not None
    assert "exceeds maximum" in res.error


def test_oversize_unknown_type_reports_size_small_unknown_reports_format() -> None:
    big = validate_audio_file(b"OggS" + b"\x00" * MAX_FILE_SIZE_BYTES, "a.ogg")
    assert big.error is not None
    assert "exceeds maximum" in big.error
    small = validate_audio_file(b"OggS" + b"\x00" * 10, "a.ogg")
    assert small.error is not None
    assert "Unsupported" in small.error
