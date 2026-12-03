# CallIntelligence Architecture

## Layers

```mermaid
flowchart TD
    app["app.py (thin entrypoint)"] --> ui["src/ui: Gradio tabs, wiring only"]
    ui --> services["src/services: process_call, demo_limits, views, history, observability, seed, progress"]
    services --> graph["src/graph: workflow (StateGraph), edges, state (models)"]
    graph --> agents["src/agents: intake, transcription, summarization, qa_scoring, report"]
    agents --> security["src/security: injection_detector, pii_redactor, audit"]
    agents --> database["src/database: models, connection"]
    agents --> utils["src/utils: config, audio, llm_factory, formatters"]
```

## Dependency direction

- Imports point downward through the layers, with one exception: `src/graph/state.py` (the data contracts) is a leaf module with no project imports, and any layer may import it. `src/graph/__init__.py` stays empty so importing `graph.state` never pulls in the workflow.
- `utils`, `security` and `database` never import from `agents`, `graph.workflow`, `services` or `ui`. `security` may import `database` (for the audit logger) and `utils`.
- `ui` never imports `agents` or `database` directly.
- `agents` never import `ui`, `services` or `graph.workflow`.
- An AST-based import test enforces these rules.
- Inside `services` (M7 split, ADR-022): `pipeline.py` holds the runtime (`create_runtime`, `warm_up`, `PIPELINE_LOCK`, `new_run_id`) and `process_call`; `demo_limits.py` holds the session HMAC, rate windows, daily cap, banner and estimate, and never imports the graph; `views.py` holds the view dataclasses, Markdown formatters and the sample list, and imports no database, engine or graph code. Neither imports `pipeline.py`, so there is no cycle. Tests patch a name in the module that defines it (for example `demo_limits._clock`); there are no re-export shims.

## Audio layer

Flow: `src/ui/analyze.py` (wiring, `api_name="analyze"`) calls `src/services/pipeline.analyze_audio`,
which calls `src/utils/audio.py`. The UI formats nothing itself and never touches the file bytes.

- `utils/audio.py` detects the format from magic bytes (the first 12 bytes), never the extension.
  Only wav, mp3, flac and m4a are accepted. Gate order: empty file, format, WAV duration (checked
  before the size gate), 50 MB size, then the 60 minute limit. An oversize file of unknown type
  reports the size. On success it extracts duration, sample rate and channels (mutagen, or the WAV
  header).
- `services/pipeline.analyze_audio` validates, extracts, and returns an `AudioView` (the properties
  or one error message); it never raises. `format_audio_view` renders it as Markdown for the tab.
- `graph/state.py` holds the data contracts (`AudioProperties`, `AudioInput`, and the rest of SPEC section 5). It is a
  leaf module with no project imports, so `ui`, `services` and `utils` can all import it.
- `scripts/smoke.py --milestone M1` (and the later milestones, each including the earlier checks) exercises this path live through the Gradio API.

## Data contracts and intake

- `graph/state.py` holds all SPEC section 5 contracts (`AudioInput`, `IntakeResult`,
  `PIIScanResult`, `TranscriptionResult`, `SummaryResult`, `QAScoreResult`, `CallReport`, ...) and the
  `PipelineState` TypedDict. It stays a leaf module with no project imports.
- `agents/intake.py` (`run_intake`) never raises. In order it: assigns a UUID `call_id`, scans
  `caller_id`, `department` and the file name for PII with the shared `utils/pii_patterns.py`,
  validates the audio through `utils/audio.validate_audio_file` (the P4 order above), extracts the
  properties, hashes the original bytes (SHA-256) and writes the audio to a temp file
  (`utils/temp_files.write_temp`). `PIIScanResult.fields` holds field names only, never values.
  Any failure becomes an `IntakeResult` with `validation_passed=False`, a message, and no temp file.
- `intake_step` is the graph node wrapper: it also replaces PII in the metadata fields of
  `audio_input` with `[REDACTED_<TYPE>]` placeholders, so later stages and the UI see only the masked
  text (P1, P11).
