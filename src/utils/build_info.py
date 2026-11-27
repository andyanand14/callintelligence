"""Build version and commit, read from BUILD_INFO with env fallback (SPEC §13)."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "BUILD_INFO"
_KEYS = ("APP_VERSION", "GIT_SHA")


@dataclass(frozen=True)
class BuildInfo:
    version: str
    sha: str

    @property
    def label(self) -> str:
        return f"{self.version}+{self.sha}"


def _parse(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines; skip blanks, comments, unknown keys and empty values."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        key, value = key.strip(), value.strip()
        if sep and key in _KEYS and value:
            found[key] = value
    return found


def _read_file(path: Path) -> dict[str, str]:
    try:
        return _parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        logger.info("BUILD_INFO not readable at %s; using env/defaults", path)
        return {}


def get_build_info(path: Path | None = None, env: Mapping[str, str] | None = None) -> BuildInfo:
    """File first, then ``env`` (APP_VERSION / GIT_SHA from Config), then ``dev`` / ``unknown``.

    Never raises and never reads the process environment itself (P9).
    """
    values = _read_file(path or DEFAULT_PATH)
    env = {} if env is None else env
    for key in _KEYS:
        if key not in values and env.get(key, "").strip():
            values[key] = env[key].strip()
    return BuildInfo(version=values.get("APP_VERSION", "dev"), sha=values.get("GIT_SHA", "unknown"))
