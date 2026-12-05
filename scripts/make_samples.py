"""Generate the synthetic sample calls in data/samples (SPEC §14). Local use only.

Reads ``<out>/scripts/<stem>.txt`` (one turn per line, ``Agent: ...`` / ``Customer: ...``),
renders each turn with Kokoro-82M (Apache-2.0 model and voices, run through the ``kokoro-onnx``
package; two voices), joins the turns with short silences using ffmpeg, and encodes mono MP3.
Also writes the two invalid inputs (``bad.ogg``, ``text_as.wav``). CI never runs this; the
generated files are committed. The TTS package and model files are a local, one-off install:

    pip install kokoro-onnx
    python scripts/make_samples.py --model kokoro-v1.0.onnx --voices voices-v1.0.bin
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import tempfile
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger("make_samples")

VOICES: dict[str, str] = {"Agent": "af_heart", "Customer": "am_michael"}
SAMPLE_RATE = 16000
TTS_SAMPLE_RATE = 24000
SPEECH_SPEED = 1.0
TTS_LANG = "en-us"
TURN_GAP_SECONDS = 0.5
MP3_BITRATE = "64k"
OGG_SECONDS = 1.5
NOT_AUDIO_TEXT = "This is a plain text file, not audio. It only has a .wav extension.\n"
BAD_OGG_NAME = "bad.ogg"
TEXT_AS_WAV_NAME = "text_as.wav"
DEFAULT_OUT = "data/samples"


class SampleError(RuntimeError):
    """A tool is missing or a command failed."""


@dataclass(frozen=True)
class Turn:
    speaker: str
    text: str


def parse_script(text: str) -> list[Turn]:
    """Parse ``Speaker: text`` lines; speakers must alternate, starting with Agent."""
    turns: list[Turn] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        speaker, sep, body = line.partition(":")
        speaker, body = speaker.strip(), body.strip()
        if not sep or speaker not in VOICES or not body:
            raise ValueError(f"bad script line: {line!r}")
        turns.append(Turn(speaker, body))
    if not turns:
        raise ValueError("empty script")
    expected = ["Agent" if i % 2 == 0 else "Customer" for i in range(len(turns))]
    if [t.speaker for t in turns] != expected:
        raise ValueError("turns must alternate Agent/Customer, starting with Agent")
    if len(turns) < 2:
        raise ValueError("a call needs at least two turns")
    return turns


class Synthesizer(Protocol):
    """The part of ``kokoro_onnx.Kokoro`` this script uses."""

    def create(self, text: str, voice: str, speed: float, lang: str) -> tuple[Any, int]: ...


def load_tts(model: Path, voices: Path) -> Synthesizer:
    """Load Kokoro-82M through kokoro-onnx (imported lazily: a local, one-off install)."""
    for path in (model, voices):
        if not path.is_file():
            raise SampleError(f"Kokoro model file not found: {path}")
    try:
        from kokoro_onnx import Kokoro
    except ImportError as exc:
        raise SampleError(
            "kokoro-onnx is required to render samples: pip install kokoro-onnx"
        ) from exc
    return Kokoro(str(model), str(voices))


def pcm16(samples: Any) -> bytes:
    """Float samples in [-1, 1] to little-endian 16-bit PCM (clipped)."""
    import numpy as np

    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def write_wav(out: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(out), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)


def render_turn(tts: Synthesizer, voice: str, text: str, out: Path) -> None:
    samples, rate = tts.create(text, voice=voice, speed=SPEECH_SPEED, lang=TTS_LANG)
    if rate != TTS_SAMPLE_RATE:
        raise SampleError(f"unexpected TTS sample rate {rate}")
    write_wav(out, pcm16(samples), rate)


def silence_args(out: Path, seconds: float) -> list[str]:
    return [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-bitexact",
        "-f", "lavfi", "-i", f"anullsrc=r={TTS_SAMPLE_RATE}:cl=mono",
        "-t", str(seconds), "-c:a", "pcm_s16le", str(out),
    ]  # fmt: skip


def concat_list_text(files: Sequence[Path]) -> str:
    def quote(p: Path) -> str:
        return "'" + str(p).replace("'", "'\\''") + "'"

    return "".join(f"file {quote(p)}\n" for p in files)


def concat_encode_args(list_file: Path, out: Path) -> list[str]:
    return [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-map_metadata", "-1", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-c:a", "libmp3lame", "-b:a", MP3_BITRATE,
        "-bitexact", "-fflags", "+bitexact", "-flags:a", "+bitexact", "-write_xing", "0",
        str(out),
    ]  # fmt: skip


def ogg_args(out: Path) -> list[str]:
    return [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={OGG_SECONDS}:sample_rate={SAMPLE_RATE}",
        "-map_metadata", "-1", "-ac", "1", "-c:a", "libopus", "-b:a", "24k",
        "-bitexact", "-fflags", "+bitexact", "-flags:a", "+bitexact",
        str(out),
    ]  # fmt: skip


def run_cmd(cmd: list[str]) -> None:
    """Run one external command (thin wrapper so tests can mock it)."""
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except FileNotFoundError as exc:
        raise SampleError(f"required tool not found: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", "replace").strip()
        raise SampleError(f"{cmd[0]} failed: {detail}") from exc


def audio_duration(path: Path) -> float:
    from mutagen import File as MutagenFile

    audio = MutagenFile(path)
    return float(audio.info.length) if audio is not None else 0.0


def render_call(tts: Synthesizer, turns: Sequence[Turn], out: Path, workdir: Path) -> None:
    gap = workdir / "gap.wav"
    run_cmd(silence_args(gap, TURN_GAP_SECONDS))
    parts: list[Path] = []
    for i, turn in enumerate(turns):
        wav = workdir / f"turn{i:02d}.wav"
        render_turn(tts, VOICES[turn.speaker], turn.text, wav)
        if parts:
            parts.append(gap)
        parts.append(wav)
    list_file = workdir / "list.txt"
    list_file.write_text(concat_list_text(parts), encoding="utf-8")
    run_cmd(concat_encode_args(list_file, out))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generate synthetic sample calls.")
    p.add_argument("--out", type=Path, default=Path(DEFAULT_OUT), help="output directory")
    p.add_argument("--model", type=Path, required=True, help="Kokoro ONNX model file")
    p.add_argument("--voices", type=Path, required=True, help="Kokoro voices file")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser().parse_args(argv)
    out: Path = args.out
    try:
        tts = load_tts(args.model, args.voices)
        scripts = sorted((out / "scripts").glob("*.txt"))
        if not scripts:
            raise SampleError(f"no script files in {out / 'scripts'}")
        out.mkdir(parents=True, exist_ok=True)
        for script in scripts:
            turns = parse_script(script.read_text(encoding="utf-8"))
            target = out / f"{script.stem}.mp3"
            with tempfile.TemporaryDirectory() as tmp:
                render_call(tts, turns, target, Path(tmp))
            logger.info("wrote %s (%.1f s)", target.name, audio_duration(target))
        ogg = out / BAD_OGG_NAME
        run_cmd(ogg_args(ogg))
        logger.info("wrote %s (%.1f s)", ogg.name, audio_duration(ogg))
        (out / TEXT_AS_WAV_NAME).write_text(NOT_AUDIO_TEXT, encoding="utf-8")
        logger.info("wrote %s (text)", TEXT_AS_WAV_NAME)
    except (SampleError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