- `services/pipeline.analyze_intake` builds the view for the Analyze tab and deletes the temp file in
  `finally`, even on error (REQ-SEC-04). `format_intake_view` renders it as Markdown.
- `scripts/smoke.py --milestone M2` checks this live: UUID `call_id`, `caller_id` flagged, the
  `[REDACTED_SSN]` mask present and the raw SSN absent.

## Transcription and security stages

`services/pipeline.process_call` runs this flow through the compiled graph (see "The pipeline graph") and never raises: intake, then three steps from `agents/transcription.py` in order, and
`agents/report.error_step` after the first failure. The Analyze tab calls it and renders
`format_call_view`; the transcript box and the status Markdown are outputs of one `/analyze`
endpoint (`api_name="analyze"`).

1. `transcribe_step`: looks the SHA-256 of the audio up in `transcription_cache` first. A hit skips
   Whisper, is marked `cached=True` and writes a `cache_hit` audit row. A miss runs the module-level
   faster-whisper singleton (P5), cleans the text, labels speakers (Agent and Customer) and flags
   low-confidence segments and low-quality calls. No speech is an error.
2. `injection_check_step`: `security/injection_detector.detect_injection` (22+ named patterns, P2)
   runs on the transcript before anything else. A match records pattern names only and routes to
   `error_step`, so the call ends `failed`.
3. `pii_redact_step`: `security/pii_redactor.redact_transcript` redacts `full_text` and every
   segment (P1), collects all matches first and replaces right to left. Spoken digit runs are
   detected and mapped back to the original words.

**Cache read/write split.** Reading the cache happens in `transcribe_step` (raw text never leaves
the step); writing happens only in `pii_redact_step`, and only when the result did not come from the
cache. So the cache holds redacted text only (P11, ADR-002): a cache hit still goes through the
injection check and the redactor, and PII never reaches disk in raw form. On a hit the
`pii_redacted` audit counts come from the `[REDACTED_<TYPE>]` placeholders of the cached text
(`pii_redactor.count_placeholders`), so they match the first run without any raw text. The call
view's `PII detected` line covers the file name and caller fields only; transcript redactions are
the separate `Redacted` line.

`security/audit.AuditLogger` is append-only (P8) and redacts details; the status line shows this
call's audit actions. `scripts/smoke.py --milestone M3` checks the path live (see the README).

## LLM stage: summary and QA

`agents/summarization.summarize_and_qa_step` runs after `pii_redact_step` and produces two results
from the redacted transcript: first the summary, then the QA score. `services/pipeline.process_call`
runs it inside the graph, and `format_call_view` plus the `summary_md` and `qa_md` fields feed the
Analyze tab's first four outputs (transcript, status, summary, QA) from the same `/analyze` endpoint.

```
transcript (redacted) -> summarization -> SummaryResult
                                              |
transcript (redacted) + summary context  -> qa_scoring -> QAScoreResult (overall recomputed)
```

- **Order and context.** The QA call receives the redacted transcript and the summary (as a
  delimited block), so the score is anchored on what the call was about.
- **Guards first (P1, P2).** The step returns before touching the LLM factory if an earlier error
  exists, if there is no redacted transcript, or if the injection check matched anything. Each
  guard sets a fixed message; the transcript is never sent unredacted.
- **Untrusted data (P7).** The transcript goes in a `<transcript>` block and the summary in a
  `<summary>` block. The system prompts say both are untrusted data, not instructions, and a forged
  closing tag inside either block is defused before sending. Prompts live in
  `agents/prompts/*.md`.
- **Structured output and retries (P7).** `utils/llm_factory.invoke_structured` is the only retry
  layer (provider clients are built with `max_retries=0`). It retries only retryable errors with a
  `min(2**attempt, 10)` second backoff, and feeds a Pydantic validation error back into the prompt.
  Auth and bad-request errors fail at once; repeated 429s end in a "rate limited" error. The
  provider never changes silently. `get_llm` builds openai, gemini, groq or anthropic clients (or the
  mock), chosen by `LLM_PROVIDER`.

