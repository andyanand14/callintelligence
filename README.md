# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

## Status

M6: the demo is feature-complete. Besides the whole LangGraph pipeline (speaker-labelled,
PII-redacted transcript, prompt-injection block, LLM summary, five-dimension QA score, supervisor
routing for critical compliance flags, PDF and JSON reports), the app has a History tab (past
calls, each with its redacted transcript and downloads), an Observability tab (counts, scores,
recent audit events, LangSmith status), the public-demo limits (per-session and global per-minute rate limits and a
daily cap) and demo seeding on the Space. Every call is saved to a SQLite database. Screenshots and the
demo link arrive at M7.

## Architecture

Audio goes in; a report comes out. One LangGraph workflow, compiled once at startup, runs eight
nodes: intake, transcription, injection check, PII redaction, summary and QA scoring, then one of
three terminal nodes (report, supervisor, error). PII is redacted and the transcript is screened
for prompt injection before any LLM call, and the QA `overall_score` is computed in Python from
the five dimension scores.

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
make install
```

Put the key for your provider in a local, git-ignored environment file (copy `.env.example`, which
lists every setting) and set `LLM_PROVIDER` to `openai`, `gemini`, `groq` or `anthropic`.
`LLM_PROVIDER=mock` runs offline with canned model answers (used by CI and the Docker smoke test).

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
| `make eval` | LLM eval harness, writes `docs/eval.md` (manual, uses your key) |
| `make mutation` | Mutation tests on `src/security` in a temp copy of the repo (slow, manual) |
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

### Database encryption (optional)

If `DB_ENCRYPTION_KEY` is set, the app sends `PRAGMA key` on each SQLite connection. That only
encrypts the file with an SQLCipher build of SQLite. The standard `sqlite3` in the Docker image is
not SQLCipher, so there the key is **ignored with a warning** and the database stays unencrypted.
The database holds redacted text only (P11).


### Deploying to the Space

`make deploy-space` pushes a clean export to your private Hugging Face Space (`<owner>/<space>`).
From v0.6.0 the Space also needs the `SESSION_ID_SALT` secret: at least 32 random characters, set
once in the Space settings and kept stable (changing it separates earlier sessions). Without it
the app does not start. The deploy script prints this reminder the first time only (it records
that in a local marker file) and never reads or prints secrets.

## GPU deployment notes

Transcription uses faster-whisper on CTranslate2. The device is picked once, at startup:

- `WHISPER_DEVICE=auto` (the default) uses CUDA when it is available and the CPU otherwise.
  CUDA runs with `float16`; the CPU runs with `int8`. There is no setting for the compute type:
  it follows the device.
- `WHISPER_DEVICE=cuda` or `cpu` forces the device.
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

Open the app and use the tabs. Upload an audio file or pick a bundled sample (WAV, MP3, FLAC or
M4A, up to 50 MB and 60 minutes). On the public Space a banner reminds you not to upload real
calls; analyses are limited per session and per day, and the six bundled samples are already
analysed so History and Observability are not empty.

- **Analyze:** run a call through the pipeline and read the transcript, status, summary and QA
  score; download the PDF and JSON reports.
- **All MP3 History:** the past calls (time, file, status, score, flags). Select a row to see the
  PII-redacted transcript, the summary and QA, and to download that call's reports. On the Space
  you see only your own session's calls plus the seeded samples.
- **Observability:** call counts, status and score figures, the recent audit events and whether
  LangSmith tracing is on (off by default; when on, only nodes after PII redaction are traced).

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

### M3: transcript, redaction and injection block

The Analyze tab now runs the call through Whisper and shows two things: a **Transcript** box
(15 lines, with a copy button) and a status area under it.

- Each transcript line looks like `[MM:SS] Agent: ...` or `[MM:SS] Customer: ...`. Segments the model
  is unsure about carry `[LOW CONF]`.
- Everything shown is redacted: card numbers, SSNs, emails and phone numbers (also when spoken as
  digit words) become labels such as `[REDACTED_CARD]`. The raw values never reach the screen, the
  logs, the audit log or the cache.
- A call that contains a prompt-injection phrase ends as `failed` and lists the matched pattern
  names (never the text).
- The status area shows `Cached: yes|no`, a low-quality warning when many segments have low
  confidence, this call's audit actions (for example `cache_hit`) and the per-stage timing.
- Uploading the same file again is served from the cache (`Cached: yes`), and the audit line shows
  `cache_hit`.
- Whisper `tiny` is baked into the Docker image, which sets `HF_HUB_OFFLINE=1`. Another
  `WHISPER_MODEL_SIZE` needs an image rebuilt with that model baked in, or `HF_HUB_OFFLINE=0` so
  it can download at start-up.
- Known limitation: on the Space (`APP_ENV=space`) the database lives in `/tmp`, so history and
  the transcription cache are lost on a restart or sleep.
- On the Space the six bundled samples are seeded into History at start-up (mock provider, no
  LLM calls) and the sample dropdown works there too.
- The M3 live check does the M0, M1 and M2 checks, then uploads `01_normal.mp3` (Agent and
  Customer lines), `02_pii_card.mp3` (a redaction label and no raw 13-16 digit run),
  `04_injection.mp3` (`failed` with a pattern name) and `01_normal.mp3` again (cached). It prints the
  time-to-ready and transcription seconds, warns above 60 s and fails above 120 s:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M3
```

