"""Tests of the compilation database that the hook corrects for clang-tidy."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cpp_linter_hooks import clang_tidy, compile_db
from cpp_linter_hooks.clang_tidy import run_clang_tidy

SILENCE = " ".join(compile_db.SILENCE)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository, also the current directory, with an empty build/."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "build").mkdir()
    return tmp_path


@pytest.fixture
def tool(repo):
    """A file that stands for the clang-tidy executable."""
    path = repo / "clang-tidy"
    path.touch()
    return str(path)


@pytest.fixture
def probe(monkeypatch):
    """Answer clang-tidy's probe with set values and record the calls."""
    fake = SimpleNamespace(unusable=set(), noisy=False, calls=[])

    def run(executable, compiler, options):
        fake.calls.append((compiler, options))
        return fake.unusable, fake.noisy

    monkeypatch.setattr(compile_db, "_probe", run)
    return fake


def write_db(repo, *commands, **fields):
    """Write build/compile_commands.json, one entry per command."""
    entries = [
        {
            "directory": str(repo / "build"),
            "file": str(repo / "main.cpp"),
            ("arguments" if isinstance(command, list) else "command"): command,
            **fields,
        }
        for command in commands
    ]
    database = repo / "build" / "compile_commands.json"
    database.write_text(json.dumps(entries), encoding="utf-8")


def adapted_entries(tool):
    """Return the entries of the corrected copy, which must exist."""
    directory = compile_db.adapt_database("build", tool)
    assert directory != "build"
    return json.loads(Path(directory, "compile_commands.json").read_text())


def adapted_command(tool):
    """Return the command of the only entry of the corrected copy."""
    (entry,) = adapted_entries(tool)
    return entry["command"]


# --- what stays as it is ----------------------------------------------------


def test_clean_database_is_used_as_it_is(repo, tool, probe):
    write_db(repo, "clang++ -std=c++20 -Wall -c main.cpp")
    assert compile_db.adapt_database("build", tool) == "build"
    assert compile_db.adapt_database("build", tool) == "build"
    assert len(probe.calls) == 1, "the second run reuses the first answer"


@pytest.mark.parametrize("content", ["not json", "[1]", '{"a": 1}', "[]"])
def test_unreadable_database_is_left_to_clang_tidy(repo, tool, probe, content):
    (repo / "build" / "compile_commands.json").write_text(content)
    assert compile_db.adapt_database("build", tool) == "build"


def test_missing_database(repo, tool):
    assert compile_db.adapt_database("build", tool) == "build"


def test_entry_without_command(repo, tool, probe):
    write_db(repo, "", [])
    assert compile_db.adapt_database("build", tool) == "build"
    assert probe.calls == []


def test_outside_a_git_repository(repo, tool, monkeypatch):
    write_db(repo, "g++ -Werror -c main.cpp")
    monkeypatch.setenv("GIT_DIR", str(repo / "nowhere"))
    assert compile_db.adapt_database("build", tool) == "build"


def test_copy_that_cannot_be_written(repo, tool, probe):
    write_db(repo, "g++ -Werror -c main.cpp")
    (repo / ".git" / "cpp-linter-hooks").touch()
    assert compile_db.adapt_database("build", tool) == "build"


# --- corrections --------------------------------------------------------------


def test_unknown_options_are_dropped(repo, tool, probe):
    probe.unusable, probe.noisy = {"-fmodules-ts"}, True
    write_db(repo, "g++ -fmodules-ts -Wlogical-op -c main.cpp")
    assert adapted_command(tool) == (f"g++ {SILENCE} -Wlogical-op -c main.cpp")


def test_value_of_another_option_is_kept(repo, tool, probe):
    probe.unusable = {"-fcc1-only", "-fgcc-only"}
    write_db(repo, "clang++ -Xclang -fcc1-only -fgcc-only -c main.cpp")
    assert adapted_command(tool) == "clang++ -Xclang -fcc1-only -c main.cpp"
    assert probe.calls == [("clang++", ["-fgcc-only"])]


def test_option_named_without_its_value_is_dropped(repo, tool, probe):
    probe.unusable = {"-mabi="}
    write_db(repo, "g++ -mabi=ms -mavx -c main.cpp")
    assert adapted_command(tool) == "g++ -mavx -c main.cpp"


def test_options_that_would_spoil_the_probe_are_left_out(repo, tool, probe):
    write_db(
        repo,
        "g++ -Wfatal-errors --param max-inline-insns-single=9 -fgcc-only -c a.cpp",
        "g++ -w -c b.cpp",
    )
    compile_db.adapt_database("build", tool)
    assert probe.calls == [("g++", ["-fgcc-only"])]