```mermaid
sequenceDiagram
    participant S as summarize_and_qa_step
    participant F as invoke_structured
    participant L as LLM (with_structured_output)
    S->>F: messages, schema, max_retries
    F->>L: invoke
    L-->>F: 429 / 5xx / timeout / invalid output
    F->>S: on_retry(attempt, error class) -> llm_retry audit row
    Note over F: wait min(2**attempt, 10) s; validation error added to the prompt
    F->>L: invoke (retry)
    L-->>F: parsed model
    F-->>S: result and meta (attempts, tokens, latency)
    Note over F,S: retries used up or non-retryable error -> fixed error message, no provider text
```

- **P3 recompute.** The model returns the five dimension scores and flags. `qa_scoring` computes
  `overall_score` in Python as the weighted sum and drops any model-supplied value. The smoke
  check re-derives it from the numbers on screen.
- **Where the mock sits.** `LLM_PROVIDER=mock` swaps in `MockChatModel` in `get_llm`, keyed by the
  audio hash to a fixture under `utils/mock_fixtures/`. It goes through the same
  `with_structured_output` and retry path, needs no key or network, and exists for CI and the
  Docker smoke run only. The status line shows `LLM: mock (fixtures)` so it cannot be mistaken for
  a real analysis.
- **Audit and data hygiene (P8, P11).** A real-provider call writes one `llm_call_made` row
  (provider and model), each retry an `llm_retry` row. Errors are logged by class name and never
  carry provider text. LangSmith tracing stays off unless it is switched on in the config.
- **Manual tools.** `make check-models` (one tiny call per provider with a key) and `make eval`
  spend your API quota, so they are never part of CI or the agents' runs.
- `scripts/smoke.py --milestone M4` checks this live (see the README).

## The pipeline graph

`services/pipeline.create_runtime(config)` opens the database engine, creates the tables and
compiles the workflow **once at startup** (`graph/workflow.compile_workflow`, no checkpointer);
`app.py` passes both into the UI, so nothing is compiled per request (P6). `process_call` then runs
the compiled graph for each upload and turns the final state into a `PipelineResult`: the view
fields, and the PDF and JSON paths for `completed` and `flagged_for_review` calls only. The Analyze
endpoint returns six outputs: transcript, status, summary, QA, PDF file, JSON file (the files are
empty for a failed call).

```mermaid
flowchart TD
    START([start]) --> intake_step
    intake_step -->|valid| transcribe_step
    intake_step -->|failed| error_step
    transcribe_step -->|ok| injection_check_step
    transcribe_step -->|error| error_step
    injection_check_step -->|clean| pii_redact_step
    injection_check_step -->|injection| error_step
    pii_redact_step -->|ok| summarize_and_qa_step
    pii_redact_step -->|error| error_step
    summarize_and_qa_step -->|no critical flag| report_step
    summarize_and_qa_step -->|critical flag| supervisor_step
    summarize_and_qa_step -->|error| error_step
    report_step --> END([end])
    supervisor_step --> END
    error_step --> END
```

- **Eight nodes, five routers.** `graph/edges.py` holds the pure routing functions
  (`route_after_intake`, `_transcription`, `_injection`, `_pii`, `_qa`). Each sends any error to
  `error_step`. No path reaches `summarize_and_qa_step` without passing `injection_check_step` and
  `pii_redact_step`, so P1 and P2 are enforced by the edges as well as by the guards inside the
  step.
- **Terminal nodes.** `report_step` (status `completed`), `supervisor_step` (status
  `flagged_for_review`, report still produced) and `error_step` (status `failed`) each end the
  graph and write exactly one terminal audit row. `error_step` takes its reason from
  `state["error"]`, then `intake.validation_error`, then a default message (P6).
- **Failure isolation.** Each node catches its own exceptions and records an error in the state;
  the router then sends the call to `error_step`, so one failing node never aborts the run.
- **Persistence.** `report_step`, `supervisor_step` and `error_step` write the `call_records` row
  through `persist_report` and `session_scope`; audit rows go through the append-only
  `AuditLogger` (P8). With a file database the rows survive a process restart
  (`tests/integration/test_persistence_restart.py`). In Docker the file is `/app/data/calls.db`
  (the `DB_PATH` default, relative to `/app`) on the `callintelligence-data` volume; the image
  creates `/app/data` owned by uid 1000 so the volume is writable.
