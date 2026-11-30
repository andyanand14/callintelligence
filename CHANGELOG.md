# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.0] - 2026-11-29

Milestone M4: LLM summary and QA scoring.

### Added
- `src/utils/llm_factory.py`: `get_llm` for openai, gemini, groq and anthropic, chosen by `LLM_PROVIDER`
  (models, timeouts and limits from env), and one structured-output retry loop: `min(2**attempt, 10)` s
  backoff on retryable errors only, the Pydantic error fed back after invalid output, a fail-fast path
  for auth and 400 errors, and a clear "rate limited" error after repeated 429s, with no provider switch.
- A deterministic `mock` provider with per-sample fixtures, for CI and Docker smoke tests only.
- `src/agents/summarization.py`: `SummaryResult` from the redacted transcript, which goes to the model
  in a delimited block marked as untrusted data; long transcripts are truncated and the truncation is logged.
- `src/agents/qa_scoring.py`: five-dimension QA scores with `MM:SS` justifications and compliance flags.
  The summary goes in as context, and `overall_score` is computed in Python from `DIMENSION_WEIGHTS`
  (the model's value is never used).
- `summarize_and_qa_step`: refuses unredacted or injection-flagged transcripts before any LLM call,
  and writes audit rows with counts only.
- The Analyze tab shows the summary and the QA scorecard.
- `scripts/eval.py` (`make eval`): eval harness v1 with quota pacing; the first real report is in
  `docs/eval.md`.
- `make check-models`: one tiny call per configured provider.
- `scripts/smoke.py --milestone M4`.

### Changed
- Default models: `gemini-3.5-flash-lite`, `openai/gpt-oss-120b` (Groq) and `claude-haiku-5-5`
  (Anthropic); the old Gemini and Llama defaults are retired.

### Fixed
- `make eval` treats a closed stdin or Ctrl-C at the prompt as "no".
- Two log-hygiene tests used short substrings that could match timings; they now match whole values.

## [0.4.0] - 2026-11-28

Milestone M3: transcription and security.

### Added
- `src/database/`: three tables (`call_records`, `audit_log`, `transcription_cache`), a cached engine and
  session, and `session_scope`.
- `src/security/audit.py`: an append-only audit logger whose details are PII-redacted.
- `src/security/injection_detector.py`: 22 named prompt-injection patterns. Detection runs on a normalised copy
  (NFKC, zero-width characters removed, look-alike letters folded, punctuation between words ignored) and
  checks every segment start.
- `src/security/pii_redactor.py`: SSN, card, email and phone redaction in the full text and every segment,
  including spoken and spaced digits, long digit runs, spoken email, and PII split across segments.
- `src/agents/transcription.py`: a Whisper singleton loaded at startup with the graded P5 settings and CUDA/CPU
  device detection; transcript cleaning and per-segment confidence; heuristic Agent/Customer speaker labels; a
  SHA-256 transcript cache that stores redacted text only, is versioned, and drops stale rows; a low-quality
  flag; and the transcribe, injection-check and PII-redaction steps.
- `src/agents/report.py`: `error_step`, which never returns an unredacted transcript.
- `src/services/pipeline.py`: `analyze_call`. The Analyze tab shows the redacted `[MM:SS] Speaker: text`
  transcript and a status panel (cached, low-quality warning, audit actions, timing).
- `scripts/smoke.py --milestone M3`; `make mutation` (mutmut on `src/security`).
- `GRADIO_CACHE_CLEAN_SECONDS`: Gradio's upload cache is cleaned on a timer.

### Security
- PII is redacted before anything is cached, logged or shown.
- The audit log is append-only at the database level: SQLite triggers block UPDATE, DELETE and INSERT OR REPLACE.
- Pipeline steps isolate their own errors; audit and cache writes are best-effort and never fail a redacted call.
- An injection match stops the call before redaction and caching.
- Logs carry class names, counts and pattern names only.

### Changed
- The Docker image runs Whisper offline (`HF_HUB_OFFLINE=1`). The healthcheck timeout is now 10 s.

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
