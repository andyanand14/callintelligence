# CallIntelligence Architecture

## Layers

```mermaid
flowchart TD
    app["app.py (thin entrypoint)"] --> ui["src/ui: Gradio tabs, wiring only"]
    ui --> services["src/services: process_call, observability, progress"]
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
- An AST-based import test enforces these rules from M2.

## Audio layer (M1)

Flow: `src/ui/analyze.py` (wiring, `api_name="analyze"`) calls `src/services/pipeline.analyze_audio`,
which calls `src/utils/audio.py`. The UI formats nothing itself and never touches the file bytes.

- `utils/audio.py` detects the format from magic bytes (the first 12 bytes), never the extension.
  Only wav, mp3, flac and m4a are accepted. Gate order: empty file, format, WAV duration (checked
  before the size gate), 50 MB size, then the 60 minute limit. An oversize file of unknown type
  reports the size. On success it extracts duration, sample rate and channels (mutagen, or the WAV
  header).
- `services/pipeline.analyze_audio` validates, extracts, and returns an `AudioView` (the properties
  or one error message); it never raises. `format_audio_view` renders it as Markdown for the tab.
- `graph/state.py` holds the data contracts (`AudioProperties`, `AudioInput`, more from M2). It is a
  leaf module with no project imports, so `ui`, `services` and `utils` can all import it.
- `scripts/smoke.py --milestone M1` exercises this path live through the Gradio API.

## Data contracts and intake (M2)

- `graph/state.py` now holds all SPEC section 5 contracts (`AudioInput`, `IntakeResult`,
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

## Transcription and security stages (M3)

`services/pipeline.analyze_call` runs the M3 flow and never raises: intake, then three steps from
`agents/transcription.py` in order, with `agents/report.error_step` run inline once after the first
failure (the LangGraph graph takes over this wiring at M5). The Analyze tab calls it and renders
`format_call_view`; the transcript box and the status Markdown are two outputs of one `/analyze`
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
injection check and the redactor, and PII never reaches disk in raw form.

`security/audit.AuditLogger` is append-only (P8) and redacts details; the status line shows this
call's audit actions. `scripts/smoke.py --milestone M3` checks the path live (see the README).
