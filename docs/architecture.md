# CallIntelligence Architecture

How CallIntelligence is built: the layers, where raw data may live, the LLM stage, the pipeline
graph, call status and the saved data. The diagrams give the overview; the bullets are reference.

Rule numbers (P1–P11) are the product rules listed in [CLAUDE.md](../CLAUDE.md); `REQ-*` IDs are the requirements in
[docs/spec/SPEC.md](spec/SPEC.md) §3.1. Milestone IDs (M0–M7) name the build stages in SPEC §15, and
`scripts/smoke.py --milestone M<n>` runs that stage's live checks plus every earlier one. Decision
records (ADR-*) are kept private; the decisions they record are summarised here and in the SPEC.

| 🧱 [Layers](#layers) | 🧩 [Dependency direction](#dependency-direction) | 🎧 [Audio layer](#audio-layer) | 📥 [Data contracts and intake](#data-contracts-and-intake) |
|---|---|---|---|
| 🛡️ [Transcription and security](#transcription-and-security-stages) | 🔐 [Where raw data may live](#where-raw-data-may-live) | 🤖 [LLM stage](#llm-stage-summary-and-qa) | 🧭 [Pipeline graph](#the-pipeline-graph) |
| 🚦 [Call status](#call-status) | 🗄️ [Saved data](#saved-data) | 🖥️ [UI and demo](#ui-history-and-the-public-demo) | ✅ [Release checks](#release-checks) |

The coloured diagrams use these colours:

| Colour | Meaning |
|---|---|
| 🟦 Blue | Processing and app code |
| 🟥 Red | Security: the injection check and PII redaction gates, and the `src/security` package |
| 🟪 Purple, thick border | **An LLM call**: the only step that sends data to an external AI provider (Whisper speech-to-text runs locally) |
| 🟨 Amber | Plain Python decisions, no AI |
| 🟧 Orange | Supervisor review |
| 🩷 Pink, dashed | Raw, unredacted data |
| 🟩 Green | Stored or returned outputs |
| ⬜ Grey, dashed | Errors |

## Layers

The five layers are `ui`, `services`, `graph`, `agents` and `database`; `security` and `utils` are
supporting packages that the layers above them use. Arrows point from the importer to what it
imports.

```mermaid
flowchart TD
    app_layer["app.py (thin entrypoint)"]
    ui_layer["src/ui: Gradio tabs, wiring only"]
    services_layer["src/services: process_call, demo_limits, views, history, observability, seed, progress"]
    graph_layer["src/graph: workflow (StateGraph), edges, state (models)"]
    agents_layer["src/agents: intake, transcription, report,<br/>summarization + qa_scoring (build the LLM requests)"]
    security_layer["src/security: injection_detector, pii_redactor, audit"]
    database_layer["src/database: models, connection"]
    utils_layer["src/utils: config, audio, llm_factory, formatters"]

    app_layer --> ui_layer
    app_layer --> services_layer
    app_layer --> utils_layer
    ui_layer --> services_layer
    services_layer --> graph_layer
    services_layer --> agents_layer
    services_layer --> security_layer
    services_layer --> database_layer
    graph_layer --> agents_layer
    agents_layer --> security_layer
    agents_layer --> database_layer
    agents_layer --> utils_layer
    security_layer --> database_layer
    security_layer --> utils_layer
    services_layer --> utils_layer
    graph_layer --> utils_layer
    ui_layer --> utils_layer

    llm_ext["🤖 External LLM provider"]
    utils_layer -. "llm_factory.invoke_structured" .-> llm_ext

    class app_layer,ui_layer,services_layer,graph_layer,agents_layer,utils_layer proc
    class llm_ext llm
    class security_layer sec
    class database_layer out

    classDef proc fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef sec fill:#FEE2E2,stroke:#DC2626,color:#7F1D1D,stroke-width:2px
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#4C1D95,stroke-width:4px
    classDef code fill:#FEF3C7,stroke:#D97706,color:#78350F
    classDef out fill:#DCFCE7,stroke:#16A34A,color:#14532D
    classDef warn fill:#FFEDD5,stroke:#EA580C,color:#7C2D12
    classDef err fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:5 3
```

The dotted arrow is not an import: it is the one call that leaves the app. The summary and QA
agents build the requests, and `utils/llm_factory.invoke_structured` sends them (with retries).

## Dependency direction

- Imports point downward through the layers. `services` sits above both `graph` and the lower
  layers: besides running the graph, it reads `database` (history, observability, the demo cap),
  uses `security` (audit rows, placeholder counts) and calls `agents` helpers directly (the
  report builders, `error_step`, the Whisper preload).
- One exception to the downward rule: `src/graph/state.py` (the data contracts) is a leaf module
  with no project imports, and any layer may import it. `src/graph/__init__.py` stays empty so
  importing `graph.state` never pulls in the workflow.
- `utils`, `security` and `database` never import from `agents`, `graph.workflow`, `services` or `ui`.
- `security` may import `database` (for the audit logger) and `utils`.
- `ui` never imports `agents` or `database` directly.
- `agents` never import `ui`, `services` or `graph.workflow`.
- An AST-based import test (`tests/unit/test_import_rules.py`) enforces these rules.
- Inside `services`:
  - `pipeline.py` holds the runtime (`create_runtime`, `warm_up`, `PIPELINE_LOCK`, `new_run_id`)
    and `process_call`.
  - `demo_limits.py` holds the session HMAC, rate windows, daily cap, banner and estimate, and
    never imports the graph.
  - `views.py` holds the view dataclasses, Markdown formatters and the sample list, and imports no
    database, engine or graph code.
  - Neither `demo_limits.py` nor `views.py` imports `pipeline.py`, so there is no cycle. Tests
    patch a name in the module that defines it (for example `demo_limits._clock`); there are no
    re-export shims.

## Audio layer

Flow: the `/analyze` endpoint in `src/ui/analyze.py` calls `services/pipeline.process_call`, which
first refuses a missing, unreadable or oversize file (`_precheck`: a `stat` size check before any
bytes are read, so an oversize WAV reports its size, not its duration; Gradio's `max_file_size`
usually stops it at upload). Such a file never reaches the graph and leaves no record or audit
row. Otherwise the intake step validates the bytes through `src/utils/audio.py`. Before the run,
`pipeline.processing_message` calls `analyze_audio` (same validator) for the time estimate. The UI
formats nothing itself and never touches the file bytes.

- `utils/audio.py` detects the format from magic bytes (the first 12 bytes), never the extension.
  Only wav, mp3, flac and m4a are accepted. Gate order: empty file, format, WAV duration (read from
  the RIFF header, checked before the size gate), then the 50 MB size. This order applies inside `validate_audio_file`, so to every file under the
  size cap; a larger file is refused earlier, by the precheck. An oversize file of unknown
  type reports the size. On success it extracts duration, sample rate and channels: for WAV from
  the RIFF `fmt ` and `data` chunks for any codec (PCM, mu-law, A-law, IEEE float, extensible;
  duration = data size ÷ byte rate), for the others with mutagen.
- The 60 minute limit holds for every format, at three points: the WAV header before the size
  gate, the MP3/FLAC/M4A container headers at intake, and the decoded length just before
  Whisper runs (`AudioTooLongError`, same message).
- `services/pipeline.analyze_audio` validates, extracts, and returns an `AudioView` (the properties
  or one error message); it never raises. The Analyze Call tab uses it for the "est. ~N s" message
  shown while a call runs.
- `scripts/smoke.py --milestone M1` (and every later milestone, each including the earlier checks)
  exercises this path live through the Gradio API.

## Data contracts and intake

- `graph/state.py` holds all SPEC section 5 contracts (`AudioInput`, `IntakeResult`,
  `PIIScanResult`, `TranscriptionResult`, `SummaryResult`, `QAScoreResult`, `CallReport`, ...) and the
  `PipelineState` TypedDict. The graph has no
  reducers (last write wins): `intake_step` returns a partial update, and every other node returns
  a full copy of the state (`{**state, ...}`), which is what lets `error_step` strip the transcript.
- `agents/intake.py` (`run_intake`) never raises. In order it: assigns a UUID `call_id`, scans
  `caller_id`, `department` and the file name for PII with the shared `utils/pii_patterns.py`,
  validates the audio through `utils/audio.validate_audio_file` (the P4 order above), extracts the
  properties, hashes the original bytes (SHA-256) and writes the audio to a temp file
  (`utils/temp_files.write_temp`). `PIIScanResult.fields` holds field names only, never values.
  Any failure becomes an `IntakeResult` with `validation_passed=False`, a message, and no temp file.
- `intake_step` is the graph node wrapper: it also replaces PII in the metadata fields of
  `audio_input` with `[REDACTED_<TYPE>]` placeholders, so later stages and the UI see only the masked
  text (P1, P11).
- `services/pipeline.process_call` turns the intake part of the final state into the Analyze Call tab's
  call ID, audio properties and masked metadata through `_build_intake_view`, and deletes the
  upload's temp file in `finally`, even on error (REQ-SEC-04). That delete never raises and logs
  the exception class only.
- `scripts/smoke.py --milestone M2` checks this live: UUID `call_id`, `caller_id` flagged, the
  `[REDACTED_SSN]` mask present and the raw SSN absent.

## Transcription and security stages

`services/pipeline.process_call` runs this flow through the compiled graph (see [The pipeline graph](#the-pipeline-graph)) and never raises: intake, then three steps from `agents/transcription.py` in order, and
`agents/report.error_step` after the first failure. The Analyze Call tab calls it and renders
`format_call_view`; the transcript box and the status Markdown are outputs of one `/analyze`
endpoint (`api_name="analyze"`).

1. `transcribe_step`: looks the SHA-256 of the audio up in `transcription_cache` first. A hit skips
   Whisper, is marked `cached=True` and writes a `cache_hit` audit row. A miss runs the module-level
   faster-whisper singleton (P5), cleans the text, labels speakers (Agent and Customer) and flags
   low-confidence segments and low-quality calls. No speech is an error. In `auto` device mode a
   failed CUDA load falls back to CPU `int8` with a warning; an explicit `cuda` setting still
   fails. Cleaning removes footer phrases ("thanks for watching", "please subscribe") only when
   they are the whole segment, non-speech captions in `[]`, `()` or `**` (including
   `[BLANK_AUDIO]`) and runs of four or more dots, and collapses a 1–4 word phrase repeated three
   or more times in a row to one. Each segment's confidence is
   `round(0.7 × clamp(1 + avg_logprob) + 0.3 × clamp(1 − no_speech_prob), 4)`; a segment below
   `CONFIDENCE_THRESHOLD` (default 0.6) is marked `[LOW CONF]`.
2. `injection_check_step`: `security/injection_detector.detect_injection` (22 named patterns, P2)
   runs on the transcript before anything else. A match records pattern names only and routes to
   `error_step`, so the call ends `failed`.
3. `pii_redact_step`: `security/pii_redactor.redact_transcript` redacts `full_text` and every
   segment (P1), collects all matches first, fuses overlapping matches into one span and replaces
   right to left. Spoken digit runs are detected and mapped back to the original words.

### Where raw data may live

Raw (unredacted) data exists only on the left, along with the caller ID, department and file name
until intake masks them. Transcript text reaches the LLM, the database, the
reports and traces only after both red gates. Steps before redaction write only IDs, counts, field
names and pattern names to the logs and the audit log, and a blocked call stores a `failed`
record with no transcript (P1, P2, P11).

```mermaid
flowchart LR
    subgraph rawzone["⚠️ Raw zone: unredacted"]
        audio["🎧 Uploaded audio<br/>Gradio cache (up to ~2 h)<br/>+ 0600 temp copy, deleted after the call"]:::raw
        rawtext["📝 Raw transcript<br/>in memory only"]:::raw
    end
    subgraph gates["🛡️ Gates"]
        inj{"Injection check"}:::sec
        red["PII redaction<br/>full text + every segment"]:::sec
    end
    subgraph safezone["Redacted zone: SSN, card, email, phone masked"]
        llm["🤖 LLM provider"]:::llm
        db[("🗄️ SQLite records<br/>+ transcription cache")]:::out
        files["📄 PDF / JSON reports"]:::out
        logs["📜 Logs + audit log<br/>counts and names only"]:::out
        traces["🔭 LangSmith traces (opt-in)<br/>redacted text"]:::out
    end
    blocked["⛔ Error node<br/>transcript withheld"]:::err

    audio --> rawtext --> inj
    inj -- clean --> red
    inj -- match --> blocked
    blocked -- "failed record + pattern names, no transcript" --> db
    red --> llm
    red --> db
    red --> files
    red --> logs
    red --> traces
    rawzone -. "IDs, counts, field and pattern names" .-> logs

    style rawzone fill:#FFF1F2,stroke:#BE123C,color:#881337
    style gates fill:#FEF2F2,stroke:#DC2626,color:#7F1D1D
    style safezone fill:#F0FDF4,stroke:#16A34A,color:#14532D

    classDef raw fill:#FFE4E6,stroke:#BE123C,color:#881337,stroke-dasharray:4 2
    classDef proc fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef sec fill:#FEE2E2,stroke:#DC2626,color:#7F1D1D,stroke-width:2px
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#4C1D95,stroke-width:4px
    classDef code fill:#FEF3C7,stroke:#D97706,color:#78350F
    classDef out fill:#DCFCE7,stroke:#16A34A,color:#14532D
    classDef warn fill:#FFEDD5,stroke:#EA580C,color:#7C2D12
    classDef err fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:5 3
```

**Speaker labels (diarization).** `SpeakerDiarizer` in `agents/transcription.py` uses the voice
first. `utils/audio.median_pitch` estimates each segment's median pitch (autocorrelation on 40 ms
frames, 70–400 Hz). The log pitches are split into two groups; when there are at least four
pitched segments, at least two per group, and the group means differ by at least 25%
(`PITCH_RATIO_MIN`), each pitched segment takes its group's label. Content-pattern votes ("thank
you for calling" for the Agent, "I'm calling about…" for the Customer) decide which group is the Agent; on
a tie the first pitched segment's group is the Agent unless it matches a customer pattern.
Segments without a pitch, and calls without two clear voices, fall back to the text rules in
priority order: content pattern, a gap over 1.2 s, a previous segment ending in "?", a short
affirmation after a long segment, else the same speaker.

**Decoding cost.** On a cache miss the audio is decoded three times: a streaming frame count for
the 60-minute check (flat memory, stops at the limit), Whisper's own 16 kHz decode, and one more
16 kHz decode for the pitch estimate. The pitch array is the same size as Whisper's (about 230 MB
for a 60-minute call) and is released before the labels are written. Sharing one decode between
Whisper and the pitch step would halve that; it is left as is so the graded `transcribe` call
keeps taking the file path. A cache hit decodes nothing.

**Cache version.** Each cached result carries `r<REDACTOR_VERSION>-t<TRANSCRIPT_VERSION>-<model
size>-b<beam>`; a row written by older redaction, cleaning or labelling code, or by another model,
is never served.

**Cache read/write split.** Reading the cache happens in `transcribe_step` (raw text never leaves
the step); writing happens only in `pii_redact_step`, and only when the result did not come from the
cache. So the cache holds redacted text only (P11): a cache hit still goes through the
injection check and the redactor, and no unredacted transcript text reaches disk. Two caveats: the uploaded
audio does reach disk (see [Where raw data may live](#where-raw-data-may-live)), and only the four
pattern types are masked. On a hit the
`pii_redacted` audit counts come from the `[REDACTED_<TYPE>]` placeholders of the cached text
(`pii_redactor.count_placeholders`), so they match the first run without any raw text. The call
view's `PII detected` line covers the file name and caller fields only; transcript redactions are
the separate `Redacted` line.

`security/audit.AuditLogger` is append-only (P8) and redacts details; the status line shows this
call's audit actions. `scripts/smoke.py --milestone M3` checks the path live (see the [README](../README.md#live-checks)).

## LLM stage: summary and QA

`agents/summarization.summarize_and_qa_step` runs after `pii_redact_step` and produces two results
from the redacted transcript: first the summary, then the QA score. `services/pipeline.process_call`
runs it inside the graph, and `format_call_view` plus the `summary_md` and `qa_md` fields feed the
Analyze Call tab's first four outputs (transcript, status, summary, QA) from the same `/analyze` endpoint.

```mermaid
flowchart LR
    tx["🔒 Redacted transcript<br/>(after both gates)"]:::proc
    sumc["🤖 Summary call<br/>summarization"]:::llm
    qac["🤖 QA call<br/>qa_scoring, transcript + summary"]:::llm
    py["🧮 Python, no AI<br/>overall_score recomputed<br/>+ escalate_compliance,<br/>enforce_compliance"]:::code
    res["📦 SummaryResult<br/>QAScoreResult"]:::out
    tx --> sumc --> qac --> py --> res
    tx --> qac

    classDef proc fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#4C1D95,stroke-width:4px
    classDef code fill:#FEF3C7,stroke:#D97706,color:#78350F
    classDef out fill:#DCFCE7,stroke:#16A34A,color:#14532D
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
    box rgba(124,58,237,0.18) 🤖 LLM provider
        participant L as LLM (with_structured_output)
    end
    S->>F: messages, schema, max_retries
    F->>L: invoke
    L-->>F: 429 / 5xx / timeout / invalid output
    F->>S: on_retry(attempt, error class) -> llm_retry audit row
    Note over F: wait min(2**attempt, 10) s, validation error added to the prompt
    F->>L: invoke (retry)
    L-->>F: parsed model
    F-->>S: result and meta (attempts, tokens, latency)
    Note over F,S: retries used up or non-retryable error -> fixed error message, no provider text
```

- **Retries live inside each LLM call.** Nodes catch their own errors and route to `error_step`,
  so there is no graph-level retry; the only retry loop is `invoke_structured`. The step builds
  one client (`get_llm` bound to its config) and passes it to both agents.
- **P3 recompute.** The model returns the five dimension scores and flags. `qa_scoring` computes
  `overall_score` in Python as the weighted sum (weights in SPEC §9 and the
  [README's Architecture section](../README.md#architecture)) and drops any model-supplied value (`tests/unit/test_qa_scoring.py::test_mf_6_llm_overall_discarded`). The
  smoke check re-derives it from the numbers on screen.
- **Severity guards.** After parsing, a recording-disclosure-only flag is lowered from `critical`
  to `medium`. Then `escalate_compliance()` enforces the converse: a compliance score of 1 always
  carries a critical flag. It raises the worst other flag to `critical`, or adds a fixed-text
  critical flag at the first `MM:SS` of the compliance justification, and logs a count only. So a
  call the model scores 1 on compliance always reaches `supervisor_step`.
- **Compliance checks from the transcript (v1.0.4).** `enforce_compliance()` then checks the
  redacted transcript: with no "recorded"/"recording" (or "we/I record") in any segment it adds a fixed-text
  `medium` flag (unless one exists) and caps compliance at 2; any `critical` flag sets compliance
  to 1. The note added to the justification is fixed text, and `overall_score` is computed from
  the adjusted scores.
- **Where the mock sits.** `LLM_PROVIDER=mock` swaps in `MockChatModel` in `get_llm`, keyed by the
  audio hash to a fixture under `utils/mock_fixtures/`. It goes through the same
  `with_structured_output` and retry path, needs no key or network, and exists for CI and the
  Docker smoke run only. The status line shows `LLM: mock (fixtures)` so it cannot be mistaken for
  a real analysis.
- **Audit and data hygiene (P8, P11).** A real-provider analysis writes one `llm_call_made`
  row (provider and model) before its first call, and each retry an `llm_retry` row. Errors are logged by class name and never
  carry provider text. LangSmith tracing stays off unless it is switched on in the config.
- **Manual tools.** `make check-models` (one tiny call per provider with a key) and `make eval`
  spend your API quota, so they are never part of CI or the agents' runs.
- `scripts/smoke.py --milestone M4` checks this live (see the [README](../README.md#live-checks)).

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

    class intake_step,transcribe_step proc
    class injection_check_step,pii_redact_step sec
    class summarize_and_qa_step llm
    class report_step out
    class supervisor_step warn
    class error_step err

    classDef proc fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A
    classDef sec fill:#FEE2E2,stroke:#DC2626,color:#7F1D1D,stroke-width:2px
    classDef llm fill:#EDE9FE,stroke:#7C3AED,color:#4C1D95,stroke-width:4px
    classDef code fill:#FEF3C7,stroke:#D97706,color:#78350F
    classDef out fill:#DCFCE7,stroke:#16A34A,color:#14532D
    classDef warn fill:#FFEDD5,stroke:#EA580C,color:#7C2D12
    classDef err fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:5 3
```

The requirement's named stages map onto these nodes as in SPEC §4.2; summary and QA scoring share
`summarize_and_qa_step`.

- **Eight nodes, five routers.** `graph/edges.py` holds the pure routing functions
  (`route_after_intake`, `_transcription`, `_injection`, `_pii`, `_qa`). Each sends any error to
  `error_step`. No path reaches `summarize_and_qa_step` without passing `injection_check_step` and
  `pii_redact_step`, so P1 and P2 are enforced by the edges as well as by the guards inside the
  step.
- **Terminal nodes.** `report_step` (status `completed`), `supervisor_step` (status
  `flagged_for_review`, report still produced) and `error_step` (status `failed`) each end the
  graph and write exactly one terminal audit row. `error_step` takes its reason from
  `state["error"]`, then `intake.validation_error`, then a default message (P6).
- **Failure isolation.** Each node catches its own exceptions (intake's `run_intake` never raises) and records an error in the state;
  the router then sends the call to `error_step`, so one failing node never aborts the run.
- **Persistence.** `report_step`, `supervisor_step` and `error_step` write the `call_records` row
  through `persist_report` and `session_scope`; audit rows go through the append-only
  `AuditLogger` (P8). With a file database the rows survive a process restart
  (`tests/integration/test_persistence_restart.py`). In Docker the file is `/app/data/calls.db`
  (the `DB_PATH` default, relative to `/app`) on the `callintelligence-data` volume; the image
  creates `/app/data` owned by uid 1000 so the volume is writable.
- **Tracing boundary (P11).** `graph/workflow.run_workflow`, the only way the graph is run, wraps
  it in `tracing_context(enabled=False)`,
  so graph and node runs, which carry the raw upload and transcript, are never traced, whatever
  the environment says. `agents/steps.make_steps` switches tracing back on only for the nodes
  after `pii_redact_step` (summary and QA, report, supervisor), only when `LANGCHAIN_TRACING_V2`
  is enabled, with the node runs cut down to redacted fields (`process_inputs`, `process_outputs`);
  the LLM calls inside `summarize_and_qa_step` are traced as child runs with their full, redacted
  prompts and responses. `error_step` and every node before redaction are never traced. Reports
  and records hold pattern-redacted text only (SSN, card, email, phone masked).
- `scripts/smoke.py --milestone M5` checks this live: PDF and JSON downloads that open, a
  `flagged_for_review` call and a failed call with `intake_failed` in its audit line.

## Call status

Every upload that reaches the graph starts as `processing` and ends in exactly one of three
statuses, each written by one terminal node with one terminal audit row. An upload refused by the
precheck or the demo limits never becomes a call.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> processing: upload accepted
    processing --> completed: report_step
    processing --> flagged_for_review: supervisor_step, a critical flag
    processing --> failed: error_step, invalid audio, injection or any node error
    completed --> [*]
    flagged_for_review --> [*]
    failed --> [*]

    classDef ok fill:#DCFCE7,stroke:#16A34A,color:#14532D
    classDef review fill:#FFEDD5,stroke:#EA580C,color:#7C2D12
    classDef bad fill:#F3F4F6,stroke:#6B7280,color:#111827,stroke-dasharray:5 3
    class completed ok
    class flagged_for_review review
    class failed bad
```

| Status | Report files | Shown in History |
|---|---|---|
| ✅ `completed` | PDF and JSON | yes |
| 🚩 `flagged_for_review` | PDF and JSON | yes, with the critical flag |
| ⛔ `failed` | none | yes |

## Saved data

Three tables (`src/database/models.py`). The audit log is append-only: an ORM listener and SQLite
triggers refuse updates and deletes (P8). `call_id` links a call to its audit rows by value; there
is no foreign key. Demo-limit refusals use the fixed `call_id` `demo-limits` and have no call
record.

```mermaid
erDiagram
    call_records |o..o{ audit_log : "call_id (by value)"
    call_records {
        int id PK
        string call_id UK
        string session_id "null outside a Space"
        string status "completed, flagged_for_review, failed"
        string audio_filename "masked"
        text transcript_text "redacted"
        text summary_json
        text qa_scores_json
        text report_json
        datetime processed_at "UTC"
        string trace_id
    }
    audit_log {
        int id PK
        string call_id
        string session_id
        string action "for example llm_call_made"
        string user
        datetime timestamp "UTC"
        text details "counts and names only"
    }
    transcription_cache {
        int id PK
        string audio_hash UK "SHA-256 of the upload"
        text transcription_json "redacted, versioned"
        datetime created_at "UTC"
    }
```

## UI, history and the public demo

- **UI layer.** `ui/app_ui.py` builds the tabs (Analyze Call, All MP3 History, Observability, and Build
  Progress when enabled); each tab module only wires components to a service function, so the UI
  holds no logic and never imports `agents` or `database`. Event handlers that are not part of the
  public API use `api_name=False`. The named endpoints are `/analyze`, `/history` and
  `/observability` (the last two read-only and viewer-filtered); the smoke script drives all three.
- **Header.** `views.intro_markdown(config)` puts a header above the tabs: what the demo produces
  and its limits, read from the same config the validators use. On the Analyze Call tab, alerts (a
  critical flag, a low-quality transcript) come first in the status area, and an injection block
  is explained in plain words with the pattern names in code format. Empty tables show a hint.
- **Read services.** `services/history.py` and `services/observability.py` read `call_records` and
  the audit log inside one `session_scope`. Both apply the same `viewer_filter` (REQ-SEC-06): outside a
  Space there is no filter; on a Space a viewer sees seeded rows (no session id) plus their own.
  Text is rebuilt from the redacted report and passed through the PII patterns again, so the raw
  transcript is never read (P11).
- **Session ids.** `process_call` derives `session_id` from Gradio's `session_hash` and
  `SESSION_ID_SALT` (never the raw hash, never the client IP) and stores it on records and audit
  rows. Without a Space and a salt it is `None` and the limits below are off. On a Space, a request
  with a missing or empty `session_hash` is refused ("Your session was not recognised…") instead
  of running without limits.
- **Demo limits (REQ-SEC-06).** `demo_limits.demo_limits` (in `services/demo_limits.py`) runs before the graph. A per-session sliding
  window (`RATE_LIMIT_PER_MIN`, in memory, expired entries pruned on each call), a global window
  over all sessions (`RATE_LIMIT_GLOBAL_PER_MIN`; the client chooses `session_hash`, so only this
  and the cap bound cost) and a global daily cap (`DAILY_CALL_CAP`) counted from `llm_call_made`
  audit rows since 00:00 UTC that have a session id and a JSON `provider` other than `mock`. A refusal writes `rate_limited` or `cap_reached` with counts only.
- **Request body cap.** `ui/app_ui.py` adds a middleware that refuses a POST body over 1 MB
  (64 KB on `/gradio_api/component_server`), or one with no `Content-Length`, on every route
  except `/gradio_api/upload`, which has its own `max_file_size`.
- **Seeding.** On `APP_ENV=space` with an empty `call_records`, `services/seed.py` runs the six
  bundled samples through the real graph with the mock LLM in a background thread (under the same
  pipeline lock as visitors), with no session id so everyone sees them. It compiles its own,
  second workflow with a mock-LLM factory (`partial(get_llm, provider="mock")`) and a mock config,
  so no `llm_call_made` rows are written and the cap never counts them.
- **Run id.** Each run logs `pipeline start: run_id=...` and a matching finish line; the intake
  step logs the same id, so one call's log lines can be correlated (REQ-OBS-04). Log lines use
  `%(asctime)s %(levelname)s %(name)s %(message)s`.
- **Database connections.** Every SQLite connection sets WAL and `busy_timeout=5000` ms
  (`BUSY_TIMEOUT_MS`), so concurrent requests wait briefly for a lock instead of failing.
- **Temp files.** The rolling cleanup keeps at most `TEMP_FILE_MAX` files but never deletes one
  younger than `TEMP_FILE_GRACE_SECONDS` (default 600), so another visitor's upload is not removed
  before Whisper opens it.
- **History detail.** Selecting a row fills five outputs: transcript, summary, QA, PDF and JSON.
  The transcript is speaker-labelled, rebuilt from the stored redacted segments.
  The compliance flags (with severity icons) are part of the QA Markdown from `format_qa`, the same
  text the Analyze Call tab shows, so they appear once.

## Release checks

- `scripts/smoke.py --milestone M7` runs the full set of user-journey checks against the public URL. The Build Progress
  tab must be absent from `/config` and the run adds no extra analysis; `--anonymous` runs it
  signed out, without a token (a saved token is ignored).
- `make clean-clone` clones HEAD into a temporary directory and runs `make install`,
  `make test-all` and `docker build` there, to prove the repository builds on its own (needs
  network; manual).
- `make public-check` scans the tracked files for secrets, personal details and course text; it
  also runs in CI. The README screenshots in `docs/images/` are PNGs without metadata, made from a
  mock run on synthetic samples.
