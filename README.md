# CallIntelligence — AI quality review for call center calls

Turns a support call recording into a speaker-labelled transcript, a PII-redacted summary and a QA score.
Built as a LangGraph pipeline with a Gradio UI.

## Status

M5: the app runs the whole LangGraph pipeline on a call: speaker-labelled, PII-redacted transcript,
prompt-injection block, LLM summary, five-dimension QA score, supervisor routing for critical
compliance flags, and a PDF and JSON report you can download. Every call is saved to a SQLite
database that survives restarts. The History and Observability views arrive in a later milestone.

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
- The sample dropdown works in local Docker only. Samples on the Space and the seeded demo
  history arrive in M6 (SPEC v1.36, ADR-020).
- The M3 live check does the M0, M1 and M2 checks, then uploads `01_normal.mp3` (Agent and
  Customer lines), `02_pii_card.mp3` (a redaction label and no raw 13-16 digit run),
  `04_injection.mp3` (`failed` with a pattern name) and `01_normal.mp3` again (cached). It prints the
  time-to-ready and transcription seconds, warns above 60 s and fails above 120 s:

```
.venv/bin/python scripts/smoke.py --url http://127.0.0.1:7860 --milestone M3
```

- Mutation testing on the security package (manual, slow): `.venv/bin/mutmut run`, then
  `.venv/bin/mutmut results`.

### Database encryption (optional)

If `DB_ENCRYPTION_KEY` is set, the app sends `PRAGMA key` on each SQLite connection. That only
encrypts the file with an SQLCipher build of SQLite. The standard `sqlite3` in the Docker image is
not SQLCipher, so there the key is **ignored with a warning** and the database stays unencrypted.
The database holds redacted text only (P11).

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
| `make docker-run` | Run the image on :7860, with call records kept in the `callintelligence-data` volume |
| `make smoke` | Live smoke checks (manual) |
| `make check-models` | One tiny structured call per provider with a key (manual, uses your key) |
| `make eval` | LLM eval harness, writes `docs/eval.md` (manual, uses your key) |
| `make mutation` | Mutation tests on `src/security` in a temp copy of the repo (slow, manual) |
| `make public-check` | Scan for secrets, personal details, course text |
| `make lock` | Regenerate `requirements.lock` with hashes (needs network) |

`make check-models` and `make eval` are manual: they call your provider with your key and spend
quota, so CI and agents never run them.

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

## Testing

Tests need no API keys and no network, run in random order, and must keep line coverage at or above 90%.

## Configuration

All settings come from environment variables; see `.env.example` for the list.
GPU notes: added at M7.

### Deploying to the Space

`make deploy-space` pushes a clean export to your private Hugging Face Space. From v0.6.0 the
Space also needs the `SESSION_ID_SALT` secret: at least 32 random characters, set once in the
Space settings and kept stable (changing it separates earlier sessions). Without it the app does
not start. The deploy script only reminds you; it never reads or prints secrets.

## Licence

MIT, see [LICENSE](LICENSE).
