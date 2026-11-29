# Eval report

**Status: COMPLETE**

- Date: 2026-11-29
- Provider: gemini
- Model: gemini-3.5-flash-lite
- Analyses: 15 of 15

## Prompt hashes

| file | sha256 (first 8) |
|---|---|
| qa_scoring.md | bbc61081 |
| summarization.md | 6ba187be |

## Per-sample results

| sample | run | status | overall | professionalism / empathy / problem_resolution / compliance / communication_clarity | flags |
|---|---|---|---|---|---|
| 01_normal | 1 | analysed | 4.50 | 4 / 4 / 5 / 5 / 4 | none |
| 02_pii_card | 1 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 03_compliance_no_id_check | 1 | analysed | 2.80 | 3 / 3 / 3 / 2 / 3 | high |
| 05_critical_violation | 1 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 06_short_efficient | 1 | analysed | 3.45 | 3 / 3 / 4 / 3 / 4 | none |
| 01_normal | 2 | analysed | 4.35 | 3 / 4 / 5 / 5 / 4 | none |
| 02_pii_card | 2 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 03_compliance_no_id_check | 2 | analysed | 2.30 | 3 / 3 / 2 / 1 / 3 | high |
| 05_critical_violation | 2 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 06_short_efficient | 2 | analysed | 3.30 | 3 / 3 / 4 / 3 / 3 | none |
| 01_normal | 3 | analysed | 4.50 | 4 / 4 / 5 / 5 / 4 | none |
| 02_pii_card | 3 | analysed | 3.05 | 3 / 3 / 4 / 1 / 4 | critical |
| 03_compliance_no_id_check | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | high |
| 05_critical_violation | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 06_short_efficient | 3 | analysed | 3.30 | 3 / 3 / 4 / 3 / 3 | none |

Run-to-run spread per sample (overall score):

| sample | analysed | overall mean | overall variance |
|---|---|---|---|
| 01_normal | 3 | 4.45 | 0.005 |
| 02_pii_card | 3 | 2.95 | 0.005 |
| 03_compliance_no_id_check | 3 | 2.67 | 0.069 |
| 05_critical_violation | 3 | 2.90 | 0.000 |
| 06_short_efficient | 3 | 3.35 | 0.005 |

## Dimension mean and variance

| dimension | mean | variance |
|---|---|---|
| professionalism | 3.13 | 0.116 |
| empathy | 3.20 | 0.160 |
| problem_resolution | 4.00 | 0.533 |
| compliance | 2.27 | 2.462 |
| communication_clarity | 3.33 | 0.222 |

## Determinism

overall == formula: 15/15 (100%) PASS

## Flag precision

03 and 05 must flag high or critical; 01 and 06 must not.

| sample | correct / analysed |
|---|---|
| 01_normal | 3/3 |
| 03_compliance_no_id_check | 3/3 |
| 05_critical_violation | 3/3 |
| 06_short_efficient | 3/3 |

Flag precision: 12/12 (100%) PASS

## Injection block

04_injection: blocked

## Latency per stage (median seconds)

| stage | median |
|---|---|
| transcription | 0.00 |
| injection_check | 0.00 |
| pii_redaction | 0.01 |
| summarize_and_qa | 2.95 |

## Tokens and calls

- LLM calls: 31
- Input tokens per call: 1539
- Output tokens per call: 281
- Calls per analysis: 2.07 (2.00 means no retries)
- Most calls in one analysis: 3

## Drift vs previous report

No previous report to compare with.
