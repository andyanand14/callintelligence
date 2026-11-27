# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-26

Milestone M0: foundation, live hello world, walking skeleton.

### Added
- Project skeleton: `src/` layers (ui, services, utils), Makefile with every target, hash-pinned `requirements.lock`.
- Hello-world Gradio app with a version + commit footer, then a tab shell (Analyze, History, Observability) and a
  Build Progress tab; `app.py` is a thin entrypoint.
- Deploy to a private Hugging Face Space and a live smoke check (`scripts/smoke.py`).
- Local gates: pre-commit (ruff, gitleaks, public-check), pytest guards (no network, patched sleep, per-test DB,
  random order), `scripts/public_check.py`.
- CI on GitHub Actions: lint, tests with coverage ≥ 90%, pip-audit, Docker build and smoke, gitleaks; Dependabot.
- Production Dockerfile: `python:3.11-slim` pinned by digest, ffmpeg, non-root user, Whisper `tiny` baked in.
- Synthetic two-voice sample calls and invalid inputs (`scripts/make_samples.py`, `data/samples/`).
- Layer import rules test, MIT licence, README with make targets and layout.

### Security
- `pip install --require-hashes` for the runtime lock; the deploy scans the copied progress file before shipping.
- Known, unreachable upstream CVEs are listed in `.pip-audit-ignore` and reviewed at every milestone.
