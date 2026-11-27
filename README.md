# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

## Status

M0: foundation and a live hello world. The app starts with its four tabs and a build footer; the
call-analysis pipeline arrives in later milestones.

## Requirements

- Python 3.11
- Docker (to build and run the image)
- ffmpeg (to generate the sample calls locally; the Docker image already includes it)

## Quick start

```
make install
make test
make run      # http://localhost:7860
```

## Make targets

| Target | What it does |
|---|---|
| `make install` | Install the hashed lock, then the package with dev extras and pre-commit hooks |
| `make test` | Unit and security tests |
| `make test-integration` | Integration tests (if the suite exists) |
| `make test-all` | All suites with coverage (fails under 90%) |
| `make lint` | Ruff check and format check |
| `make format` | Auto-format and fix |
| `make run` | Run the app on http://localhost:7860 |
| `make clean` | Remove caches and build artefacts |
| `make docker-build` | Build the image |
| `make docker-run` | Run the image on :7860 |
| `make smoke` | Live smoke checks (manual) |
| `make public-check` | Scan for secrets, personal details, course text |
| `make lock` | Regenerate `requirements.lock` with hashes (needs network) |

`make eval` and `make check-models` arrive at M4.

## Project layout

```
app.py          # thin entrypoint
src/ui/         # Gradio tabs (wiring only)
src/services/   # logic the UI calls
src/utils/      # shared helpers
tests/          # unit tests
scripts/        # version, smoke, samples, public check
data/samples/   # synthetic sample calls
```

See [docs/architecture.md](docs/architecture.md) and SPEC §21 in [docs/spec/SPEC.md](docs/spec/SPEC.md)
for the full layout.

## Testing

Tests need no API keys and no network, run in random order, and must keep line coverage at or above 90%.

## Configuration

All settings come from environment variables; see `.env.example` for the list.
GPU notes: added at M7.

## Licence

MIT, see [LICENSE](LICENSE).
