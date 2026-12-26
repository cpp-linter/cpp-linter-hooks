"""Tests of the compile_commands.json that the hook corrects for clang-tidy."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cpp_linter_hooks import clang_tidy, compile_commands
from cpp_linter_hooks.clang_tidy import run_clang_tidy

SILENCE = " ".join(compile_commands.SILENCE)


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch, real_correction, real_compile_db_check):
    """A git repository, also the current directory, with an empty build/."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "build").mkdir()
    return tmp_path


@pytest.fixture
def probe(monkeypatch):
    """Answer which options clang-tidy rejects, and record the questions."""
    fake = SimpleNamespace(rejected=set(), calls=[])

    def rejected(executable, compiler, options):
        fake.calls.append((compiler, options))
        return fake.rejected

    monkeypatch.setattr(compile_commands, "_rejected", rejected)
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


def corrected(repo):
    """Return the corrected commands of build/compile_commands.json."""
    assert compile_commands.write_corrected_database("build", str(repo), "tidy")
    entries = json.loads((repo / "compile_commands.json").read_bytes())
    return [entry["arguments"] for entry in entries]


# --- corrections --------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("g++ -Wall -c main.cpp", f"g++ {SILENCE} -Wall -c main.cpp"),
        (
            "g++ -Werror -Werror=format -Wno-error=foo -c main.cpp",
            f"g++ {SILENCE} -Wformat -Wno-error=foo -c main.cpp",
        ),
        ("ccache /bin/g++ -c a.cpp", f"/bin/g++ {SILENCE} -c a.cpp"),
        # CMake's precompiled header for clang.
        (
            (
                "clang++ -Xclang -include-pch -Xclang /b/pch.hxx.pch "
                "-Xclang -include -Xclang /b/pch.hxx -c main.cpp"
            ),
            f"clang++ {SILENCE} -Xclang -include -Xclang /b/pch.hxx -c main.cpp",
        ),
        (
            "clang++ @missing.modmap @other.rsp -c main.cpp",
            f"clang++ {SILENCE} @other.rsp -c main.cpp",
        ),
        (
            "clang++ -include defs.modmap -c main.cpp",
            f"clang++ {SILENCE} -include defs.modmap -c main.cpp",
        ),
        (
            "cl.exe /nologo /WX /analyze /Yupch.h /Fppch.pch /FIpch.h /c main.cpp",
            f"cl.exe {SILENCE} /nologo /FIpch.h /c main.cpp",
        ),
    ],
)
def test_options_that_no_clang_tidy_can_use(repo, probe, command, expected):
    write_db(repo, command, command.split())
    assert corrected(repo) == [expected.split()] * 2


def test_modmap_that_exists_is_kept(repo, probe):
    (repo / "build" / "main.modmap").touch()
    write_db(repo, "clang++ @main.modmap -c main.cpp")
    assert "@main.modmap" in corrected(repo)[0]


def test_rejected_options_are_dropped(repo, probe):
    probe.rejected = {"-fgcc-only", "-mabi=", "-std=c++1", "-fcc1-only"}
    write_db(
        repo,
        "g++ -fgcc-only -mabi=ms -std=c++1 -mavx -Xclang -fcc1-only -c main.cpp",
        "g++ -std=c++11 -c main.cpp",
    )
    assert corrected(repo) == [
        f"g++ {SILENCE} -mavx -Xclang -fcc1-only -c main.cpp".split(),
        f"g++ {SILENCE} -std=c++11 -c main.cpp".split(),
    ]


def test_clang_tidy_is_asked_once_for_each_compiler_and_target(repo, probe):
    write_db(
        repo,
        # The first and the last option would hide the others.
        "g++ -Wfatal-errors --param max-inline-insns=9 -fgcc-only -Ia -c a.cpp -w",
        "g++ -O2 -c b.cpp",
        "clang++ --target=arm-none-eabi -mthumb -c a.cpp",
        "clang++ -target x86_64-linux-gnu -mavx -c b.cpp",
        "cl.exe /MP /c c.cpp",
    )
    corrected(repo)
    assert probe.calls == [
        ("g++", ["-fgcc-only", "-O2"]),
        ("clang++", ["--target=arm-none-eabi", "--target=arm-none-eabi", "-mthumb"]),
        ("clang++", ["-target", "x86_64-linux-gnu", "-mavx"]),
    ]


@pytest.mark.parametrize("content", ["not json", "[1]", '{"a": 1}', '[{"file": "a"}]'])
def test_invalid_database(repo, probe, content):
    (repo / "build" / "compile_commands.json").write_text(content)
    assert not compile_commands.write_corrected_database("build", str(repo), "tidy")


@pytest.mark.parametrize("empty", ["", " ", []])
def test_entry_without_a_command_is_left_out(repo, probe, empty):
    write_db(repo, empty, "g++ -c main.cpp")
    assert corrected(repo) == [f"g++ {SILENCE} -c main.cpp".split()]


def test_database_without_any_command(repo, probe):
    write_db(repo, "", "")
    assert not compile_commands.write_corrected_database("build", str(repo), "tidy")


def test_copy_that_cannot_be_written(repo, probe):
    write_db(repo, "g++ -c main.cpp")
    copy = str(repo / "missing")
    assert not compile_commands.write_corrected_database("build", copy, "tidy")


