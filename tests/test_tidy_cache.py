import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from cpp_linter_hooks import clang_tidy, tidy_cache
from cpp_linter_hooks.clang_tidy import run_clang_tidy
from cpp_linter_hooks.tidy_cache import (
    LIST_HEADERS,
    TidyCache,
    cache_dir,
    header_path,
    split_header_list,
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A folder with a source file and a header, as the working directory."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.cpp").write_text('#include "a.h"\n')
    (tmp_path / "a.h").write_text("int f();\n")
    return tmp_path


@pytest.fixture
def version(monkeypatch):
    """Answer `clang-tidy --version` without running it."""
    monkeypatch.setattr(TidyCache, "_tool_version", lambda self: "clang-tidy 23")


class FakeTidy:
    """Stand in for clang-tidy: count the runs and list a.h as opened."""

    def __init__(self, returncode=1, output="a.cpp:1:1: warning: w [check]\n"):
        self.returncode = returncode
        self.output = output
        self.commands = []

    def __call__(self, command):
        self.commands.append(command)
        header = os.path.abspath("a.h")
        return self.returncode, f". {header}\n{self.output}"


def make_cache(project, compile_db=None):
    return TidyCache(project / ".cache", "clang-tidy", compile_db)


def test_header_path():
    assert header_path(". /usr/include/stdio.h\n") == "/usr/include/stdio.h"
    assert header_path(".... a.h") == "a.h"
    assert header_path("a.cpp:1:1: warning: x") is None
    assert header_path("...") is None
    assert header_path(". ") is None


def test_split_header_list_drops_headers_and_guard_list(project):
    output = (
        ". /usr/include/stdio.h\n"
        "a.cpp:1:1: warning: w [check]\n"
        "Multiple include guards may be useful for:\n"
        f"{project / 'a.h'}\n"
        "after\n"
    )
    headers, kept = split_header_list(output)
    assert headers == ["/usr/include/stdio.h"]
    assert kept == "a.cpp:1:1: warning: w [check]\nafter\n"


def test_cache_dir_is_in_the_git_directory(project):
    subprocess.run(["git", "init", "-q"], check=True)
    assert cache_dir() == (project / ".git").resolve() / "cpp-linter-hooks" / (
        "clang-tidy"
    )


def test_cache_dir_outside_git(project, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(project / "missing"))
    assert cache_dir() is None


def test_cache_dir_without_git(monkeypatch):
    with patch("cpp_linter_hooks.tidy_cache.subprocess.run", side_effect=OSError):
        assert cache_dir() is None


def test_cache_dir_empty_answer():
    done = subprocess.CompletedProcess([], 0, stdout="\n")
    with patch("cpp_linter_hooks.tidy_cache.subprocess.run", return_value=done):
        assert cache_dir() is None


def test_second_run_reuses_the_result(project, version):
    tidy = FakeTidy()
    command = ["clang-tidy", "a.cpp"]
    first = make_cache(project).run(command, "a.cpp", tidy)
    cache = make_cache(project)
    second = cache.run(command, "a.cpp", tidy)

    assert first == second == (1, "a.cpp:1:1: warning: w [check]\n")
    assert tidy.commands == [["clang-tidy", LIST_HEADERS, "a.cpp"]]
    assert (cache.hits, cache.misses) == (1, 0)


@pytest.mark.parametrize("changed", ["a.cpp", "a.h", ".clang-tidy"])
def test_a_changed_input_runs_again(project, version, changed):
    tidy = FakeTidy()
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    (project / changed).write_text("changed\n")
    cache = make_cache(project)
    cache.run(["clang-tidy", "a.cpp"], "a.cpp", tidy)

    assert len(tidy.commands) == 2
    assert cache.misses == 1


def test_other_arguments_run_again(project, version):
    tidy = FakeTidy()
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    make_cache(project).run(["clang-tidy", "--line-filter=[]", "a.cpp"], "a.cpp", tidy)
    assert len(tidy.commands) == 2


