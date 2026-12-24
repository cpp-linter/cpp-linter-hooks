"""Files with different .clang-tidy files are all checked with their own."""

import subprocess

import pytest

from cpp_linter_hooks.clang_tidy import run_clang_tidy


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository whose tests/ folder has its own .clang-tidy file."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / ".clang-tidy").write_text("Checks: '-*,modernize-use-nullptr'\n")
    (tmp_path / "tests" / ".clang-tidy").write_text(
        "Checks: '-*,bugprone-integer-division'\n"
    )
    (tmp_path / "a.cpp").write_text("int *pointer = 0;\n")
    (tmp_path / "tests" / "t.cpp").write_text("int zero() { return 0; }\n")
    return tmp_path


FILES = ["a.cpp", "tests/t.cpp"]


def commit():
    """Commit the staged files, or nothing."""
    git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com"]
    options = ["-q", "--no-gpg-sign", "--allow-empty", "-m", "start"]
    subprocess.run([*git, "commit", *options], check=True)


@pytest.mark.parametrize("args", [["--jobs=1"], ["--jobs=2"]])
def test_no_warning_is_lost(repo, args):
    retval, output = run_clang_tidy([*args, "--no-compile-commands", *FILES])
    assert retval == 1
    assert output.count("[modernize-use-nullptr]") == 1


@pytest.mark.parametrize("args", [["--jobs=1"], ["--jobs=2"], ["--fix"]])
def test_header_warning_that_depends_on_the_includer_is_shown(
    repo, real_changed_lines, args
):
    """t.cpp defines the macro, so only its run sees the warning in a.h."""
    commit()
    (repo / "a.h").write_text(
        "#pragma once\n#ifdef CHECKED\ninline double half() { return 1 / 2; }\n#endif\n"
    )
    (repo / "tests" / "t.cpp").write_text('#define CHECKED\n#include "../a.h"\n')
    subprocess.run(["git", "add", "-A"], check=True)
    files = ["a.cpp", "a.h", "tests/t.cpp"]
    retval, output = run_clang_tidy([*args, "--no-compile-commands", *files])
    assert retval == 1
    assert output.count("[bugprone-integer-division]") == 1


def test_fix_changes_only_changed_lines(repo, real_changed_lines):
    """The braces move the lines below them, also for b.cpp."""
    (repo / ".clang-tidy").write_text(
        "Checks: '-*,modernize-use-nullptr,readability-braces-around-statements'\n"
        "HeaderFilterRegex: '.*'\n"
    )
    header = "#pragma once\ninline int f(int a) {\n%s  return a;\n}\n%s"
    unchanged = "inline int *a() { return 0; }\ninline int *b() { return 0; }\n"
    (repo / "a.h").write_text(header % ("", unchanged))
    subprocess.run(["git", "add", "-A"], check=True)
    commit()
    (repo / "a.h").write_text(
        header
        % ("  if (a)\n    return 1;\n", unchanged + "inline int *c() { return 0; }\n")
    )
    files = ["a.cpp", "b.cpp", "a.h"]
    for file in files[:2]:
        (repo / file).write_text('#include "a.h"\n')
    subprocess.run(["git", "add", "-A"], check=True)
    # pre-commit adds the files after args.
    run_clang_tidy(["--fix", "--", "-xc++", *files])
    fixed = (repo / "a.h").read_text()
    assert "if (a) {" in fixed
    assert fixed.endswith(unchanged + "inline int *c() { return nullptr; }\n")
