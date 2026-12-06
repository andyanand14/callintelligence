# CallIntelligence — AI quality review for call center calls (capstone)

> **For outside readers:** this is the working instruction file used to build the project with Claude Code as a course capstone.
> Local-only files it mentions (STATE.md, ADRs, reviews, course sources) are not in the repo.

**What it does:** audio of a support call → speaker-labelled transcript → PII redaction + injection check → LLM summary + 5-dimension QA score → PDF/JSON report, SQLite history, observability dashboard.
Built as a LangGraph pipeline with a Gradio UI.

- **Spec (what to build, REQ IDs, acceptance):** `docs/spec/SPEC.md`. Code follows the spec; change the spec first (ADR + version bump).
- **Playbook:** `docs/process/ORCHESTRATOR-PROMPT.md` covers milestones, slices, reviews, releases, the window mode and resume.
- **Current state:** `docs/progress/STATE.md` (local, git-ignored). Read it first every session; say "resume" (or type `/ec-resume`, available after M0 S1, not the built-in `/resume`) to continue.
- **Context:** aim for ≤ 150k tokens per slice (≤ 250k for a milestone gate; never past 300k of the 350k ceiling; on a 1M window self-capped at 350k; on a 200k window use 100k/150k/170k, see ORCHESTRATOR R5); one slice per session, then `/clear` and resume. Read SPEC by § (grep + line ranges), never whole. Local `.md` files (`STATE.md`, `PLAN.md`, slice cards) are the memory.
- **Quick refs:** milestone gate is ORCHESTRATOR §7 · window mode §6.0 · learning mode §6.1 step 8 (default ON) · git conventions §14.

## Sources of truth
- **Requirements:** `docs/source/requirements.md` (the course problem statement, converted to Markdown).
- **Rubric:** `docs/source/rubric.md`. Target the top rubric band; track progress in the local `docs/reviews/RUBRIC-MATRIX.md`.
- **Milestones and FAQ:** `docs/source/milestones.md`.
- All three are local only: the learner adds the course files to `docs/source/` at setup, and the first session converts them to these generic names (git-ignored).
- **Precedence:** rubric > requirements > milestones doc > SPEC. Record decisions in `docs/decisions/ADR-*.md` (local, git-ignored).
- `docs/source/` is git-ignored (course material). Never open any reference solution repo before v1.0.0.

## Stack
- **Language:** Python 3.11 in Docker and CI; `pyproject.toml` allows 3.11–3.12
- **Pipeline:** LangGraph, faster-whisper, Pydantic v2
- **Storage:** SQLite + SQLAlchemy
- **UI and reports:** Gradio 5, ReportLab, mutagen
- **LLM providers:** langchain-openai, langchain-google-genai, langchain-groq, langchain-anthropic; LangSmith tracing optional
- **Tooling:** pytest (+ pytest-cov, pytest-socket, pytest-randomly, mutmut), ruff + pre-commit + gitleaks, pip-audit
- **Container:** Docker on python:3.11-slim (pinned by digest) with ffmpeg

## Layout
The full tree, which milestone creates each item, and what may go public are in **SPEC §21**. In short:
```
app.py                 # thin entrypoint, < 50 lines
src/ui/                # Gradio tabs only (wiring, no logic)
src/services/          # progress.py, pipeline.py (M1 → process_call at M5), demo_limits.py, views.py, seed.py, history.py, observability.py
src/agents/            # intake, transcription, summarization, qa_scoring, report, steps (make_steps, M5); prompts/*.md
src/graph/             # state.py (contracts, leaf module), edges.py, workflow.py
src/security/          # injection_detector, pii_redactor, audit
src/database/          # models.py (3 tables), connection.py
src/utils/             # build_info, config, audio, pii_patterns, temp_files, formatters, llm_factory, mock_fixtures/
tests/unit|integration|security/ + conftest.py
scripts/               # version.sh, deploy_space.sh, smoke.py, public_check.py, make_samples.py, eval.py
data/samples/          # synthetic calls (committed); data/audio/ and data/*.db are git-ignored
docs/spec/             # SPEC.md — what to build
docs/process/          # ORCHESTRATOR-PROMPT.md — how the build is run
docs/                  # source (git-ignored), plan, progress, decisions, reviews, learn, architecture.md, eval.md, images/ (M7 screenshots)
```
Root files (Makefile, Dockerfile, `.github/`, `.claude/commands/`, dotfiles): see SPEC §21.1. New folders or files outside SPEC §21 need a spec change first.