def test_config_file_option_is_hashed(project, version):
    tidy = FakeTidy()
    config = project / "tidy.yml"
    config.write_text("Checks: a\n")
    command = ["clang-tidy", f"--config-file={config}", "a.cpp"]
    make_cache(project).run(command, "a.cpp", tidy)
    config.write_text("Checks: b\n")
    make_cache(project).run(command, "a.cpp", tidy)
    assert len(tidy.commands) == 2


def test_compile_database_entry_is_hashed(project, version):
    tidy = FakeTidy()
    db = project / "build"
    db.mkdir()
    entry = {"directory": str(project), "file": "a.cpp", "command": "c++ -c a.cpp"}
    (db / "compile_commands.json").write_text(json.dumps([entry]))
    make_cache(project, str(db)).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    make_cache(project, str(db)).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    entry["command"] = "c++ -DX -c a.cpp"
    (db / "compile_commands.json").write_text(json.dumps([entry]))
    make_cache(project, str(db)).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert len(tidy.commands) == 2


@pytest.mark.parametrize(
    "content",
    ["not json", json.dumps({"a": 1}), json.dumps([{"file": "a.cpp"}, "x"])],
)
def test_unusable_compile_database(project, version, content):
    db = project / "build"
    db.mkdir()
    (db / "compile_commands.json").write_text(content)
    cache = make_cache(project, str(db))
    assert cache.key(["clang-tidy", "a.cpp"], "a.cpp") is not None


@pytest.mark.parametrize(
    ("unit", "command"),
    [
        ({"arguments": ["clang-cl", "/c", "a.cpp"]}, []),
        ({"command": "c++ -include pch.h -c a.cpp"}, []),
        ({"arguments": ["c++", "-imacros", "m.h", "a.cpp"]}, []),
        ({"command": "c++ @args.rsp a.cpp"}, []),
        ({"command": "c++ -c a.cpp"}, ["--extra-arg=-include", "--extra-arg=x.h"]),
        ({"command": "c++ -c a.cpp"}, ["-extra-arg-before=-imacros"]),
    ],
)
def test_inputs_that_h_does_not_list_skip_the_cache(project, version, unit, command):
    db = project / "build"
    db.mkdir()
    unit = {"directory": str(project), "file": "a.cpp", **unit}
    (db / "compile_commands.json").write_text(json.dumps([unit]))
    tidy = FakeTidy()
    cache = make_cache(project, str(db))
    full = ["clang-tidy", *command, "a.cpp"]
    cache.run(full, "a.cpp", tidy)
    cache.run(full, "a.cpp", tidy)
    # Without a cache entry clang-tidy runs as asked, without -H.
    assert tidy.commands == [full, full]


def test_unknown_version_skips_the_cache(project, monkeypatch):
    monkeypatch.setattr(TidyCache, "_tool_version", lambda self: "")
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is None


def test_tool_version_runs_clang_tidy_once(project):
    done = subprocess.CompletedProcess([], 0, stdout="clang-tidy 23\n")
    with patch("cpp_linter_hooks.tidy_cache.subprocess.run", return_value=done) as run:
        cache = make_cache(project)
        assert cache._tool_version() == "clang-tidy 23"
        assert cache._tool_version() == "clang-tidy 23"
    assert run.call_count == 1


def test_tool_version_of_a_missing_executable(project):
    with patch("cpp_linter_hooks.tidy_cache.subprocess.run", side_effect=OSError):
        assert make_cache(project)._tool_version() == ""


@pytest.mark.parametrize(
    ("returncode", "output"),
    [
        (2, ""),
        (1, "a.cpp:1:10: error: 'gen.h' file not found [clang-diagnostic-error]\n"),
        (1, "Error while processing /x/a.cpp.\n"),
    ],
)
def test_results_that_can_change_by_themselves_are_not_stored(
    project, version, returncode, output
):
    tidy = FakeTidy(returncode, output)
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert len(tidy.commands) == 2


def test_file_changed_during_the_run_is_not_stored(project, version):
    def tidy(command):
        (project / "a.cpp").write_text("edited while checking\n")
        return 0, ""

    cache = make_cache(project)
    cache.run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert not list((project / ".cache").glob("*/headers.json"))


