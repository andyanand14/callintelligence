# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

## Status

v1.0.1. The whole pipeline is built and tested: speaker-labelled, PII-redacted transcript,
prompt-injection block, LLM summary, five-dimension QA score, supervisor routing for critical
compliance flags, PDF and JSON reports, a History tab, an Observability tab, public-demo limits
and a Docker image. Every call is saved to a SQLite database. Demo: <link added when the demo goes public>

## Architecture

Audio goes in; a report comes out. One LangGraph workflow, compiled once at startup, runs eight
nodes: intake, transcription, injection check, PII redaction, summary and QA scoring, then one of
three terminal nodes (report, supervisor, error). PII is redacted and the transcript is screened
for prompt injection before any LLM call, and the QA `overall_score` is computed in Python from
the five dimension scores. The requirement's stages 5 (summary) and 6 (QA scoring) share one node,
`summarize_and_qa_step`: two agents and two LLM calls, the QA call taking the summary as context.
Retries live inside each LLM call (exponential backoff on rate limits, server errors, timeouts and
invalid structured output); every node catches its own errors and routes to the error node, so
there is no graph-level retry.

```
app.py          # thin entrypoint
src/ui/         # Gradio tabs (wiring only)
src/services/   # logic the UI calls: pipeline, demo_limits, views, history, observability, seed
src/graph/      # state contracts, routing edges, the workflow
src/agents/     # intake, transcription, summarization, QA scoring, report, prompts/*.md
src/security/   # injection detector, PII redactor, append-only audit log
src/database/   # SQLAlchemy models and sessions
src/utils/      # config, audio, formatters, LLM factory, shared helpers
tests/          # unit, integration and security suites
scripts/        # version, smoke, samples, public check, deploy, eval
data/samples/   # synthetic sample calls
```

See [docs/architecture.md](docs/architecture.md) and SPEC §21 in [docs/spec/SPEC.md](docs/spec/SPEC.md)
for the layers, the graph diagram and the full layout.

## Setup

### Requirements

- Python 3.11
- Docker (to build and run the image)
- ffmpeg (to generate the sample calls locally; the Docker image already includes it)

### Install

```
git clone <repo-url> callintelligence
cd callintelligence
python3.11 -m venv .venv
source .venv/bin/activate
make install
cp .env.example .env
```

