"""Format detection and validation (REQ-AUD-01..03, P4)."""

import hashlib
import struct
from pathlib import Path

import pytest

from src.graph.state import AudioProperties
from src.utils.audio import (
    DURATION_ERROR,
    MAX_DURATION_SECONDS,
    MAX_FILE_SIZE_BYTES,
    PROPERTIES_ERROR,
    SUPPORTED_FORMATS,
    UNSUPPORTED_MESSAGE,
    AudioValidationError,
    ValidationResult,
    detect_audio_format,
    extract_audio_properties,
    size_error,
    validate_audio_file,
)
from tests.conftest import make_wav_bytes
from tests.helpers import riff_wav, wav_claiming

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "audio"

M4A = b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 32
MP3_SYNC = b"\xff\xfb\x90\x00" + b"\x00" * 100
MP3_ID3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 50


def test_exception_type() -> None:
    assert issubclass(AudioValidationError, Exception)


# --- detection -------------------------------------------------------------------------
def test_detect_wav() -> None:
    assert detect_audio_format(make_wav_bytes()) == "wav"


def test_detect_mp3_id3() -> None:
    assert detect_audio_format(MP3_ID3) == "mp3"


def test_detect_mp3_sync() -> None:
    assert detect_audio_format(MP3_SYNC) == "mp3"


@pytest.mark.parametrize("b1", [0xE0, 0xF1, 0xF9])
def test_bare_ff_e0_sync_is_mp3_per_course_rule(b1: int) -> None:
    """Course rule: 0xFF + 0xE0 sync bits -> mp3. AAC ADTS (FF F1/F9) matches too (known limit)."""
    assert detect_audio_format(bytes([0xFF, b1]) + b"\x00" * 100) == "mp3"


def test_sync_bits_not_all_set_is_not_mp3() -> None:
    assert detect_audio_format(b"\xff\xd0" + b"\x00" * 100) is None


def test_adts_rejected_at_properties() -> None:
    data = bytes([0xFF, 0xF1, 0x50, 0x80]) + b"junk" * 50
    with pytest.raises(AudioValidationError):
        extract_audio_properties(data, "mp3")


@pytest.mark.parametrize("b1", [0xFB, 0xF3, 0xE3])
def test_detect_mp3_layer_iii_variants(b1: int) -> None:
    """MPEG-1 (FB), MPEG-2 (F3) and MPEG-2.5 (E3) Layer III sync words."""
    assert detect_audio_format(bytes([0xFF, b1, 0x90, 0x00]) + b"\x00" * 100) == "mp3"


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
    assert res.error == "Empty file."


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


# --- non-PCM WAV (telephony codecs; audio review F2) -------------------------------------

FLOAT_EXT = struct.pack("<H", 0)  # cbSize = 0, as most float writers emit
FACT = b"fact" + struct.pack("<II", 4, 8000)
EXTENSIBLE = struct.pack("<HHI", 22, 16, 0x4) + b"\x01\x00" + b"\x00" * 14  # PCM sub-format
ODD_LIST = b"LIST" + struct.pack("<I", 3) + b"abc" + b"\x00"  # odd size + pad byte

NON_PCM = [
    pytest.param(7, 8000, 1, 8, b"", b"", id="mu-law-8k"),
    pytest.param(6, 8000, 1, 8, b"", b"", id="a-law-8k"),
    pytest.param(3, 16000, 1, 32, FLOAT_EXT, FACT, id="float32"),
    pytest.param(0xFFFE, 16000, 2, 16, EXTENSIBLE, b"", id="extensible-stereo"),
    pytest.param(7, 8000, 1, 8, b"", ODD_LIST, id="odd-chunk-padding"),
]


