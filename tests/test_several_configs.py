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


@pytest.mark.parametrize("args", [["--jobs=1"], ["--jobs=2"]])
def test_no_warning_is_lost(repo, args):
    retval, output = run_clang_tidy([*args, "--no-compile-commands", *FILES])
    assert retval == 1
    assert output.count("[modernize-use-nullptr]") == 1


def test_fix_is_applied(repo):
    run_clang_tidy(["--fix", "--no-compile-commands", *FILES])
    assert (repo / "a.cpp").read_text() == "int *pointer = nullptr;\n"


def test_export_fixes_takes_one_command(repo):
    run_clang_tidy(
        ["--export-fixes=fixes.yaml", "--no-compile-commands", *reversed(FILES)]
    )
    assert "modernize-use-nullptr" in (repo / "fixes.yaml").read_text()


@pytest.mark.parametrize("args", [["--jobs=1"], ["--jobs=2"], ["--fix"]])
def test_header_warning_that_depends_on_the_includer_is_shown(
    repo, real_changed_lines, args
):
    """t.cpp defines the macro, so only its run sees the warning in a.h."""
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    subprocess.run(
        [
            "git",
            *identity,
            "commit",
            "-q",
            "--no-gpg-sign",
            "--allow-empty",
            "-m",
            "start",
        ],
        check=True,
    )
    (repo / "a.h").write_text(
        "#pragma once\n#ifdef CHECKED\ninline double half() { return 1 / 2; }\n#endif\n"
    )
    (repo / "tests" / "t.cpp").write_text('#define CHECKED\n#include "../a.h"\n')
    subprocess.run(["git", "add", "-A"], check=True)
    files = ["a.cpp", "a.h", "tests/t.cpp"]
    retval, output = run_clang_tidy([*args, "--no-compile-commands", *files])
    assert retval == 1
    assert output.count("[bugprone-integer-division]") == 1
