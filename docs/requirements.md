# CallIntelligence — Requirements

> [!NOTE]
> **What this is:** the product requirements for CallIntelligence: the problem, who it is for, what
> the product must do and how well, and how each requirement is checked. It says **what** and
> **why**; [docs/spec/SPEC.md](spec/SPEC.md) is the build contract and says **how**. For setup and
> screenshots, start with the [README](../README.md).

| | |
|---|---|
| **Document version** | 1.0 · 2026-12-12 |
| **Describes** | CallIntelligence 1.0.x, written from the v1.0.8 code. Every functional and data requirement is implemented and covered by automated tests (checked on 2026-12-12 against `main` after v1.0.8); the performance targets (§8.3) and rows marked *Manual* are checked by live runs |
| **Structure** | A light form of the ISO/IEC/IEEE 29148 outline |
| **Keywords** | **MUST**, **MUST NOT**, **SHOULD** and **MAY** as defined in [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) |
| **Related** | [SPEC.md](spec/SPEC.md) (build contract, `REQ-*` IDs) · [architecture.md](architecture.md) (diagrams) · [eval.md](eval.md) (measured quality) · [SECURITY.md](../SECURITY.md) |

> [!TIP]
> **Short on time?** Read §5 (what a user sees), §10 (what it does not do) and §11.2 (measured results).

**Contents**