def test_quotes(repo, probe):
    write_db(repo, r'g++ -DV=\"a\" "-I/a b" "-DW=\"c\"" -c "main.cpp"')
    assert corrected(repo)[0][5:] == [
        '-DV="a"',
        "-I/a b",
        '-DW="c"',
        "-c",
        "main.cpp",
    ]


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
def test_escapes_of_a_posix_shell(repo, probe):
    # CMake escapes a backtick, and Ninja a dollar sign, inside double quotes.
    write_db(repo, r"""g++ "-DA=\"\$5\`\"" '-DB="\n"' -DC=\'\  -c main.cpp""")
    assert corrected(repo)[0][5:] == [
        '-DA="$5`"',
        r'-DB="\n"',
        "-DC=' ",
        "-c",
        "main.cpp",
    ]


def test_folder_named_with_an_emoji(repo, probe):
    write_db(repo, "g++ -I/😀 -c main.cpp")
    assert corrected(repo)[0][5] == "-I/😀"
    assert "😀" in (repo / "compile_commands.json").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="needs Windows paths")
def test_windows_paths(repo, probe):  # pragma: no cover
    write_db(repo, r'C:\bin\g++.exe "-IC:\a b" -c C:\main.cpp')
    assert corrected(repo)[0][0] == r"C:\bin\g++.exe"
    assert corrected(repo)[0][5:] == [r"-IC:\a b", "-c", r"C:\main.cpp"]


# --- the compilers' answers ---------------------------------------------------


def fake_run(monkeypatch, stdout="", stderr=""):
    """Replace subprocess.run and return the list of recorded commands."""
    commands = []

    def run(command, **_):
        commands.append(command)
        return SimpleNamespace(stdout=stdout, stderr=stderr)

    monkeypatch.setattr(compile_commands.subprocess, "run", run)
    return commands


@pytest.mark.parametrize(
    ("compiler", "source"), [("/usr/bin/g++", "empty.cpp"), ("gcc", "empty.c")]
)
def test_how_clang_names_the_options_it_rejects(monkeypatch, compiler, source):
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
    )
    assert compile_commands._rejected("clang-tidy", compiler, ["-O2"]) == {
        "-fmodules-ts",
        "-fanalyzer",
        "-mlong-calls",
        "-mtune=foo",
        "-std=c++99",
        "-fdiagnostics-format=json",
    }
    assert Path(commands[0][-1]).name == source


SEARCH_LIST = """\
#include "..." search starts here:
#include <...> search starts here:
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/../../../../arm-none-eabi/include/c++/13.2.1
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/include
 /opt/arm/lib/gcc/arm-none-eabi/13.2.1/include-fixed
 /opt/arm/arm-none-eabi/include
End of search list.
"""


@pytest.mark.parametrize(("file", "language"), [("a.c", "c"), ("a.cpp", "c++")])
def test_headers_of_a_cross_compiler(repo, probe, monkeypatch, file, language):
    compile_commands._cross_headers.cache_clear()
    monkeypatch.setattr(compile_commands.shutil, "which", lambda name: f"/bin/{name}")
    commands = fake_run(monkeypatch, stderr=SEARCH_LIST)
    write_db(repo, *["arm-none-eabi-g++ -mthumb -O2"] * 2, file=file)
    headers = [
        os.path.normpath("/opt/arm/arm-none-eabi/include/c++/13.2.1"),
        os.path.normpath("/opt/arm/arm-none-eabi/include"),
    ]
    expected = ["arm-none-eabi-g++", *SILENCE.split()]
    expected += ["-idirafter", headers[0], "-idirafter", headers[1], "-mthumb", "-O2"]
    assert corrected(repo) == [expected] * 2
    # The compiler is asked once, not for every file.
    assert [command[:4] for command in commands] == [
        ["/bin/arm-none-eabi-g++", "-mthumb", "-x", language]
    ]


def test_cross_compiler_that_is_not_installed(repo, probe):
    write_db(repo, "no-such-target-g++ -c a.cpp")
    assert corrected(repo) == [["no-such-target-g++", *SILENCE.split(), "-c", "a.cpp"]]


def test_cross_compiler_that_does_not_answer(repo, probe, monkeypatch):
    def run(command, timeout, **_):
        raise subprocess.TimeoutExpired(command, timeout)

    compile_commands._cross_headers.cache_clear()
    monkeypatch.setattr(compile_commands.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(compile_commands.subprocess, "run", run)
    write_db(repo, "arm-none-eabi-g++ -c a.cpp")
    assert not compile_commands.write_corrected_database("build", str(repo), "tidy")


# --- in the hook ----------------------------------------------------------------


@pytest.fixture
def commands(repo, monkeypatch):
    """Run the hook without clang-tidy; record its commands."""
    recorded = []
    monkeypatch.setattr(
        clang_tidy, "resolve_install_with_diagnostics", lambda *_: ("tidy", None)
    )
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
def test_hook_uses_a_corrected_copy(repo, probe, commands, args, capsys):
    write_db(repo, "g++ -c main.cpp")
    assert run_clang_tidy([*args, "-v", "--checks=a", "main.cpp"]) == (0, "")
    ((tidy, p, copy, *rest),) = commands
    assert (tidy, p, rest) == ("tidy", "-p", ["--checks=a", "main.cpp"])
    assert copy != "build"
    assert not os.path.exists(copy)
    assert "Using the compilation database in build" in capsys.readouterr().err


def test_hook_corrects_a_database_above_the_file(repo, commands):
    (repo / "compile_commands.json").write_text("[]")
    run_clang_tidy(["main.cpp"])
    assert commands[0][:3] == ["tidy", "-quiet", "-p"]
    assert commands[0][3] != str(repo)
    run_clang_tidy(["--no-compile-commands", "main.cpp"])
    assert commands[1] == ["tidy", "-quiet", "main.cpp"]


def test_hook_leaves_several_databases_to_clang_tidy(repo, commands):
    (repo / "compile_flags.txt").touch()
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
