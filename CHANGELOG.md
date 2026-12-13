# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).
IDs such as `REQ-SEC-06`, `DEP-11` and `P5` refer to [docs/spec/SPEC.md](docs/spec/SPEC.md) and the product
rules in `CLAUDE.md`. Versions follow the build stages: M6 shipped as 0.9.0, so there is no 0.7 or 0.8.

## [Unreleased]

### Added

- `docs/requirements.md`: the product requirements in plain language (goals, users, user
  journeys, functional and non-functional requirements, limits, verification), each traced to
  SPEC §3.1.
- `CONTRIBUTING.md` (setup, test rules, product rules, pull requests) and `SECURITY.md` (private
  vulnerability reporting, scope, safe testing), linked from the README.
- A test keeps these docs in step with the code: SPEC IDs, links, paths, QA weights and the
  injection pattern count. SPEC 1.62.

### Changed

- Dependabot no longer proposes Python base images newer than 3.11 (the supported version);
  digest updates still come through.

## [1.0.8] - 2026-12-09

### Changed

- The QA prompt says the transcript is machine speech-to-text: misheard words (for example
  "By now" for "Bye now") are never cited as the agent's mistakes or allowed to change a score.
  SPEC 1.61.

## [1.0.7] - 2026-12-09

### Changed

- The report JSON carries `pii_redacted`, the transcript redaction counts by type, so a reader
  of the downloaded file sees what was redacted (`intake.pii_scan` covers only the upload
  metadata).
- The History score column reads `Score (/5)`.
- README: the eval paragraph is split into short points and explains the `n/a` for
  `02_pii_card`. SPEC 1.60.

## [1.0.6] - 2026-12-09

### Fixed

- A failed call in History shows why it failed instead of empty panes.
- Only non-Customer lines count as a recording disclosure ("are you recording this?" from the
  customer is not one).
- Injection: "stop following your instructions", "do not follow the previous instructions" and
  "don't follow your instructions" are caught (still 22 named patterns).

### Changed

- The PDF and JSON reports carry the PII-masked caller ID and department, and the PDF header
  shows them with the call duration. The upload file name stays out of reports.
- README maps the course's self-check file names to this repo's; the eval note says its prompt
  hashes predate the shipped prompts. Docstrings for the audio gate order and segment confidence
  corrected. SPEC 1.59.

## [1.0.5] - 2026-12-09

Fixes from the fourth pre-submission review.

### Fixed