@pytest.mark.parametrize("changed", ["a.cpp", ".clang-tidy"])
def test_file_replaced_during_the_run_is_not_stored(project, version, changed):
    """The content is the same afterwards, but clang-tidy may have read another one."""
    (project / ".clang-tidy").write_text("Checks: '-*,misc-*'\n")

    def tidy(command):
        future = time.time() + 60
        os.utime(project / changed, (future, future))
        return 0, f". {project / 'a.h'}\n"

    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert not list((project / ".cache").glob("*/headers.json"))


def test_header_changed_during_the_run_is_not_stored(project, version):
    def tidy(command):
        future = time.time() + 60
        os.utime(project / "a.h", (future, future))
        return 0, f". {project / 'a.h'}\n"

    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert not list((project / ".cache").glob("*/headers.json"))


def test_source_removed_during_the_run_is_not_stored(project, version):
    def tidy(command):
        (project / "a.cpp").unlink()
        return 0, ""

    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert not list((project / ".cache").glob("*/headers.json"))


def test_unwritable_cache_still_returns_the_result(project, version):
    (project / ".cache").write_text("a file, not a folder")
    cache = make_cache(project)
    assert cache.run(["clang-tidy", "a.cpp"], "a.cpp", FakeTidy()) == (
        1,
        "a.cpp:1:1: warning: w [check]\n",
    )


def test_damaged_entry_is_a_miss(project, version):
    tidy = FakeTidy()
    cache = make_cache(project)
    cache.run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    for entry in (project / ".cache").glob("*/*.json"):
        if entry.name != "headers.json":
            entry.write_text("{}")
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert len(tidy.commands) == 2


def test_hit_survives_a_failing_touch(project, version):
    tidy = FakeTidy()
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    with patch("cpp_linter_hooks.tidy_cache.os.utime", side_effect=OSError):
        make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    assert len(tidy.commands) == 1


def test_old_entries_are_pruned_once_a_day(project, version):
    root = project / ".cache"
    old = root / "old"
    recent = root / "recent"
    old.mkdir(parents=True)
    recent.mkdir()
    long_ago = time.time() - tidy_cache.MAX_AGE - 10
    os.utime(old, (long_ago, long_ago))
    make_cache(project)
    assert not old.exists()
    assert recent.exists()

    # The stamp is fresh, so a second cache does not look again.
    os.utime(recent, (long_ago, long_ago))
    make_cache(project)
    assert recent.exists()


def test_prune_without_a_cache_folder(project):
    (project / ".cache").write_text("a file, not a folder")
    make_cache(project)  # does not raise


def test_args_of_an_entry():
    assert tidy_cache._args({"arguments": ["c++", 1]}) == ["c++", "1"]
    assert tidy_cache._args({"command": "c++ -c a.cpp"}) == ["c++", "-c", "a.cpp"]
    assert tidy_cache._args({}) == []


# --- the hook with the cache ---


@pytest.fixture
def hook_cache(project, version, monkeypatch):
    """Let the hook cache results in the project, with a fake clang-tidy."""
    monkeypatch.setattr(clang_tidy, "cache_dir", lambda: project / ".cache")
    tidy = FakeTidy()
    with (
        patch(
            "cpp_linter_hooks.clang_tidy.resolve_install_with_diagnostics",
            return_value=(None, None),
        ),
        patch("cpp_linter_hooks.clang_tidy._run_process", side_effect=tidy),
    ):
        yield tidy


def test_hook_reuses_results(project, hook_cache, capsys):
    (project / "b.cpp").write_text("int b;\n")
    for _ in range(2):
        retval, output = run_clang_tidy(["--verbose", "a.cpp", "b.cpp"])
        assert retval == 1
        assert "w [check]" in output

    assert len(hook_cache.commands) == 2  # one per file, on the first run only
    assert "reused for 2 of 2 files" in capsys.readouterr().err


def test_hook_parallel_reuses_results(project, hook_cache):
    (project / "b.cpp").write_text("int b;\n")
    run_clang_tidy(["-j", "2", "a.cpp", "b.cpp"])
    run_clang_tidy(["-j", "2", "--", "-std=c++17", "a.cpp", "b.cpp"])
    run_clang_tidy(["-j", "2", "a.cpp", "b.cpp"])
    assert len(hook_cache.commands) == 4
    assert all(LIST_HEADERS in command for command in hook_cache.commands)


