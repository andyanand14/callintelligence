"""Demo limits for the public Space (REQ-SEC-06, SPEC §6, §11, §17; ADR-022).

Split out of `services/pipeline.py` at M7: the salted session id, the per-session and global
one-minute rate windows, the refusal-row throttle, the daily cap, the demo banner and the
processing estimate. `process_call` calls `demo_limits` before any graph run, so this module
never imports the graph. Audit rows carry counts only (P11); the raw `session_hash` is never
stored or logged.
"""

import hashlib
import hmac
import math
import threading
import time
from collections import deque
from datetime import UTC, datetime

from sqlalchemy import Engine, func, or_, select

from src.database.connection import session_scope
from src.database.models import AuditLogEntry
from src.security.audit import log_best_effort
from src.utils.config import Config

CAP_MESSAGE = "Demo quota reached, try tomorrow"
RATE_LIMIT_MESSAGE = "Too many analyses in a minute. Please wait a moment and try again."
SESSION_REQUIRED_MESSAGE = "Your session was not recognised. Please reload the page and try again."
DEMO_BANNER = "Demo — do not upload real calls; storage resets on restart"
_RATE_WINDOW_SECONDS = 60.0
_LIMITS_CALL_ID = "demo-limits"  # audit rows need a call id; a refused request has none

# Sliding window of accepted-call times per `session_id`; in memory, so it resets with the Space.
_rate_windows: dict[str, deque[float]] = {}
# One window over all sessions: `session_hash` is client-chosen, so rotating it dodges the
# per-session window; this one (RATE_LIMIT_GLOBAL_PER_MIN) and the daily cap bound the cost.
_global_window: deque[float] = deque()
_rate_lock = threading.Lock()
# Last time a `rate_limited` audit row was written per scope (session id, or the global key), so a
# flood of refusals adds at most one row per scope per window (SPEC §17).
_refusal_logged: dict[str, float] = {}
_GLOBAL_SCOPE = "\0global"  # cannot collide with a hex session id


def _clock() -> float:
    """Monotonic seconds for the rate window; tests patch this instead of sleeping."""
    return time.monotonic()


def reset_rate_windows() -> None:
    """Empty both rate windows (tests; the Space resets them on restart)."""
    with _rate_lock:
        _rate_windows.clear()
        _global_window.clear()
        _refusal_logged.clear()


def _utcnow() -> datetime:
    """Wall-clock UTC now for the daily cap's day boundary; tests patch this."""
    return datetime.now(UTC)


def _session_id(config: Config, session_hash: str | None) -> str | None:
    """HMAC-SHA256(salt, session_hash) as 32 hex chars; None without a hash or a salt.

    The raw Gradio `session_hash` is never stored or logged (P11, REQ-SEC-06). Without a salt
    (local or docker) there is no session id, so no session filter or cap applies (SPEC §11).
    """
    if not session_hash or not config.session_id_salt:
        return None
    digest = hmac.new(config.session_id_salt.encode(), session_hash.encode(), hashlib.sha256)
    return digest.hexdigest()[:32]


def viewer_session_id(config: Config, session_hash: str | None) -> str | None:
    """Public form of the session HMAC, so the UI never hashes (P11, REQ-SEC-06)."""
    return _session_id(config, session_hash)


def estimate_message(duration_seconds: float) -> str:
    """The status text shown while a call runs: `ceil(10 + 1.0 x seconds)` (REQ-UI-04, §6)."""
    return f"Processing… est. ~{math.ceil(10 + 1.0 * duration_seconds)} s. Do not refresh."


def demo_banner(config: Config) -> str:
    """The Analyze-tab demo banner (REQ-SEC-06); empty off the Space."""
    return DEMO_BANNER if config.app_env == "space" else ""


def _expire(window: deque[float], now: float) -> None:
    while window and now - window[0] >= _RATE_WINDOW_SECONDS:
        window.popleft()


def _rate_limited(session_id: str, limit: int, global_limit: int) -> str | None:
    """Record this attempt in the one-minute windows; the name of the limit hit, else None.

    The per-session window is checked first, then the global one. A refused attempt is
    recorded in neither window, so it never extends a wait.
    """
    now = _clock()
    with _rate_lock:
        for sid in list(_rate_windows):  # drop sessions whose window has fully expired
            _expire(_rate_windows[sid], now)
            if not _rate_windows[sid]:
                del _rate_windows[sid]
        _expire(_global_window, now)
        window = _rate_windows.get(session_id, deque())
        if len(window) >= limit:
            return "session"
        if len(_global_window) >= global_limit:
            return "global"
        window.append(now)
        _rate_windows[session_id] = window
        _global_window.append(now)
        return None


def _should_log_refusal(scope: str) -> bool:
    """True once per scope per rate window; the refusal message is returned either way."""
    now = _clock()
    with _rate_lock:
        for key in [k for k, t in _refusal_logged.items() if now - t >= _RATE_WINDOW_SECONDS]:
            del _refusal_logged[key]
        if scope in _refusal_logged:
            return False
        _refusal_logged[scope] = now
        return True


def _real_calls_today(engine: Engine) -> int:
    """`llm_call_made` rows since 00:00 UTC with a session id and a non-mock provider."""
    midnight = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    provider = func.json_extract(AuditLogEntry.details, "$.provider")  # written by summarization
    stmt = select(func.count()).where(
        AuditLogEntry.action == "llm_call_made",
        AuditLogEntry.session_id.is_not(None),
        AuditLogEntry.timestamp >= midnight,
        or_(provider.is_(None), provider != "mock"),
    )
    with session_scope(engine) as session:
        return int(session.scalar(stmt) or 0)


def demo_limits(engine: Engine, config: Config, session_id: str | None) -> str | None:
    """The refusal message when the session is rate limited or the daily cap is spent, else None.

    Active only with a `session_id` (Space + salt, SPEC §11). A refusal writes `rate_limited` or
    `cap_reached` with counts only (P11) and runs before the graph, so no LLM factory call
    happens. The cap never blocks the mock provider, which makes no LLM call. On the Space a
    missing session id (no or empty `session_hash`) is refused rather than left unlimited, so the
    limits never depend on Gradio rejecting such a request first (M7 F6).
    """
    if session_id is None:
        return SESSION_REQUIRED_MESSAGE if config.app_env == "space" else None
    hit = _rate_limited(session_id, config.rate_limit_per_min, config.rate_limit_global_per_min)
    if hit is not None:
        details = (
            {"limit_per_min": config.rate_limit_per_min}
            if hit == "session"
            else {"global_limit_per_min": config.rate_limit_global_per_min}
        )
        if _should_log_refusal(session_id if hit == "session" else _GLOBAL_SCOPE):
            log_best_effort(engine, _LIMITS_CALL_ID, "rate_limited", details, session_id)
        return RATE_LIMIT_MESSAGE
    if config.llm_provider == "mock":
        return None
    count = _real_calls_today(engine)
    if count >= config.daily_call_cap:
        log_best_effort(
            engine, _LIMITS_CALL_ID, "cap_reached",
            {"cap": config.daily_call_cap, "count": count}, session_id,
        )  # fmt: skip
        return CAP_MESSAGE
    return None