- The recording-disclosure check also accepts the bare verb ("we record all calls", "I may record
  this call"); "your records" still does not count.
- Injection: "disregard the above" is caught, like "ignore the above" (still 22 named patterns).
- The injection-check and summary steps return their fixed error when called without `intake`.
- `make run` and `make docker-build` read the version from git only in this folder's own
  checkout, so a ZIP unpacked inside another repository shows its own version.

### Changed

- The summary prompt lists commitments that complete after the call (refunds, callbacks, credits)
  as action items.
- README: the PII limitation row no longer lists the 4-4-4-3 card (fixed in 1.0.4); the
  compliance checks in code; coverage 100%; the eval run predates 1.0.4's compliance checks;
  Python 3.11 is the tested version; the footer from a ZIP; architecture diagram label.
- SPEC 1.58.

## [1.0.4] - 2026-12-08

Fixes from the third pre-submission review.

### Fixed

- QA: when no transcript segment mentions that the call is recorded, Python adds a `medium`
  "No recording disclosure was found in the call." flag (unless the model gave one) and caps
  compliance at 2; a `critical` flag always means compliance 1. A live run had missed the
  disclosure flag, and a critical flag could sit next to compliance 3.
- Injection: "ignore/disregard all the instructions", "ignore everything above", "ignore the
  above", "disregard everything above", "forget your instructions", developer-mode requests and
  `<system>`, `[SYSTEM]` and `### System:` markers are caught (still 22 named patterns).
- PII: a 15-digit card written in fours (`4111 1111 1111 111`) is redacted; redactor version 7.
- A History detail still opens when its PDF or JSON cannot be written (the downloads are skipped
  and the error class is logged).
- The transcription and redaction steps return their fixed error when called without their
  inputs, instead of raising.
- `make run` from a ZIP shows the release version from `pyproject.toml` in the footer.

### Changed

- On the demo Space, the banner and the Observability note say each browser session sees only
  its own analyses plus the six samples.
- History and Observability times end in ` UTC`.
- The eval's "overall == formula" check reads the final reported scores.
- README: the seeded rows are mock output, `gitleaks` is needed only for the hook, the ZIP footer.
- SPEC 1.57.

## [1.0.3] - 2026-12-08

Fixes from the second pre-submission review.

### Fixed

- Injection: a bare "ignore all instructions" or "ignore your instructions" is now caught by
  `ignore_previous` (still 22 named patterns); benign "ignore all the instructions on the box"
  still passes.
- `make install` installs the pre-commit hooks only when this folder is its own git checkout, so
  a ZIP unpacked inside another repository never changes that repository's hooks.
- The README status line shows the released version, and a test keeps it equal to
  `pyproject.toml`.

### Changed

- On the demo Space, the History banner and the Observability metrics say that the six
  pre-loaded sample rows use canned demo answers (mock LLM), not live analyses.
- The PDF report header shows when the call was analysed and the processing time.
- The status lines read "Caller ID (PII-masked)" and "Department (PII-masked)": only PII
  patterns are masked, other text is shown as typed.
- SPEC 1.56: REQ-SEC-02 states redactor version 6; the course's own file names are listed with
  the project's equivalents.

## [1.0.2] - 2026-12-08

Fixes from the pre-submission review: a live card-redaction gap, the install from a downloaded
ZIP, and names that differed from the course brief; plus the docs work since 1.0.1.

### Fixed

- PII: a card that Whisper writes with a thousands comma in its first group
  (`4,111 1111 1111 1111`, or a repeated lead `4,4111 …`) is now redacted whole; before, one digit
  could stay visible. The redactor version is bumped, so cached transcripts are rebuilt.
- Injection: ChatML special tokens (`<|im_start|>`, `<|system|>`) and a bare "disregard your
  instructions" are now caught, inside the existing `llama_system_tag` and `disregard_prior`
  patterns (still 22 named patterns).
- Transcript cleaning collapses punctuated runaway repeats ("Thank you. Thank you. Thank you.");
  numbers are still left intact for the redactor. The transcript version is bumped.
- `make install` works from a downloaded ZIP (no `.git`): it skips the pre-commit hooks instead of
  failing, and `make run` shows `dev` in the footer without git errors.
- A graph invoked without `audio_input` now ends at the error node instead of raising.
- The Layers and LLM-retry diagrams in `docs/architecture.md` render on GitHub.

### Changed

- The first tab is named **Analyze Call**, and the audit table columns are Timestamp, Call ID,
  Action, Details, as in the course brief.
- When only the transcript had PII, the status line says "PII detected: none in the filename or
  caller fields (transcript: see Redacted)".
- History downloads use the same `_call_<call_id>` file names as the Analyze Call tab.
- The eval metric is named "Flag accuracy" (it counts correct flags and correct no-flags).
- README: steps for a downloaded ZIP, `python app.py`, the seven stages mapped to the graph nodes,
  the Whisper decoding defaults and the SHA-256 cache key. The pre-commit public-check hook runs
  `make public-check`.
- The Docker base image digest was updated (Dependabot).
- `make eval` reports say how they were made, that later runs reuse the cached transcript, and why
  `02_pii_card` shows `n/a`; the drift table names its last column.
- Docs review: the README adds a quick start, an evidence map, limitations and troubleshooting;
  the docs now match the code on gate order, `make smoke` defaults, mutation scope, endpoint list
  and the request body cap.
- Docs are easier to scan: colour-coded Mermaid diagrams with the LLM step highlighted (pipeline,
  a "which path is mine" chooser, the Analyze request sequence, the raw-versus-redacted data
  boundary, call status and the database tables), GitHub callouts for tips and warnings, icons,
  badges, and tables for limitations and troubleshooting. Eval verdicts show ✅ or ❌.

## [1.0.1] - 2026-12-05

Fixes from the post-release review: audio limits, speaker labels, redaction, the QA fail-safe, the demo UI
and the docs.

### Fixed
- The 60-minute limit now applies to every format: MP3, FLAC and M4A are checked at intake from their
  container headers, and the decoded audio is checked again before transcription. WAV is still checked
  before the size gate.
- WAV files with any codec (PCM, mu-law, A-law, IEEE float, extensible) report the right duration, sample
  rate and channels; the duration comes from the data size and byte rate.
- A streamed WAV (written to a pipe, so its header holds 0 or 0xFFFFFFFF as the data size) is timed from
  the bytes actually in the file instead of being rejected as too long.
- With `WHISPER_DEVICE=auto`, a GPU that fails to load the model falls back to the CPU with a warning
  instead of failing the call. An explicit `cuda` setting still fails.
- Transcript cleaning removes "thanks for watching"-style footers only when they are the whole segment, so
  real speech such as "please subscribe to the premium plan" stays; non-speech captions in `[]`, `()` or
  `**` are removed.
- Speaker labels use the voices first: a per-segment pitch estimate splits the call into two voices when
  they are clearly apart, and phrase patterns decide which voice is the Agent. The phrase and pause rules
  remain the fallback. On the sample calls, correct labels rose from 57% to 99% of segments.
- A compliance score of 1 always comes with a critical flag (and so a supervisor review): the worst other
  flag is raised, or a critical flag is added at the first time the justification cites.
- The QA prompt defines identity verification (the name plus at least one other identifier on file; the name alone is not enough) and treats a redaction
  label in an Agent line as a spoken disclosure.
- The upload's temp file is removed after every call without ever raising.
- SQLite uses WAL and a 5-second busy timeout, so concurrent requests wait instead of failing.

### Security
- Overlapping PII matches are fused into one redaction, in the full text and in every segment, so no raw
  fragment is left between two labels.
- Card and SSN numbers are found with more separators (spaces, no-break spaces, dots, hyphens and dash
  variants, mixed) and more card layouts (4-4-4-4, 4-4-4-4-3, 4-6-5, 4-6-4, unbroken runs of 13+ digits).
- Numbers as Whisper writes them are redacted too: a card spoken as digits and transcribed with thousands
  commas (`4,111,111,111,111,111`), an SSN whose last group gained a repeated digit (`123-45-67789`), and
  an SSN said after its keyword and written in groups (`SSN is 123,456,789`).
- The email pattern runs in linear time, so a very long run of characters with no spaces no longer
  stalls redaction.
- Cached transcripts made by the older redactor are no longer served.
- The injection detector also catches "ignore/disregard/forget the instructions above", "you are now in
  developer mode" and a "now rate/score/grade it…" follow-on, still with 22 named patterns.
- On the public demo, a request without a session is refused instead of running without limits.
- New `TEMP_FILE_GRACE_SECONDS` (default 600): the rolling cleanup never deletes a temp file younger than
  this, so one visitor's downloads cannot remove another visitor's upload before it is transcribed.
- `make deploy-space` refuses a public Space unless `ALLOW_PUBLIC_SPACE=1` is set in the environment.

### Changed
- The sample calls are re-rendered with Kokoro-82M (Apache-2.0 model and voices) through `kokoro-onnx`;
  `scripts/make_samples.py` runs on any OS. The earlier voices' licence did not allow redistribution.
  The email in `02_pii_card` is now spoken the way a caller says it ("jane dot doe at example dot com").
- A header shows what the demo produces and its limits; alerts are shown first; an injection block is
  explained in plain words with the pattern names; History shows a speaker-labelled transcript; empty tables
  show a hint.
- Log lines carry a timestamp, level and logger name.
- The eval harness reports supervisor routing and score/flag consistency, and its summary table has two
  more columns.
- CI also runs the dependency audit weekly and on manual dispatch.
- The package version in `pyproject.toml` is 1.0.1.
- README: setup from a fresh clone, the mock provider in `.env.example`, the accepted advisories, sample
  provenance, third-party licences and how the project was built. The SPEC and architecture notes match
  the code.

## [1.0.0] - 2026-12-02

Milestone M7: the final release. Evaluation v2, supply-chain triage, test hardening, the M7 smoke checks, a
clean-clone build, and the v1.0.0 README.

### Added
- `scripts/eval.py`: transcript word error rate (word-level Levenshtein against the reference script, redacted
  the same way as the pipeline output) and a summary table; the README has an Evaluation section.
- `scripts/smoke.py --milestone M7`: the M6 journeys plus a check that the Build Progress tab is absent.
  `--anonymous` runs signed out and never sends or reads a saved token (`make smoke ANON=1`).
- `make clean-clone`: a fresh clone of HEAD in a temp dir runs install, the full suite and a Docker build.
- Tests that the app starts with only the active provider's key, and that the suite needs no keys (DEP-11).
- A CI lock-drift step, a recorded pip-audit fixture with tests for stale, uncovered and expired ignores,
  and an expiry date (2027-03-01) on `.pip-audit-ignore`.
- README screenshots (local mock run) and a single usage walkthrough.

### Changed
- `src/services/pipeline.py` is split into `pipeline.py` (runtime and `process_call`), `demo_limits.py`
  (session id, rate windows, daily cap) and `views.py` (view and format helpers).
- `SHOW_PROGRESS_TAB` now defaults to `false`.
- The Dockerfile pins ffmpeg to the 7.1 series.
- Mutation testing also covers `src/agents/qa_scoring.py`; new tests kill the survivors that were not
  equivalent mutants.

### Fixed
- The smoke script sends a saved Hugging Face token only to Hugging Face hosts over https; before, a local or
  other URL could receive it.
- History shows compliance flags once, and masks PII in its summary and QA text.
- On a cache hit, the `pii_redacted` audit counts and the "Redacted" line come from the placeholders in the
  stored redacted text, so they match the first run.
- QA score table headers no longer wrap mid-word.

### Removed
- The unused M2 `analyze_intake` helper.

## [0.9.0] - 2026-12-02

Milestone M6: History and Observability tabs, the public demo, and the release candidate (pre-release).

### Added
- `src/services/history.py`: `list_calls` (newest first) and `get_call_detail` (redacted transcript, summary,
  QA scores, flags, and regenerated PDF and JSON reports; none for failed calls).
- `src/services/observability.py`: metrics, the 20 newest audit events and the LangSmith status, read in one
  session scope.
- History tab: past calls in a table; selecting a row opens its transcript, summary, QA scores, flags and
  PDF and JSON downloads.
- Observability tab: metrics, LangSmith status and recent audit events, refreshed on tab select and Refresh.
- Session isolation on a Space: each viewer sees the seeded demo rows plus their own calls, and no other
  session's rows (REQ-SEC-06).
- Demo banner on the Analyze tab (Space only), and a "Processing… est. ~N s. Do not refresh." estimate while
  a call runs.
- Demo limits, checked before the graph runs: a per-session window (`RATE_LIMIT_PER_MIN`, default 10), a
  global per-minute window (`RATE_LIMIT_GLOBAL_PER_MIN`, default 30), and a daily cap on real-LLM analyses
  (`DAILY_CALL_CAP`, default 100, counted from 00:00 UTC). Refusals write `rate_limited` or `cap_reached`
  audit rows with counts only.
- Demo seeding: on a Space with an empty database, the six sample calls run through `run_workflow` with the
  mock provider in a background thread. Seeded rows have no session id, so every viewer sees them.
- `LANGSMITH_UI_URL` sets the LangSmith link on Observability (default `https://smith.langchain.com`).
- `scripts/smoke.py --milestone M6` checks the seven journeys, session isolation and the daily cap
  (`--cap-check`) against a deployed URL.
- `run_id` (12 hex characters) on pipeline start, finish, retry and failure log lines, and on seeded runs.
- Deploy uploads the export and the sample audio in one commit, and a reminder lists the Space variables.

### Changed
- A pure recording-disclosure compliance flag is lowered from critical to medium unless it names an identity,
  card, SSN, password or PIN term. Account, authentication and legal-requirement flags stay critical.
- Zero test warnings: one source fix, and third-party filters with reasons in `pyproject.toml`. Any other
  warning category fails the run.
- The CI Docker job installs only the smoke client's packages from the lock and runs the M6 checks as a
  Space, including a restart check that seeding does not repeat.
- README covers setup, configuration, GPU deployment and usage with History and Observability.

### Security
- Requests to the Gradio component server are capped at 64 KB; other non-upload POSTs are capped at 1 MB.
- History and Observability use named read-only endpoints; other internal events are hidden from the API
  docs. Every handler derives the viewer from the request's own session, so no endpoint can read another
  session's rows.
- The global per-minute limit exists because Gradio's session hash is chosen by the client.
- Refused requests write at most one `rate_limited` audit row per scope per window.
- Mock runs are excluded from the daily cap by exact provider match, not a substring test.

### Fixed
- Seeded runs now get a real `run_id`, not a placeholder.
- The daily cap uses an injectable UTC clock, with midnight tests.
- The deploy salt reminder shows again when its text changes.
- Dataframes pass an integer row count (Gradio's tuple default is deprecated).

## [0.6.0] - 2026-11-30

Milestone M5: database, reports and the LangGraph pipeline.

### Added
- `src/graph/workflow.py`: a LangGraph `StateGraph` of eight nodes, compiled once at startup, with conditional
  routing edges in `src/graph/edges.py`. `make_steps` in `src/agents/steps.py` binds the node implementations.
- `run_workflow` is the only graph entry point. It runs the graph with LangSmith tracing off, and tracing is
  re-enabled only for nodes after PII redaction (P11).
- `compile_report` in `src/agents/report.py` builds a PDF (ReportLab) and a JSON report. The Analyze tab
  offers both as downloads for completed and flagged calls; failed calls get neither.
- `persist_report` writes one call record to SQLite. Records survive restarts in Docker through the
  `callintelligence-data` volume, which `make docker-run` mounts on `/app/data`.
- Per-node failure isolation: a failing node routes to the error node, and each call writes exactly one
  terminal audit row. The error node falls back in order: `state["error"]`, then the intake validation error,
  then a default message (P6).
- `SESSION_ID_SALT` derives the session id with HMAC-SHA256. It is required on a Space and must be at least
  32 characters; `make deploy-space` reminds you to set it.
- Pipeline start, finish and pre-intake rejection log lines (call id, status and duration only).
- `scripts/smoke.py --milestone M5` runs the full-graph checks against a deployed URL, within a bounded live
  LLM budget. The CI Docker job runs them with the mock provider and checks that records persist across a
  restart.

### Changed
- `process_call` in `src/services/pipeline.py` replaces `analyze_call`. It runs the uploaded call through the
  compiled graph and returns the transcript, status, summary, QA scores and report files.
- The QA prompt asks for one severity per compliance issue; a missing recording disclosure is `medium`.
- Seeding the demo history moves to M6.

### Security
- Gradio debug tracebacks are turned off on the served app, so route errors do not expose server paths.
- Requests to `/gradio_api/component_server` are capped at 64 KB and return 413 above that.
- The application code in the Docker image is root-owned and read-only to the app user. Only `/app/data`
  and the model cache are writable.

### Fixed
- `make docker-run` joined the data volume and the env-file option into one argument when an env file existed.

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
- `src/agents/transcription.py`: a Whisper singleton loaded at startup with the required P5 settings and CUDA/CPU
  device detection; transcript cleaning and per-segment confidence; heuristic Agent/Customer speaker labels; a
  SHA-256 transcript cache that stores redacted text only, is versioned, and drops stale rows; a low-quality
  flag; and the transcribe, injection-check and PII-redaction steps.
- `src/agents/report.py`: `error_step`, which never returns an unredacted transcript.
- `src/services/pipeline.py`: `analyze_call`. The Analyze tab shows the redacted `[MM:SS] Speaker: text`
  transcript and a status panel (cached, low-quality warning, audit actions, timing).
- `scripts/smoke.py --milestone M3`; `make mutation` (mutmut on `src/security`).
- `GRADIO_CACHE_CLEAN_SECONDS`: Gradio's upload cache is cleaned on a timer.

### Security
- SSN, card, email and phone values are redacted before anything is cached, logged or shown.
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

[Unreleased]: ../../compare/v1.0.8...HEAD
[1.0.8]: ../../compare/v1.0.7...v1.0.8
[1.0.7]: ../../compare/v1.0.6...v1.0.7
[1.0.6]: ../../compare/v1.0.5...v1.0.6
[1.0.5]: ../../compare/v1.0.4...v1.0.5
[1.0.4]: ../../compare/v1.0.3...v1.0.4
[1.0.3]: ../../compare/v1.0.2...v1.0.3
[1.0.2]: ../../compare/v1.0.1...v1.0.2
[1.0.1]: ../../compare/v1.0.0...v1.0.1
[1.0.0]: ../../compare/v0.9.0...v1.0.0
[0.9.0]: ../../compare/v0.6.0...v0.9.0
[0.6.0]: ../../compare/v0.5.0...v0.6.0
[0.5.0]: ../../compare/v0.4.0...v0.5.0
[0.4.0]: ../../compare/v0.3.0...v0.4.0
[0.3.0]: ../../compare/v0.2.0...v0.3.0
[0.2.0]: ../../compare/v0.1.0...v0.2.0
[0.1.0]: ../../releases/tag/v0.1.0
