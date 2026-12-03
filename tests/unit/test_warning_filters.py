"""REQ-TST-04: the suite runs with warnings as errors; each ignore carries a reason."""

import tomllib
from pathlib import Path

import pytest

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _filters() -> list[str]:
    data = tomllib.loads(PYPROJECT.read_text())
    return list(data["tool"]["pytest"]["ini_options"]["filterwarnings"])


def test_warning_categories_are_errors_before_any_ignore() -> None:
    errors = [f for f in _filters() if f.startswith("error::")]
    for category in ("DeprecationWarning", "FutureWarning", "UserWarning", "RuntimeWarning"):
        assert f"error::{category}" in errors
    # an exception in a daemon thread (seeding) or a finalizer must fail the run, not just warn
    for category in (
        "pytest.PytestUnraisableExceptionWarning",
        "pytest.PytestUnhandledThreadExceptionWarning",
    ):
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


def test_unlisted_warning_fails_with_project_config(pytester: pytest.Pytester) -> None:
    """End to end with the project's own `filterwarnings`: an unlisted DeprecationWarning fails.

    Fails if the `error::DeprecationWarning` entry is removed from pyproject.toml.
    """
    pytester.makeini("[pytest]\nfilterwarnings =\n" + "".join(f"    {f}\n" for f in _filters()))
    pytester.makepyfile(
        """
        import warnings

        def test_new_warning():
            warnings.warn("x", DeprecationWarning)
        """
    )
    result = pytester.runpytest_inprocess("-p", "no:randomly", "-p", "no:cacheprovider")
    assert result.ret != 0
    result.assert_outcomes(failed=1)


def test_a_thread_exception_fails_the_test(pytester: pytest.Pytester) -> None:
    """End to end: with the project's filters, an exception raised in a thread fails a test."""
    pytester.makeini(
        "[pytest]\nfilterwarnings =\n"
        + "".join(f"    {f}\n" for f in _filters() if f.startswith("error::pytest."))
    )
    pytester.makepyfile(
        """
        import threading

        def test_thread():
            t = threading.Thread(target=lambda: 1 / 0)
            t.start()
            t.join()
        """
    )
    result = pytester.runpytest_inprocess("-p", "no:randomly", "-p", "no:cacheprovider")
    assert result.ret != 0
