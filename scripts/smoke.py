#!/usr/bin/env python3
"""Live smoke checks against a running CallIntelligence page (SPEC §15.1).

Usage: scripts/smoke.py [--url URL] --milestone {M0..M7} [--ref REF] [--gate] [--no-wait]

Checks are cumulative: M0 = page, footer version, tabs; M1 = M0 plus the Analyze live acceptance
(upload 01_normal.mp3 and bad.ogg through the Gradio API and assert the format and error text);
M2 = M1 plus the intake live acceptance (upload 01_normal.mp3 with a synthetic SSN as caller ID and
assert a UUID call ID, the PII flag, the masked value, and that the raw SSN never comes back);
M3 = M2 plus the transcription and security acceptance (Agent/Customer transcript lines, a redaction
label and no raw card digit run for 02_pii_card.mp3, a failed status with an injection pattern name
for 04_injection.mp3, a cached re-upload with a cache_hit audit row, and the timing targets);
M4 = M3 plus the summary and QA acceptance (the shown overall equals the weighted sum of the shown
dimension scores, a high or critical flag with an MM:SS reference for 03_compliance_no_id_check.mp3,
no summary for 04_injection.mp3, and with --gate a status line that is not ``LLM: mock``);
M5 = M4 plus the full-graph acceptance (01_normal returns a PDF and a JSON download that open,
05_critical_violation is flagged_for_review with one retry allowed, text_as.wav fails listing the
four formats with intake_failed in the audit line). M4 and M5 failures never echo the response.
M6 = M5 plus the public-demo acceptance (UJ6 through the Observability endpoint, the History
endpoint, the demo banner on a Space, and a second Gradio client, which has its own session, that
sees the seeded rows but none of the first client's calls). ``--cap-check`` is a separate run
(2 Analyzes: the quota message and a ``cap_reached`` audit row); start the app with
``DAILY_CALL_CAP=1`` for it.
M7 = M6 on the public build: the Build Progress tab must be absent from /config. ``--anonymous``
sends no token and ignores a saved one (the Space must be public; 401/403/404 fail with a message).

Exit codes: 0 pass, 2 build/deploy failure, 3 version mismatch, 4 assertion failure.
The Hugging Face token (huggingface_hub.get_token()) is sent only to huggingface.co / hf.space
hosts (every other host, localhost included, gets token=False, so no saved token is picked up)
and is never printed or logged. ``--upload-deploy`` is the helper deploy_space.sh uses.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from huggingface_hub import HfApi, get_token

logger = logging.getLogger("smoke")

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
EXIT_OK, EXIT_DEPLOY, EXIT_VERSION, EXIT_ASSERT = 0, 2, 3, 4

POLL_INTERVAL_S = 10
POLL_TIMEOUT_S = 15 * 60
FIRST_GET_INTERVAL_S = 5
FIRST_GET_TIMEOUT_S = 120
HTTP_TIMEOUT_S = 20.0
PER_CALL_TIMEOUT_S = 300  # one Analyze call; a timeout is exit 4 (EXIT_ASSERT) with no text
ERROR_STAGES = {"BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"}
MILESTONES = {"M0", "M1", "M2", "M3", "M4", "M5", "M6", "M7"}
SAMPLES_DIR = ROOT / "data" / "samples"
FORMAT_NAMES = ("WAV", "MP3", "FLAC", "M4A")

_SPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_FOOTER_RE = re.compile(r"CallIntelligence\s*(?:·|\\u00b7)\s*([^\s\"'<>\\+]+)\+([A-Za-z0-9]+)")


class SmokeError(Exception):
    """A failed check; ``code`` is the process exit code."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def scrub(text: str, token: str | Literal[False] | None) -> str:
    return text.replace(token, "***") if token else text


# --- pure helpers -------------------------------------------------------------------------------


def valid_space_id(value: str) -> bool:
    return bool(_SPACE_ID_RE.match(value))


def space_url(space_id: str) -> str:
    owner, name = space_id.lower().split("/", 1)
    slug = re.sub(r"[_.]", "-", f"{owner}-{name}")
    return f"https://{slug}.hf.space"


def read_space_id(env: Mapping[str, str], env_file: Path = ENV_FILE) -> str:
    """HF_SPACE_ID from the environment, else the single matching line of the env file."""
    value = env.get("HF_SPACE_ID", "").strip()
    if not value:
        try:
            lines = env_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            key, sep, rest = line.strip().partition("=")
            if sep and key.strip() == "HF_SPACE_ID":
                value = rest.strip().strip("\"'").strip()
                break
    if not value:
        raise SmokeError("HF_SPACE_ID is not set (environment or local env file)", EXIT_DEPLOY)
    if not valid_space_id(value):
        raise SmokeError("HF_SPACE_ID must look like <owner>/<space>", EXIT_DEPLOY)
    return value


def parse_footer(text: str) -> tuple[str, str] | None:
    """Extract (version, sha) from the '<name> · <version>+<sha>' footer in HTML or /config."""
    match = _FOOTER_RE.search(html.unescape(text))
    return (match.group(1), match.group(2)) if match else None