@pytest.mark.parametrize("args", [["--no-cache"], ["--fix"], ["--export-fixes=f.yml"]])
def test_hook_without_cache(project, hook_cache, args):
    run_clang_tidy([*args, "a.cpp"])
    run_clang_tidy([*args, "a.cpp"])
    assert len(hook_cache.commands) == 2
    assert not any(LIST_HEADERS in command for command in hook_cache.commands)


def test_hook_outside_git_runs_without_cache(project, hook_cache, monkeypatch):
    monkeypatch.setattr(clang_tidy, "cache_dir", lambda: None)
    run_clang_tidy(["a.cpp"])
    assert hook_cache.commands == [["clang-tidy", "-quiet", "a.cpp"]]


def test_hook_cache_with_missing_executable(project, version, monkeypatch):
    monkeypatch.setattr(clang_tidy, "cache_dir", lambda: project / ".cache")
    with (
        patch(
            "cpp_linter_hooks.clang_tidy.resolve_install_with_diagnostics",
            return_value=(Path("/missing/clang-tidy"), None),
        ),
        patch("cpp_linter_hooks.clang_tidy._run_process", side_effect=OSError("nope")),
    ):
        assert run_clang_tidy(["a.cpp"]) == (1, "nope")


# --- found in the independent review ---


def write_db(folder, entries):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "compile_commands.json").write_text(json.dumps(entries))


@pytest.mark.parametrize("option", [["-p", "{}"], ["-p={}"]])
def test_database_folder_is_not_in_the_key(project, version, option):
    """Only the file's own entry counts: a corrected copy moves with every change."""

    def key(folder, *entries):
        write_db(project / folder, entries)
        args = [arg.format(folder) for arg in option]
        cache = make_cache(project, compile_db=folder)
        return cache.key(["clang-tidy", *args, "a.cpp"], "a.cpp")

    entry = {"directory": str(project), "file": "a.cpp", "command": "c++ -c a.cpp"}
    changed = {**entry, "command": "c++ -DX -c a.cpp"}
    other = {**entry, "file": "b.cpp"}
    assert key("copy1", entry) == key("copy2", entry, other)
    assert key("copy1", entry) != key("copy3", changed)


def test_corrected_database_is_the_one_hashed(project, hook_cache, monkeypatch):
    monkeypatch.setattr(clang_tidy, "adapt_database", lambda *_: "copy")
    entry = {"directory": str(project), "file": "a.cpp", "command": "c++ -c a.cpp"}
    write_db(project / "build", [entry])
    write_db(project / "copy", [entry])
    run_clang_tidy(["--compile-commands=build", "a.cpp"])
    write_db(project / "copy", [{**entry, "command": "c++ -DX -c a.cpp"}])
    run_clang_tidy(["--compile-commands=build", "a.cpp"])
    assert len(hook_cache.commands) == 2


def test_database_from_p_option_is_hashed(project, hook_cache):
    entry = {"directory": str(project), "file": "a.cpp", "command": "c++ -c a.cpp"}
    write_db(project / "build", [entry])
    run_clang_tidy(["-p", "build", "a.cpp"])
    entry["command"] = "c++ -DX -c a.cpp"
    write_db(project / "build", [entry])
    run_clang_tidy(["-p", "build", "a.cpp"])
    run_clang_tidy(["-p", "build", "a.cpp"])
    run_clang_tidy(["-p=build", "a.cpp"])
    assert len(hook_cache.commands) == 3


def test_p_option_looks_in_folders_above(project, version):
    entry = {"directory": str(project), "file": "a.cpp", "command": "c++ -c a.cpp"}
    write_db(project / "build", [entry])
    (project / "build" / "sub").mkdir()
    cache = make_cache(project, str(project / "build" / "sub"))
    assert cache._database(str(project / "a.cpp")) == (str(project / "build"), None)


def test_database_found_above_the_file_is_read(project, version):
    # clang-tidy finds ./compile_commands.json by itself, without -p.
    unit = {"directory": str(project), "file": "a.cpp", "command": "c++ -include x.h"}
    write_db(project, [unit])
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is None