def test_each_target_is_probed_by_itself(repo, tool, probe):
    write_db(
        repo,
        "clang++ --target=arm-none-eabi -mthumb -c a.cpp",
        "clang++ -target x86_64-linux-gnu -mavx -c b.cpp",
    )
    compile_db.adapt_database("build", tool)
    assert probe.calls == [
        ("clang++", ["--target=arm-none-eabi", "--target=arm-none-eabi", "-mthumb"]),
        ("clang++", ["-target", "x86_64-linux-gnu", "-mavx"]),
    ]


def test_werror(repo, tool, probe):
    write_db(repo, "g++ -Werror -Werror=format -Wall -Wno-error=foo -c main.cpp")
    assert adapted_command(tool) == "g++ -Wformat -Wall -Wno-error=foo -c main.cpp"


def test_only_the_entries_that_need_it_change(repo, tool, probe):
    write_db(repo, "g++ -c a.cpp", "g++ -Werror -c b.cpp")
    first, second = adapted_entries(tool)
    assert first["command"] == second["command"].replace("b.cpp", "a.cpp")


def test_quoting_of_the_other_words_is_kept(repo, tool, probe):
    write_db(repo, r'g++ -DV=\"a\" "-I/a b" -Werror "-DW=\"c\"" -c "main.cpp"')
    assert adapted_command(tool) == (
        r'g++ -DV=\"a\" "-I/a b" "-DW=\"c\"" -c "main.cpp"'
    )


def test_arguments_list(repo, tool, probe):
    write_db(repo, ["ccache", "/usr/bin/g++", "-DA=a b", "-Werror", "main.cpp"])
    (entry,) = adapted_entries(tool)
    assert entry["arguments"] == ["ccache", "/usr/bin/g++", "-DA=a b", "main.cpp"]
    assert probe.calls == [("/usr/bin/g++", [])]


def test_cmake_clang_precompiled_header(repo, tool, probe):
    write_db(
        repo,
        "clang++ -Winvalid-pch -Xclang -include-pch -Xclang /b/pch.hxx.pch "
        "-Xclang -include -Xclang /b/pch.hxx -c main.cpp",
    )
    assert adapted_command(tool) == (
        f"clang++ {SILENCE} -Wno-ignored-gch "
        "-Winvalid-pch -Xclang -include -Xclang /b/pch.hxx -c main.cpp"
    )


def test_gcc_precompiled_header(repo, tool, probe):
    write_db(repo, "g++ -include /b/pch.hxx -c main.cpp")
    assert adapted_command(tool) == (
        f"g++ {SILENCE} -Wno-ignored-gch -include /b/pch.hxx -c main.cpp"
    )


def test_msvc(repo, tool, probe):
    write_db(
        repo, "cl.exe /nologo /W4 /WX /analyze /Yupch.h /Fppch.pch /FIpch.h /c main.cpp"
    )
    assert adapted_command(tool) == (
        "cl.exe -Qunused-arguments /nologo /W4 /FIpch.h /c main.cpp"
    )
    assert probe.calls == []


def test_missing_modmap_is_dropped_until_it_exists(repo, tool, probe):
    write_db(repo, "clang++ @main.modmap @other.rsp -c main.cpp")
    assert adapted_command(tool) == "clang++ @other.rsp -c main.cpp"
    # The build writes the file, but does not change compile_commands.json.
    (repo / "build" / "main.modmap").touch()
    assert compile_db.adapt_database("build", tool) == "build"
    # "ninja clean" removes it again.
    (repo / "build" / "main.modmap").unlink()
    assert adapted_command(tool) == "clang++ @other.rsp -c main.cpp"


def test_cross_compiler_headers(repo, tool, probe, monkeypatch):
    calls = []

    def headers(*key):
        calls.append(key)
        return [str(repo / "arm include")]

    monkeypatch.setattr(compile_db, "_cross_headers", headers)
    (repo / "arm include").mkdir()
    write_db(
        repo,
        "arm-none-eabi-g++ -mthumb -O2 -c a.cpp",
        "arm-none-eabi-g++ -mthumb -O0 -c b.cpp",
    )
    first, second = adapted_entries(tool)
    folder = compile_db._quote(str(repo / "arm include"))
    assert first["command"] == (
        f"arm-none-eabi-g++ -idirafter {folder} -mthumb -O2 -c a.cpp"
    )
    assert folder in second["command"]
    assert calls == [("arm-none-eabi-g++", ("-mthumb",), "c++")]

    # Another toolchain version puts its headers elsewhere.
    adapted_entries(tool)
    assert len(calls) == 1
    (repo / "arm include").rmdir()
    adapted_entries(tool)
    assert len(calls) == 2


def test_cross_compiler_headers_for_c(repo, tool, probe, monkeypatch):
    languages = []
    monkeypatch.setattr(
        compile_db, "_cross_headers", lambda *key: languages.append(key[2]) or []
    )
    write_db(repo, "arm-none-eabi-gcc -c main.c", file="main.c")
    compile_db.adapt_database("build", tool)
    assert languages == ["c"]


