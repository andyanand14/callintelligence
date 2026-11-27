"""Build Progress tab data (SPEC §12.4): parse progress.json, render it as Markdown.

Never raises on bad input and never logs file contents (P11): a missing or malformed file
yields an empty view whose Markdown is "No progress data yet". Review scores are not modelled,
so they cannot be rendered (§21.4).
"""

import logging
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

# Resolved from the app root (src/services/progress.py -> repo root), never from the cwd.
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "docs" / "progress" / "progress.json"
EMPTY_MESSAGE = "No progress data yet"
_STATUS_EMOJI = {"done": "✅", "in_progress": "🟡", "planned": "⏳"}

# TODO(M1): this flag moves into src/utils/config.py (P9) once the config module exists.
_SHOW_ENV = "SHOW_PROGRESS_TAB"
_TRUE = {"true", "1", "yes"}
_FALSE = {"false", "0", "no"}


class Milestone(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    name: str
    release: str | None = None
    status: str = "planned"
    date: str | None = None
    review_passed: bool = False


class ProgressView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    milestones: tuple[Milestone, ...] = ()
    tests: int | None = None
    coverage: float | None = None
    review_passed: bool = False


class _File(BaseModel):
    model_config = ConfigDict(extra="ignore")

    milestones: list[Milestone]
    tests: int | None = None
    coverage: float | None = None


def _empty() -> ProgressView:
    return ProgressView()


def load_progress(path: Path | str = DEFAULT_PATH) -> ProgressView:
    """Parse progress.json; any problem gives an empty view (warning logged, no contents)."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
        parsed = _File.model_validate_json(raw)
    except OSError:
        logger.warning("progress file not readable; showing empty Build Progress")
        return _empty()
    except (ValueError, ValidationError):  # bad UTF-8, invalid JSON, wrong shape
        logger.warning("progress file is invalid; showing empty Build Progress")
        return _empty()
    started = [m for m in parsed.milestones if m.status != "planned"]
    return ProgressView(
        milestones=tuple(parsed.milestones),
        tests=parsed.tests,
        coverage=parsed.coverage,
        review_passed=started[-1].review_passed if started else False,
    )


def render_markdown(view: ProgressView) -> str:
    """Milestone table, tests/coverage, and a repo-relative CHANGELOG link."""
    if not view.milestones:
        return EMPTY_MESSAGE
    lines = [
        "| Milestone | Status | Release | Date | Review passed |",
        "|---|---|---|---|---|",
    ]
    for m in view.milestones:
        emoji = _STATUS_EMOJI.get(m.status, _STATUS_EMOJI["planned"])
        review = "✅" if m.review_passed else "⏳"
        lines.append(
            f"| {m.id} {m.name} | {emoji} | {m.release or '—'} | {m.date or '—'} | {review} |"
        )
    tests = "—" if view.tests is None else str(view.tests)
    cov = "—" if view.coverage is None else f"{view.coverage:g}%"
    lines += ["", f"**Tests:** {tests} · **Coverage:** {cov}", "", "[CHANGELOG](CHANGELOG.md)"]
    return "\n".join(lines)


def progress_markdown(path: Path | None = None) -> str:
    """One call for the tab: load progress.json (default path) and render it."""
    return render_markdown(load_progress(path or DEFAULT_PATH))


def show_progress_tab(env: Mapping[str, str] = os.environ) -> bool:
    """SHOW_PROGRESS_TAB: true/false/1/0/yes/no (case-insensitive); default and invalid: true."""
    raw = env.get(_SHOW_ENV)
    if raw is None:
        return True
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    logger.warning("invalid %s value; defaulting to true", _SHOW_ENV)
    return True