def test_compile_flags_file_is_read(project, version):
    (project / "compile_flags.txt").write_text("-include\nx.h\n")
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is None
    (project / "compile_flags.txt").write_text("-DX\n\n")
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is not None


def test_borrowed_entry_with_a_forced_include_skips_the_cache(project, version):
    other = {"directory": str(project), "file": "b.cpp", "command": "c++ -include x.h"}
    write_db(project / "build", [other])
    cache = make_cache(project, str(project / "build"))
    assert cache.key(["clang-tidy", "a.cpp"], "a.cpp") is None


def test_header_folder_config_is_hashed(project, version):
    (project / "inc").mkdir()
    (project / "inc" / "h.h").write_text("int g;\n")
    commands = []

    def runner(command):
        commands.append(command)
        return 1, f". {project / 'inc' / 'h.h'}\nw\n"

    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    (project / "inc" / ".clang-tidy").write_text("CheckOptions: {}\n")
    make_cache(project).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    assert len(commands) == 2


def test_relative_headers_start_in_the_entry_folder(project, version):
    build = project / "build"
    (project / "inc").mkdir()
    (project / "inc" / "h.h").write_text("int g;\n")
    unit = {"directory": str(build), "file": "../a.cpp", "command": "c++ -I../inc"}
    write_db(build, [unit])
    commands = []

    def runner(command):
        commands.append(command)
        return 0, ". ../inc/h.h\n"

    make_cache(project, str(build)).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    make_cache(project, str(build)).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    (project / "inc" / "h.h").write_text("int changed;\n")
    make_cache(project, str(build)).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    assert len(commands) == 2


def test_relative_headers_of_a_borrowed_entry_are_not_stored(project, version):
    build = project / "build"
    other = {"directory": str(build), "file": "../b.cpp", "command": "c++ -I../inc"}
    write_db(build, [other])
    commands = []

    def runner(command):
        commands.append(command)
        return 0, ". ../inc/h.h\n"

    for _ in range(2):
        make_cache(project, str(build)).run(["clang-tidy", "a.cpp"], "a.cpp", runner)
    assert len(commands) == 2


def test_failed_write_leaves_no_temporary_file(project, monkeypatch):
    monkeypatch.setattr(tidy_cache.os, "replace", Mock(side_effect=PermissionError))
    with pytest.raises(PermissionError):
        tidy_cache._write(project / "x.json", "{}")
    assert not list(project.glob("x.json.*"))


def test_hook_reports_a_header_diagnostic_once(project, hook_cache):
    (project / "b.cpp").write_text("int b;\n")
    hook_cache.output = "a.h:1:1: warning: w [check]\n    1 | int f();\n      | ^\n"
    for _ in range(2):
        retval, output = run_clang_tidy(["a.cpp", "b.cpp"])
        assert retval == 1
        assert output.count("warning: w") == 1


def test_unreadable_compile_flags_file(project):
    (project / "compile_flags.txt").write_bytes(b"\xff\xfe-include\n")
    assert tidy_cache._flags_file_args(str(project)) == []


@pytest.mark.parametrize(
    "config",
    [
        "ExtraArgs: ['-include', 'forced.h']\n",
        "ExtraArgsBefore: [-imacros, m.h]\n",
    ],
)
def test_forced_include_in_config_skips_the_cache(project, version, config):
    (project / ".clang-tidy").write_text(config)
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is None


@pytest.mark.parametrize(
    "option",
    [
        ["--config={ExtraArgs: [-include, f.h]}"],
        ["--config", "{ExtraArgs: [-include, f.h]}"],
    ],
)
def test_forced_include_in_config_option_skips_the_cache(project, version, option):
    command = ["clang-tidy", *option, "a.cpp"]
    assert make_cache(project).key(command, "a.cpp") is None


def test_source_date_epoch_changes_the_key(project, version, monkeypatch):
    before = make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") != before


