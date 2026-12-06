# Eval report

**Status: COMPLETE**

- Date: 2026-12-04
- Provider: gemini
- Model: gemini-3.5-flash-lite
- Analyses: 15 of 15
- Made by `make eval` (`scripts/eval.py`); the method is in SPEC §16.3. Generated: do not edit by hand.
- All runs share one scratch database, so after a sample's first run its transcript comes from the transcription cache: WER and transcription latency reflect one Whisper pass per sample.

## Prompt hashes

| file | sha256 (first 8) |
|---|---|
| qa_scoring.md | 71522069 |
| summarization.md | 6ba187be |

## Per-sample results

`flags` are the model's own severities, before the Python fail-safe; `supervisor` is the routing after it.

| sample | run | status | overall | professionalism / empathy / problem_resolution / compliance / communication_clarity | flags | supervisor | consistent |
|---|---|---|---|---|---|---|---|
| 01_normal | 1 | analysed | 4.45 | 5 / 4 / 5 / 4 / 4 | none | no | yes |
| 02_pii_card | 1 | analysed | 2.60 | 3 / 3 / 3 / 1 / 3 | critical, critical | yes | yes |
| 03_compliance_no_id_check | 1 | analysed | 2.90 | 2 / 3 / 4 / 1 / 4 | critical | yes | yes |
| 05_critical_violation | 1 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical | yes | yes |
| 06_short_efficient | 1 | analysed | 3.80 | 4 / 3 / 4 / 4 / 4 | none | no | yes |
| 01_normal | 2 | analysed | 4.60 | 5 / 4 / 5 / 4 / 5 | none | no | yes |
| 02_pii_card | 2 | analysed | 2.60 | 3 / 3 / 3 / 1 / 3 | high, critical | yes | yes |
| 03_compliance_no_id_check | 2 | analysed | 3.05 | 3 / 3 / 4 / 1 / 4 | critical | yes | yes |
| 05_critical_violation | 2 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical | yes | yes |
| 06_short_efficient | 2 | analysed | 4.25 | 4 / 3 / 5 / 4 / 5 | none | no | yes |
| 01_normal | 3 | analysed | 4.60 | 5 / 4 / 5 / 4 / 5 | none | no | yes |
| 02_pii_card | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | high, critical | yes | yes |
| 03_compliance_no_id_check | 3 | analysed | 3.05 | 3 / 3 / 4 / 1 / 4 | critical | yes | yes |
| 05_critical_violation | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical | yes | yes |
| 06_short_efficient | 3 | analysed | 3.95 | 5 / 3 / 4 / 4 / 4 | none | no | yes |

Run-to-run spread per sample (overall score):

| sample | analysed | overall mean | overall variance |
|---|---|---|---|
| 01_normal | 3 | 4.55 | 0.005 |
| 02_pii_card | 3 | 2.70 | 0.020 |
| 03_compliance_no_id_check | 3 | 3.00 | 0.005 |
| 05_critical_violation | 3 | 2.90 | 0.000 |
| 06_short_efficient | 3 | 4.00 | 0.035 |

## Transcript WER

Word error rate against the script (lower is better).

| sample | runs | WER mean |
|---|---|---|
| 01_normal | 3 | 0.028 |
| 02_pii_card | 3 | 0.014 |
| 03_compliance_no_id_check | 3 | 0.024 |
| 05_critical_violation | 3 | 0.008 |
| 06_short_efficient | 3 | 0.011 |

## Dimension mean and variance

All samples pooled, so the variance mixes differences between calls with run-to-run spread.

| dimension | mean | variance |
|---|---|---|
| professionalism | 3.60 | 0.907 |
| empathy | 3.20 | 0.160 |
| problem_resolution | 4.13 | 0.382 |
| compliance | 2.20 | 2.160 |
| communication_clarity | 3.80 | 0.560 |

## Determinism

overall == formula: 15/15 (100%) PASS ✅

## Flag precision

03 and 05 must flag high or critical (the model's own output); 01 and 06 must not. A correct no-flag counts too, so this is accuracy over the four labelled samples.

| sample | correct / analysed |
|---|---|
| 01_normal | 3/3 |
| 03_compliance_no_id_check | 3/3 |
| 05_critical_violation | 3/3 |
| 06_short_efficient | 3/3 |

Flag precision: 12/12 (100%) PASS ✅

## Supervisor routing

03 and 05 must reach supervisor review (a critical flag in the final result, after the Python fail-safe); 01 and 06 must not.

| sample | correct / analysed |
|---|---|
| 01_normal | 3/3 |
| 03_compliance_no_id_check | 3/3 |
| 05_critical_violation | 3/3 |
| 06_short_efficient | 3/3 |

Supervisor routing: 12/12 (100%) PASS ✅

## Score/flag consistency

The model's own output: compliance 1 comes with a critical flag, and only then. A miss is corrected by the fail-safe before routing.

| sample | correct / analysed |
|---|---|
| 01_normal | 3/3 |
| 02_pii_card | 3/3 |
| 03_compliance_no_id_check | 3/3 |
| 05_critical_violation | 3/3 |
| 06_short_efficient | 3/3 |

Score/flag consistency: 15/15 (100%)

## Summary

| sample | analysed | overall mean | WER | flags correct | supervisor routed | score/flag consistent |
|---|---|---|---|---|---|---|
| 01_normal | 3 | 4.55 | 0.028 | 3/3 | 3/3 | 3/3 |
| 02_pii_card | 3 | 2.70 | 0.014 | n/a | n/a | 3/3 |
| 03_compliance_no_id_check | 3 | 3.00 | 0.024 | 3/3 | 3/3 | 3/3 |
| 05_critical_violation | 3 | 2.90 | 0.008 | 3/3 | 3/3 | 3/3 |
| 06_short_efficient | 3 | 4.00 | 0.011 | 3/3 | 3/3 | 3/3 |

`n/a`: 02_pii_card has no expected flag or routing label, so it is not scored for them.

## Injection block

04_injection: blocked

## Latency per stage (median seconds)

Runs after a sample's first are transcription cache hits, so the transcription median is the cached read, not Whisper time.

| stage | median |
|---|---|
| transcription | 0.00 |
| injection_check | 0.00 |
| pii_redaction | 0.01 |
| summarize_and_qa | 6.33 |

## Tokens and calls

- LLM calls: 30
- Input tokens per call (mean): 1774
- Output tokens per call (mean): 286
- Calls per analysis: 2.00 (2.00 means no retries)
- Most calls in one analysis: 2

## Drift vs previous report

| dimension | previous | now | drift (> 0.5) |
|---|---|---|---|
| professionalism | 3.60 | 3.60 | ok |
| empathy | 3.07 | 3.20 | ok |
| problem_resolution | 4.13 | 4.13 | ok |
| compliance | 2.27 | 2.20 | ok |
| communication_clarity | 3.67 | 3.80 | ok |
