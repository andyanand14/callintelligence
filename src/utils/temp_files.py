"""Temp-file helpers: private per-app directory and rolling cleanup (REQ-SEC-04, P10, P11).

Uploaded audio is written under one app-owned directory (mode 0700) with 0600 files, and the
oldest files beyond a cap are removed on a rolling basis rather than at process exit, so a
crash cannot leave an unbounded pile. The cap comes from callers (`config.temp_file_max`,
P9); this module never reads the environment. Logs carry counts only, never names (P11).
"""

import logging
import stat
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

APP_TEMP_DIR_NAME = "callintelligence"
_DIR_MODE = 0o700
_FILE_MODE = 0o600


def default_temp_dir() -> Path:
    """The app's private temp directory under the system temp dir; created if missing."""
    path = Path(tempfile.gettempdir()) / APP_TEMP_DIR_NAME
    path.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    path.chmod(_DIR_MODE)  # mkdir's mode is masked by the umask
    return path


def write_temp(data: bytes, suffix: str, dir: Path | None = None) -> Path:
    """Write `data` to a new 0600 file with `suffix` and return its path (kept on disk)."""
    target = dir if dir is not None else default_temp_dir()
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=target) as handle:
        handle.write(data)
    path = Path(handle.name)
    path.chmod(_FILE_MODE)
    return path


def cleanup_rolling(dir: Path, max_files: int, *, min_age_seconds: float = 0.0) -> int:
    """Delete the oldest regular files (by mtime) beyond `max_files`; return how many went.

    A file modified less than `min_age_seconds` ago is never deleted, even past the cap: the
    directory is shared, so a young file may be another visitor's upload that Whisper has not
    opened yet (M7 F5; `config.temp_file_grace_seconds`). Subdirectories are ignored, files that
    vanish mid-scan are tolerated, and a missing directory counts as nothing to do.
    """
    if max_files < 0:
        raise ValueError("max_files must be >= 0")
    if min_age_seconds < 0:
        raise ValueError("min_age_seconds must be >= 0")
    if not dir.is_dir():
        return 0
    cutoff = time.time() - min_age_seconds
    entries: list[tuple[float, str, Path]] = []
    for path in dir.iterdir():
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            entries.append((info.st_mtime, path.name, path))
    entries.sort()
    removed = 0
    for mtime, _name, path in entries[: max(len(entries) - max_files, 0)]:
        if mtime > cutoff:
            break  # sorted by mtime: every later entry is younger still
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        removed += 1
    if removed:
        logger.info("temp cleanup removed %d file(s)", removed)
    return removed
