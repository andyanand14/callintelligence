"""Generate the synthetic sample calls in data/samples (SPEC §14). Local use only.

Reads ``<out>/scripts/<stem>.txt`` (one turn per line, ``Agent: ...`` / ``Customer: ...``),
renders each turn with macOS ``say`` (two voices), joins the turns with short silences
using ffmpeg, and encodes mono MP3. Also writes the two invalid inputs (``bad.ogg``,
``text_as.wav``). CI never runs this; the generated files are committed.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("make_samples")

VOICES: dict[str, str] = {"Agent": "Samantha", "Customer": "Daniel"}
SAMPLE_RATE = 16000
SPEECH_RATE_WPM = 185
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


def say_args(voice: str, rate: int, out: Path, text: str) -> list[str]:
    return [
        "say", "-v", voice, "-r", str(rate),
        "--file-format=WAVE", f"--data-format=LEI16@{SAMPLE_RATE}",
        "-o", str(out), "--", text,
    ]  # fmt: skip


def silence_args(out: Path, seconds: float) -> list[str]:
    return [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-bitexact",
        "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono",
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


def list_voices() -> str:
    try:
        done = subprocess.run(["say", "-v", "?"], check=True, capture_output=True, text=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise SampleError("macOS `say` is required to render samples") from exc
    return done.stdout


def check_voices() -> None:
    names = {line.split()[0] for line in list_voices().splitlines() if line.strip()}
    missing = sorted(set(VOICES.values()) - names)
    if missing:
        raise SampleError(f"missing macOS voice(s): {', '.join(missing)}")


def audio_duration(path: Path) -> float:
    from mutagen import File as MutagenFile

    audio = MutagenFile(path)
    return float(audio.info.length) if audio is not None else 0.0


def render_call(turns: Sequence[Turn], out: Path, workdir: Path) -> None:
    gap = workdir / "gap.wav"
    run_cmd(silence_args(gap, TURN_GAP_SECONDS))
    parts: list[Path] = []
    for i, turn in enumerate(turns):
        wav = workdir / f"turn{i:02d}.wav"
        run_cmd(say_args(VOICES[turn.speaker], SPEECH_RATE_WPM, wav, turn.text))
        if parts:
            parts.append(gap)
        parts.append(wav)
    list_file = workdir / "list.txt"
    list_file.write_text(concat_list_text(parts), encoding="utf-8")
    run_cmd(concat_encode_args(list_file, out))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generate synthetic sample calls.")
    p.add_argument("--out", type=Path, default=Path(DEFAULT_OUT), help="output directory")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser().parse_args(argv)
    out: Path = args.out
    try:
        check_voices()
        scripts = sorted((out / "scripts").glob("*.txt"))
        if not scripts:
            raise SampleError(f"no script files in {out / 'scripts'}")
        out.mkdir(parents=True, exist_ok=True)
        for script in scripts:
            turns = parse_script(script.read_text(encoding="utf-8"))
            target = out / f"{script.stem}.mp3"
            with tempfile.TemporaryDirectory() as tmp:
                render_call(turns, target, Path(tmp))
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
