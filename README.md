# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

## Status

M0: foundation and a live hello world. The app starts with its four tabs and a build footer; the
call-analysis pipeline arrives in later milestones.

## What you can try

### M1: the Analyze tab

Upload (or pick a bundled sample) in the Analyze tab and press the button. The app checks the file
and shows its format, duration, sample rate and channels. A file it cannot accept gets an error
that lists the supported formats instead.

- Supported formats: WAV, MP3, FLAC and M4A, detected from the file's first bytes, not its name.
- Limits: 50 MB and 60 minutes.
- Live check on any URL (local, Docker or a private Space `<owner>/<space>`): it runs the M0 checks,
  then uploads `01_normal.mp3` and `bad.ogg` through the Gradio API and asserts the result:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M1
```

Exit codes: 0 pass, 2 build or deploy failure, 3 version mismatch, 4 assertion failure.

### M2: intake, caller metadata and PII masking

The Analyze tab also has optional **Caller ID** and **Department** boxes. Pressing the button now
runs the intake stage, which gives the call a `call_id` (a UUID) and lists the audio properties as
before.

- If the caller ID, department or file name looks like PII (SSN, card, email or phone), the result
  says `PII detected` and names the field (for example `caller_id`). It never shows the raw value:
  the masked field appears as `[REDACTED_SSN]` and similar labels.
- Try it with the sample call and the caller ID `123-45-6789`.
- A rejected file still gets a `call_id`, with the error shown above it.
- Live check: the M2 smoke run does the M0 and M1 checks, then uploads `01_normal.mp3` with caller
  ID `123-45-6789` and asserts a UUID `call_id`, `caller_id` in the PII line, `[REDACTED_SSN]` in
  the result and the raw number absent from the response:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M2
```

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
