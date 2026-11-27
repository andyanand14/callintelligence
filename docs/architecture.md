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