def test_unused_copies_are_removed(repo, tool, probe):
    write_db(repo, "g++ -Werror -c main.cpp")
    old = Path(compile_db.adapt_database("build", tool))
    long_ago = time.time() - compile_db.MAX_AGE - 60
    os.utime(old, (long_ago, long_ago))
    write_db(repo, "g++ -Werror -O2 -c main.cpp")
    new = Path(compile_db.adapt_database("build", tool))
    assert new.is_dir()
    assert not old.exists()


# --- the compilers' answers ---------------------------------------------------


def fake_run(monkeypatch, stdout="", stderr="", error=None):
    """Replace subprocess.run and return the list of recorded commands."""
    commands = []

    def run(command, **_):
        commands.append(command)
        if error:
            raise error
        return SimpleNamespace(stdout=stdout, stderr=stderr)

    monkeypatch.setattr(compile_db.subprocess, "run", run)
    return commands


def test_probe_reads_what_clang_tidy_rejects(monkeypatch):
    commands = fake_run(
        monkeypatch,
        stdout=(
            "error: unknown argument: '-fmodules-ts' [clang-diagnostic-error]\n"
            "error: unknown argument '-fanalyzer'; did you mean '-Xanalyzer'?\n"
            "error: unsupported option '-mlong-calls' for target 'x86_64'\n"
            "error: unsupported argument 'foo' to option '-mtune='\n"
            "error: invalid value 'c++99' in '-std=c++99'\n"
            "error: invalid value 'json' in '-fdiagnostics-format json'\n"
        ),
        stderr="5 errors generated.\n",
    )
    assert compile_db._probe("clang-tidy", "/usr/bin/g++", ["-O2"]) == (
        {
            "-fmodules-ts",
            "-fanalyzer",
            "-mlong-calls",
            "-mtune=foo",
            "-std=c++99",
            "-fdiagnostics-format=json",
        },
        True,
    )
    assert commands[0][-1].endswith("probe.cpp")


def test_probe_of_known_options(monkeypatch):
    commands = fake_run(monkeypatch)
    assert compile_db._probe("clang-tidy", "gcc", ["-O2"]) == (set(), False)
    assert commands[0][-1].endswith("probe.c")


def test_probe_without_clang_tidy(monkeypatch):
    fake_run(monkeypatch, error=OSError())
    assert compile_db._probe("clang-tidy", "gcc", []) == (set(), False)


SEARCH_LIST = """\
#include "..." search starts here:
#include <...> search starts here:
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/../../../../arm-none-eabi/include/c++/13.2.1
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/include
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/include-fixed
 /opt/arm/arm-none-eabi/include
End of search list.
"""


def test_cross_headers(monkeypatch):
    commands = fake_run(monkeypatch, stderr=SEARCH_LIST)
    monkeypatch.setattr(compile_db.shutil, "which", lambda name: f"/bin/{name}")
    folders = compile_db._cross_headers("arm-none-eabi-g++", ("-mthumb",), "c++")
    assert folders == [
        os.path.normpath("/opt/arm/arm-none-eabi/include/c++/13.2.1"),
        os.path.normpath("/opt/arm/arm-none-eabi/include"),
    ]
    assert commands[0][:3] == ["/bin/arm-none-eabi-g++", "-mthumb", "-E"]


def test_cross_headers_without_an_answer(monkeypatch):
    fake_run(monkeypatch, stderr="unknown option")
    assert compile_db._cross_headers("no-such-target-g++", (), "c++") == []
    monkeypatch.setattr(compile_db.shutil, "which", lambda name: name)
    assert compile_db._cross_headers("arm-none-eabi-g++", (), "c++") == []
    fake_run(monkeypatch, error=OSError())
    assert compile_db._cross_headers("arm-none-eabi-g++", (), "c++") == []


# --- quoting on both kinds of system ------------------------------------------


def test_words_on_posix():
    if os.name == "nt":
        pytest.skip("POSIX quoting")
    command = r"""g++ -DA=\"x\ y\" '-DB="c d"' "-I/a b" -c main.cpp"""
    words = compile_db.WORD.findall(command)
    assert " ".join(words) == command
    assert [compile_db._unquote(word) for word in words] == shlex.split(command)
    assert compile_db._quote("/a b") == "'/a b'"


@pytest.mark.skipif(os.name != "nt", reason="Windows quoting")
def test_words_on_windows():  # pragma: no cover
    command = r'C:\bin\g++.exe -DA=\"x\" "-IC:\a b" -c C:\main.cpp'
    words = compile_db.WORD.findall(command)
    assert " ".join(words) == command
    assert [compile_db._unquote(word) for word in words] == [
        r"C:\bin\g++.exe",
        '-DA="x"',
        r"-IC:\a b",
        "-c",
        r"C:\main.cpp",
    ]
    assert compile_db._quote(r"C:\a b") == r'"C:\a b"'


