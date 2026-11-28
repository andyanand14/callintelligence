# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-11-28

Milestone M2: data models and the intake agent.

### Added
- `src/graph/state.py`: all fourteen pipeline data contracts (Pydantic v2) with field constraints, and the
  `PipelineState` TypedDict. The module stays a leaf with no project imports.
- `src/agents/intake.py`: the intake agent. It assigns a UUID `call_id`, validates the audio (WAV duration before
  size), hashes the original bytes, writes a temp file with the right suffix, and scans caller ID, department and
  the uploaded filename for PII. It never raises; failures come back as a result with a safe message.
- `src/utils/pii_patterns.py`: one shared table of SSN, card, email and phone patterns, plus helpers that collect
  every match first and replace right to left. The M3 transcript redactor reuses them.
- `src/utils/temp_files.py`: private temp files (mode 0600) and rolling cleanup with a configurable cap
  (`TEMP_FILE_MAX`).
- Analyze tab: optional Caller ID and Department boxes; the result shows the call ID, validation, properties and
  which fields held PII, with masked values only.
- `scripts/smoke.py --milestone M2`: checks the call ID, the PII flag and the mask, and that the raw value never
  comes back.

### Security
- Caller metadata and filenames are masked (`[REDACTED_<TYPE>]`) before they reach the UI or any later stage; logs
  carry the call ID and field names only.
- The uploaded-audio temp file is deleted in a `finally` block, and the app temp directory is trimmed to the cap
  after every call.

## [0.2.0] - 2026-11-27

Milestone M1: config and audio layer.

### Added
- `src/utils/config.py`: one frozen `Config` loaded from environment variables for every documented setting;
  invalid values fail fast with an error naming the variable (never its value). `.env.example` documents every
  variable.
- `src/utils/audio.py`: format detection from the first 12 bytes (WAV, MP3, FLAC, M4A; never the file extension),
  validation (empty, 60-minute WAV limit read from the header before the 50 MB size limit, unsupported formats),
  and duration / sample rate / channels via `wave` and mutagen without decoding.
- `src/graph/state.py`: the first data contracts, `AudioInput` and `AudioProperties`.
- Analyze tab: upload, record, or pick a sample; shows format and properties or a clear error, never a traceback.
  `/analyze` API endpoint.
- `scripts/smoke.py --milestone M1`: uploads sample calls through the API on a local, Docker or Space URL.

### Security
- Gradio enforces the upload size limit from config, hides raw errors, and bounds the request queue.
- Uploads are size-checked with `stat()` and read with a bounded length.
- Error messages and logs never contain the uploaded filename or file bytes; tests run with Gradio analytics off.

## [0.1.0] - 2026-11-26

Milestone M0: foundation, live hello world, walking skeleton.

### Added
- Project skeleton: `src/` layers (ui, services, utils), Makefile with every target, hash-pinned `requirements.lock`.
- Hello-world Gradio app with a version + commit footer, then a tab shell (Analyze, History, Observability) and a
  Build Progress tab; `app.py` is a thin entrypoint.
- Deploy to a private Hugging Face Space and a live smoke check (`scripts/smoke.py`).
- Local gates: pre-commit (ruff, gitleaks, public-check), pytest guards (no network, patched sleep, per-test DB,
  random order), `scripts/public_check.py`.
- CI on GitHub Actions: lint, tests with coverage ≥ 90%, pip-audit, Docker build and smoke, gitleaks; Dependabot.
- Production Dockerfile: `python:3.11-slim` pinned by digest, ffmpeg, non-root user, Whisper `tiny` baked in.
- Synthetic two-voice sample calls and invalid inputs (`scripts/make_samples.py`, `data/samples/`).
- Layer import rules test, MIT licence, README with make targets and layout.

### Security
- `pip install --require-hashes` for the runtime lock; the deploy scans the copied progress file before shipping.
- Known, unreachable upstream CVEs are listed in `.pip-audit-ignore` and reviewed at every milestone.
