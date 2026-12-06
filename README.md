# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

**Why:** support teams can review only a small sample of calls by hand, and human reviewers often
disagree. This reviews every call the same way: it redacts personal data, screens the transcript
for known prompt-injection phrases before any LLM sees it, and scores five quality dimensions with a weighted
score computed in code, not by the model.

**Try it in a few minutes** (no API key; needs network for the install and the first start, which
downloads the Whisper model; uses canned model answers):

```
python3.11 -m venv .venv && source .venv/bin/activate
make install && cp .env.example .env
make run           # http://localhost:7860, then pick 01_normal.mp3 and press Analyze Call
```

![A normal call analysed: transcript, summary and QA score](docs/images/analyze-normal.png)

## Status

v1.0.1. The whole pipeline is built and tested: speaker-labelled, PII-redacted transcript,
prompt-injection block, LLM summary, five-dimension QA score, supervisor routing for critical
compliance flags, PDF and JSON reports, a History tab, an Observability tab, public-demo limits
and a Docker image. Every call is saved to a SQLite database. Demo: <link added when the demo goes public> (until then, run it locally as above).

## Architecture

Audio goes in; a report comes out. One LangGraph workflow, compiled once at startup, runs eight
nodes: intake, transcription, injection check, PII redaction, summary and QA scoring, then one of
three terminal nodes (report, supervisor, error).

- **Safety gates come first.** The transcript is screened for prompt injection and PII is
  redacted before any LLM call.
- **The score is computed in code.** The QA `overall_score` is a weighted sum of the five
  dimension scores. Resolving the problem counts most (30%), empathy and compliance 20% each, and
  professionalism and clarity 15% each; the weights table is in `src/agents/qa_scoring.py`. The
  model's own overall number is discarded.
- **Summary and QA share one node,** `summarize_and_qa_step`: two agents and two LLM calls, the QA
  call taking the summary as context.
- **Errors stay in their node.** Retries live inside each LLM call (exponential backoff on rate
  limits, server errors, timeouts and invalid structured output); every node catches its own
  errors and routes to the error node, so there is no graph-level retry.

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

## Where to find the evidence

Each feature, the code that implements it and the tests that prove it. The full list, one row per
requirement with its check, is the table in SPEC §3.1.