@pytest.mark.parametrize(("codec", "rate", "channels", "bits", "ext", "chunks"), NON_PCM)
def test_non_pcm_wav_is_accepted_with_header_properties(
    codec: int, rate: int, channels: int, bits: int, ext: bytes, chunks: bytes
) -> None:
    """Python's `wave` rejects these; the RIFF chunk parser reads them (1.5 s each)."""
    data = riff_wav(
        codec,
        rate=rate,
        channels=channels,
        bits=bits,
        data=b"\x00" * int(1.5 * rate * channels * bits // 8),
        fmt_extra=ext,
        before_data=chunks,
    )
    assert validate_audio_file(data, "call.wav") == ValidationResult(True, "wav", None)
    props = extract_audio_properties(data, "wav")
    assert props.duration_seconds == pytest.approx(1.5)
    assert (props.sample_rate, props.channels, props.format) == (rate, channels, "wav")


@pytest.mark.parametrize("codec", [6, 7, 3])
def test_long_non_pcm_wav_gives_duration_error_before_size(codec: int) -> None:
    """Break-check (P4): the header claim is judged before the size gate for any codec."""
    data = riff_wav(codec, data=b"\x00" * 64, data_size=8000 * (MAX_DURATION_SECONDS + 1))
    res = validate_audio_file(data, "long.wav", max_bytes=10)
    assert res.error == "Audio exceeds maximum duration of 60 minutes."
    assert res.error == DURATION_ERROR


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(riff_wav(7)[:30], id="fmt-body-truncated"),
        pytest.param(
            b"RIFF\x00\x00\x00\x00WAVE" + b"fmt " + struct.pack("<I", 14) + b"\x00" * 14,
            id="fmt-too-short",
        ),
        pytest.param(
            b"RIFF\x00\x00\x00\x00WAVE" + b"data" + struct.pack("<I", 4) + b"\x00" * 4,
            id="data-before-fmt",
        ),
        pytest.param(b"RIFF\x00\x00\x00\x00WAVE" + FACT, id="no-data-chunk"),
        pytest.param(riff_wav(7, channels=0), id="zero-channels"),
    ],
)
def test_malformed_riff_is_unreadable(data: bytes) -> None:
    assert validate_audio_file(data, "bad.wav").error == "Could not read WAV header."
    with pytest.raises(AudioValidationError):
        extract_audio_properties(data, "wav")


def test_wav_properties_need_a_riff_wave_signature() -> None:
    """`extract_audio_properties(..., "wav")` re-checks the signature (big-endian RIFX: no)."""
    with pytest.raises(AudioValidationError):
        extract_audio_properties(b"RIFX" + riff_wav(7, data=b"\x00" * 80)[4:], "wav")


LEAKY_NAME = "caller-555-0199-ssn.wav"

ONE_MB = 1024 * 1024

LEAK_CASES = [
    pytest.param(b"", MAX_FILE_SIZE_BYTES, "Empty file.", id="empty"),
    pytest.param(b"garbage", MAX_FILE_SIZE_BYTES, UNSUPPORTED_MESSAGE, id="unsupported"),
    pytest.param(
        b"RIFF\x00\x00\x00\x00WAVEjunkjunkjunk",
        MAX_FILE_SIZE_BYTES,
        "Could not read WAV header.",
        id="wav-header",
    ),
    pytest.param(
        wav_claiming(7200),
        MAX_FILE_SIZE_BYTES,
        "Audio exceeds maximum duration of 60 minutes.",
        id="duration",
    ),
    pytest.param(MP3_SYNC + b"\x00" * ONE_MB, ONE_MB, size_error(ONE_MB), id="oversize"),
]


@pytest.mark.parametrize(("data", "max_bytes", "expected"), LEAK_CASES)
def test_filename_never_in_errors(data: bytes, max_bytes: int, expected: str) -> None:
    res = validate_audio_file(data, LEAKY_NAME, max_bytes=max_bytes)
    assert res.is_valid is False
    assert res.error is not None
    assert res.error == expected
    for leak in ("caller", "555", "0199", "ssn", ".wav"):
        assert leak not in res.error


def test_size_error_text() -> None:
    assert size_error(MAX_FILE_SIZE_BYTES) == "File size exceeds maximum of 50 MB."
    assert size_error(ONE_MB) == "File size exceeds maximum of 1 MB."


def _padded_wav() -> bytes:
    """16-bit 44.1 kHz stereo WAV (~297 s when full) padded to the real 50 MB limit."""
    frames = (MAX_FILE_SIZE_BYTES - 44) // 4
    data = make_wav_bytes(frames / 44100, 44100, channels=2)
    assert len(data) == MAX_FILE_SIZE_BYTES
    return data


def test_wav_exact_limit_is_valid_and_one_over_is_size_error() -> None:
    data = _padded_wav()
    assert validate_audio_file(data, "x.wav") == ValidationResult(True, "wav", None)
    over = validate_audio_file(data + b"\x00", "x.wav")
    assert over.is_valid is False
    assert over.error == size_error(MAX_FILE_SIZE_BYTES)


def test_wav_boundary_with_custom_max_bytes() -> None:
    data = make_wav_bytes(2.0, 44100, channels=2)
    assert validate_audio_file(data, "x.wav", max_bytes=len(data)).is_valid
    res = validate_audio_file(data, "x.wav", max_bytes=len(data) - 1)
    assert res.error == size_error(len(data) - 1)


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


