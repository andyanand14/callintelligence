"""REQ-TST-04: the suite runs with warnings as errors; each ignore carries a reason."""

import tomllib
import warnings
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _filters() -> list[str]:
    data = tomllib.loads(PYPROJECT.read_text())
    return list(data["tool"]["pytest"]["ini_options"]["filterwarnings"])


def test_warning_categories_are_errors_before_any_ignore() -> None:
    errors = [f for f in _filters() if f.startswith("error::")]
    for category in ("DeprecationWarning", "FutureWarning", "UserWarning", "RuntimeWarning"):
        assert f"error::{category}" in errors
    first_ignore = next(i for i, f in enumerate(_filters()) if f.startswith("ignore"))
    assert all(f.startswith("error") for f in _filters()[:first_ignore])


def test_every_ignore_names_an_exact_message_and_has_a_reason_comment() -> None:
    lines = PYPROJECT.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("filterwarnings"))
    ignores = [f for f in _filters() if f.startswith("ignore")]
    assert ignores
    for flt in ignores:
        action, message, category = flt.split(":")[:3]
        assert message.strip(), f"filter needs an exact message: {flt}"
        assert category.strip(), f"filter needs a category: {flt}"
        index = next(i for i in range(start, len(lines)) if flt in lines[i])
        assert lines[index - 1].lstrip().startswith("#"), f"no reason comment above: {flt}"


def test_an_unlisted_warning_fails_the_run() -> None:
    """The `error::DeprecationWarning` filter is live in this very process."""
    try:
        warnings.warn("something new", DeprecationWarning, stacklevel=1)
    except DeprecationWarning:
        return
    raise AssertionError("an unlisted warning did not raise")
