# Security policy

CallIntelligence handles call recordings, which can contain personal data. Reports that help keep
that data safe are very welcome.

## Supported versions

Only the latest 1.0.x patch release gets security fixes. A report against an older version is
checked on the latest release first. Fixes ship as the next patch release and are listed in [CHANGELOG.md](CHANGELOG.md).

## How to report

**Report privately. Do not open a public issue, discussion or pull request.**

1. Open the repository's **Security** tab and choose **Report a vulnerability** (GitHub private
   vulnerability reporting is enabled).
2. Include:
   - what is affected (file, setting or page) and the version shown in the app footer;
   - steps to reproduce, using the synthetic samples in `data/samples/` or made-up values only;
   - what you expected and what happened;
   - how serious you think it is.

If the **Report a vulnerability** button is missing, open a public issue that asks for a private
channel and contains **no details**.

## What to expect

This is a small project; the maintainer (the repository owner) handles reports on a best-effort
basis:

| Step | Target |
|---|---|
| Acknowledge the report | Within 7 days |
| First assessment (valid or not, how serious) | Within 14 days |
| Fix released | Serious issues first; we aim to fix and disclose within 90 days |

- **Coordinated disclosure.** Please keep the details private until a fix is released or 90 days
  have passed, whichever comes first. Confirmed issues are published as a GitHub Security Advisory
  (with a CVE where one applies), and you are credited if you want to be.
- **Safe harbour.** Good-faith research that follows this policy is authorised, and we will not
  pursue it: synthetic data only, no access to other people's data, and no disruption of the public demo.

## In scope

Problems that break a promise the product makes, for example:

- **Personal data reaching the LLM provider:** an SSN, card number, email address or phone number
  in a format the product claims to handle that is not redacted before the LLM call.
- **Personal data stored or shown unredacted** in the database, the transcription cache, reports,
  logs, audit entries, error messages or traces.
- **Skipping the safety gates:** any way to get transcript text to the LLM without passing the
  injection check and redaction first.
- **Uploaded audio:** an upload that stays on disk longer than the configured cache window
  (`GRADIO_CACHE_CLEAN_SECONDS` plus one sweep), or that another visitor can read or download.
- **Demo isolation:** one visitor of the public demo seeing another visitor's calls or reports, or
  getting around the per-session, global or daily limits.
- **Secrets:** an API key or the session-id salt (`SESSION_ID_SALT`) exposed in the app, the repository, the image or logs.
- **The app itself:** tracebacks or server details shown to users, request bodies accepted beyond
  the documented limits, or any way for a visitor to read or change files or data they should not.
- **The audit log:** any way to change or delete an audit entry through the product.
- **Dependencies:** a known vulnerability in a dependency that the product's own use makes
  exploitable.

## Out of scope

These are known and documented limitations (see the
[README](README.md#limitations-and-trade-offs) and
[docs/requirements.md](docs/requirements.md#10-known-limitations-and-risks)):

- personal data the product does not claim to redact (names, addresses, dates of birth, account
  numbers, unusual number formats);
- unredacted uploaded audio held in Gradio's upload cache within the configured window (up to about
  two hours by default);
- injection phrasings the pattern list does not cover (paraphrases, other languages); a new
  phrasing that changes scores is welcome as an ordinary issue;
- wrong speaker labels or transcription mistakes;
- vulnerabilities in third-party packages that the product does not make exploitable (report those
  upstream); advisories accepted for now are listed with reasons in `.pip-audit-ignore`;
- issues in the hosting platform or the LLM providers themselves;
- an operator's own handling of real call data (provider terms, retention, consent): see
  [docs/requirements.md §8.2](docs/requirements.md#82-privacy-and-compliance-position-informative);
- reports that need a stolen key, a compromised machine or physical access;
- volume testing or denial of service against the public demo.

## Testing safely

- Use only the synthetic sample calls and made-up values. **Never upload a real call** to the
  public demo or attach one to a report.
- Prefer a local copy (`make run`, or Docker) over the public demo. The `mock` provider needs no key
  and makes no LLM calls.
- Do not try to access other people's data, and stop as soon as you see any.

## How the product protects data

This describes the design, not a certification. See [docs/requirements.md](docs/requirements.md)
(§6.3 safety gates, §8.1 security, §8.2 privacy and compliance position, §10 what is not covered)
and the threat table in [SPEC §17](docs/spec/SPEC.md#17-security-and-privacy).