# --- properties (REQ-AUD-04) -----------------------------------------------------------
def test_mf_5_wav_properties() -> None:
    props = extract_audio_properties(make_wav_bytes(5.0, 16000), "wav")
    assert isinstance(props, AudioProperties)
    assert 4.9 <= props.duration_seconds <= 5.1
    assert (props.sample_rate, props.channels, props.format) == (16000, 1, "wav")


def test_properties_wav_stereo_44100() -> None:
    props = extract_audio_properties(make_wav_bytes(2.0, 44100, channels=2), "wav")
    assert props.duration_seconds == pytest.approx(2.0, abs=0.01)
    assert (props.sample_rate, props.channels) == (44100, 2)


def test_properties_mp3() -> None:
    data = (ROOT / "data" / "samples" / "01_normal.mp3").read_bytes()
    props = extract_audio_properties(data, "mp3")
    assert props.format == "mp3"
    assert props.duration_seconds == pytest.approx(73.08, abs=0.5)
    assert props.sample_rate == 16000
    assert props.channels == 1


def test_properties_flac() -> None:
    r"""Fixture made once with ffmpeg 9.1 (CI never regenerates it):

    ffmpeg -hide_banner -loglevel error -y -f lavfi \
      -i "sine=frequency=440:sample_rate=16000:duration=1" -ac 1 \
      -fflags +bitexact -flags:a +bitexact -map_metadata -1 \
      tests/fixtures/audio/tiny.flac
    """
    data = (FIXTURES / "tiny.flac").read_bytes()
    assert detect_audio_format(data) == "flac"
    props = extract_audio_properties(data, "flac")
    assert props.duration_seconds == pytest.approx(1.0, abs=0.05)
    assert (props.sample_rate, props.channels, props.format) == (16000, 1, "flac")


def test_properties_m4a() -> None:
    r"""Fixture made once with ffmpeg 9.1 (CI never regenerates it):

    ffmpeg -hide_banner -loglevel error -y -f lavfi \
      -i "sine=frequency=440:sample_rate=16000:duration=1" -ac 1 \
      -fflags +bitexact -flags:a +bitexact -map_metadata -1 \
      -c:a aac -b:a 32k tests/fixtures/audio/tiny.m4a
    """
    data = (FIXTURES / "tiny.m4a").read_bytes()
    assert detect_audio_format(data) == "m4a"
    props = extract_audio_properties(data, "m4a")
    assert props.duration_seconds == pytest.approx(1.0, abs=0.1)
    assert (props.sample_rate, props.channels, props.format) == (16000, 1, "m4a")


FLAC_FIXTURE = (FIXTURES / "tiny.flac").read_bytes()
M4A_FIXTURE = (FIXTURES / "tiny.m4a").read_bytes()

CORRUPT = [
    pytest.param(make_wav_bytes(1.0)[:20], "wav", id="wav-truncated-mid-fmt"),
    pytest.param(b"RIFF\x00\x00\x00\x00WAVE", "wav", id="wav-header-only"),
    pytest.param(wav_claiming(1.0, rate=0, extra=8), "wav", id="wav-framerate-zero"),
    pytest.param(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"junk" * 20, "mp3", id="mp3-junk"),
    pytest.param(b"fLaC" + b"junk" * 20, "flac", id="flac-junk"),
    pytest.param(b"\x00\x00\x00\x20ftypM4A " + b"junk" * 20, "m4a", id="m4a-junk"),
    pytest.param(FLAC_FIXTURE[:60], "flac", id="flac-fixture-truncated"),
    pytest.param(M4A_FIXTURE[:200], "m4a", id="m4a-fixture-truncated"),
]


@pytest.mark.parametrize(("data", "fmt"), CORRUPT)
def test_corrupt_raises(data: bytes, fmt: str) -> None:
    with pytest.raises(AudioValidationError):
        extract_audio_properties(data, fmt)


