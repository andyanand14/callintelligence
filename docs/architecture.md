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