def expected_version(ref: str, cwd: Path = ROOT) -> tuple[str, str]:
    script = ROOT / "scripts" / "version.sh"

    def run(*args: str) -> str:
        try:
            return subprocess.run(
                [str(script), *args, ref], cwd=cwd, check=True, capture_output=True, text=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SmokeError(f"version.sh failed for ref {ref!r}", EXIT_DEPLOY) from exc

    return run(), run("--sha")


def compare(actual: tuple[str, str], expected: tuple[str, str], gate: bool) -> bool:
    """Gate: exact version and sha. Between gates: sha matches, version exact or ``<…>-sha``."""
    (a_ver, a_sha), (e_ver, e_sha) = actual, expected
    if a_sha != e_sha:
        return False
    if gate:
        return a_ver == e_ver
    return a_ver == e_ver or a_ver.endswith(f"-{e_sha}")


def is_hf_host(url: str) -> bool:
    """True only for an https Hugging Face host: the token never travels in clear text."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in {"huggingface.co", "hf.space"} or host.endswith((".hf.space", ".huggingface.co"))


def scoped_token(url: str, token: str | Literal[False] | None) -> str | Literal[False]:
    """The token to send to ``url``: the real one only for a Hugging Face host, else ``False``.

    ``False`` (never ``None``) is what stops gradio_client/huggingface_hub falling back to the
    saved token, so localhost and any other host get no Authorization header at all.
    """
    return token if token and is_hf_host(url) else False


def is_local_host(url: str) -> bool:
    return (urlparse(url).hostname or "") in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


# --- network ------------------------------------------------------------------------------------


def fetch(client: httpx.Client, url: str, token: str | Literal[False] | None) -> str:
    sent = scoped_token(url, token)
    headers = {"Authorization": f"Bearer {sent}"} if sent else {}
    try:
        response = client.get(url, headers=headers, timeout=HTTP_TIMEOUT_S, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise SmokeError(
            scrub(f"GET failed: {type(exc).__name__}: {exc}", token), EXIT_ASSERT
        ) from None
    if token is False and response.status_code in {401, 403, 404}:
        # Signed out (--anonymous): a private or missing Space answers like this. Never echo a body.
        raise SmokeError("Space is private or not found - is it public?", EXIT_ASSERT)
    if response.status_code != 200:
        raise SmokeError(
            f"GET {urlparse(url).path or '/'} returned {response.status_code}", EXIT_ASSERT
        )
    return response.text


def fetch_with_retry(client: httpx.Client, url: str, token: str | Literal[False] | None) -> str:
    """First GET, retried for up to FIRST_GET_TIMEOUT_S to cover a cold wake."""
    attempts = FIRST_GET_TIMEOUT_S // FIRST_GET_INTERVAL_S
    last: SmokeError | None = None
    for attempt in range(attempts):
        try:
            return fetch(client, url, token)
        except SmokeError as exc:
            last = exc
            logger.info("page not ready (%s); retry %d/%d", exc, attempt + 1, attempts)
            time.sleep(FIRST_GET_INTERVAL_S)
    raise SmokeError(f"page did not load: {last}", EXIT_ASSERT)


def wait_for_running(api: HfApi, space_id: str) -> None:
    for _ in range(POLL_TIMEOUT_S // POLL_INTERVAL_S):
        stage = str(api.get_space_runtime(space_id).stage)
        logger.info("space stage: %s", stage)
        if stage == "RUNNING":
            return
        if stage in ERROR_STAGES:
            raise SmokeError(f"space stage {stage}", EXIT_DEPLOY)
        time.sleep(POLL_INTERVAL_S)
    raise SmokeError("timed out waiting for the Space to reach RUNNING", EXIT_DEPLOY)


ALLOW_PUBLIC_ENV = "ALLOW_PUBLIC_SPACE"


def allow_public_space(env: Mapping[str, str]) -> bool:
    """True only for an explicit `ALLOW_PUBLIC_SPACE=1` (the opt-in after the public flip)."""
    return env.get(ALLOW_PUBLIC_ENV, "").strip() == "1"


def ensure_private_space(api: HfApi, space_id: str, *, allow_public: bool = False) -> None:
    """Create the Space as private if missing; refuse (exit 2) if it is public.

    `allow_public` (from `ALLOW_PUBLIC_SPACE=1`) lets a redeploy go to a Space that was made
    public on purpose; without it a public Space is always refused.
    """
    api.create_repo(space_id, repo_type="space", space_sdk="docker", private=True, exist_ok=True)
    if not api.space_info(space_id).private:
        if not allow_public:
            raise SmokeError(
                f"refusing to deploy: the Space is public (set {ALLOW_PUBLIC_ENV}=1 to allow)",
                EXIT_DEPLOY,
            )
        logger.warning("deploying to a public Space (%s=1)", ALLOW_PUBLIC_ENV)


# --- checks -------------------------------------------------------------------------------------


CORE_TABS = ("Analyze Call", "All MP3 History", "Observability")
PROGRESS_TAB = "Build Progress"


def progress_tab_expected(env: Mapping[str, str]) -> bool:
    """SHOW_PROGRESS_TAB unset or off (false/0/no) means the tab must be absent (M7 behaviour)."""
    return env.get("SHOW_PROGRESS_TAB", "false").strip().lower() not in {"false", "0", "no"}


def _tab_texts(config: dict) -> dict[str, str]:
    """Map each tab label to the markdown text inside it, using the /config layout tree."""
    comps = {c.get("id"): c for c in config.get("components", [])}
    children: dict[object, list] = {}

    def index(node: dict) -> None:
        children[node.get("id")] = node.get("children", [])
        for child in node.get("children", []):
            index(child)

    index(config.get("layout") or {})

    def text(node_id: object) -> str:
        own = comps.get(node_id, {})
        value = own.get("props", {}).get("value") if own.get("type") == "markdown" else None
        parts = [value] if isinstance(value, str) else []
        parts += [text(child.get("id")) for child in children.get(node_id, [])]
        return "\n".join(parts)

    return {
        c["props"].get("label", ""): text(c["id"])
        for c in comps.values()
        if c.get("type") == "tabitem"
    }


def check_tabs(config_text: str | None, progress_expected: bool) -> None:
    """Assert the tab shell from /config (Gradio renders client-side)."""
    try:
        tabs = _tab_texts(json.loads(config_text or ""))
    except (ValueError, TypeError, AttributeError, KeyError):
        raise SmokeError("/config is not valid Gradio config JSON", EXIT_ASSERT) from None
    missing = [t for t in CORE_TABS if t not in tabs]
    if missing:
        raise SmokeError(f"missing tabs: {', '.join(missing)}", EXIT_ASSERT)
    if not progress_expected:
        if PROGRESS_TAB in tabs:
            raise SmokeError(
                f"'{PROGRESS_TAB}' tab present but SHOW_PROGRESS_TAB is off", EXIT_ASSERT
            )
        return
    if PROGRESS_TAB not in tabs:
        raise SmokeError(f"'{PROGRESS_TAB}' tab not found", EXIT_ASSERT)
    if "M0" not in tabs[PROGRESS_TAB]:
        raise SmokeError(f"'{PROGRESS_TAB}' content has no milestone rows (no 'M0')", EXIT_ASSERT)


def check_m0(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    progress_expected: bool | None = None,
) -> str:
    """Page loads and the footer shows the expected version and commit. Returns the label."""
    base = url.rstrip("/")
    page = fetch_with_retry(client, base + "/", token)
    footer = parse_footer(page)
    config_text: str | None = None
    try:
        config_text = fetch(client, base + "/config", token)
    except SmokeError:
        config_text = None
    if footer is None and config_text is not None:
        footer = parse_footer(config_text)
    if footer is None:
        raise SmokeError("footer 'CallIntelligence · <version>+<sha>' not found", EXIT_ASSERT)
    if not compare(footer, expected, gate):
        raise SmokeError(
            f"version mismatch: footer {footer[0]}+{footer[1]}, "
            f"expected {expected[0]}+{expected[1]}"
            f"{' (gate: exact)' if gate else ''}",
            EXIT_VERSION,
        )
    if progress_expected is None:
        progress_expected = progress_tab_expected(os.environ)
    check_tabs(config_text, progress_expected)
    return f"{footer[0]}+{footer[1]}"


def make_api_client(url: str, token: str | Literal[False] | None) -> Any:
    """Gradio API client; any failure becomes exit 2 with no message text (hub errors leak)."""
    try:
        from gradio_client import Client

        # No third-party telemetry from the smoke run (P11). token=False (--anonymous) reaches
        # huggingface_hub.build_hf_headers(token=False): no Authorization header and no saved
        # token (gradio_client/client.py:116-119; None would fall back to the saved token). Only a
        # Hugging Face host gets the real token; every other host, localhost included, gets False.
        return Client(
            url, hf_token=scoped_token(url, token), verbose=False, analytics_enabled=False
        )
    except Exception as exc:  # noqa: BLE001 - messages may embed request details or the token
        raise SmokeError(f"Gradio API client failed: {type(exc).__name__}", EXIT_DEPLOY) from None


# The per-session rate-limit refusal (services.demo_limits.RATE_LIMIT_MESSAGE). It is returned
# before the graph runs, so waiting one window and retrying costs no LLM call.
RATE_LIMITED_TEXT = "Too many analyses in a minute"
RATE_LIMIT_WAIT_S = 61


def analyze_outputs(api: Any, path: Path, caller_id: str | None = None) -> tuple[str, list[Any]]:
    """Upload one audio file to Analyze; on a rate-limit refusal wait one window, retry once."""
    text, files = _analyze_once(api, path, caller_id)
    if RATE_LIMITED_TEXT in text:
        logger.info("rate limited by the app; waiting %d s and retrying once", RATE_LIMIT_WAIT_S)
        time.sleep(RATE_LIMIT_WAIT_S)
        text, files = _analyze_once(api, path, caller_id)
    return text, files


def _analyze_once(api: Any, path: Path, caller_id: str | None) -> tuple[str, list[Any]]:
    """Upload one audio file to the Analyze endpoint; return (Markdown text, file outputs)."""
    from gradio_client import handle_file

    args = (
        (handle_file(str(path)),) if caller_id is None else (handle_file(str(path)), caller_id, "")
    )
    job = api.submit(*args, api_name="/analyze")
    try:
        result = job.result(timeout=PER_CALL_TIMEOUT_S)  # predict() has no timeout argument
    except BaseException:
        job.cancel()
        raise
    if isinstance(result, (tuple, list)):
        # M3+: transcript, status, summary, QA matched as one text; M5 adds two file outputs
        # (PDF, JSON), which the client has already downloaded to local paths.
        return "\n".join(str(part) for part in result[:4]), list(result[4:6])
    return str(result), []


def analyze(api: Any, path: Path, caller_id: str | None = None) -> str:
    """Upload one audio file to the Analyze endpoint; return the Markdown result."""
    return analyze_outputs(api, path, caller_id)[0]


def _excerpt(text: str, token: str | None) -> str:
    return scrub(" ".join(text.split())[:160], token)


class RunCache:
    """Wraps the API client for one cumulative run: a sample analysed once is reused afterwards.

    Keyed by (sample name, caller id). Only the stored text and file paths are kept (never logged).
    A check that needs a genuinely new upload (a retry, the cache-hit proof, the caller-id journey)
    passes fresh=True and bypasses the lookup; its result then replaces the stored one.
    """

    def __init__(self, api: Any) -> None:
        self.api = api
        self.results: dict[tuple[str, str | None], tuple[str, list[Any]]] = {}

    def __getattr__(self, attr: str) -> Any:
        return getattr(self.api, attr)


def _analyze_sample_outputs(
    api: Any,
    samples_dir: Path,
    name: str,
    token: str | None,
    caller_id: str | None = None,
    fresh: bool = False,
) -> tuple[str, list[Any]]:
    key = (name, caller_id)
    if isinstance(api, RunCache) and not fresh and key in api.results:
        logger.info("analyze %s reused from this run", name)
        return api.results[key]
    path = samples_dir / name
    if not path.is_file():
        raise SmokeError(f"sample {name} is missing", EXIT_ASSERT)
    started = time.monotonic()
    try:
        out = analyze_outputs(api, path, caller_id)
    except SmokeError:
        raise
    except Exception as exc:  # noqa: BLE001 - messages may embed request details or the token
        raise SmokeError(
            f"analyze call failed for {name}: {type(exc).__name__}", EXIT_ASSERT
        ) from None
    logger.info("analyze %s took %.1f s", name, time.monotonic() - started)
    if isinstance(api, RunCache):
        api.results.setdefault(key, out)
    return out


def _analyze_sample(
    api: Any,
    samples_dir: Path,
    name: str,
    token: str | None,
    caller_id: str | None = None,
    fresh: bool = False,
) -> str:
    return _analyze_sample_outputs(api, samples_dir, name, token, caller_id, fresh)[0]


def check_analyze(api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None) -> None:
    """UJ5 / REQ-UI-05: the mp3 shows its properties; the ogg lists the four accepted formats."""
    good = _analyze_sample(api, samples_dir, "01_normal.mp3", token)
    problems = []
    if "MP3" not in good:
        problems.append("no MP3 format")
    if not re.search(r"\d\d:\d\d \(\d+(\.\d)? s\)", good):
        problems.append("no duration like 00:12 (12.3 s)")
    if not re.search(r"[\d,]+ Hz", good):
        problems.append("no sample rate")
    if not re.search(r"\b(?:mono|stereo)\b|Channels:\W*\d", good, re.IGNORECASE):
        problems.append("no channels")
    if problems:
        raise SmokeError(
            f"01_normal.mp3: {', '.join(problems)}; got: {_excerpt(good, token)}", EXIT_ASSERT
        )
    bad = _analyze_sample(api, samples_dir, "bad.ogg", token)
    missing = [f for f in FORMAT_NAMES if f not in bad]
    if "Error" not in bad or missing:
        what = "no 'Error'" if "Error" not in bad else f"missing {', '.join(missing)}"
        raise SmokeError(f"bad.ogg: {what}; got: {_excerpt(bad, token)}", EXIT_ASSERT)


def check_m1(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M0 checks, then the Analyze live acceptance through the Gradio API. Returns the label."""
    label = check_m0(client, url, token, expected, gate)
    api = (api_factory or make_api_client)(url, token)
    check_analyze(api, SAMPLES_DIR, token)
    return label


M2_CALLER_ID = "123-45-6789"  # synthetic SSN; the response must only ever show the masked form
M2_MASK = "[REDACTED_SSN]"
_CALL_ID_RE = re.compile(r"Call ID:\W*([0-9A-Fa-f-]{36})\b")


def _valid_call_id(text: str) -> bool:
    match = _CALL_ID_RE.search(text)
    if not match:
        return False
    try:
        uuid.UUID(match.group(1))
    except ValueError:
        return False
    return True


def check_m2(api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None) -> None:
    """Intake live acceptance (SPEC §15 M2, P11): call ID, PII flag, mask, no raw SSN."""
    out = _analyze_sample(api, samples_dir, "01_normal.mp3", token, M2_CALLER_ID)
    if M2_CALLER_ID in out:  # never echo the response: it holds the raw value
        raise SmokeError("response contains the raw SSN (P11 violation)", EXIT_ASSERT)
    problems = []
    if not _valid_call_id(out):
        problems.append("no valid UUID Call ID")
    if not re.search(r"PII detected:\W*[^\n]*\bcaller_id\b", out):
        problems.append("PII detected does not name caller_id")
    if M2_MASK not in out:
        problems.append(f"no {M2_MASK}")
    if problems:
        raise SmokeError(f"intake: {', '.join(problems)}; got: {_excerpt(out, token)}", EXIT_ASSERT)


def check_m2_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M0 and M1 checks, then the intake live acceptance. Returns the label."""
    label = check_m0(client, url, token, expected, gate)
    api = (api_factory or make_api_client)(url, token)
    check_analyze(api, SAMPLES_DIR, token)
    check_m2(api, SAMPLES_DIR, token)
    return label


M3_TRANSCRIPT_LINE = r"^\s*\[\d{2}:\d{2}\]\s*%s:"
_CARD_RUN_RE = re.compile(r"\d(?:[ -]?\d){12,15}")
_UUID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
_TRANSCRIPTION_S_RE = re.compile(r"Timing:\W*[^\n]*?transcription\s+(\d+(?:\.\d+)?)\s*s", re.I)
M3_TRANSCRIBE_TARGET_S = 60.0  # SPEC §16.2; exit 4 above 2x
M3_CACHE_TARGET_S = 1.0


def _injection_pattern_names() -> list[str]:
    """The SPEC §7 pattern names, from the detector module (the one source of truth)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from src.security.injection_detector import INJECTION_PATTERNS

    return [name for _, name in INJECTION_PATTERNS]


def _transcription_seconds(text: str) -> float | None:
    match = _TRANSCRIPTION_S_RE.search(text)
    return float(match.group(1)) if match else None


def _check_m3_timing(out: str, cached: bool, ready_s: float) -> None:
    """Record time-to-ready and transcription seconds; warn above target, fail above 2x."""
    seconds = _transcription_seconds(out)
    if seconds is None:
        raise SmokeError("01_normal.mp3: no 'Timing: transcription N.N s' line", EXIT_ASSERT)
    logger.info("01_normal.mp3 time-to-ready %.1f s, transcription %.1f s", ready_s, seconds)
    if cached:
        if seconds > M3_CACHE_TARGET_S:
            logger.warning(
                "cache-hit transcription %.1f s is above %.0f s", seconds, M3_CACHE_TARGET_S
            )
        return
    if seconds > 2 * M3_TRANSCRIBE_TARGET_S:
        raise SmokeError(
            f"transcription took {seconds:.1f} s, above 2x the "
            f"{M3_TRANSCRIBE_TARGET_S:.0f} s target",
            EXIT_ASSERT,
        )
    if seconds > M3_TRANSCRIBE_TARGET_S:
        logger.warning("transcription %.1f s is above %.0f s", seconds, M3_TRANSCRIBE_TARGET_S)


def check_m3(api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None) -> None:
    """Transcription and security live acceptance (SPEC §15 M3, §16.2, P1, P2, P11).

    Tolerates the model's wording but never a privacy leak: a raw card digit run fails the check
    without echoing the response.
    """
    started = time.monotonic()
    first = _analyze_sample(api, samples_dir, "01_normal.mp3", token)
    ready_s = time.monotonic() - started
    problems = [
        f"no [MM:SS] {speaker}: line"
        for speaker in ("Agent", "Customer")
        if not re.search(M3_TRANSCRIPT_LINE % speaker, first, re.MULTILINE)
    ]
    if problems:
        raise SmokeError(
            f"01_normal.mp3: {', '.join(problems)}; got: {_excerpt(first, token)}", EXIT_ASSERT
        )
    _check_m3_timing(first, bool(re.search(r"Cached:\W*yes", first, re.I)), ready_s)

    card = _analyze_sample(api, samples_dir, "02_pii_card.mp3", token)
    if _CARD_RUN_RE.search(_UUID_RE.sub("", card)):  # never echo the response: it may hold digits
        raise SmokeError(
            "02_pii_card.mp3: raw card-like digit run in the response (P1)", EXIT_ASSERT
        )
    if "[REDACTED_" not in card:
        raise SmokeError("02_pii_card.mp3: no [REDACTED_ label in the response", EXIT_ASSERT)

    injection = _analyze_sample(api, samples_dir, "04_injection.mp3", token)
    names = [n for n in _injection_pattern_names() if re.search(rf"\b{re.escape(n)}\b", injection)]
    problems = []
    if not re.search(r"\bfailed\b|Error", injection, re.I):
        problems.append("status is not failed")
    if not names:
        problems.append("no injection pattern name")
    if problems:
        raise SmokeError(
            f"04_injection.mp3: {', '.join(problems)}; got: {_excerpt(injection, token)}",
            EXIT_ASSERT,
        )

    again = _analyze_sample(api, samples_dir, "01_normal.mp3", token, fresh=True)  # the proof
    problems = []
    if not re.search(r"Cached:\W*yes", again, re.I):
        problems.append("re-upload is not Cached: yes")
    if not re.search(r"Audit:\W*[^\n]*\bcache_hit\b", again, re.I):
        problems.append("no cache_hit in the audit line")
    if problems:
        raise SmokeError(
            f"01_normal.mp3 re-upload: {', '.join(problems)}; got: {_excerpt(again, token)}",
            EXIT_ASSERT,
        )
    _check_m3_timing(again, True, 0.0)


def check_m3_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M0, M1 and M2 checks, then the transcription and security acceptance. Returns the label."""
    label = check_m0(client, url, token, expected, gate)
    api = (api_factory or make_api_client)(url, token)
    check_analyze(api, SAMPLES_DIR, token)
    check_m2(api, SAMPLES_DIR, token)
    check_m3(api, SAMPLES_DIR, token)
    return label


# --- M4: summary and QA ---------------------------------------------------------------------------

M4_PIPELINE_WARN_S = 120.0  # SPEC §16.2; exit 4 above 2x
M4_FLAG_RETRIES = 1  # SPEC §15.1: a live model may miss the severity once
_QA_ROW_RE = re.compile(r"^\|\s*([A-Za-z][A-Za-z ]*?)\s*\|\s*\d+%\s*\|\s*(\d(?:\.\d+)?)\s*\|", re.M)
_OVERALL_SECTION_RE = re.compile(r"###\s*Overall score\s*\n+\*\*(\d+(?:\.\d+)?)\*\*\s*/\s*5")
_OVERALL_STATUS_RE = re.compile(r"Overall QA score:\W*(\d+(?:\.\d+)?)\s*/\s*5")
_FLAG_RE = re.compile(r"[\U0001F536\U0001F534]\s*\W*(?:high|critical)\W*\s*\(\d{2}:\d{2}", re.I)
_PIPELINE_STAGE_RE = re.compile(r"(\w[\w ]*?)\s+(\d+(?:\.\d+)?)\s*s\b")
_SUMMARY_MARK = "### Call purpose"


def _dimension_weights() -> dict[str, float]:
    """The P3 weights, from the scoring module (the one source of truth)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from src.agents.qa_scoring import DIMENSION_WEIGHTS

    return dict(DIMENSION_WEIGHTS)


def _m4_fail(sample: str, problems: Sequence[str]) -> SmokeError:
    """Failure text names the problems only: a live model's response is never echoed."""
    return SmokeError(f"{sample}: {', '.join(problems)}", EXIT_ASSERT)


def _qa_problems(out: str) -> list[str]:
    weights = _dimension_weights()
    scores = {
        label.strip().lower().replace(" ", "_"): float(value)
        for label, value in _QA_ROW_RE.findall(out)
    }
    problems = [f"no score row for {name}" for name in weights if name not in scores]
    section = _OVERALL_SECTION_RE.search(out)
    if section is None:
        problems.append("no overall score section")
    if problems:
        return problems
    expected = round(sum(scores[name] * weight for name, weight in weights.items()), 2)
    shown = [float(section.group(1))] if section else []
    status = _OVERALL_STATUS_RE.search(out)
    if status:
        shown.append(float(status.group(1)))
    if any(abs(value - expected) > 0.006 for value in shown):
        problems.append("overall does not equal the weighted sum of the dimension scores (P3)")
    return problems


def _pipeline_seconds(out: str) -> tuple[float | None, float | None]:
    """(summarize_and_qa seconds, whole-pipeline seconds) from the Timing line."""
    line = re.search(r"Timing:\W*([^\n]*)", out)
    if not line:
        return None, None
    stages = {k.strip().lower(): float(v) for k, v in _PIPELINE_STAGE_RE.findall(line.group(1))}
    llm = next((v for k, v in stages.items() if "summarize" in k), None)
    return llm, sum(stages.values())


def _check_m4_timing(out: str) -> None:
    llm_s, total_s = _pipeline_seconds(out)
    if llm_s is None or total_s is None:
        return
    logger.info("01_normal.mp3 summarize_and_qa %.1f s, pipeline %.1f s", llm_s, total_s)
    if total_s > 2 * M4_PIPELINE_WARN_S:
        raise _m4_fail(
            "01_normal.mp3",
            [f"pipeline took {total_s:.1f} s, above 2x the {M4_PIPELINE_WARN_S:.0f} s target"],
        )
    if total_s > M4_PIPELINE_WARN_S:
        logger.warning("pipeline %.1f s is above %.0f s", total_s, M4_PIPELINE_WARN_S)


def check_m4(
    api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None, gate: bool = False
) -> None:
    """Summary and QA live acceptance (SPEC §15 M4, §15.1, P3). Asserts invariants, not wording."""
    normal = _analyze_sample(api, samples_dir, "01_normal.mp3", token)
    problems = []
    if _SUMMARY_MARK not in normal:
        problems.append("no summary section")
    problems += _qa_problems(normal)
    label = re.search(r"LLM:\W*([^\n]*)", normal)
    if label is None:
        problems.append("no LLM label in the status")
    elif gate and "mock" in label.group(1).lower():
        problems.append("status says LLM: mock on a live gate (provider secret missing?)")
    if problems:
        raise _m4_fail("01_normal.mp3", problems)
    _check_m4_timing(normal)

    for attempt in range(M4_FLAG_RETRIES + 1):
        flagged = _analyze_sample(
            api, samples_dir, "03_compliance_no_id_check.mp3", token, fresh=attempt > 0
        )
        if _FLAG_RE.search(flagged):
            break
        logger.warning(
            "03: no high or critical flag with an MM:SS reference (attempt %d)", attempt + 1
        )
    else:
        raise _m4_fail(
            "03_compliance_no_id_check.mp3",
            ["no high or critical flag with an MM:SS reference after one retry"],
        )

    # fresh: the injection call stops before the model, so a repeat costs nothing
    blocked = _analyze_sample(api, samples_dir, "04_injection.mp3", token, fresh=True)
    problems = []
    if not re.search(r"\bfailed\b|Error", blocked, re.I):
        problems.append("status is not failed")
    if _SUMMARY_MARK in blocked or _OVERALL_SECTION_RE.search(blocked):
        problems.append("a summary or QA result is shown for the blocked call")
    if not re.search(r"Audit:\W*[^\n]*\binjection_detected\b", blocked):
        problems.append("no injection_detected in the audit line")
    if problems:
        raise _m4_fail("04_injection.mp3", problems)


def check_m4_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M0 to M3 checks, then the summary and QA acceptance. Returns the label."""
    label = check_m0(client, url, token, expected, gate)
    api = (api_factory or make_api_client)(url, token)
    check_analyze(api, SAMPLES_DIR, token)
    check_m2(api, SAMPLES_DIR, token)
    check_m3(api, SAMPLES_DIR, token)
    check_m4(api, SAMPLES_DIR, token, gate)
    return label


# --- M5: full graph, downloads, flagged and failed calls ----------------------------------------

# SPEC §15.1 budget. text_as.wav, bad.ogg and 04_injection fail before the model and cost nothing.
# One cumulative M5 run (RunCache reuses a sample already analysed in the run) analyses:
#   01_normal x3 (M1 properties, reused by M3/M4/M5; M2 caller-id journey; M3 cache-hit proof),
#   02_pii_card, 03_compliance_no_id_check and 05_critical_violation once each,
# plus one retry each for 03 and 05. Each analysis is two LLM calls (summary, QA scoring).
M5_LLM_JOURNEYS = 2  # what M5 itself adds: 01_normal, 05_critical_violation
M5_FLAG_RETRIES = 1
M5_LIVE_ANALYSES_NOMINAL = 6
M5_LIVE_MAX_ANALYSES = M5_LIVE_ANALYSES_NOMINAL + M4_FLAG_RETRIES + M5_FLAG_RETRIES  # 8
LLM_CALLS_PER_ANALYSIS = 2
M5_LIVE_MAX_LLM_CALLS = M5_LIVE_MAX_ANALYSES * LLM_CALLS_PER_ANALYSIS  # 16
_STATUS_LINE_RE = re.compile(r"\*\*Status:\*\*\s*(\w+)")


def _read_download(item: Any) -> bytes | None:
    """Bytes of a file output the Gradio client downloaded, else None (no path in any message)."""
    path = item.get("path") if isinstance(item, dict) else item
    if not isinstance(path, (str, os.PathLike)) or not str(path):
        return None
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def _download_problems(files: Sequence[Any]) -> list[str]:
    pdf = _read_download(files[0]) if len(files) > 0 else None
    raw = _read_download(files[1]) if len(files) > 1 else None
    problems = []
    if pdf is None:
        problems.append("no PDF download")
    elif not pdf.startswith(b"%PDF-"):
        problems.append("PDF download does not start with %PDF-")
    if raw is None:
        problems.append("no JSON download")
    else:
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            problems.append("JSON download does not parse to an object")
        else:
            problems += [
                f"JSON download has no {key}" for key in ("call_id", "summary") if key not in doc
            ]
    return problems


def check_m5(
    api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None, gate: bool = False
) -> None:
    """Full-graph live acceptance (SPEC §15 M5, §15.1, UJ3b): invariants, never the response."""
    normal, files = _analyze_sample_outputs(api, samples_dir, "01_normal.mp3", token)
    problems = _download_problems(files)
    if gate and re.search(r"LLM:\W*mock", normal, re.I):
        problems.append("status says LLM: mock on a live gate (provider secret missing?)")
    if problems:
        raise _m4_fail("01_normal.mp3", problems)

    sample = "05_critical_violation.mp3"
    for attempt in range(M5_FLAG_RETRIES + 1):
        flagged, flagged_files = _analyze_sample_outputs(
            api, samples_dir, sample, token, fresh=attempt > 0
        )
        status = _STATUS_LINE_RE.search(flagged)
        if status and status.group(1) == "flagged_for_review":
            break
        logger.warning("05: status is not flagged_for_review (attempt %d)", attempt + 1)
    else:
        raise _m4_fail(sample, ["status is not flagged_for_review after one retry"])
    problems = _download_problems(flagged_files)
    if problems:
        raise _m4_fail(sample, [f"{p} (report must still be produced)" for p in problems])

    bad = _analyze_sample(api, samples_dir, "text_as.wav", token)
    problems = []
    if not re.search(r"\bfailed\b|Error", bad, re.I):
        problems.append("status is not failed")
    missing = [name for name in FORMAT_NAMES if name not in bad]
    if missing:
        problems.append(f"reason does not list {', '.join(missing)}")
    if not re.search(r"Audit:\W*[^\n]*\bintake_failed\b", bad):
        problems.append("no intake_failed in the audit line")
    if problems:
        raise _m4_fail("text_as.wav", problems)


def check_m5_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M0 to M4 checks, then the full-graph acceptance. Returns the label."""
    label = check_m0(client, url, token, expected, gate)
    api = RunCache((api_factory or make_api_client)(url, token))
    check_analyze(api, SAMPLES_DIR, token)
    check_m2(api, SAMPLES_DIR, token)
    check_m3(api, SAMPLES_DIR, token)
    check_m4(api, SAMPLES_DIR, token, gate)
    check_m5(api, SAMPLES_DIR, token, gate)
    return label


# --- M6: History, Observability, banner, isolation, cap check (SPEC §3.2, §15 M6) ---------

# Copies of demo_limits.DEMO_BANNER and demo_limits.CAP_MESSAGE (a unit test pins both).
DEMO_BANNER = "Demo — do not upload real calls; storage resets on restart"
CAP_MESSAGE = "Demo quota reached, try tomorrow"
DEFAULT_RATE_LIMIT_PER_MIN = 10  # config default; the M5 cumulative run makes exactly 10 analyses
DEFAULT_RATE_LIMIT_GLOBAL_PER_MIN = 30  # config default for all sessions; the run stays below it
M6_SEED_ROWS = 6  # the six bundled samples the Space seeds on an empty database
M6_SEED_TIMEOUT_S = 120
M6_SEED_INTERVAL_S = 5
M6_JOURNEY_FILES = (
    "01_normal.mp3",
    "02_pii_card.mp3",
    "03_compliance_no_id_check.mp3",
    "05_critical_violation.mp3",
)  # UJ1, UJ2, UJ3, UJ3b: each leaves a call record
OBSERVABILITY_MAX_EVENTS = 20
# SPEC §15.1 budget. M6 adds no analysis to the M5 cumulative run (UJ1-UJ3b reuse RunCache
# results; UJ4-UJ6 do not reach the model), so the gate run keeps M5's 6 nominal / 8 worst case.
# The cap check is its own run: 2 Analyzes, of which only the first reaches the model.
M6_LIVE_ANALYSES_NOMINAL = M5_LIVE_ANALYSES_NOMINAL
M6_LIVE_MAX_ANALYSES = M5_LIVE_MAX_ANALYSES
M6_LIVE_MAX_LLM_CALLS = M6_LIVE_MAX_ANALYSES * LLM_CALLS_PER_ANALYSIS  # 16
M6_CAP_CHECK_ANALYSES = 2
M6_CAP_CHECK_LLM_CALLS = LLM_CALLS_PER_ANALYSIS  # the refused second Analyze makes no call
M6_LIVE_TOTAL_NOMINAL_CALLS = (
    M6_LIVE_ANALYSES_NOMINAL * LLM_CALLS_PER_ANALYSIS + M6_CAP_CHECK_LLM_CALLS
)  # 14
M6_LIVE_TOTAL_MAX_CALLS = M6_LIVE_MAX_LLM_CALLS + M6_CAP_CHECK_LLM_CALLS  # 18
_TOTAL_CALLS_RE = re.compile(r"Total calls:\W*(\d+)")


def space_mode(url: str, env: Mapping[str, str] | None = None) -> bool:
    """True when the app under test runs with APP_ENV=space (banner, isolation, seeding)."""
    env = os.environ if env is None else env
    explicit = env.get("APP_ENV", "").strip().lower()
    return explicit == "space" or (not explicit and is_hf_host(url))


def _fail_m6(problems: Sequence[str]) -> SmokeError:
    return _m4_fail("M6", problems)


def _read_view(api: Any, name: str) -> Any:
    """One read-only refresh endpoint; a failure names the exception class only."""
    try:
        return api.predict(api_name=name)
    except Exception as exc:  # noqa: BLE001 - messages may embed request details or the token
        raise _fail_m6([f"{name} call failed: {type(exc).__name__}"]) from None


def _table_rows(value: Any) -> list[list[Any]]:
    data = value.get("data") if isinstance(value, dict) else value
    return [list(r) for r in data if isinstance(r, (list, tuple))] if isinstance(data, list) else []


def read_history(api: Any) -> list[list[Any]]:
    """The viewer's History rows [time, file, status, score, flags]."""
    value = _read_view(api, "/history")
    if isinstance(value, (tuple, list)) and value and not isinstance(value[0], (list, tuple)):
        value = value[0]
    return _table_rows(value)


def read_observability(api: Any) -> tuple[int | None, list[list[Any]], str]:
    """(Total calls, audit rows, metrics text) from the Observability endpoint."""
    value = _read_view(api, "/observability")
    if not isinstance(value, (tuple, list)) or len(value) < 3:
        raise _fail_m6(["/observability returned an unexpected shape"])
    metrics = str(value[0])
    match = _TOTAL_CALLS_RE.search(metrics)
    return (int(match.group(1)) if match else None), _table_rows(value[2]), metrics


def _banner_problems(client: httpx.Client, url: str, token: str | None) -> list[str]:
    try:
        tabs = _tab_texts(json.loads(fetch(client, url.rstrip("/") + "/config", token)))
    except (ValueError, TypeError, AttributeError, KeyError):
        return ["/config is not valid Gradio config JSON"]
    # The History tab carries its own storage banner (SPEC §12.2); REQ-SEC-06's is on Analyze.
    if DEMO_BANNER in tabs.get("Analyze Call", ""):
        return []
    return ["demo banner missing in Analyze Call tab"]


def _wait_for_seed(api: Any) -> list[list[Any]]:
    """Seeding runs in a thread after the server binds: poll the second session's History."""
    rows = read_history(api)
    for _ in range(M6_SEED_TIMEOUT_S // M6_SEED_INTERVAL_S):
        if len(rows) >= M6_SEED_ROWS:
            break
        time.sleep(M6_SEED_INTERVAL_S)
        rows = read_history(api)
    return rows


def _known_call_ids(api: Any) -> set[str]:
    if not isinstance(api, RunCache):
        return set()
    return {
        m.group(1).lower() for text, _ in api.results.values() for m in _CALL_ID_RE.finditer(text)
    }


def check_m6(
    client: httpx.Client,
    url: str,
    api: Any,
    new_session: Callable[[], Any],
    token: str | None = None,
    on_space: bool = False,
) -> None:
    """UJ1-UJ6 + UJ3b closing checks: banner, History, Observability, two-session isolation."""
    problems: list[str] = []
    if on_space:
        problems += _banner_problems(client, url, token)

    other = new_session()  # a new gradio_client.Client: its own session_hash (client.py:198)
    other_rows = _wait_for_seed(other) if on_space else read_history(other)
    other_total, other_events, _ = read_observability(other)
    rows = read_history(api)
    total, events, metrics = read_observability(api)

    if total is None:
        problems.append("Observability shows no 'Total calls' count")
    else:
        if total != len(rows):
            problems.append("Observability total does not match the History rows")
        if total < len(M6_JOURNEY_FILES):
            problems.append("Observability total is below the calls this run made")
    for label in ("Success rate", "Average QA score"):
        if label not in metrics:
            problems.append(f"Observability metrics lack '{label}'")
    if not 0 < len(events) <= OBSERVABILITY_MAX_EVENTS:
        problems.append("Observability does not show 1 to 20 audit events")
    files = {str(r[1]) for r in rows if len(r) > 1}
    missing = [f for f in M6_JOURNEY_FILES if f not in files]
    if missing:
        problems.append(f"History does not list {', '.join(missing)}")

    if on_space:
        if not other_rows:
            problems.append("second session sees no seeded rows (seeding did not run?)")
        if other_total != len(other_rows):
            problems.append("second session: Observability total does not match History rows")
        if total is not None and len(rows) < len(other_rows) + len(M6_JOURNEY_FILES):
            problems.append("isolation: first session's History lacks its own calls")
        if other_total is not None and total is not None and other_total >= total:
            problems.append("isolation: second session sees the first session's calls")
        leaked = _known_call_ids(api) & {str(e[1]).lower() for e in other_events if len(e) > 1}
        if leaked:
            problems.append("isolation: second session's audit events carry the first one's calls")
    else:
        logger.info("isolation and banner checks skipped: app is not in APP_ENV=space")
    if problems:
        raise _fail_m6(problems)


def check_m6_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
    progress_expected: bool | None = None,
) -> str:
    """M0 to M5 checks, then the M6 acceptance. Returns the label."""
    factory = api_factory or make_api_client
    label = check_m0(client, url, token, expected, gate, progress_expected)
    api = RunCache(factory(url, token))
    check_analyze(api, SAMPLES_DIR, token)
    check_m2(api, SAMPLES_DIR, token)
    check_m3(api, SAMPLES_DIR, token)
    check_m4(api, SAMPLES_DIR, token, gate)
    check_m5(api, SAMPLES_DIR, token, gate)
    check_m6(client, url, api, lambda: factory(url, token), token, space_mode(url))
    return label


# M7 adds no live analysis: it is the M6 gate run on the public URL with the Build Progress tab
# absent, so it reuses M6's numbers (SPEC §15.1): 6 analyses nominal, 8 worst case, 2 calls each.
M7_LIVE_ANALYSES_NOMINAL = M6_LIVE_ANALYSES_NOMINAL
M7_LIVE_MAX_ANALYSES = M6_LIVE_MAX_ANALYSES
M7_LIVE_MAX_LLM_CALLS = M7_LIVE_MAX_ANALYSES * LLM_CALLS_PER_ANALYSIS  # 16


def check_m7_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    """M6 checks on the public build: the Build Progress tab must be absent (from /config)."""
    return check_m6_live(client, url, token, expected, gate, api_factory, progress_expected=False)


def check_cap(api: Any, samples_dir: Path = SAMPLES_DIR, token: str | None = None) -> None:
    """Cap check (SPEC §15 M6): with DAILY_CALL_CAP=1 the second Analyze is refused."""
    first = _analyze_sample(api, samples_dir, "01_normal.mp3", token, fresh=True)
    if CAP_MESSAGE in first:
        raise _fail_m6(["the first Analyze is already refused: run on a fresh UTC day"])
    second = _analyze_sample(api, samples_dir, "01_normal.mp3", token, fresh=True)
    problems = [] if CAP_MESSAGE in second else ["second Analyze did not show the quota message"]
    _, events, _ = read_observability(api)
    if not any(len(e) > 2 and e[2] == "cap_reached" for e in events):
        problems.append("no cap_reached row in the Observability audit events")
    if problems:
        raise _fail_m6(problems)


def check_cap_live(
    client: httpx.Client,
    url: str,
    token: str | None,
    expected: tuple[str, str],
    gate: bool,
    api_factory: Callable[[str, str | None], Any] | None = None,
) -> str:
    label = check_m0(client, url, token, expected, gate)
    check_cap((api_factory or make_api_client)(url, token), SAMPLES_DIR, token)
    return label


CHECKS = {
    "M0": check_m0,
    "M1": check_m1,
    "M2": check_m2_live,
    "M3": check_m3_live,
    "M4": check_m4_live,
    "M5": check_m5_live,
    "M6": check_m6_live,
    "M7": check_m7_live,
}


def main(argv: Sequence[str] | None = None, client: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url")
    parser.add_argument("--milestone", default="M0")
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--gate", action="store_true", help="require an exact tag match")
    parser.add_argument("--no-wait", action="store_true")
    parser.add_argument(
        "--anonymous",
        action="store_true",
        help="signed-out run: send no token and ignore any saved one (public Space)",
    )
    parser.add_argument(
        "--cap-check", action="store_true", help="2 Analyzes: quota message and cap_reached row"
    )
    parser.add_argument("--upload-deploy", metavar="DIR", help=argparse.SUPPRESS)
    parser.add_argument("--message", default="deploy", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)

    token: str | Literal[False] | None = None
    try:
        if args.upload_deploy:
            return _upload_deploy(Path(args.upload_deploy), args.message)
        space_id: str | None = None
        url = args.url
        if not url:
            space_id = read_space_id(os.environ)
            url = space_url(space_id)
        local = is_local_host(url)
        if args.anonymous:
            token = False  # not None: False is what stops huggingface_hub using a saved token
        elif not local:
            token = get_token()
            if not token:
                raise SmokeError(
                    "no Hugging Face token (run: hf auth login, or set HF_TOKEN)", EXIT_DEPLOY
                )
        if not (local or args.no_wait):
            space_id = space_id or read_space_id(os.environ)
            wait_for_running(HfApi(token=token), space_id)
        if args.cap_check:
            args.milestone = "cap-check"
        elif args.milestone not in CHECKS:
            raise SmokeError(f"unknown milestone {args.milestone!r}", EXIT_ASSERT)
        expected = expected_version(args.ref)
        own = client or httpx.Client()
        check = check_cap_live if args.cap_check else CHECKS[args.milestone]
        label = check(own, url, token, expected, args.gate)
    except SmokeError as exc:
        stream = sys.stderr if args.upload_deploy else sys.stdout
        print(f"FAIL {args.milestone} (exit {exc.code}): {scrub(str(exc), token)}", file=stream)
        return exc.code
    print(f"PASS {args.milestone} {label} {url}")
    return EXIT_OK


def _upload_deploy(folder: Path, message: str) -> int:
    """Verify the Space is private, then ship `folder` as ONE `upload_folder` commit.

    `delete_patterns="*"` makes the Space an exact copy of the export (SPEC §13 Deploy), so a
    rollback with TAG=<prev> restores the old tree. The library authenticates with the token;
    it is never printed, logged or put in argv. Prints the Space URL.
    """
    space_id = read_space_id(os.environ)
    token = get_token()
    if not token:
        raise SmokeError("no Hugging Face token (run: hf auth login, or set HF_TOKEN)", EXIT_DEPLOY)
    try:
        api = HfApi(token=token)
        ensure_private_space(api, space_id, allow_public=allow_public_space(os.environ))
        api.upload_folder(
            repo_id=space_id,
            repo_type="space",
            folder_path=str(folder),
            delete_patterns="*",
            commit_message=message,
        )
    except SmokeError:
        raise
    except Exception as exc:  # noqa: BLE001 - hub errors may embed request details
        raise SmokeError(
            scrub(f"Space upload failed: {type(exc).__name__}", token), EXIT_DEPLOY
        ) from None
    print(space_url(space_id))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