`.env` is your local, git-ignored settings file; `.env.example` lists every setting with its
default. Both `make run` and `make docker-run` read `.env`. The example ships with
`LLM_PROVIDER=mock`, so a fresh copy runs without a key and without network, using canned model
answers (the same mock CI and the Docker smoke test use; it is never a real analysis). If
`LLM_PROVIDER` is not set at all, the app uses `gemini`. For a real analysis set `LLM_PROVIDER` to
`openai`, `gemini`, `groq` or `anthropic` and put that provider's key in `.env`
(see [LLM providers](#llm-providers)).

## Run

```
make run           # http://localhost:7860
make docker-build  # image with the Whisper tiny model baked in
make docker-run    # http://localhost:7860, records kept in the callintelligence-data volume
```

The Whisper model is loaded once at startup and shared by every call. See
[Usage](#usage) for what each tab does and [Configuration](#configuration) for the settings.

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
| `make docker-run` | Run the image on :7860, with call records kept in the `callintelligence-data` volume |
| `make smoke` | Live smoke checks (manual) |
| `make check-models` | One tiny structured call per provider with a key (manual, uses your key) |
| `make deploy-space` | Push a clean export to your Hugging Face Space (manual; see below) |
| `make clean-clone` | Clone HEAD into a temp dir and run `make install`, `make test-all` and `docker build` there (manual, needs network) |
| `make eval` | LLM eval harness, writes `docs/eval.md` (manual, uses your key) |
| `make mutation` | Mutation tests on `src/security` and QA scoring in a temp copy of the repo (slow, manual) |
| `make public-check` | Scan for secrets, personal details, course text |
| `make lock` | Regenerate `requirements.lock` with hashes (needs network) |

`make check-models` and `make eval` are manual: they call your provider with your key and spend
quota, so CI and agents never run them.

## Configuration

All settings come from environment variables; `.env.example` lists every one with its default.
The ones you will touch first:

| Variable | Default | What it does |
|---|---|---|
| `LLM_PROVIDER` | see `.env.example` | `openai`, `gemini`, `groq`, `anthropic` or `mock` |
| `WHISPER_MODEL_SIZE` | `tiny` | `tiny`, `base`, `small` or `large-v3` |
| `WHISPER_DEVICE` | `auto` | `auto`, `cpu` or `cuda` |
| `DB_PATH` | `data/calls.db` (`/tmp/calls.db` on a Space) | where call records are stored |
| `APP_ENV` | `local` | `space` turns on the demo limits, the banner and seeding |
| `RATE_LIMIT_PER_MIN` | `10` | analyses per session per minute (on the Space) |
| `RATE_LIMIT_GLOBAL_PER_MIN` | `30` | analyses per minute across all sessions (on the Space) |
| `DAILY_CALL_CAP` | `100` | real-provider calls per day (on the Space) |
| `TEMP_FILE_GRACE_SECONDS` | `600` | temp files younger than this are never swept (`0` turns it off) |

### Database encryption (optional)

If `DB_ENCRYPTION_KEY` is set, the app sends `PRAGMA key` on each SQLite connection. That only
encrypts the file with an SQLCipher build of SQLite. The standard `sqlite3` in the Docker image is
not SQLCipher, so there the key is **ignored with a warning** and the database stays unencrypted.
The database holds redacted text only.

### Deploying to the Space

`make deploy-space` pushes a clean export to your private Hugging Face Space (`<owner>/<space>`).
The Space also needs the `SESSION_ID_SALT` secret: at least 32 random characters, set
once in the Space settings and kept stable (changing it separates earlier sessions). Without it
the app does not start. The deploy script prints this reminder the first time only (it records
that in a local marker file) and never reads or prints secrets.

The deploy refuses to push to a Space that is public unless `ALLOW_PUBLIC_SPACE=1` is set in the
shell environment for that run (it is not read from `.env`), so a public redeploy is always a
deliberate choice:

```
ALLOW_PUBLIC_SPACE=1 make deploy-space
```

## GPU deployment notes

Transcription uses faster-whisper on CTranslate2. The device is picked once, at startup:

- `WHISPER_DEVICE=auto` (the default) uses CUDA when it is available and the CPU otherwise.
  CUDA runs with `float16`; the CPU runs with `int8`. There is no setting for the compute type:
  it follows the device.
- If CUDA is reported but the model fails to load on it, `auto` falls back to the CPU with `int8`
  and logs a warning. `WHISPER_DEVICE=cuda` or `cpu` forces the device; a forced `cuda` that
  cannot load fails instead of falling back.
- `WHISPER_MODEL_SIZE` picks the model: `tiny` (the default, and the one baked into the Docker
  image), `base`, `small` or `large-v3`. Use `large-v3` only on a GPU; on a CPU it is far too slow
  for a demo. Running locally, a model other than `tiny` is downloaded on first use. The Docker
  image sets `HF_HUB_OFFLINE=1` and only bakes in `tiny`, so a bigger model there must be baked in
  at build time, or the image run with `HF_HUB_OFFLINE=0`.
- CTranslate2 has no Apple MPS backend, so on a Mac the app runs on the CPU with `int8`.

To run on a GPU (for example a T4 Space), use hardware with an NVIDIA GPU and a CUDA 12 runtime
with cuDNN that CTranslate2 can load, then set `WHISPER_MODEL_SIZE=large-v3`. The Dockerfile in
this repository is CPU-only (`python:3.11-slim`), so a GPU deployment needs a CUDA base image or
the CUDA libraries added to it. The startup log line `whisper model loaded` reports the size,
device and compute type that were chosen.

## Usage

Open the app (`make run`, or the Docker image) and use the tabs. A header at the top says what the
app produces and its limits. Upload an audio file or pick a bundled sample (WAV, MP3, FLAC or M4A,
up to 50 MB and 60 minutes for every format; the format is read from the file's first bytes, not
its name). On the public Space a banner reminds you not to upload real
calls; analyses are limited per session and per day, and the six bundled samples are already
analysed so History and Observability are not empty.

### Analyze a call

Pick `01_normal.mp3` (or upload your own) and press the button. The tab shows the speaker-labelled
transcript (`[MM:SS] Agent: ...`, with `[LOW CONF]` on uncertain segments), a status area, the
summary and the QA scorecard, and offers the PDF and JSON reports to download. The overall score
is computed in Python from the five dimension scores; the model's own number is discarded. The
status area also shows the call ID, the audio properties, whether the answer came from the cache
and which model produced the analysis (`LLM: mock (fixtures)` when the mock is active). Alerts (a
critical compliance flag, a low-quality transcript) are shown first.

Speakers are labelled from the voices first: when the segments' pitches form two clearly separate
groups, each group is one speaker, and phrases such as "thank you for calling" decide which group
is the Agent. When the pitch gives no clear answer, phrase patterns and pauses between segments
decide.

![A normal call analysed: transcript, summary and QA score](docs/images/analyze-normal.png)

*The screenshots in this section come from a local Docker run with the mock provider (`LLM: mock (fixtures)`) and cached samples, so the footer version and the scores are illustrative.*

Everything on screen is redacted: card numbers, SSNs, emails and phone numbers (also when spoken
as digit words) become labels such as `[REDACTED_CREDIT_CARD]`, and the raw values never reach the
screen, the logs, the audit log or the cache. The optional **Caller ID** and **Department**
boxes are masked the same way, and the `PII detected` line names the field, never the value. The
`Redacted` line counts the redactions in the transcript. Uploading the same file again is served
from the cache (`Cached: yes`) with the same counts.

### A flagged call

`05_critical_violation.mp3` carries a critical compliance flag, so its status is
`flagged_for_review` and the call goes to the supervisor node; the report is still produced.
Flags show a severity icon and a `MM:SS` reference, for example the high flag on
`03_compliance_no_id_check.mp3`, where account details are given before the caller is identified.

![A call flagged for supervisor review](docs/images/analyze-flagged.png)

### A blocked call

A transcript with a prompt-injection phrase (try `04_injection.mp3`) ends as `failed` with the
message "Error: call blocked. Possible prompt-injection phrases were found in the call, so no AI
analysis was run. The transcript is withheld because the call stopped before PII redaction." and the matched pattern names, never the text. It makes no LLM call and has no summary or score. A
file that is not audio (`text_as.wav`) also fails, with the list of supported formats.

![An injection attempt blocked before any LLM call](docs/images/analyze-injection.png)

### History

**All MP3 History** lists the past calls (time, file, status, score, flags). Select a row to see
that call's PII-redacted, speaker-labelled transcript, summary and QA, and to download its reports. On the Space you
see only your own session's calls plus the seeded samples.

![The call history with a selected call](docs/images/history.png)

### Observability

**Observability** shows call counts, success rate, the average QA score, the compliance flag
total, the recent audit events and whether LangSmith tracing is on (off by default; when on, only
nodes after PII redaction are traced).

![Counts, scores and recent audit events](docs/images/observability.png)

### LLM providers

Set `LLM_PROVIDER`; the matching key goes in your local `.env` file, never in the repo:

| `LLM_PROVIDER` | Key variable | Model variable (default) | Notes |
|---|---|---|---|
| `groq` | `GROQ_API_KEY` | `GROQ_MODEL` (`openai/gpt-oss-120b`) | Free tier, about 8K tokens per minute |
| `gemini` | `GOOGLE_API_KEY` | `GEMINI_MODEL` (`gemini-3.5-flash-lite`) | Default provider. Free tier; Lite models answer in about 1 s, full Flash models are often overloaded |
| `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL` (`gpt-4o`) | Paid |
| `anthropic` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` (`claude-haiku-5-5`) | Paid only, no free tier; Haiku is the cheapest Claude tier |
| `mock` | none | none | Fixtures for CI and Docker smoke tests only; never a real analysis |

The models first suggested for this kind of project (Gemini 2.0 Flash, Llama 3.3 70B) are retired,
so the defaults above moved to current models; every model name can be overridden by its variable.

Switching provider is a restart with a different `LLM_PROVIDER`; the app never falls back to
another provider on its own. Free tiers have small per-minute limits, so a rate-limited call ends
with a clear "rate limited" message rather than hanging. Lower `LLM_MAX_TRANSCRIPT_CHARS` and
`LLM_MAX_TOKENS` if you hit a token limit.

Two manual tools use your own key and spend a little quota, so run them yourself:

```
make check-models   # one tiny structured call per provider that has a key; OK or FAIL <ErrorClass>
make eval           # eval harness: asks to confirm, then runs the LLM samples and writes docs/eval.md
```

### Saved calls and the Docker volume

Each call writes one row to `call_records` and its audit rows to `audit_log` in `data/calls.db`
(`DB_PATH`). A failed call has a saved record but no downloads. On the public Space the database
lives in `/tmp`, so history and the transcription cache are lost on a restart or sleep.

**Docker volume.** `make docker-run` mounts the named volume `callintelligence-data` on `/app/data`,
where the container keeps its database. The image creates that folder owned by the app user (uid
1000), so the volume is writable and the records survive `docker restart` and a fresh `docker run`
with the same volume:

```
make docker-build && make docker-run
docker volume ls                       # callintelligence-data
docker volume rm callintelligence-data # forget every saved call
```

**Data at rest.** The SQLite file is **not encrypted** unless you set `DB_ENCRYPTION_KEY` and run an
SQLCipher build of SQLite (see "Database encryption" above); the standard image ignores the key with a
warning. What the file holds is redacted text only, but treat the volume as private data and
do not share it.

### Live checks

`scripts/smoke.py` drives a running app through the Gradio API. `M=` picks a check set named after
the build stages (M1 to M7, see SPEC §15), each including the earlier ones; `M=M7` is the full
release set. `--url` accepts a local, Docker or Space URL, and the exit codes are 0 pass,
2 build or deploy failure, 3 version mismatch, 4 assertion failure:

```
make smoke URL=http://127.0.0.1:7860 M=M7
```

Mutation testing on the security package is manual and slow: `make mutation`.

## Tests

```
make test              # unit + security
make test-integration  # integration
make test-all          # all suites with coverage (fails under 90%)
pytest tests/ -v       # every suite, verbose (inside the activated .venv)
```

The synthetic sample calls in `data/samples/` are committed. They were rendered with Kokoro-82M
(Apache-2.0 model and voices) through the `kokoro-onnx` package, with one voice for the Agent and
one for the Customer, and encoded with ffmpeg. To regenerate them (any OS; a one-off local
install, no make target):

```
pip install kokoro-onnx
python scripts/make_samples.py --model kokoro-v1.0.onnx --voices voices-v1.0.bin
```

The model and voices files come from the kokoro-onnx releases.

Known accepted advisories: 74 advisory IDs are accepted on purpose and listed in `.pip-audit-ignore`
(59 pillow, 7 gradio, 5 starlette, 3 cryptography), with a re-triage expiry of 2027-03-01. The
pillow, gradio and starlette fixes need Gradio 6, while this app stays on Gradio 5.x. `cryptography`
stays below 49 because 49 ships no Intel-macOS wheel, and the single hash-pinned lock applies that
cap to the Linux image too. CI runs the audit on pull requests, on pushes to `main` and weekly.

Tests need no API keys and no network, run in random order, and must keep line coverage at or
above 90%. Any warning that is not listed (with a reason) in `pyproject.toml` fails the run, so
the suite reports none.

## Evaluation

`make eval` (manual, uses your key) runs the five LLM samples three times and writes `docs/eval.md`:
QA score mean and variance, determinism, flag precision, supervisor routing, score/flag consistency,
latency, tokens and transcript word error rate (WER) against the sample scripts. The numbers below are copied from the `## Summary` table in
`docs/eval.md`; they are not hand-written.

| sample | analysed | overall mean | WER | flags correct | supervisor routed | score/flag consistent |
|---|---|---|---|---|---|---|
| 01_normal | 3 | 4.55 | 0.028 | 3/3 | 3/3 | 3/3 |
| 02_pii_card | 3 | 2.70 | 0.014 | n/a | n/a | 3/3 |
| 03_compliance_no_id_check | 3 | 3.00 | 0.024 | 3/3 | 3/3 | 3/3 |
| 05_critical_violation | 3 | 2.90 | 0.008 | 3/3 | 3/3 | 3/3 |
| 06_short_efficient | 3 | 4.00 | 0.011 | 3/3 | 3/3 | 3/3 |

"Supervisor routed" checks that 03 and 05 reach supervisor review and 01 and 06 do not, after the
Python fail-safe. "Score/flag consistent" counts how often the model's own answer already paired a
compliance score of 1 with a critical flag; the fail-safe corrects the rest before routing.

Run: 2026-12-04, `gemini-3.5-flash-lite`, 3 runs per sample, 30 LLM calls (2.00 per analysis, so no retries). `04_injection` is blocked before any LLM call, so it has no scores.

## How this was built

The project was built with Claude Code as a course capstone. `CLAUDE.md` holds the working rules
(the product rules P1–P11 cited across the docs, engineering and git rules),
[docs/spec/SPEC.md](docs/spec/SPEC.md) is the specification the code follows (requirement IDs
`REQ-*`, build stages M0–M7), and [docs/process/ORCHESTRATOR-PROMPT.md](docs/process/ORCHESTRATOR-PROMPT.md)
describes how the build was run. Decision records (ADR-*), reviews and local progress notes
referenced in those files are kept private; the decisions are summarised in the SPEC.

## Licence

The application code is MIT, see [LICENSE](LICENSE). Third-party components keep their own
licences: the Docker image bundles Debian's ffmpeg (a GPL build) and the `mutagen` library
(GPL-2.0-or-later), and the sample calls were rendered with Kokoro-82M (Apache-2.0).