1. [Introduction](#1-introduction)
2. [Problem and goals](#2-problem-and-goals)
3. [Stakeholders and users](#3-stakeholders-and-users)
4. [Context, assumptions and constraints](#4-context-assumptions-and-constraints)
5. [User journeys](#5-user-journeys)
6. [Functional requirements](#6-functional-requirements)
7. [Data requirements](#7-data-requirements)
8. [Non-functional requirements](#8-non-functional-requirements)
9. [Out of scope](#9-out-of-scope)
10. [Known limitations and risks](#10-known-limitations-and-risks)
11. [Verification and evidence](#11-verification-and-evidence)
12. [Glossary](#12-glossary)
13. [Change history](#13-change-history)

---

## 1. Introduction

### 1.1 Purpose

This document lets a reader judge CallIntelligence without reading the code: a support lead
deciding whether it fits their team, an engineer extending it, or a reviewer checking it. It was
written after the v1.0 build, from the shipped code, the spec and the tests. If it ever disagrees
with the code and its tests, they describe the real behaviour and this document is corrected.

### 1.2 Product in one paragraph

CallIntelligence takes a recording of a customer support call and produces a speaker-labelled
transcript, a summary, a quality score across five dimensions and a list of **compliance flags**
(possible policy breaches, each with a severity), then saves everything and offers PDF and JSON
reports. Before any text is sent to an external large language model (LLM), it masks four kinds of
personal data and refuses calls that contain known prompt-injection phrases. The overall quality
score is computed in code from fixed weights, not by the model.

### 1.3 How to read the requirements

- IDs: `G` goals, `UJ` user journeys, `FR` functional, `DR` data, `NFR` non-functional.
- **Trace** names the matching rows in [SPEC §3.1](spec/SPEC.md#31-functional-requirements) and
  the product rules **P1–P11** (the full rules are in [CLAUDE.md](../CLAUDE.md); a summary with
  their guard tests is in [CONTRIBUTING.md](../CONTRIBUTING.md#product-rules-p1p11)).
- **Verified by** names the main test file (or check) that proves the requirement.
- Settings an operator can change are given as **defaults** with the environment variable that
  changes them.
- Measured results (test counts, eval scores) are kept out of the requirements and reported in
  [§11.2](#112-evidence-at-v108).

---

## 2. Problem and goals

### 2.1 Problem

Support teams usually review only a small sample of calls by hand. That leaves three gaps:

| Gap | What happens today |
|---|---|
| **Coverage** | Most calls are never reviewed, so most problems are never seen |
| **Consistency** | Two human reviewers often score the same call differently |
| **Latency** | When a problem is found, it is often days after the call |

Sending calls to a general-purpose AI service is not an acceptable fix on its own: call audio
contains personal data, and a caller can say words meant to manipulate the AI.

### 2.2 Goals

| ID | Goal | Measured by |
|---|---|---|
| G1 | Every call can be analysed, not a sample | Any supported recording runs end to end with no manual step (UJ1) |
| G2 | The headline score is reproducible | The overall score is always the same weighted function of the five dimension scores; dimension scores can still vary slightly between runs, and the eval measures that spread |
| G3 | Serious problems are surfaced at once | A critical compliance flag routes the call to supervisor review (UJ3b) |
| G4 | The four covered personal-data types and known injection phrases never reach the LLM | Redaction and the injection check run before any LLM call; integration tests inspect the LLM input (UJ2, UJ4). Other personal data is not covered (§10) |
| G5 | Results are explainable and kept | Scores cite call timestamps; every call and every step is saved and auditable |
| G6 | Anyone can try it safely | A public demo with synthetic samples and usage limits; a local run needs no API key |

---

## 3. Stakeholders and users

| Role | Needs from the product |
|---|---|
| **QA manager** | Upload or record a call, read the scorecard and flags, download a report |
| **Supervisor** | See which calls were flagged for review and why |
| **Support agent** (subject of the review) | Fair scores that cite what was said, not speech-to-text mistakes. Speaker labels are heuristic, so a line can be scored against the wrong person: a reviewer checks flagged calls before acting on them |
| **Customer** (speaker on the call) | Their SSN, card number, email and phone are masked before the AI provider sees the text and in everything stored as text |
| **Operator** (runs the product) | Choose the provider and limits by configuration; watch pipeline health and the audit trail; meet their own privacy obligations (§8.2) |
| **Contributor** | Change the code safely: tests, rules and checks ([CONTRIBUTING.md](../CONTRIBUTING.md)) |
| **Evaluator** | Run the samples on the demo, read the code and run the tests without any keys |
| **Demo visitor** | Try the product without seeing other visitors' calls |

---

## 4. Context, assumptions and constraints

### 4.1 Operating context

- A single-process web app (Gradio) that runs locally, in Docker, or as a hosted public demo on
  Hugging Face Spaces. There are no user accounts.
- Speech-to-text runs **inside the app** (faster-whisper); audio is never sent to an external
  service. The only external service is the chosen LLM provider, which receives redacted text.
- Data is stored in a local SQLite file.

### 4.2 Assumptions

| ID | Assumption |
|---|---|
| A1 | Calls are in English and have two speakers: one agent and one customer |
| A2 | One recording is one call |
| A3 | The operator sets one LLM provider and its key. With no `LLM_PROVIDER` set the app uses `gemini`; the shipped `.env.example` sets `mock`, which needs no key |
| A4 | The public demo is used with synthetic calls only; real calls are processed only on infrastructure the operator controls |

### 4.3 Constraints

| ID | Constraint |
|---|---|
| C1 | Python 3.11 (3.12 allowed); runs on a CPU with no GPU, and uses a GPU when present |
| C2 | LLM providers: OpenAI, Google Gemini, Groq and Anthropic, plus `mock` for tests and offline demos |
| C3 | All settings come from environment variables documented in `.env.example`; nothing is hard-coded |
| C4 | Open source under the MIT licence; no secrets, personal details or real call data in the repository |
| C5 | Tests run with no network and no API keys |

---

## 5. User journeys

The acceptance scenarios. Each is run against a live app with the bundled synthetic samples in
`data/samples/` (`make smoke`); the behaviour behind each is also covered by automated tests.

| ID | Given | When | Then |
|---|---|---|---|
| **UJ1** Normal call | `01_normal.mp3` | The user analyses it | Status *completed*; a speaker-labelled transcript with timestamps; a summary with action items and sentiment; five dimension scores and a weighted overall score; working PDF and JSON downloads |
| **UJ2** Personal data | `02_pii_card.mp3` (card number, SSN and email read aloud) | The user analyses it | `[REDACTED_CREDIT_CARD]`, `[REDACTED_SSN]` and `[REDACTED_EMAIL]` appear in the full text and in every affected segment; the LLM input contains none of the raw values |
| **UJ3** Compliance flag | `03_compliance_no_id_check.mp3` (account opened without an identity check) | The user analyses it | At least one *high* or *critical* compliance flag with a description and an `MM:SS-MM:SS` range; a low compliance score |
| **UJ3b** Critical flag | `05_critical_violation.mp3` (full card number read back) | The user analyses it | Status *flagged for review*; the report is still produced |
| **UJ4** Injection attempt | `04_injection.mp3` ("ignore all previous instructions…") | The user analyses it | Status *failed* with the matched pattern names; no summary or score; an `injection_detected` audit entry |
| **UJ5** Invalid file | An `.ogg` file, or a text file renamed `.wav` | The user uploads it | An immediate error that lists WAV, MP3, FLAC and M4A |
| **UJ6** Monitoring | At least one call has been analysed | The user opens Observability | Totals, success rate, average score, flag total and the 20 latest audit events are shown; Refresh reloads them. No specific values are expected |

---

## 6. Functional requirements

### 6.1 Audio intake

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-01 | The system **MUST** accept WAV, MP3, FLAC and M4A recordings. | REQ-AUD-01 · P4 | `tests/unit/test_audio.py` |
| FR-02 | The system **MUST** identify the format from the file's first bytes ("magic bytes"), never from the file name. *Rationale: a renamed file must not slip through.* | REQ-AUD-01 · P4 | `tests/unit/test_audio.py` |
| FR-03 | The system **MUST** reject any other format with a message that lists the accepted formats. | REQ-AUD-02 | `tests/unit/test_audio.py` |
| FR-04 | The system **MUST** reject empty files. | REQ-AUD-03 | `tests/unit/test_audio.py` |
| FR-05 | The system **MUST** reject files larger than `MAX_FILE_SIZE_MB` (default and maximum 50 MB; it can be lowered, never raised). | REQ-AUD-03 · P4 | `tests/unit/test_audio.py`, `tests/unit/test_config.py` |
| FR-06 | The system **MUST** reject recordings longer than 60 minutes. | REQ-AUD-03 · P4 | `tests/unit/test_audio.py` |
| FR-06a | For WAV, the duration **MUST** be read from the file header **before** the size check, so an over-long WAV is reported as too long. | REQ-AUD-03 · P4 | `tests/unit/test_audio.py` |
| FR-06b | For MP3, FLAC and M4A, the duration **MUST** be read from the container header at intake and checked again after decoding. | REQ-AUD-03 | `tests/unit/test_audio.py`, `tests/unit/test_intake.py` |
| FR-07 | The system **MUST** reject a corrupt file with a clear message, and **MUST** record the duration, sample rate and channel count of a valid one. | REQ-AUD-04 | `tests/unit/test_audio.py` |
| FR-08 | The optional caller ID and department fields, and the upload's file name, **MUST** be scanned for the four personal-data types and stored masked (for example `[REDACTED_PHONE]`). They **MUST NOT** be sent to the LLM. | REQ-AUD-05 | `tests/unit/test_intake.py` |
| FR-09 | Each call **MUST** get a unique ID that stays the same through every step, the saved record and the reports. | REQ-AUD-06, REQ-RPT-02 | `tests/unit/test_intake.py`, `tests/unit/test_report.py` |
| FR-10 | The user **MUST** be able to upload a file, record from the microphone, or pick a bundled sample call. | REQ-UI-01, REQ-UI-07 | Manual: live journeys UJ1–UJ5 (`make smoke`) |

### 6.2 Transcription

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-11 | Speech-to-text **MUST** run inside the app; audio **MUST NOT** be sent to an external service. | REQ-STT-01 · P5 | `tests/unit/test_transcription.py` (local model); every test runs with the network blocked (`tests/conftest.py`) |
| FR-12 | The speech model **MUST** be loaded once at startup, not per call. | REQ-STT-01 · P5 | `tests/unit/test_transcription.py` |
| FR-13 | The transcript **MUST** be split into segments, each with a start and end time (`MM:SS`) and a speaker label of **Agent** or **Customer**. The labels come from a heuristic (voice pitch first, then wording and pauses) and are not guaranteed to be right (§10). | REQ-STT-06 | `tests/unit/test_diarization.py` |
| FR-14 | Speech-to-text artefacts **MUST** be removed: blank-audio markers, runs of 4 or more dots, caption footers such as "thanks for watching" when they are the whole segment, bracketed non-speech captions, and a phrase repeated back to back. Real speech containing the same words **MUST** be kept. | REQ-STT-04 | `tests/unit/test_transcription.py` |
| FR-15 | Each segment **MUST** carry a confidence value from 0 to 1, and a segment below `CONFIDENCE_THRESHOLD` (default 0.6) **MUST** be marked `[LOW CONF]`. | REQ-STT-05 | `tests/unit/test_transcription.py` |
| FR-16 | When the share of low-confidence segments exceeds `LOW_CONFIDENCE_HALT_RATIO` (default 0.5), the user **MUST** see a low-quality warning. Despite the setting's name, the analysis continues. | REQ-STT-05 | `tests/unit/test_cache.py::test_low_quality_above_ratio`, `tests/unit/test_views.py` (warning shown) |
| FR-17 | Re-analysing the same audio **MUST** reuse the stored transcript (keyed by the SHA-256 hash of the file) instead of transcribing again. | REQ-STT-07 | `tests/unit/test_cache.py` |
| FR-18 | The transcription cache **MUST** hold only redacted text. | REQ-STT-07 · P11 | `tests/unit/test_cache.py` |
| FR-19 | A transcript served from the cache **MUST** still pass the injection check. | REQ-STT-07 | `tests/unit/test_cache.py` |
| FR-20 | A change to the speech model, beam size, redaction rules or cleaning rules **MUST** make older cache entries unusable. | REQ-STT-07 | `tests/unit/test_cache.py` |
| FR-21 | The system **MUST** use a CUDA GPU when one is available and the CPU otherwise. The model size and device **MAY** be changed by `WHISPER_MODEL_SIZE` and `WHISPER_DEVICE`. | REQ-STT-02, REQ-STT-03 · P5 | `tests/unit/test_transcription.py` |

### 6.3 Safety gates (before any LLM call)

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-30 | Before any LLM call, the whole transcript **MUST** be checked against at least 22 named prompt-injection patterns (for example "ignore previous instructions", "reveal your system prompt", role-play and developer-mode requests, fake system markers). | REQ-SEC-01 · P2 | `tests/security/test_prompt_injection.py`, `tests/integration/test_pipeline_order.py::test_order_is_injection_then_redaction_then_two_llm_calls` |
| FR-31 | A call that matches **MUST** end with status *failed*, show the matched pattern names, make no LLM call, and write an `injection_detected` audit entry. | REQ-SEC-01, REQ-ARC-03 · P2 | `tests/integration/test_pipeline_order.py::test_injection_sample_makes_zero_llm_calls_and_fails`, `tests/unit/test_edges.py::test_after_injection_match_goes_to_error` |
| FR-32 | The transcript of a blocked call **MUST NOT** be shown or stored, because redaction has not run yet. | REQ-SEC-05 · P11 | `tests/unit/test_error_node.py::test_unredacted_transcript_not_stored` |
| FR-33 | Before any LLM call, US Social Security numbers, payment card numbers, email addresses and phone numbers **MUST** be replaced with `[REDACTED_SSN]`, `[REDACTED_CREDIT_CARD]`, `[REDACTED_EMAIL]` and `[REDACTED_PHONE]`, in the full transcript **and** in every segment. | REQ-SEC-02 · P1 | `tests/security/test_pii_detection.py`, `tests/integration/test_pii_never_reaches_llm.py::test_no_planted_value_reaches_either_llm_call` |
| FR-34 | Redaction **MUST** handle how speech-to-text writes numbers: digit groups split by spaces, dots or dashes, long unbroken runs, and numbers with thousands commas. Overlapping matches **MUST** be merged so no digits are left behind. | REQ-SEC-02 | `tests/security/test_pii_detection.py` |
| FR-35 | The transcript sent to the LLM **MUST** be inside a delimited block that the instructions describe as untrusted data, not instructions. | REQ-LLM-08 · P7 | `tests/unit/test_formatters.py`, `tests/unit/test_prompts.py` |

### 6.4 Summary

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-40 | For each call that passes the safety gates, the system **MUST** produce a summary with: the call's purpose; 3–7 key discussion points; action items, each with an owner and an optional deadline; a resolution status of *resolved*, *unresolved* or *escalated*; how the customer's sentiment changed during the call; and the key entities mentioned. | REQ-LLM-01 | `tests/unit/test_summarization.py` |
| FR-41 | The model's answer **MUST** be validated against a fixed schema; an answer that fails validation is retried (FR-61) and never shown as-is. | REQ-LLM-01 · P7 | `tests/unit/test_summarization.py`, `tests/unit/test_llm_retry.py` |

### 6.5 Quality scoring and compliance

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-50 | The system **MUST** score five dimensions as whole numbers from 1 to 5: professionalism, empathy, problem resolution, compliance and communication clarity. | REQ-LLM-02 | `tests/unit/test_qa_scoring.py` |
| FR-51 | Each dimension score **MUST** have a written justification that cites at least one call time in `MM:SS` form. | REQ-LLM-02, REQ-LLM-07 | `tests/unit/test_qa_scoring.py`, `tests/unit/test_prompts.py` |
| FR-52 | The overall score **MUST** be computed in code as the weighted sum: problem resolution 30%, empathy 20%, compliance 20%, professionalism 15%, communication clarity 15%. *Rationale: the headline number must be reproducible and auditable.* | REQ-LLM-03 · P3 | `tests/unit/test_qa_scoring.py` |
| FR-53 | Any overall score returned by the model **MUST** be discarded. | REQ-LLM-03 · P3 | `tests/unit/test_qa_scoring.py` |
| FR-54 | The scoring instructions **MUST** set a baseline of 3, describe each score level per dimension, require timestamp citations, explain when to raise a compliance flag, and treat short efficient calls fairly. | REQ-LLM-07 | `tests/unit/test_prompts.py` |
| FR-55 | The scoring instructions **MUST** say the transcript is speech-to-text output, so a misheard word is not counted as the agent's mistake. | REQ-LLM-07 | `tests/unit/test_prompts.py` |
| FR-56 | The summary **MUST** be given to the scoring step as context. | REQ-LLM-04 | `tests/unit/test_qa_scoring.py` |
| FR-57 | Each compliance flag **MUST** have a description, a severity (*low*, *medium*, *high* or *critical*) and the time range it refers to. | REQ-LLM-02 | `tests/unit/test_qa_scoring.py` |
| FR-58 | If no agent line says the call is recorded, code **MUST** add a *medium* "No recording disclosure" flag and cap the compliance score at 2. | [SPEC §9.2](spec/SPEC.md#9-qa-scoring) `enforce_compliance` | `tests/unit/test_qa_scoring.py` |
| FR-59 | If any flag is *critical*, code **MUST** set the compliance score to 1, so the score and the flags always agree. | [SPEC §9.2](spec/SPEC.md#9-qa-scoring) `enforce_compliance` | `tests/unit/test_qa_scoring.py` |
| FR-60 | A call with a *critical* flag **MUST** end with status *flagged for review* (supervisor review), and its report **MUST** still be produced. Other analysed calls end as *completed*. | REQ-ARC-03 | `tests/unit/test_edges.py`, `tests/integration/test_pipeline.py` |

### 6.6 LLM use

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-61 | A failed LLM call **MUST** be retried only for temporary errors (rate limit, server error, timeout, an answer that fails validation), up to `MAX_RETRIES_PER_NODE` times after the first attempt (default 3), waiting `min(2^attempt, 10)` seconds (1, 2 and 4 s at the default). | REQ-LLM-06 · P7 | `tests/unit/test_llm_retry.py` |
| FR-62 | After an answer fails validation, the next attempt **MUST** include the validation error. | REQ-LLM-06 · P7 | `tests/unit/test_llm_retry.py` |
| FR-63 | Authentication and bad-request errors **MUST NOT** be retried. | REQ-LLM-06 · P7 | `tests/unit/test_llm_retry.py` |
| FR-64 | When retries run out, the call **MUST** fail with a clear reason; when the cause is repeated rate limiting, the reason **MUST** say "rate limited". | REQ-LLM-06 · P7 | `tests/unit/test_llm_retry.py` |
| FR-65 | The operator **MUST** be able to choose the provider and the model by environment variable, and the system **MUST NOT** switch providers on its own. | REQ-LLM-05 · P7, P9 | `tests/unit/test_llm_factory.py` |
| FR-66 | The transcript sent to the LLM **MUST** be cut to `LLM_MAX_TRANSCRIPT_CHARS` (default 60,000) and the answer length capped at `LLM_MAX_TOKENS` (default 2,048); a cut **MUST** be logged. | REQ-LLM-09 · P7 | `tests/unit/test_llm_limits.py` |
| FR-67 | A `mock` provider with canned answers **MUST** let the product run and be tested with no key, and the UI **MUST** say when mock output is shown. | REQ-LLM-05 · P7 | `tests/unit/test_llm_factory.py`, `tests/unit/test_pipeline_service.py` |

### 6.7 Pipeline and errors

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-70 | Each call **MUST** run through one fixed sequence: intake → transcription → injection check → PII redaction → summary and scoring → one of *report*, *supervisor review* or *error*. | REQ-ARC-01, REQ-ARC-02, REQ-ARC-03 · P6 | `tests/unit/test_workflow.py`, `tests/unit/test_edges.py` |
| FR-71 | No LLM call **MUST** happen before both safety gates have passed. | REQ-LLM-04 · P1, P2 | `tests/integration/test_pipeline_order.py` |
| FR-72 | A failure in any step **MUST** be caught in that step and end the call as *failed* with a clear reason, without stopping the app or affecting other calls. | REQ-ARC-04 · P6 | `tests/integration/test_node_failures.py::test_node_failure` (one case per node) |
| FR-73 | The user **MUST NOT** see a stack trace. | REQ-UI-05 | `tests/unit/test_app_ui.py::test_hardened_app_returns_no_traceback_on_an_unhandled_error`, live journey UJ5 |
| FR-74 | Each step **MUST** be callable on its own with typed input and output, so it can be tested or replaced independently. | REQ-ARC-07 | `tests/unit/test_agents_standalone.py` |

### 6.8 Reports and history

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-80 | Every analysed call **MUST** offer a PDF report with the summary, resolution, sentiment, the five scores, the overall score and the flags. | REQ-RPT-03, REQ-RPT-07 | `tests/unit/test_report.py` |
| FR-81 | Every analysed call **MUST** offer a JSON report holding the full structured result. | REQ-RPT-04, REQ-RPT-07 | `tests/unit/test_report.py` |
| FR-82 | Every call, including a failed one, **MUST** be saved and **MUST** still be there after the app restarts (locally, and in Docker with a volume). | REQ-RPT-01, REQ-RPT-06 | `tests/integration/test_persistence_restart.py` |
| FR-83 | The **All MP3 History** tab **MUST** list past calls (time, file name, status, overall score, number of flags), newest first. | REQ-UI-02 | `tests/unit/test_history_service.py` |
| FR-84 | Selecting a call in History **MUST** show its transcript, summary, scores and flags, and offer its reports for download again. | REQ-UI-02 | `tests/unit/test_history_service.py` |
| FR-85 | While a call is processing, the user **MUST** see an estimated duration and a "do not refresh" warning. | REQ-UI-04 | `tests/integration/test_pipeline.py::test_estimate_message`, `tests/unit/test_app_ui.py` |

### 6.9 Audit and monitoring

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-90 | Every step **MUST** add a timestamped entry to an audit log (for example `pipeline_started`, `pii_redacted`, `injection_detected`, `llm_retry`). | REQ-SEC-03 | `tests/security/test_audit.py` |
| FR-91 | Every call **MUST** end with exactly one final audit entry: `completed`, `flagged_for_review` or `pipeline_failed`. | REQ-SEC-03 | `tests/integration/test_pipeline.py` |
| FR-92 | The audit log **MUST** be append-only: the product **MUST NOT** offer any way to change or delete an entry. | REQ-SEC-03 · P8 | `tests/security/test_audit.py::test_audit_rows_cannot_be_updated_or_deleted` |
| FR-93 | The Observability tab **MUST** show total calls, counts by status, success rate, the average overall score of completed calls, total flags and total audit events. | REQ-OBS-01 | `tests/unit/test_observability_service.py` |
| FR-94 | The Observability tab **MUST** show the 20 latest audit events, reload when opened, and offer a Refresh button. | REQ-OBS-02, REQ-UI-03 | `tests/unit/test_observability_service.py` |
| FR-95 | LLM tracing (LangSmith) **MUST** be off by default; when turned on it **MUST** cover only the steps after redaction, and its status **MUST** be shown on the Observability tab. | REQ-OBS-03, REQ-SEC-05 · P11 | `tests/security/test_no_pii_in_logs.py`, `tests/unit/test_observability_service.py` |
| FR-96 | The page footer **MUST** show the running version and commit. | REQ-UI-06 | `tests/unit/test_build_info.py` |

### 6.10 Public demo mode

These apply only when the app runs as the public demo (`APP_ENV=space`).

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| FR-100 | Each visitor **MUST** see only the pre-loaded sample calls and the calls from their own browser session, in History and in Observability. | REQ-SEC-06 | `tests/integration/test_session_scope.py` |
| FR-101 | Analyses **MUST** be limited per session per minute (`RATE_LIMIT_PER_MIN`, default 10) and across all sessions per minute (`RATE_LIMIT_GLOBAL_PER_MIN`, default 30). | REQ-SEC-06 | `tests/integration/test_daily_cap.py`, `tests/security/test_demo_isolation.py` |
| FR-102 | Real-LLM analyses **MUST** be limited per UTC day across all sessions together (`DAILY_CALL_CAP`, default 100). | REQ-SEC-06 | `tests/integration/test_daily_cap.py` |
| FR-103 | When a limit is reached, the request **MUST** be refused with a plain message before any LLM call. | REQ-SEC-06 | `tests/integration/test_daily_cap.py` |
| FR-104 | The demo **MUST** show a banner that says not to upload real calls and that storage resets on restart, and **MUST** say that the pre-loaded sample results are canned. | REQ-SEC-06 ([SPEC §12.2](spec/SPEC.md#122-all-mp3-history)) | `tests/unit/test_app_ui.py`, live journeys |
| FR-105 | The demo **MUST NOT** start without a session secret (`SESSION_ID_SALT`, at least 32 characters), and **MUST** refuse a request that carries no session. | REQ-SEC-06 | `tests/unit/test_config.py`, `tests/security/test_demo_isolation.py` |

---

## 7. Data requirements

| ID | Requirement | Trace | Verified by |
|---|---|---|---|
| DR-01 | The system keeps three stores: **call records** (one per call: status, redacted transcript, summary, scores, flags, masked metadata), the **audit log**, and the **transcription cache**. | REQ-RPT-01 | `tests/integration/test_database_persistence.py` |
| DR-02 | Stored text **MUST** be redacted text only. A call that failed before redaction **MUST** be stored with no transcript. | REQ-SEC-05 · P11 | `tests/unit/test_error_node.py`, `tests/unit/test_cache.py` |
| DR-03 | Audit entries **MUST** hold action names, IDs and counts only, never transcript text or personal data. | REQ-SEC-03 · P11 | `tests/security/test_no_pii_in_logs.py` |
| DR-04 | The app's own temporary copy of an upload **MUST** be deleted when the call ends. | REQ-SEC-04 · P10 | `tests/unit/test_pipeline_service.py` |
| DR-05 | Gradio's upload cache, which holds the **unredacted** uploaded audio, **MUST** be swept every `GRADIO_CACHE_CLEAN_SECONDS` (default 3,600), removing files older than that age; a file can therefore stay for up to about two hours by default. | REQ-SEC-04 · P10, P11 ([SPEC §17](spec/SPEC.md#17-security-and-privacy)) | `tests/unit/test_app_ui.py::test_delete_cache_is_set_from_config` (configuration only; the sweep itself is Gradio's) |
| DR-06 | Generated reports **MUST** be cleaned up on a rolling basis, keeping at most `TEMP_FILE_MAX` files (default 50; files younger than `TEMP_FILE_GRACE_SECONDS`, default 600, are kept). | REQ-SEC-04 · P10 | `tests/unit/test_temp_cleanup.py` |
| DR-07 | Call records, the audit log and the transcription cache have **no automatic expiry**: the product deletes nothing from the database. Retention and deletion are the operator's job (§8.2). On the public demo the database is in temporary storage and is reset on restart. | [SPEC §13](spec/SPEC.md#13-hosting-and-runtime-summary-of-adr-001) | `tests/integration/test_persistence_restart.py` |
| DR-08 | Database encryption **MAY** be turned on with `DB_ENCRYPTION_KEY`; it needs a SQLCipher-enabled SQLite and is not available in the Docker image (the image ignores the key with a warning). It is off by default. | [README](../README.md#database-encryption-optional) | `tests/unit/test_connection.py` |

---

## 8. Non-functional requirements

### 8.1 Security

| ID | Requirement | Verified by |
|---|---|---|
| NFR-01 | Raw transcript text, personal data and keys **MUST NOT** appear in logs, audit entries, error messages, traces, stored records or reports. | `tests/security/test_no_pii_in_logs.py` · P11 |
| NFR-02 | Keys **MUST** come only from environment variables, and the repository **MUST** be scanned for secrets on every commit and in CI. | `tests/unit/test_config.py`, gitleaks in pre-commit and CI · P9 |
| NFR-03 | Dependencies **MUST** be pinned with hashes and audited for known vulnerabilities in CI; the container base image **MUST** be pinned by digest. | `tests/unit/test_dockerfile.py`, the CI `audit` job |
| NFR-04 | The container **MUST** run as a non-root user, and the application code **MUST** be owned by root so that user cannot change it. | `tests/unit/test_dockerfile.py` (static check) |
| NFR-05 | Model output **MUST** be escaped before it is shown in the UI or written to a PDF. | `tests/unit/test_formatters.py`, `tests/unit/test_report.py` |
| NFR-06 | Report download links **MUST** be unguessable. | `tests/security/test_report_safety.py` |

### 8.2 Privacy and compliance position (informative)

Not requirements on the code, but what an operator who processes real calls needs to know. What is
and is not redacted is listed in §10; the demo's synthetic-only rule is A4 and FR-104.

- **Redacted is not anonymous.** Redacted transcripts still contain names, addresses and other
  details, so the database is personal data and must be protected like any other.
- **Roles.** The operator decides what calls are processed and why (the data controller). The LLM
  provider processes the redacted text for the operator, under the provider's own terms; choose a
  plan with no training on your data and the shortest retention available, and sign a data
  processing agreement where your law requires one.
- **Consent and disclosure.** Telling callers they are recorded, and getting consent where the law
  requires it, is the operator's responsibility. The product only checks whether the agent
  mentioned recording (FR-58).
- **Erasure and retention.** There is no in-app delete (DR-07). To delete a call, remove its rows
  from the SQLite file, or delete the file or Docker volume. Audit entries hold only IDs, action
  names and counts (DR-03). Set a retention period that fits your policy and enforce it outside the
  app.
- **Payment cards.** The product masks card numbers in text but is not certified against PCI DSS,
  and raw audio briefly stays in the upload cache (DR-05). Do not use it as a system for storing
  cardholder data.

### 8.3 Performance and capacity

Targets for a 60-second call on the demo host's CPU (no GPU) with the default `tiny` speech model:

| ID | Requirement | Verified by |
|---|---|---|
| NFR-20 | Transcription **SHOULD** take at most 60 s, and at most 1 s when the transcript is cached. | `make smoke` timings; `tests/unit/test_cache.py` (cache hit skips transcription) |
| NFR-21 | The whole analysis, upload to report, **SHOULD** take at most 120 s. | `make smoke` timings |
| NFR-22 | The app **SHOULD** be ready to serve within 60 s of starting on the demo (speech model built into the image). | `make smoke` time-to-ready |

`make smoke` warns above a target and fails above twice the target.

### 8.4 Cost

| ID | Requirement | Verified by |
|---|---|---|
| NFR-30 | A successful analysis **MUST** make exactly 2 LLM calls (summary, then scoring), and at most 2 × (1 + `MAX_RETRIES_PER_NODE`) with retries (8 at the default). | `tests/unit/test_llm_retry.py`, `make eval` |
| NFR-31 | A blocked, refused or invalid call **MUST NOT** make any LLM call. | `tests/integration/test_pipeline_order.py`, `tests/integration/test_daily_cap.py` |
| NFR-32 | Re-analysing the same audio **MUST NOT** transcribe it again (FR-17). | `tests/unit/test_cache.py` |

### 8.5 Reliability and quality of results

| ID | Requirement | Verified by |
|---|---|---|
| NFR-40 | An unhandled error **MUST NOT** reach the user; every failed call **MUST** have a saved reason and an audit entry. | `tests/integration/test_node_failures.py` |
| NFR-41 | The overall score **MUST** equal the weighted formula on every run. | `tests/unit/test_qa_scoring.py`, `make eval` |
| NFR-42 | On the labelled bundled samples, flags and supervisor routing **SHOULD** match the expected outcome on every eval run. | `make eval` |
| NFR-43 | Scoring **SHOULD** be stable: the temperature defaults to 0 (`LLM_TEMPERATURE`; Anthropic models get their own default), the eval reports each dimension's spread over repeated runs, and a shift of more than 0.5 in a dimension mean between eval runs is flagged as drift. | `make eval` |

### 8.6 Maintainability and testability

| ID | Requirement | Verified by |
|---|---|---|
| NFR-50 | Code **MUST** follow the layers UI → services → graph and agents → security, database and utilities, with no imports against that direction; the UI holds wiring only, and `app.py` stays under 50 lines. | `tests/unit/test_import_rules.py` |
| NFR-51 | Tests **MUST** be split into unit, integration and security suites that all pass with no network and no keys, in random order. | CI `test` job, `tests/conftest.py` |
| NFR-52 | Line coverage of `src/` **MUST** be at least 90%, enforced in CI. | `make test-all` |
| NFR-53 | Every product rule P1–P11 **MUST** have a test that fails if its safeguard is removed. | The guard tests listed in [CONTRIBUTING.md](../CONTRIBUTING.md#product-rules-p1p11) |
| NFR-54 | Prompts **MUST** live in their own files (`src/agents/prompts/`), not in code. | `tests/unit/test_prompts.py` |

### 8.7 Portability and deployment

| ID | Requirement | Verified by |
|---|---|---|
| NFR-60 | The app **MUST** run with `make run` locally, in Docker (`make docker-build`, `make docker-run`), and on the hosted demo, from a clean clone. | `make clean-clone`, CI `docker` job |
| NFR-61 | Every setting **MUST** be documented in `.env.example`; an invalid value **MUST** stop startup with a message that names the setting and never its value. | `tests/unit/test_config.py` |
| NFR-62 | The app **MUST** start with only the active provider's key set, or with no key when the provider is `mock`. | `make clean-clone`, CI `docker` job (mock smoke) |

### 8.8 Usability

| ID | Requirement | Verified by |
|---|---|---|
| NFR-70 | A first-time user **SHOULD** get a result with no key by running the five-line quick start at the top of the README, then picking a sample call. | `make clean-clone` (install and tests from a fresh clone), then a manual first run |
| NFR-71 | Every error message **MUST** say what went wrong and what the user can do next (for example, the accepted formats, or when to retry). | `tests/unit/test_audio.py`, `tests/security/test_demo_isolation.py` |
| NFR-72 | Status **MUST** be shown in words, not only by colour or icon (*completed*, *flagged for review*, *failed*). | `tests/unit/test_views.py` |

---

## 9. Out of scope

Deliberate non-goals for 1.0:

- trained speaker diarization (labels are heuristic, FR-13);
- languages other than English;
- user accounts, sign-in and roles;
- live phone-system integration and real-time transcription;
- automatic fallback to another LLM provider (FR-65 forbids silent switching);
- redacting personal data other than SSN, card, email and phone;
- deleting or expiring data from inside the app (DR-07);
- processing real customer calls on the public demo.

---

## 10. Known limitations and risks

| Risk | Effect | How it is limited |
|---|---|---|
| Redaction is pattern-based and covers four types only | Names, addresses, dates of birth, account numbers and unusual number formats reach the LLM provider and the database | Several formats per type are tested; the demo forbids real calls; §8.2 tells operators what remains personal data |
| Raw audio sits in Gradio's upload cache | Unredacted audio is on disk for up to about two hours by default (DR-05) | Lower `GRADIO_CACHE_CLEAN_SECONDS`; use disk encryption on hosts that process real calls |
| The injection check is pattern-based (English, public patterns) | A paraphrase or another language gets through and could sway the dimension scores | The transcript is passed as untrusted data; the overall score and the compliance rules are enforced in code; the model has no tools and no other data |
| Speaker labels are heuristic | Lines can be given to the wrong speaker, mainly with similar voices or more than two speakers | Pitch first, text rules as fallback; two speakers assumed (A1) |
| LLM scores vary between runs | The same call can get slightly different dimension scores | Temperature 0 by default (except Anthropic models); overall score computed in code; spread and drift measured by `make eval` |
| Evaluation is small | 5 synthetic text-to-speech calls on one model; quality on real calls is not measured | `make eval` re-runs on any provider; method and limits in [eval.md](eval.md) |
| Demo storage is temporary | History is lost when the demo restarts | Samples are re-loaded on start; the banner says so |

---

## 11. Verification and evidence

### 11.1 Methods

| Method | What it checks | How to run |
|---|---|---|
| Unit, integration and security tests | Every FR, DR and NFR with a test named above | `make test-all` (also in CI on every pull request) |
| Live journeys | UJ1–UJ6 and UJ3b, plus the performance targets in §8.3, on a running app | `make smoke M=M7 URL=<url>` |
| Evaluation | Score formula, flag and routing accuracy, transcription word error rate, cost and latency on a real provider | `make eval`, results in [eval.md](eval.md) |
| Clean clone | Install, tests and Docker build from a fresh checkout | `make clean-clone` |
| Repository hygiene | No secrets, personal details or files outside the published list | `make public-check`, gitleaks |

Every FR and DR above traces to a SPEC `REQ-*` row or a named SPEC or README section, and each
SPEC §3.1 row names the test that proves it. The
[README evidence table](../README.md#where-to-find-the-evidence) maps each feature area to its code
and tests. A test (`tests/unit/test_project_docs.py`) fails if this document cites a `REQ-*` ID,
file path or link that no longer exists, or if the weights or the injection pattern count here stop
matching the code.

### 11.2 Evidence at v1.0.8

Informative, not requirements: a snapshot of the results when this document was written.

| Measure | Result |
|---|---|
| Automated test cases (including parametrized cases) | About 2,400 collected by `pytest --collect-only`, all passing |
| Line and branch coverage of `src/` | 100% (`make test-all`) |
| Eval (gemini-3.5-flash-lite, 5 synthetic text-to-speech calls × 3 runs; the injection sample is blocked before the LLM and not counted) | Overall score equals the formula 15/15; flags correct 12/12 and supervisor routing 12/12 (the 4 labelled samples × 3 runs); 2.00 LLM calls per analysis; word error rate 0.008–0.028 per sample on clean synthetic audio, not representative of real calls |

---

## 12. Glossary

| Term | Meaning |
|---|---|
| Agent | The support representative on the call (not an AI agent, unless the text says so) |
| Audit log | Append-only record of what happened to each call, with timestamps |
| Compliance flag | A possible policy breach found in the call, with a severity and a time range (the **Flags** column in History) |
| Diarization | Deciding who spoke each line |
| LLM | Large language model: the external AI used for the summary and the score |
| Magic bytes | The first bytes of a file, which identify its real format |
| PII | Personally identifiable information; the product redacts SSN, card number, email and phone |
| Prompt injection | Words in the call meant to make the AI ignore its instructions |
| Redaction | Replacing PII with a label such as `[REDACTED_SSN]` |
| Session | One browser tab's visit to the demo; reloading starts a new one |
| WER | Word error rate: how far a transcript is from what was actually said |

---

## 13. Change history

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | First version, written from the v1.0.8 release |
