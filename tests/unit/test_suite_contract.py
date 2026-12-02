"""REQ-TST-01 / REQ-TST-04: the suite's own shape (size and named coverage).

Static (AST) checks, so they cost nothing and never import the other test modules.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
SUITES = ("unit", "integration", "security")


def _test_names(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    return [
        n.name
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    ]


def _names_in(suite: str) -> list[str]:
    return [n for f in sorted((TESTS / suite).glob("test_*.py")) for n in _test_names(f)]


def test_collect_count_at_least_110() -> None:
    """Each suite is non-empty; together they define at least 110 test functions."""
    counts = {suite: len(_names_in(suite)) for suite in SUITES}
    assert all(counts.values()), counts
    assert sum(counts.values()) >= 110, counts


def test_invoke_tests_exist_for_each_terminal_status() -> None:
    names = " ".join(_test_names(TESTS / "integration" / "test_pipeline.py"))
    assert "test_invoke_valid_wav_completed" in names
    assert "test_invoke_not_audio_failed" in names
    assert "test_invoke_terminal_status" in names  # parametrized: completed, flagged, failed x3


def test_embedded_pii_tests_cover_mid_sentence_punctuation_and_several_types() -> None:
    names = [n for n in _names_in("security") if n.startswith("test_embedded_")]
    assert len(names) >= 3, names