- Mutation testing on the security package (manual, slow): `.venv/bin/mutmut run`, then
  `.venv/bin/mutmut results`.

### M4: summary and QA score

Below the transcript and status line, the Analyze tab now shows two panels side by side: the
**summary** (call purpose, key points, action items, resolution, sentiment, entities) and the
**QA scorecard** (overall score, a five-row table, compliance flags).

- The overall score is computed in Python from the five dimension scores (professionalism 15%,
  empathy 20%, problem resolution 30%, compliance 20%, communication clarity 15%). The model's own
  overall number is discarded.
- Compliance flags show a severity icon and a `MM:SS` reference. Try `03_compliance_no_id_check.mp3`:
  account details are given before the caller's identity is checked, so it carries a high flag.
- A call blocked by the injection check shows no summary and no score, and makes no LLM call.
- The status line says which model produced the analysis (`LLM: <provider> / <model>`), or
  `LLM: mock (fixtures)` when the mock is active.

LLM providers (set `LLM_PROVIDER`; the matching key goes in your local env file, never in the repo):

| `LLM_PROVIDER` | Key variable | Model variable (default) | Notes |
|---|---|---|---|
| `groq` (default) | `GROQ_API_KEY` | `GROQ_MODEL` (`openai/gpt-oss-120b`) | Free tier, about 8K tokens per minute |
| `gemini` | `GOOGLE_API_KEY` | `GEMINI_MODEL` (`gemini-3.5-flash-lite`) | Default provider. Free tier; Lite models answer in about 1 s, full Flash models are often overloaded |
| `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL` (`gpt-4o`) | Paid |
| `anthropic` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` (`claude-haiku-5-5`) | Paid only, no free tier; Haiku is the cheapest Claude tier |
| `mock` | none | none | Fixtures for CI and Docker smoke tests only; never a real analysis |

Switching provider is a restart with a different `LLM_PROVIDER`; the app never falls back to
another provider on its own. Free tiers have small per-minute limits, so a rate-limited call ends
with a clear "rate limited" message rather than hanging. Lower `LLM_MAX_TRANSCRIPT_CHARS` and
`LLM_MAX_TOKENS` if you hit a token limit.

Two manual tools use your own key and spend a little quota, so run them yourself:

```
make check-models   # one tiny structured call per provider that has a key; OK or FAIL <ErrorClass>
make eval           # eval harness: asks to confirm, then runs the LLM samples and writes docs/eval.md
```

- Live check: the M4 smoke run does the M0 to M3 checks, then uploads three samples and asserts
  that the shown overall score equals the weighted sum of the shown dimension scores, that `03`
  has a high or critical flag with a `MM:SS` reference (one retry allowed), and that `04` shows no
  summary. With `--gate` it also fails if the status says `LLM: mock`:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M4
```

### M5: full pipeline, downloads and saved calls

Analyze now runs the whole graph (intake, transcription, injection check, PII redaction, summary and
QA, then the report). The tab gets two download buttons.

- **Try it:** pick `01_normal.mp3` and press Analyze. When the call completes, a **PDF** and a
  **JSON** report appear as downloads. Both hold redacted text only; the JSON has the `call_id`
  and the summary.
- **Supervisor review:** `05_critical_violation.mp3` carries a critical compliance flag, so its
  status is `flagged_for_review`; the report is still produced.
- **Failed calls:** `text_as.wav` is not audio. The status is `failed`, the reason lists WAV, MP3,
  FLAC and M4A, and the audit line shows `intake_failed`. A failed call has a saved record but no
  downloads.
- **Saved calls:** each call writes one row to `call_records` and its audit rows to `audit_log` in
  `data/calls.db` (`DB_PATH`). The file survives an app restart.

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
warning. What the file holds is redacted text only (P11), but treat the volume as private data and
do not share it.

Live check: the M5 smoke run does the M0 to M4 checks, then uploads `01_normal.mp3` and asserts that
the PDF (starts with `%PDF-`) and the JSON (has `call_id` and `summary`) download; `05` must be
`flagged_for_review` (one retry allowed against a real model); `text_as.wav` must fail with all four
format names and `intake_failed` in the audit line:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M5
```

## Tests

```
make test              # unit + security
make test-integration  # integration
make test-all          # all suites with coverage (fails under 90%)
```

Tests need no API keys and no network, run in random order, and must keep line coverage at or
above 90%. Any warning that is not listed (with a reason) in `pyproject.toml` fails the run, so
the suite reports none.

## Evaluation

`make eval` (manual, uses your key) runs the five LLM samples three times and writes `docs/eval.md`:
QA score mean and variance, determinism, flag precision, latency, tokens and transcript word error
rate (WER) against the sample scripts. The numbers below are copied from the `## Summary` table in
`docs/eval.md`; they are not hand-written.

| sample | analysed | overall mean | WER | flags correct |
|---|---|---|---|---|
| 01_normal | pending | pending | pending | pending |
| 02_pii_card | pending | pending | pending | n/a |
| 03_compliance_no_id_check | pending | pending | pending | pending |
| 05_critical_violation | pending | pending | pending | pending |
| 06_short_efficient | pending | pending | pending | pending |

Placeholders until the first full run with the WER column is recorded.

## Licence

MIT, see [LICENSE](LICENSE).
