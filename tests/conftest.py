"""Shared fixtures for the hook tests."""

import pytest

from cpp_linter_hooks import clang_tidy, compile_db

REAL_CHANGED_LINES = clang_tidy.changed_lines
REAL_CORRECTION = clang_tidy.write_corrected_database
REAL_FIND_NEAR_FILES = compile_db.find_near_files


@pytest.fixture(autouse=True)
def hook_environment(monkeypatch):
    """Make clang-tidy's environment checks predictable in every test.

    The tests run in CI, inside this repository's git checkout, so by default:
    - the CI and pre-commit range variables are removed,
    - every line counts as changed, so no --line-filter is added,
    - clang-tidy always finds its compilation databases by itself,
    - clang-tidy gets the original compilation database, not a corrected copy.

    Tests of these checks use the fixtures below or set the variables.
    """
    for name in ("CI", "PRE_COMMIT_FROM_REF", "PRE_COMMIT_TO_REF"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(clang_tidy, "changed_lines", lambda files: None)
    # The hook only passes -p when all files share one database.
    monkeypatch.setattr(compile_db, "find_near_files", lambda files: {"a", "b"})
    monkeypatch.setattr(clang_tidy, "write_corrected_database", lambda *args: False)


@pytest.fixture
def real_changed_lines(monkeypatch):
    """Use git to find the changed lines, as the hook does."""
    monkeypatch.setattr(clang_tidy, "changed_lines", REAL_CHANGED_LINES)


@pytest.fixture
def real_compile_db_check(monkeypatch):
    """Look for a compilation database next to the files, as the hook does."""
    monkeypatch.setattr(compile_db, "find_near_files", REAL_FIND_NEAR_FILES)


@pytest.fixture
def real_correction(monkeypatch):
    """Correct the compilation database, as the hook does."""
    monkeypatch.setattr(clang_tidy, "write_corrected_database", REAL_CORRECTION)