## Commands
```
make install           # hashed lock (requirements.lock), then pip install -e ".[dev]", then pre-commit install
make test              # unit + security
make test-integration  # integration
make test-all          # all suites + coverage (fails under 90%)
make lint / make format
make run               # python app.py → http://localhost:7860
make clean
make smoke             # manual: live checks; M=M<n> (default M0; M6/M7 = the 7 journeys UJ1–UJ6 + UJ3b); URL=<url>, else the Space from HF_SPACE_ID
make mutation          # manual: mutmut on src/security + src/agents/qa_scoring.py in a temp copy (slow)
make eval              # manual: eval harness → docs/eval.md
make lock              # regenerate requirements.lock with hashes (needs network)
make clean-clone       # manual: clone HEAD to a temp dir, run install, test-all and docker build
make check-models      # manual: one tiny call per provider
make docker-build      # build the image (Whisper tiny baked in)
make docker-run        # run it with --env-file .env on :7860
make deploy-space      # export clean tree → HF Space remote (window rules apply)
make public-check      # scan for secrets, personal details, course text (runs in CI)
```

## Product rules P1–P11 (graded — never break; cite by number)
- **P1** Redact PII (SSN, card, email, phone) **before any LLM call**, in full text **and every segment**. Collect all matches first, then replace right-to-left, using labels like `[REDACTED_SSN]`.
- **P2** The injection detector has ≥22 named regex patterns and runs **before any LLM call**. A match routes to the error node and returns the pattern names.
- **P3** QA `overall_score` is computed in Python as Σ(score × weight), with weights professionalism 0.15, empathy 0.20, problem_resolution 0.30, compliance 0.20, communication_clarity 0.15. **The LLM's value is discarded.**
- **P4** Audio format is detected by **magic bytes** (first 12 bytes). WAV duration is checked **before** the size gate. Limits are 50 MB and 60 min; only wav, mp3, flac and m4a are accepted.
- **P5** Whisper is a module-level singleton loaded once at startup. Its defaults are `beam_size=1, vad_filter=True, vad_parameters={"min_silence_duration_ms":300}, condition_on_previous_text=False, word_timestamps=True, language="en"`. It uses CUDA with float16 when available, otherwise CPU with int8. Env vars may override the model size, beam size and device; the defaults above are what get graded.
- **P6** The workflow is compiled once at startup and errors are isolated per node. The error node falls back in this order: `state["error"]`, then `intake.validation_error`, then a default message.
- **P7** Every LLM call uses `with_structured_output(Model)`, with prompts in `src/agents/prompts/*.md`.
  - **Untrusted input:** the transcript goes in a delimited data block, and the system prompt says it is untrusted data.
  - **Retries:** use `min(2**attempt, 10)` s backoff with up to 3 retries after the first call, on retryable errors only (429, 5xx, timeout, invalid structured output). When a retry follows a validation failure, add the Pydantic error to the prompt. Non-retryable errors (auth, 400) fail immediately. Raise a custom error when retries run out.
  - **Rate limits:** repeated 429s end in a clear "rate limited" error. Never switch providers silently.
  - **Size limits:** `LLM_MAX_TOKENS` and `LLM_MAX_TRANSCRIPT_CHARS` come from env. Truncation is logged and tested.
  - **Test provider:** `LLM_PROVIDER=mock` exists for CI and Docker smoke tests only.