| Area | Code | Tests |
|---|---|---|
| Pipeline and routing | `src/graph/workflow.py`, `src/graph/edges.py` | `tests/unit/test_workflow.py`, `tests/unit/test_edges.py`, `tests/integration/test_node_failures.py` |
| Redaction and the injection check run before any LLM call | `src/graph/edges.py`, `src/agents/summarization.py` | `tests/integration/test_pipeline_order.py`, `tests/integration/test_pii_never_reaches_llm.py` |
| Audio intake (format, size, duration) | `src/agents/intake.py`, `src/utils/audio.py` | `tests/unit/test_audio.py`, `tests/unit/test_intake.py` |
| Transcription and speaker labels | `src/agents/transcription.py` | `tests/unit/test_transcription.py`, `tests/unit/test_diarization.py`, `tests/unit/test_cache.py` |
| Prompt-injection check | `src/security/injection_detector.py` | `tests/security/test_prompt_injection.py` |
| PII redaction, no PII in logs | `src/security/pii_redactor.py`, `src/utils/pii_patterns.py` | `tests/security/test_pii_detection.py`, `tests/security/test_no_pii_in_logs.py` |
| Append-only audit log | `src/security/audit.py`, `src/database/` | `tests/security/test_audit.py` |
| LLM calls and retries | `src/agents/summarization.py`, `src/utils/llm_factory.py` | `tests/unit/test_llm_retry.py` |
| QA score computed in Python | `src/agents/qa_scoring.py` | `tests/unit/test_qa_scoring.py` (`test_compute_overall`, `test_mf_6_llm_overall_discarded`) |
| Reports and saved calls | `src/agents/report.py`, `src/database/` | `tests/unit/test_report.py`, `tests/integration/test_database_persistence.py`, `tests/integration/test_persistence_restart.py` |
| Public demo limits and per-session isolation | `src/services/demo_limits.py`, `src/services/history.py` | `tests/security/test_demo_isolation.py`, `tests/integration/test_daily_cap.py` |
| Tracing only after redaction | `src/graph/workflow.py`, `src/agents/steps.py` | `tests/security/test_no_pii_in_logs.py` |
| Layering rules | all of `src/` | `tests/unit/test_import_rules.py` |
| Model quality on real calls | `scripts/eval.py` | [docs/eval.md](docs/eval.md) (see [Evaluation](#evaluation)) |

## Setup

### Requirements

- Python 3.11 (3.12 also works), `git` and `make`
- Network access for the first `make install` and the first start (the Whisper model is downloaded
  once)
- Docker, only to build and run the image
- ffmpeg, only to regenerate the sample calls; the app and the tests do not need it (audio is
  decoded through PyAV, which bundles its own; the Docker image still installs ffmpeg, as the
  stack in SPEC §21 specifies)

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
| `make test-integration` | Integration tests |
| `make test-all` | All suites with coverage (fails under 90%) |
| `make lint` | Ruff check and format check |
| `make format` | Auto-format and fix |
| `make run` | Run the app on http://localhost:7860 |
| `make clean` | Remove caches and build artefacts |
| `make docker-build` | Build the image |
| `make docker-run` | Run the image on :7860, with call records kept in the `callintelligence-data` volume |
| `make smoke` | Live smoke checks (manual); `URL=` defaults to the Space named by `HF_SPACE_ID`, `M=` defaults to M0 (see [Live checks](#live-checks)) |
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
| `LLM_PROVIDER` | `gemini` if unset (`.env.example` sets `mock`) | `openai`, `gemini`, `groq`, `anthropic` or `mock` |
| `WHISPER_MODEL_SIZE` | `tiny` | `tiny`, `base`, `small` or `large-v3` |
| `WHISPER_DEVICE` | `auto` | `auto`, `cpu` or `cuda` |
| `DB_PATH` | `data/calls.db` (`/tmp/calls.db` on a Space) | where call records are stored |
| `APP_ENV` | `local` | `space` turns on the demo limits, the banner and seeding |
| `RATE_LIMIT_PER_MIN` | `10` | analyses per session per minute (on the Space) |
| `RATE_LIMIT_GLOBAL_PER_MIN` | `30` | analyses per minute across all sessions (on the Space) |
| `DAILY_CALL_CAP` | `100` | real-provider analyses per day, 2 LLM calls each (on the Space; resets if the Space restarts) |
| `MAX_FILE_SIZE_MB` | `50` | upload size limit |
| `CONFIDENCE_THRESHOLD` | `0.6` | segments below this are marked `[LOW CONF]` |
| `TEMP_FILE_MAX` | `50` | most temp report files kept by the rolling cleanup |
| `TEMP_FILE_GRACE_SECONDS` | `600` | temp files younger than this are never swept (`0` turns it off) |
| `GRADIO_CACHE_CLEAN_SECONDS` | `3600` | how often, and after what age, Gradio's upload cache (raw audio) is swept |
| `LLM_MAX_TRANSCRIPT_CHARS` | `60000` | longest transcript sent to the LLM; longer ones are truncated (logged) |
| `LLM_MAX_TOKENS` | `2048` | most output tokens per LLM call |
| `SHOW_PROGRESS_TAB` | `false` | shows the Build Progress tab (build history; off on the public demo) |

### LLM providers

Set `LLM_PROVIDER`; the matching key goes in your local `.env` file, never in the repo:

| `LLM_PROVIDER` | Key variable | Model variable (default) | Notes |
|---|---|---|---|
| `groq` | `GROQ_API_KEY` | `GROQ_MODEL` (`openai/gpt-oss-120b`) | Free tier, about 8K tokens per minute |
| `gemini` | `GOOGLE_API_KEY` | `GEMINI_MODEL` (`gemini-3.5-flash-lite`) | Used when `LLM_PROVIDER` is unset. Free tier; Lite models answer in about 1 s, full Flash models are often overloaded |
| `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL` (`gpt-4o`) | Paid |
| `anthropic` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` (`claude-haiku-5-5`) | Paid only, no free tier; Haiku is the cheapest Claude tier |
| `mock` | none | none | Fixtures for CI and Docker smoke tests only; never a real analysis |

The models first suggested for this kind of project (Gemini 2.0 Flash, Llama 3.3 70B) are retired,
so the defaults above moved to current models; every model name can be overridden by its variable.

Switching provider is a restart with a different `LLM_PROVIDER`; the app never falls back to
another provider on its own. Free tiers have small per-minute limits, so a rate-limited call ends
with a clear "rate limited" message rather than hanging. Lower `LLM_MAX_TRANSCRIPT_CHARS` and
`LLM_MAX_TOKENS` if you hit a token limit.

The redacted transcript is sent to the provider you choose (and to LangSmith if tracing is on),
so check that provider's data-use terms, especially on free tiers.

Two manual tools use your own key and spend a little quota, so run them yourself:

```
make check-models   # one tiny structured call per provider that has a key; OK or FAIL <ErrorClass>
make eval           # eval harness: asks to confirm, then runs the LLM samples and writes docs/eval.md
```

Set a real `LLM_PROVIDER` and its key before `make eval`: with the shipped `mock` it runs the
fixtures and still overwrites the published `docs/eval.md`. For a dry run, write elsewhere:
`python scripts/eval.py --out /tmp/eval.md`.

### Database encryption (optional)

If `DB_ENCRYPTION_KEY` is set, the app sends `PRAGMA key` on each SQLite connection. That only
encrypts the file with an SQLCipher build of SQLite. The standard `sqlite3` in the Docker image is
not SQLCipher, so there the key is **ignored with a warning** and the database stays unencrypted.
The database holds redacted text only.

### Deploying to the Space

`make deploy-space` pushes a clean export to your private Hugging Face Space (`<owner>/<space>`).
Before the first deploy:

1. Create a private Space with the Docker SDK.
2. Log in with `hf auth login` (or export `HF_TOKEN`); the token is read through
   `huggingface_hub` and never printed.
3. Set `HF_SPACE_ID=<owner>/<space>` in your local `.env`.
4. In the Space settings, set `LLM_PROVIDER` and that provider's key as secrets or variables.

`scripts/deploy_space.sh --dry-run` builds the export without pushing and prints its path. The
Space also needs the `SESSION_ID_SALT` secret: at least 32 random characters, set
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
  for a demo. Running locally, the chosen model (`tiny` included) is downloaded to the Hugging Face
  cache on the first start, so the first `make run` needs network access. The Docker
  image sets `HF_HUB_OFFLINE=1` and only bakes in `tiny`, so a bigger model there must be baked in
  at build time, or the image run with `HF_HUB_OFFLINE=0`.
- CTranslate2 has no Apple MPS backend, so on a Mac the app runs on the CPU with `int8`.

To run on a GPU (for example a T4 Space), use hardware with an NVIDIA GPU and a CUDA 12 runtime
with cuDNN that CTranslate2 can load, then set `WHISPER_MODEL_SIZE=large-v3`. The Dockerfile in
this repository is CPU-only (`python:3.11-slim`), so a GPU deployment needs a CUDA base image or
the CUDA libraries added to it. The startup log line `whisper model loaded` reports the size,
device and compute type that were chosen.

## Usage

*The screenshots in this README come from a local Docker run with the mock provider (`LLM: mock (fixtures)`) and cached samples, so the footer version and the scores are illustrative; real-model numbers are under [Evaluation](#evaluation).*

Open the app (`make run`, or the Docker image) and use the tabs. A header at the top says what the
app produces and its limits. Upload an audio file or pick a bundled sample (WAV, MP3, FLAC or M4A,
up to 50 MB and 60 minutes for every format; the format is read from the file's first bytes, not
its name). On the public Space a banner reminds you not to upload real
calls; analyses are limited per session and per day, and the six bundled samples are already
analysed so History and Observability are not empty.

### Analyze a call

Pick `01_normal.mp3` (or upload your own) and press **Analyze Call**. The tab shows the speaker-labelled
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

Card numbers, SSNs, emails and phone numbers (also when spoken as digit words) become labels such
as `[REDACTED_CREDIT_CARD]`; a value the redactor matches never reaches the screen, the logs, the
audit log or the cache. Matching is pattern-based and can miss unusual formats (see
[Limitations](#limitations-and-trade-offs)). The optional **Caller ID** and **Department**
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
file that is not audio (`text_as.wav`, in the dropdown on a local run; in Docker, upload it from
`data/samples/`) also fails, with the list of supported formats.

![An injection attempt blocked before any LLM call](docs/images/analyze-injection.png)

### History

**All MP3 History** (the tab name comes from the original brief; it lists calls in every
supported format) lists the past calls (time, file, status, score, flags). Select a row to see
that call's PII-redacted, speaker-labelled transcript, summary and QA, and to download its reports. On the Space you
see only your own session's calls plus the seeded samples.

![The call history with a selected call](docs/images/history.png)

### Observability

**Observability** shows call counts, success rate, the average QA score, the compliance flag
total, the recent audit events and whether LangSmith tracing is on (off by default; when on, only
nodes after PII redaction are traced).

![Counts, scores and recent audit events](docs/images/observability.png)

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
do not share it. Uploaded audio is not redacted: it stays in Gradio's upload cache until it is
older than `GRADIO_CACHE_CLEAN_SECONDS` (default 3600) and the next sweep runs, so up to about
two hours.

### Live checks

`scripts/smoke.py` drives a running app through the Gradio API. `M=M7` runs every check (the
release set); a lower number runs the subset for an earlier build stage (SPEC §15). Without `M=`
only the page-load, version and tab checks run (M0). `URL=` accepts a local, Docker or Space URL; without
it the script targets the Space named by `HF_SPACE_ID`. Exit codes: 0 pass, 2 build or deploy
failure, 3 version mismatch, 4 assertion failure.

```
make smoke URL=http://127.0.0.1:7860 M=M7
```

Mutation testing on `src/security` and QA scoring (`src/agents/qa_scoring.py`) is manual and slow:
`make mutation`.

## Tests

```
make test              # unit + security
make test-integration  # integration
make test-all          # all suites with coverage (fails under 90%)
pytest tests/ -v       # every suite, verbose (inside the activated .venv)
```

The suite has over 2,200 tests (unit, integration and security). Tests need no API
keys and no network, run in random order, and must keep line coverage at or above 90% (CI fails
below it). Any deprecation, future, user or runtime warning that is not listed (with a reason) in
`pyproject.toml` fails the run, so the suite reports none. Where to look for the security tests:

- injection payloads and benign controls: `tests/security/test_prompt_injection.py`
- PII formats, several per type, embedded in sentences: `tests/security/test_pii_detection.py`
- no PII in logs, the audit log or traces: `tests/security/test_no_pii_in_logs.py`

## Data and dependencies

### Sample calls

The synthetic sample calls in `data/samples/` are committed. They were rendered with Kokoro-82M
(Apache-2.0 model and voices) through the `kokoro-onnx` package, with one voice for the Agent and
one for the Customer, and encoded with ffmpeg. To regenerate them (any OS, one-off, no make
target), use a separate virtual environment so the hash-locked `.venv` stays untouched:

```
python3.11 -m venv /tmp/kokoro && /tmp/kokoro/bin/pip install kokoro-onnx
/tmp/kokoro/bin/python scripts/make_samples.py --model kokoro-v1.0.onnx --voices voices-v1.0.bin
```

The model and voices files come from the kokoro-onnx releases.

### Dependency advisories

`pip-audit` runs in CI on pull requests, on pushes to `main` and weekly. 74 advisory IDs are
accepted on purpose and listed with reasons in `.pip-audit-ignore` (59 pillow, 7 gradio,
5 starlette, 3 cryptography), with a re-triage date of 2027-03-01. The pillow, gradio and
starlette fixes need Gradio 6, while this app stays on Gradio 5.x. `cryptography` stays below 49
because 49 ships no Intel-macOS wheel, and the single hash-pinned lock applies that cap to the
Linux image too.

## Evaluation

`make eval` (manual, uses your key) runs the five LLM samples three times and writes `docs/eval.md`:
QA score mean and variance, determinism, flag accuracy (reported as "Flag precision": correct flags and correct no-flags), supervisor routing, score/flag consistency,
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
Python fail-safe. "Score/flag consistent" counts how often the model's own answer gave a critical
flag exactly when compliance was 1 (and only then); the fail-safe corrects the rest before routing.

Run: 2026-12-04, `gemini-3.5-flash-lite`, 3 runs per sample, 30 LLM calls (2.00 per analysis, so no retries). `04_injection` is blocked before any LLM call, so it has no scores. `02_pii_card`
has no expected flag or routing label, so it shows `n/a` there. Runs 2 and 3 of each sample reuse
the first transcript from the cache, so each WER value is one Whisper pass.

## Limitations and trade-offs

- **PII redaction is pattern-based** and covers four types: SSN, card, email and phone. Names,
  addresses, dates of birth, account numbers and unusual formats (for example a 15-digit card
  split 4-4-4-3, or many non-US phone formats) are not redacted, so they reach the LLM provider
  and the database. The demo banner asks people not to upload real calls for this reason.
- **The injection check is English regex** with 22 named patterns that are public in the code.
  Paraphrases and other languages get through. What limits the damage is the rest of the design:
  the transcript is passed as untrusted data in a delimited block, the overall score is computed
  in Python, and a compliance score of 1 always forces supervisor review. A blocked call shows the
  matched pattern names, which also tells a tester which phrasing was caught.
- **Speaker labels are a heuristic** (voice pitch, then phrases and pauses), not trained
  diarization, and work for two-speaker calls.
- **English only.** Whisper runs with `language="en"`.
- **No Apple GPU.** CTranslate2 has no MPS backend, so a Mac runs on the CPU.
- **The demo Space keeps no lasting state.** Its database is in `/tmp`, so history and the cache
  are lost on a restart.
- **Database encryption needs SQLCipher,** which the Docker image does not include (see
  [Database encryption](#database-encryption-optional)).
- **Screenshots use the mock provider;** real-model results are in [Evaluation](#evaluation).

SPEC §2 lists what is out of scope on purpose, and SPEC §17 the threats and their mitigations.

## Troubleshooting

- **The app does not start on the Space:** `SESSION_ID_SALT` is missing or shorter than 32
  characters.
- **"rate limited":** free provider tiers allow few requests per minute; wait a minute, or lower
  `LLM_MAX_TRANSCRIPT_CHARS` and `LLM_MAX_TOKENS`. The app never switches provider on its own.
- **A real provider fails at once:** its key is missing or wrong in `.env`; `make check-models`
  shows `OK` or `FAIL <ErrorClass>` per provider.
- **Port 7860 is busy:** Gradio picks the next free port and prints it; stop the other app to
  keep 7860.
- **`make install` fails a hash check:** the lock is built for one platform set; on an unusual
  platform regenerate it with `make lock`.
- **The first start is slow or fails offline:** the Whisper model is being downloaded (see
  [GPU deployment notes](#gpu-deployment-notes)).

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
