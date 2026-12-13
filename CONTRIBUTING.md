# Contributing to CallIntelligence

Thanks for helping. This project processes call recordings that can contain personal data, so a
few rules here are stricter than usual. They come first.

> [!IMPORTANT]
> Found a security problem (for example personal data reaching the LLM, or one demo visitor seeing
> another's calls)? **Do not open a public issue.** Follow [SECURITY.md](SECURITY.md) instead.

**Contents:** [Ground rules](#ground-rules) · [Questions and bugs](#questions-and-bugs) ·
[Set up](#set-up) · [Make a change](#make-a-change) · [Tests](#tests) ·
[Product rules](#product-rules-p1p11) · [Pull requests](#pull-requests) ·
[Where things live](#where-things-live)

## Ground rules

1. **No real call data, ever.** Use the synthetic sample calls in `data/samples/` and made-up test
   values like those in [SPEC §8](docs/spec/SPEC.md#8-pii-patterns-and-required-test-formats)
   (for example `4111 1111 1111 1111`, `jane@co.com`). Never attach real recordings or real
   transcripts to issues or pull requests.
2. **No secrets in the repository.** Keys go in your local `.env`, which git ignores. The
   pre-commit hooks and CI scan for secrets and personal details and block the commit.
3. **The product rules P1–P11 are never broken** ([below](#product-rules-p1p11)). If a change seems
   to need an exception, open an issue first.
4. **Documented behaviour changes start in the spec.** If your change alters what
   [docs/spec/SPEC.md](docs/spec/SPEC.md) or [docs/requirements.md](docs/requirements.md) says the
   product does, update the matching rows in the same pull request. The maintainer bumps the SPEC
   version and adds its change-log line when merging. Bug fixes that make the code match the docs
   need no spec change.

## Questions and bugs

- **Bugs and ideas:** open a GitHub issue. Include the version from the app footer, the steps, what
  you expected and what happened, and which sample call you used.
- **Questions:** open an issue with "Question:" at the start of the title.
- This is a small project maintained on a best-effort basis, so a reply can take some days.

## Set up

You need Python 3.11, `git`, `make` and [gitleaks](https://github.com/gitleaks/gitleaks) (the
pre-commit hook calls it, so commits fail without it; `brew install gitleaks`, or a binary from its
releases page). On Windows, use WSL. Docker is optional, and
`ffmpeg` is needed only to regenerate the sample calls. No API key is needed.

```
git clone https://github.com/<your-user>/callintelligence.git && cd callintelligence   # your fork
python3.11 -m venv .venv && source .venv/bin/activate
make install          # hashed lockfile, editable install with dev tools, pre-commit hooks
cp .env.example .env  # LLM_PROVIDER=mock: canned answers, no key, nothing sent out
make test             # unit + security suites, no network, no keys
make run              # http://localhost:7860
```

Fork the repository on GitHub first. `make install` and the first `make run` need network: the
install fetches packages, and the first run downloads the Whisper `tiny` speech model once.
`make help` lists every target. The [README](README.md#setup) covers real LLM providers, Docker
and GPUs.

## Make a change

1. **Agree the approach** in an issue for anything bigger than a small fix.
2. **Branch** from `main` in your fork, for example `fix/card-number-format`.
3. **Write the failing test first**, run it and see it fail, then write the code that makes it pass.
4. **Keep it small:** one concern per pull request.
5. **Check locally** before you push (with the virtual environment active):

   ```
   make format           # auto-fix formatting and most lint findings
   make lint             # ruff check + format check
   make test-all         # unit, integration and security suites with coverage (fails under 90%)
   make public-check     # secrets, personal details, files outside the published list
   ```

6. **Open a pull request** from your branch to `main`. Its title becomes the squashed commit, so
   use a conventional title: `fix: …`, `feat: …`, `docs: …`, `test: …` or `chore: …`.

A new file or folder outside the layout in
[SPEC §21](docs/spec/SPEC.md#21-repository-structure-how-it-grows-and-what-goes-public) needs a spec
change, and a new published path must be added to the allowlist in `scripts/public_check.py`, or
CI fails. No sign-off (DCO) or contributor agreement is required.

## Tests

| Rule | Why |
|---|---|
| No network: `pytest-socket` blocks it | Tests pass offline and with no keys |
| Never a real LLM or a real Whisper model: mock `get_llm` and `src.agents.transcription._get_whisper_model` | Fast, free and repeatable |
| Build mocks from the real Pydantic models (`spec=` or `create_autospec`) | A mock that drifts from the real interface fails loudly |
| Patch `time.sleep` in retry tests | No real waiting |
| Random order (`pytest-randomly`; the seed is printed) | No hidden order dependence. Repeat a run with `pytest --randomly-seed=<seed>` |
| A flaky test is fixed or deleted, never skipped | A skipped test protects nothing |
| Coverage of `src/` stays at or above 90% | Enforced by `make test-all` and CI |

- **Suites:** `tests/unit/` (one file per module), `tests/integration/` (the whole pipeline and the
  database) and `tests/security/` (injection, PII, audit log, no PII in logs). `make test` runs unit
  and security; `make test-all` adds integration and coverage.
- **One test:** `python -m pytest tests/unit/test_audio.py -k unsupported`.

## Product rules (P1–P11)

These are the product's promises. Each has a guard test that fails if its safeguard is removed;
if your change touches a rule, name it in the pull request and run its guard test. The full
table below is the contributor's version; the original wording is in [CLAUDE.md](CLAUDE.md), the
instruction file the project was built with (ignore the local files and workflow it mentions).

| Rule | Promise | Guard test |
|---|---|---|
| P1 | SSN, card, email and phone are redacted **before any LLM call**, in the full text and every segment | `tests/integration/test_pii_never_reaches_llm.py`, `tests/security/test_pii_detection.py` |
| P2 | The injection check (at least 22 named patterns) runs **before any LLM call**; a match stops the call | `tests/security/test_prompt_injection.py`, `tests/integration/test_pipeline_order.py` |
| P3 | The overall QA score is computed in Python from fixed weights; the model's value is discarded | `tests/unit/test_qa_scoring.py` |
| P4 | Audio format is detected from the file's first bytes; size and duration limits apply | `tests/unit/test_audio.py` |
| P5 | The speech model is loaded once at startup with fixed default settings | `tests/unit/test_transcription.py` |
| P6 | The workflow is compiled once; each step handles its own errors | `tests/unit/test_workflow.py`, `tests/unit/test_error_node.py` |
| P7 | Every LLM call uses validated structured output, prompts in `src/agents/prompts/`, bounded retries, and never switches provider silently | `tests/unit/test_llm_retry.py`, `tests/unit/test_prompts.py` |
| P8 | The audit log is append-only | `tests/security/test_audit.py` |
| P9 | All configuration comes from environment variables, documented in `.env.example` | `tests/unit/test_config.py` |
| P10 | Temporary files are cleaned up; key events are logged | `tests/unit/test_temp_cleanup.py` |
| P11 | Raw transcripts, personal data and keys never appear in logs, audit entries, errors or traces | `tests/security/test_no_pii_in_logs.py` |

## Pull requests

- Fill in the [pull request template](.github/pull_request_template.md): what changed and why, the
  `REQ-*` IDs and product rules it touches, and the tests you added.
- `main` is protected: changes land only through a pull request. The `lint`, `test`, `docker` and
  `gitleaks` checks must pass, the branch must be up to date with `main`, review comments must be
  resolved, and the maintainer must approve before it can merge. CI also runs a dependency audit
  (`audit`).
- For a first-time contributor, CI starts after the maintainer approves the workflow run. Reviews
  are best-effort, with no guaranteed response time.
- When behaviour changes, update the README, [docs/requirements.md](docs/requirements.md) and
  [docs/architecture.md](docs/architecture.md) as needed, and add a line under **Unreleased** in
  [CHANGELOG.md](CHANGELOG.md).

## Where things live

| You want to change | Look in |
|---|---|
| What the product must do | [docs/requirements.md](docs/requirements.md), then [docs/spec/SPEC.md](docs/spec/SPEC.md) §3.1 |
| The pipeline steps and routing | `src/graph/`, `src/agents/` |
| Redaction or the injection check | `src/security/`, `src/utils/pii_patterns.py` |
| The prompts | `src/agents/prompts/` |
| The UI | `src/ui/` (wiring only) and `src/services/` (the logic it calls) |
| Settings | `src/utils/config.py` and `.env.example` |
| Diagrams | [docs/architecture.md](docs/architecture.md) |

By contributing you agree that your contribution is licensed under the [MIT licence](LICENSE).
