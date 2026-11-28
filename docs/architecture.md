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