- **P8** The audit log is append-only, with no update or delete path. The DB is accessed through a cached sessionmaker and `session_scope`.
- **P9** All config comes from env vars (`src/utils/config.py`, frozen dataclass) and is documented in `.env.example`. No hardcoded keys, model names, base URLs or timeouts.
- **P10** Temp files are cleaned up on a rolling basis, with a configurable cap (default 50). Structured `logging` covers model load, pipeline events and LLM retries.
- **P11** Data hygiene. Raw (unredacted) transcript text, PII and keys never appear in logs, the audit log, error messages or traces. LangSmith tracing is **off by default**; when on, it is attached only to nodes after `pii_redact_step`. `tests/security/test_no_pii_in_logs.py` proves this.

## Engineering rules
- **TDD:** write the failing test first.
- **Mocking:** tests never touch the network, a real LLM or a real Whisper model. Mock `src.agents.transcription._get_whisper_model` and `get_llm`, and patch `time.sleep`.
- **Coverage:** ≥ 90% line on `src/`, with branch coverage reported. Only `src/ui/*` is omitted, and it holds wiring only.
- **Mocks:** build them from the real Pydantic models with `spec=`/`create_autospec`. Run tests in random order. A flaky test gets fixed or deleted, never quarantined.
- **Break-check:** each P-rule has at least one test that fails if the guard is removed.
- **Code style:** type hints, `logging` (never `print`), small pure functions.
- **Library docs:** check current docs (context7) before using LangGraph, Gradio, faster-whisper or langchain APIs.
- **Slices:** 1–2 h each, on branch `m<n>/s<k>-<name>`, one PR per slice, conventional commits.
- **Subagents:** never commit, push, open PRs, or read `.env` / `HF_TOKEN`.

## Git & check-in rules
- **Check-in window** (hours set in the learner's global CLAUDE.md, outside this repo). While it is closed, no check-ins: no commit, push, merge, rebase, tag, PR create/merge, release or Space push.
  - Days exempted by the learner's global rules (outside this repo) are unrestricted.
  - A hook enforces this. Never work around it.
- **While the window is closed:** work on `m<n>/wip`, run `git add -N .`, save `.queue/M<n>-S<k>.patch`, and record the slice, its file list and work date in the `STATE.md` queue. Drain in milestone order, then FIFO, at the next open window (ORCHESTRATOR §6.0). Tags and releases also go out in milestone order.
- **Visibility:** the repo and the HF Space stay **private** until the v1.0.0 release, which needs the learner's explicit yes.
- **Everything committed becomes public** at v1.0.0 (SPEC §21.4): no personal details, home paths, course text or reference-solution links; repo-relative paths only.
- **Never commit:** `BUILD_INFO` (generated), `docs/decisions/` (ADRs), `docs/progress/progress.json`, `.env`, `.claude/settings.local.json`, `.public-check.local`, `docs/progress/STATE.md`, `docs/progress/daily/`, keys, `data/audio/`, `data/*.db`, model caches, `docs/source/`, `.queue/`, `docs/reviews/` (all reviews, scores and the rubric matrix are private), `docs/learn/` (local study notes), `docs/plan/`, deploy logs and the Space ID (local `.env` only). No HF account name or Space ID in any tracked file; use `<owner>/<space>` (one exception after the public flip: the demo link in README.md, SPEC §21.4).
- **Check in only what the product needs:** the allowlist in SPEC §21.3. Show `git status --short` before every check-in; anything off the list stays local.
- **Secrets stay out of chat:** never ask for them. The learner sets them via `.env`, `gh auth login`, `hf auth login` or Space secrets.

## Keep current
- **Every slice:** `docs/progress/progress.json` (single status source, local, git-ignored; copied into deploys), `STATE.md` and `daily/YYYY-MM-DD.md` (local, git-ignored), and the learning note `docs/learn/M<n>-S<k>.md` (local, git-ignored).
- **Every milestone:** `docs/reviews/` and `RUBRIC-MATRIX.md` (local only), `CHANGELOG.md` and the release notes.
- **When behaviour changes:** `README.md` and `docs/architecture.md`.
- **When a decision is made:** an ADR.

## Review history
The orchestrator prompt and the spec were reviewed repeatedly before use; milestone gates have their own review. All review material lives in `docs/reviews/`, which is local and git-ignored: never check it in or quote it in PRs, releases or the Space.