@pytest.mark.parametrize(("data", "fmt"), CORRUPT)
def test_corrupt_error_is_clean(data: bytes, fmt: str) -> None:
    """Each format: fixed message, no bytes or filename, cause not chained (P11)."""
    tainted = data + b"SECRET-caller-555-0199-ssn.wav"
    with pytest.raises(AudioValidationError) as exc:
        extract_audio_properties(tainted, fmt)
    assert str(exc.value) == PROPERTIES_ERROR
    for leak in ("SECRET", "caller", "555", "0199", "ssn", ".wav", "junk"):
        assert leak not in str(exc.value) + repr(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True


def test_unknown_format_raises() -> None:
    with pytest.raises(AudioValidationError):
        extract_audio_properties(make_wav_bytes(), "ogg")


def test_error_message_has_no_bytes_or_filename() -> None:
    secret = b"SECRET-CALLER-4111111111111111"
    with pytest.raises(AudioValidationError) as exc:
        extract_audio_properties(b"fLaC" + secret * 3, "flac")
    text = str(exc.value) + repr(exc.value)
    assert "SECRET" not in text and "4111" not in text
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True


def test_missing_sample_rate_or_channels_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import src.utils.audio as audio

    info = SimpleNamespace(length=1.0, sample_rate=0, channels=1)
    monkeypatch.setattr(audio, "FLAC", lambda _f: SimpleNamespace(info=info))
    with pytest.raises(AudioValidationError):
        extract_audio_properties(b"fLaC", "flac")
    info.sample_rate, info.channels = 16000, None
    with pytest.raises(AudioValidationError):
        extract_audio_properties(b"fLaC", "flac")
    info.channels, info.length = 1, -1.0  # pydantic rejects a negative duration
    with pytest.raises(AudioValidationError):
        extract_audio_properties(b"fLaC", "flac")


FIXTURE_SHA256 = {
    "tiny.flac": "24aed6e59d23bdc3cb3cbf8715d190627a14ce6c1cbd72f904528eed8f0f826e",
    "tiny.m4a": "f80cd27baf32897872d9ca79968695c2de6ba35566b7e5f3475e131ae64d59b9",
}


@pytest.mark.parametrize("name", sorted(FIXTURE_SHA256))
def test_fixture_sha256_is_pinned(name: str) -> None:
    """A silent fixture replacement fails here; see tests/fixtures/audio/README.md."""
    assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == FIXTURE_SHA256[name]


# ---- median_pitch (diarization signal) --------------------------------------------------------


def _sine(hz: float, seconds: float = 1.0, rate: int = 16000, amp: float = 0.5):  # type: ignore[no-untyped-def]
    import numpy as np  # noqa: PLC0415

    return amp * np.sin(2 * np.pi * hz * np.arange(int(rate * seconds)) / rate)


@pytest.mark.parametrize("hz", [110.0, 150.0, 220.0, 300.0])
def test_median_pitch_finds_the_tone(hz: float) -> None:
    from src.utils.audio import median_pitch  # noqa: PLC0415

    assert median_pitch(_sine(hz), 16000) == pytest.approx(hz, rel=0.04)


def test_median_pitch_silence_and_short_input_are_none() -> None:
    from src.utils.audio import median_pitch  # noqa: PLC0415

    assert median_pitch(_sine(150, amp=0.0), 16000) is None
    assert median_pitch(_sine(150, seconds=0.01), 16000) is None
    assert median_pitch(_sine(150), 0) is None


def test_median_pitch_noise_has_no_pitch() -> None:
    import numpy as np  # noqa: PLC0415

    from src.utils.audio import median_pitch  # noqa: PLC0415

    noise = np.random.default_rng(7).uniform(-0.5, 0.5, 16000)
    assert median_pitch(noise, 16000) is None


def test_median_pitch_caps_frames_on_long_input() -> None:
    from src.utils.audio import median_pitch  # noqa: PLC0415

    assert median_pitch(_sine(200, seconds=10.0), 16000) == pytest.approx(200, rel=0.04)


def test_median_pitch_flat_dc_signal_has_no_pitch() -> None:
    from src.utils.audio import median_pitch  # noqa: PLC0415

    assert median_pitch([0.5] * 16000, 16000) is None  # loud but no oscillation


@pytest.mark.parametrize("placeholder", [0, 0xFFFFFFFF])
def test_streamed_wav_placeholder_size_uses_the_bytes_present(placeholder: int) -> None:
    """A streamed WAV (ffmpeg to a pipe, some phone exports) writes 0 or 0xFFFFFFFF as the data
    size; the duration then comes from the bytes actually in the file."""
    data = riff_wav(1, rate=8000, bits=8, data=b"\x80" * 16000, data_size=placeholder)
    assert validate_audio_file(data, "x.wav").is_valid
    props = extract_audio_properties(data, "wav")
    assert props.duration_seconds == pytest.approx(2.0)


def test_streamed_wav_placeholder_still_checked_against_the_limit() -> None:
    data = riff_wav(1, rate=8, bits=8, data=b"\x80" * (8 * (MAX_DURATION_SECONDS + 1)), data_size=0)
    assert validate_audio_file(data, "x.wav").error == DURATION_ERROR
