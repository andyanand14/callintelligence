# Eval report

**Status: COMPLETE**

- Date: 2026-12-03
- Provider: gemini
- Model: gemini-3.5-flash-lite
- Analyses: 15 of 15

## Prompt hashes

| file | sha256 (first 8) |
|---|---|
| qa_scoring.md | be946557 |
| summarization.md | 6ba187be |

## Per-sample results

| sample | run | status | overall | professionalism / empathy / problem_resolution / compliance / communication_clarity | flags |
|---|---|---|---|---|---|
| 01_normal | 1 | analysed | 3.85 | 3 / 4 / 4 / 4 / 4 | none |
| 02_pii_card | 1 | analysed | 2.45 | 3 / 3 / 3 / 1 / 2 | high, critical |
| 03_compliance_no_id_check | 1 | analysed | 1.85 | 3 / 3 / 1 / 1 / 2 | critical |
| 05_critical_violation | 1 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | high |
| 06_short_efficient | 1 | analysed | 3.50 | 3 / 3 / 4 / 4 / 3 | none |
| 01_normal | 2 | analysed | 4.30 | 4 / 4 / 5 / 4 / 4 | none |
| 02_pii_card | 2 | analysed | 2.60 | 3 / 3 / 3 / 1 / 3 | high |
| 03_compliance_no_id_check | 2 | analysed | 2.45 | 3 / 3 / 3 / 1 / 2 | high |
| 05_critical_violation | 2 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 06_short_efficient | 2 | analysed | 3.50 | 3 / 3 / 4 / 4 / 3 | none |
| 01_normal | 3 | analysed | 3.85 | 3 / 4 / 4 / 4 / 4 | none |
| 02_pii_card | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 03_compliance_no_id_check | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | high |
| 05_critical_violation | 3 | analysed | 2.90 | 3 / 3 / 4 / 1 / 3 | critical |
| 06_short_efficient | 3 | analysed | 3.65 | 3 / 3 / 4 / 4 / 4 | none |

Run-to-run spread per sample (overall score):

| sample | analysed | overall mean | overall variance |
|---|---|---|---|
| 01_normal | 3 | 4.00 | 0.045 |
| 02_pii_card | 3 | 2.65 | 0.035 |
| 03_compliance_no_id_check | 3 | 2.40 | 0.185 |
| 05_critical_violation | 3 | 2.90 | 0.000 |
| 06_short_efficient | 3 | 3.55 | 0.005 |

## Transcript WER

Word error rate against the script (lower is better).

| sample | runs | WER mean |
|---|---|---|
| 01_normal | 3 | 0.042 |
| 02_pii_card | 3 | 0.014 |
| 03_compliance_no_id_check | 3 | 0.048 |
| 05_critical_violation | 3 | 0.017 |
| 06_short_efficient | 3 | 0.055 |

## Dimension mean and variance

| dimension | mean | variance |
|---|---|---|
| professionalism | 3.07 | 0.062 |
| empathy | 3.20 | 0.160 |
| problem_resolution | 3.67 | 0.756 |
| compliance | 2.20 | 2.160 |
| communication_clarity | 3.07 | 0.462 |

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

## Summary

| sample | analysed | overall mean | WER | flags correct |
|---|---|---|---|---|
| 01_normal | 3 | 4.00 | 0.042 | 3/3 |
| 02_pii_card | 3 | 2.65 | 0.014 | n/a |
| 03_compliance_no_id_check | 3 | 2.40 | 0.048 | 3/3 |
| 05_critical_violation | 3 | 2.90 | 0.017 | 3/3 |
| 06_short_efficient | 3 | 3.55 | 0.055 | 3/3 |

## Injection block

04_injection: blocked

## Latency per stage (median seconds)

| stage | median |
|---|---|
| transcription | 0.00 |
| injection_check | 0.00 |
| pii_redaction | 0.01 |
| summarize_and_qa | 3.01 |

## Tokens and calls

- LLM calls: 30
- Input tokens per call: 1631
- Output tokens per call: 287
- Calls per analysis: 2.00 (2.00 means no retries)
- Most calls in one analysis: 2

## Drift vs previous report

| dimension | previous | now | |
|---|---|---|---|
| professionalism | 3.13 | 3.07 | ok |
| empathy | 3.20 | 3.20 | ok |
| problem_resolution | 4.00 | 3.67 | ok |
| compliance | 2.27 | 2.20 | ok |
| communication_clarity | 3.33 | 3.07 | ok |