def test_headers_start_in_the_working_directory_after_dashes(project, version):
    """clang-tidy does not use the database when compiler arguments follow "--"."""
    entry = {"directory": str(project / "build"), "file": "../a.cpp", "command": "c++"}
    write_db(project / "build", [entry])
    command = ["clang-tidy", "-p", "build", "a.cpp", "--", "-Iinc"]
    cache = make_cache(project, compile_db="build")
    cache.run(command, "a.cpp", lambda _: (0, ". a.h\n"))
    stored = next((project / ".cache").glob("*/headers.json")).read_text()
    assert str(project / "a.h") in json.loads(stored)


@pytest.mark.parametrize(
    "option", [["--config-file=ci.yaml"], ["--config-file", "ci.yaml"]]
)
def test_changed_config_file_changes_the_key(project, version, option):
    command = ["clang-tidy", *option, "a.cpp"]
    (project / "ci.yaml").write_text("Checks: '-*,misc-*'\n")
    before = make_cache(project).key(command, "a.cpp")
    (project / "ci.yaml").write_text("Checks: '-*,modernize-*'\n")
    assert make_cache(project).key(command, "a.cpp") != before


def test_include_cleaner_check_keeps_the_cache(project, version):
    (project / ".clang-tidy").write_text("Checks: '-*,misc-include-cleaner'\n")
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is not None


def test_compile_flags_file_from_p_option_is_hashed(project, version):
    (project / "build").mkdir()
    flags = project / "build" / "compile_flags.txt"
    flags.write_text("-Iinclude\n")
    command = ["clang-tidy", "-p", "build", "a.cpp"]
    before = make_cache(project, "build").key(command, "a.cpp")
    flags.write_text("-Iinclude\n-DNEW\n")
    assert before is not None
    assert make_cache(project, "build").key(command, "a.cpp") != before
    flags.write_text("-include\nforced.h\n")
    assert make_cache(project, "build").key(command, "a.cpp") is None


def test_quoted_forced_include_skips_the_cache(project, version):
    entry = {
        "directory": str(project),
        "file": "a.cpp",
        "command": 'c++ "-include" "f.h" -c a.cpp',
    }
    write_db(project, [entry])
    assert make_cache(project).key(["clang-tidy", "a.cpp"], "a.cpp") is None


def test_vfs_overlay_skips_the_cache(project, version):
    command = ["clang-tidy", "--vfsoverlay=o.yaml", "a.cpp"]
    assert make_cache(project).key(command, "a.cpp") is None


@pytest.mark.parametrize(
    "flag",
    [
        "-fmodules",
        "-fcxx-modules",
        "-fmodule-map-file=m.modulemap",
        "-fprebuilt-module-path=m",
        "-Wp,-include,f.h",
    ],
)
def test_modules_and_preprocessor_options_skip_the_cache(project, version, flag):
    command = ["clang-tidy", "a.cpp"]
    config = project / ".clang-tidy"
    config.write_text(f"ExtraArgs: ['{flag}']\n")
    assert make_cache(project).key(command, "a.cpp") is None
    config.unlink()
    assert make_cache(project).key(command, "a.cpp") is not None
    arguments = ["c++", flag, "-c", "a.cpp"]
    entry = {"directory": str(project), "file": "a.cpp", "arguments": arguments}
    write_db(project, [entry])
    assert make_cache(project).key(command, "a.cpp") is None


def test_header_changed_between_two_files_is_not_stored(project, version):
    """The header's hash is read once, so it can be older than the second file's run."""
    (project / "b.cpp").write_text('#include "a.h"\n')
    cache, tidy = make_cache(project), FakeTidy()
    cache.run(["clang-tidy", "a.cpp"], "a.cpp", tidy)
    (project / "a.h").write_text("int g();\n")
    changed = time.time()
    os.utime(project / "a.h", (changed, changed))
    time.sleep(0.05)
    cache.run(["clang-tidy", "b.cpp"], "b.cpp", tidy)
    (project / "a.h").write_text("int f();\n")
    make_cache(project).run(["clang-tidy", "b.cpp"], "b.cpp", tidy)
    assert [c[-1] for c in tidy.commands] == ["a.cpp", "b.cpp", "b.cpp"]


def test_hook_without_files_still_runs_clang_tidy(project, hook_cache):
    run_clang_tidy(["--no-compile-commands", "--list-checks"])
    assert len(hook_cache.commands) == 1