# --- in the hook ----------------------------------------------------------------


@pytest.fixture
def commands(repo, monkeypatch):
    """Run the hook without clang-tidy; record its commands."""
    recorded = []
    monkeypatch.setattr(
        clang_tidy, "resolve_install_with_diagnostics", lambda *_: ("tidy", None)
    )
    monkeypatch.setattr(clang_tidy, "adapt_database", lambda folder, _: "copy")
    monkeypatch.setattr(
        clang_tidy,
        "_exec_clang_tidy",
        lambda command: recorded.append(command) or (0, ""),
    )
    (repo / "main.cpp").touch()
    return recorded


@pytest.mark.parametrize(
    "args", [[], ["-p", "build"], ["-p=build"], ["--compile-commands=build"]]
)
def test_hook_uses_the_copy(repo, commands, args, capsys):
    write_db(repo, "g++ -c main.cpp")
    assert run_clang_tidy([*args, "-v", "--checks=a", "main.cpp"]) == (0, "")
    assert commands == [["tidy", "-p", "copy", "--checks=a", "main.cpp"]]
    assert "Using a copy of compile_commands.json" in capsys.readouterr().err


def test_hook_uses_the_copy_of_a_database_above_the_file(repo, commands):
    (repo / "compile_commands.json").write_text("[]")
    run_clang_tidy(["main.cpp"])
    assert commands == [["tidy", "-quiet", "-p", "copy", "main.cpp"]]
    run_clang_tidy(["--no-compile-commands", "main.cpp"])
    assert commands[1] == ["tidy", "-quiet", "main.cpp"]


def test_hook_leaves_other_databases_alone(repo, commands):
    (repo / "compile_flags.txt").touch()
    run_clang_tidy(["main.cpp"])
    (repo / "sub").mkdir()
    (repo / "sub" / "compile_commands.json").touch()
    (repo / "sub" / "a.cpp").touch()
    run_clang_tidy(["main.cpp", "sub/a.cpp"])
    assert not any("-p" in command for command in commands)


def test_real_clang_tidy_accepts_a_gcc_database(repo):
    """The GCC options of a C++20 project do not fail a clean file."""
    (repo / "main.cpp").write_text("int main() { return 0; }\n")
    (repo / ".clang-tidy").write_text("Checks: 'bugprone-*'\n")
    write_db(
        repo,
        "g++ -std=gnu++20 -fmodules-ts -fdeps-format=p1689r5 -Wlogical-op -Werror "
        "-o main.o -c ../main.cpp",
    )
    retval, output = run_clang_tidy(["main.cpp"])
    assert (retval, output) == (0, "")


@pytest.mark.parametrize(
    "options",
    [
        "-Wfatal-errors -fmodules-ts -fdeps-format=p1689r5",
        "--param max-inline-insns-single=500 -fno-gnu-unique",
        "-fno-gnu-unique --param max-inline-insns-single=500",
        "-finline-limit=1000",
        "-std=gnu++99999",
    ],
)
def test_real_clang_tidy_accepts_gcc_options(repo, options):
    (repo / "main.cpp").write_text("int main() { return 0; }\n")
    (repo / ".clang-tidy").write_text("Checks: 'bugprone-*'\n")
    write_db(repo, f"g++ {options} -c ../main.cpp")
    assert run_clang_tidy(["main.cpp"]) == (0, "")


def test_real_clang_tidy_accepts_an_msvc_database(repo):
    """Ordinary MSVC options do not fail a clean file."""
    (repo / "main.cpp").write_text("int main() { return 0; }\n")
    (repo / ".clang-tidy").write_text("Checks: 'bugprone-*'\n")
    write_db(
        repo,
        "cl.exe /nologo /TP /EHsc /W4 /WX /MP /analyze:external- /Fomain.obj /c ../main.cpp",
    )
    retval, output = run_clang_tidy(["main.cpp"])
    assert (retval, output) == (0, "")


@pytest.mark.skipif(sys.platform != "linux", reason="needs a cross compiler")
@pytest.mark.skipif(not shutil.which("arm-none-eabi-g++"), reason="needs ARM GCC")
def test_real_cross_compiler(repo):  # pragma: no cover
    (repo / "main.cpp").write_text("#include <cstdint>\nstd::uint32_t value;\n")
    (repo / ".clang-tidy").write_text("Checks: 'bugprone-*'\n")
    write_db(repo, "arm-none-eabi-g++ -mcpu=cortex-m4 -mthumb -c ../main.cpp")
    assert run_clang_tidy(["main.cpp"]) == (0, "")
