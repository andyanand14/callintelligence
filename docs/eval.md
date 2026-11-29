# Eval report

No run yet.

`make eval` runs the LLM eval harness (`scripts/eval.py`, SPEC §16.3): five samples, three runs
each, through the real analysis flow with your configured provider. It spends your API quota, so
it prints the plan (provider, model, planned calls, token estimate) and asks `Proceed? [y/N]`
first. It then writes this file: QA dimension mean and variance, whether the overall score always
equals the formula, flag precision, latency per stage, tokens per call, calls per analysis and
drift against the previous report. The file holds numbers only, never transcript text.

Run it with your own key (set `LLM_PROVIDER` and the matching key in your local environment file),
for example `make eval`, or `python scripts/eval.py --provider mock --out <path>` for the free
mock run that keeps this file untouched.