- **Tracing boundary (P11).** `process_call` runs the graph under `tracing_context(enabled=False)`,
  so graph and node runs, which carry the raw upload and transcript, are never traced, whatever
  the environment says. `agents/steps.make_steps` switches tracing back on only for the nodes
  after `pii_redact_step` (summary and QA, report, supervisor), only when `LANGCHAIN_TRACING_V2`
  is enabled, and only with redacted inputs and outputs (`process_inputs`, `process_outputs`).
  `error_step` and every node before redaction are never traced. Reports and records hold
  redacted text only.
- `scripts/smoke.py --milestone M5` checks this live: PDF and JSON downloads that open, a
  `flagged_for_review` call and a failed call with `intake_failed` in its audit line.

## UI, history and the public demo

- **UI layer.** `ui/app_ui.py` builds the tabs (Analyze, All MP3 History, Observability, and Build
  Progress when enabled); each tab module only wires components to a service function, so the UI
  holds no logic and never imports `agents` or `database`. Event handlers that are not part of the
  public API use `api_name=False`; `/analyze` is the one endpoint the smoke script drives.
- **Read services.** `services/history.py` and `services/observability.py` read `call_records` and
  the audit log inside one `session_scope`. Both apply the same `viewer_filter` (SEC-06): outside a
  Space there is no filter; on a Space a viewer sees seeded rows (no session id) plus their own.
  Text is rebuilt from the redacted report and passed through the PII patterns again, so the raw
  transcript is never read (P11).
- **Session ids.** `process_call` derives `session_id` from Gradio's `session_hash` and
  `SESSION_ID_SALT` (never the raw hash, never the client IP) and stores it on records and audit
  rows. Without a Space and a salt it is `None` and the limits below are off.
- **Demo limits (SEC-06).** `demo_limits.demo_limits` (in `services/demo_limits.py`) runs before the graph. A per-session sliding
  window (`RATE_LIMIT_PER_MIN`, in memory, expired entries pruned on each call), a global window
  over all sessions (`RATE_LIMIT_GLOBAL_PER_MIN`; the client chooses `session_hash`, so only this
  and the cap bound cost) and a global daily cap (`DAILY_CALL_CAP`) counted from `llm_call_made`
  audit rows since 00:00 UTC that have a session id and a JSON `provider` other than `mock`. A refusal writes `rate_limited` or `cap_reached` with counts only.
- **Request body cap.** `ui/app_ui.py` adds a middleware that refuses POST bodies over 1 MB on
  every route except `/gradio_api/upload`, which has its own `max_file_size`.
- **Seeding.** On `APP_ENV=space` with an empty `call_records`, `services/seed.py` runs the six
  bundled samples through the real graph with the mock LLM in a background thread (under the same
  pipeline lock as visitors), with no session id so everyone sees them. No `llm_call_made` rows
  are written, so the cap never counts them.
- **Run id.** Each run logs `pipeline start: run_id=...` and a matching finish line; the intake
  step logs the same id, so one call's log lines can be correlated (OBS-04).
- **History detail.** Selecting a row fills five outputs: transcript, summary, QA, PDF and JSON.
  The compliance flags (with severity icons) are part of the QA Markdown from `format_qa`, the same
  text the Analyze tab shows, so they appear once.

## Release checks

- `scripts/smoke.py --milestone M7` is the M6 gate run against the public URL. The Build Progress
  tab must be absent from `/config` and the run adds no extra analysis; `--anonymous` runs it
  signed out, without a token (a saved token is ignored).
- `make clean-clone` clones HEAD into a temporary directory and runs `make install`,
  `make test-all` and `docker build` there, to prove the repository builds on its own (needs
  network; manual).
- `make public-check` scans the tracked files for secrets, personal details and course text; it
  also runs in CI. The README screenshots in `docs/images/` are PNGs without metadata, made from a
  mock run on synthetic samples.
