"""Pre-commit hook wrapper for clang-tidy."""

import json
import os
import re
import subprocess
import sys
from argparse import ArgumentParser, ArgumentTypeError
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

from cpp_linter_hooks.changed_lines import (
    LineRanges,
    changed_lines,
    diff_range,
    normalize,
)
from cpp_linter_hooks.compile_db import COMPILE_COMMANDS_JSON, adapt_database
from cpp_linter_hooks.tidy_cache import TidyCache, cache_dir
from cpp_linter_hooks.util import (
    file_argument,
    fix_lock,
    resolve_install_with_diagnostics,
)

COMPILE_DB_SEARCH_DIRS = ["build", "out", "cmake-build-debug", "_build", "builddir"]
# Searched after COMPILE_DB_SEARCH_DIRS. When a pattern matches several
# directories, the most recently written compile_commands.json wins.
COMPILE_DB_SEARCH_GLOBS = ["cmake-build-*", "build-*", "build/*", "out/build/*"]
# Files clang-tidy finds by itself in a source file's directory or its parents.
COMPILATION_DATABASE_FILES = (COMPILE_COMMANDS_JSON, "compile_flags.txt")
# Windows limits a whole command line to 32,767 characters and Linux limits one
# argument to 128 KiB. Commands that carry a --line-filter stay below this.
COMMAND_LINE_BUDGET = 30_000 if os.name == "nt" else 100_000
SOURCE_FILE_SUFFIXES = {
    ".c",
    ".cc",
    ".ccm",
    ".cp",
    ".cpp",
    ".cppm",
    ".cxx",
    ".cxxm",
    ".c++",
    ".c++m",
    ".cu",
    ".cuh",
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".h++",
    ".ino",
    ".ipp",
    ".inl",
    ".ixx",
    ".m",
    ".mm",
    ".tpp",
    ".txx",
}
# Files that are compiled themselves. Every other file, such as a .h or .inc,
# is included by them, so its warnings can show up there.
COMPILED_FILE_SUFFIXES = {
    ".c",
    ".cc",
    ".ccm",
    ".cp",
    ".cpp",
    ".cppm",
    ".cxx",
    ".cxxm",
    ".c++",
    ".c++m",
    ".cu",
    ".ino",
    ".ixx",
    ".m",
    ".mm",
}
COMPILE_COMMANDS_HINT = """\
Generate compile_commands.json with one of:
  CMake: cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  Meson: meson setup builddir
The hook finds it in build/ and builddir/. For another directory, pass
--compile-commands=<dir>."""

NO_CHECKS_ERROR = "Error: no checks enabled."
NO_CHECKS_HINT = """\
clang-tidy found no checks to run for some files. Their .clang-tidy file turns
every check off (for example Checks: '-*'), or they have none and clang-tidy 22
and newer enable no checks by default. To check them, set the checks you want
in a .clang-tidy file, for example
  Checks: 'bugprone-*,performance-*,readability-*'
or in args: ["--checks=bugprone-*,performance-*"]."""

MSVC_HINT = """\
Windows/MSVC clang-tidy hints:
  - Run from a Visual Studio Developer Command Prompt, or call vcvars64.bat first.
  - Make sure the Windows SDK and MSVC include paths are visible in that shell.
  - For MSVC-style compile databases, try --extra-arg-before=--driver-mode=cl.
  - If using CMake, generate compile_commands.json from the same toolchain."""


# Status lines clang-tidy prints around the diagnostics. They say nothing about
# the files being checked (e.g. "537 warnings generated." comes from system
# headers), so the hook drops them unless --verbose is given. clang-tidy 18 and
# older print the "generated" lines even with -quiet.
NOISE_LINE_PATTERNS = (
    re.compile(r"^\d+ (?:warning|error)s?(?: and \d+ errors?)? generated\.$"),
    re.compile(r"^Suppressed \d+ warnings? \(.*\)\.$"),
    re.compile(
        r"^Use -header-filter=.* to display errors from all non-system headers\."
    ),
    re.compile(r"^\[\d+/\d+\] Processing file .*\.$"),
)

# The first line of a diagnostic, and the lines that belong to it: its notes,
# the code it points at and the fix-it hints.
DIAGNOSTIC_LINE = re.compile(r"^.+:\d+:\d+: (?:warning|error): ")
CONTINUATION_LINE = re.compile(r"^(?:\s|.+:\d+:\d+: note: )")
DIAGNOSTIC_PATH = re.compile(
    r"^(.+?)(?=:\d+:\d+: (?:warning|error|note): )", re.MULTILINE
)

# Options whose value is a comma-separated list of check globs.
CHECK_GLOB_OPTIONS = (
    "--checks=",
    "-checks=",
    "--warnings-as-errors=",
    "-warnings-as-errors=",
)
CHECK_MODULES = (
    "abseil",
    "altera",
    "android",
    "boost",
    "bugprone",
    "cert",
    "clang-analyzer",
    "clang-diagnostic",
    "concurrency",
    "cppcoreguidelines",
    "darwin",
    "fuchsia",
    "google",
    "hicpp",
    "linuxkernel",
    "llvm",
    "llvmlibc",
    "misc",
    "modernize",
    "mpi",
    "objc",
    "openmp",
    "performance",
    "portability",
    "readability",
    "zircon",
)
# A single check glob such as "bugprone-*", "-modernize-use-trailing-return-type"
# or "*", optionally carrying a stray YAML quote.
CHECK_GLOB_FRAGMENT = re.compile(
    r"""^['"]?-?(?:\*[\w.*-]*|(?:"""
    + "|".join(re.escape(module) for module in CHECK_MODULES)
    + r""")-[\w.*-]*)['"]?$"""
)
QUOTES = ("'", '"')
# clang-tidy options that change files, with either one or two dashes.
FIX_NAMES = {"fix", "fix-errors", "fix-notes", "export-fixes"}


def _positive_int(value: str) -> int:
    """Parse a positive integer for the --jobs option."""
    jobs = int(value)
    if jobs < 1:
        raise ArgumentTypeError("--jobs must be greater than 0")
    return jobs


# No -h: argparse would read clang-tidy's -header-filter=... as -h, print the help
# and exit with 0, so the hook would pass without checking anything.
parser = ArgumentParser(add_help=False)
parser.add_argument("--help", action="help", help="Show this help message and exit")
parser.add_argument(
    "--version",
    default=None,
    help=(
        "Version of clang-tidy to install and run; defaults to the latest stable "
        "wheel on PyPI"
    ),
)
parser.add_argument(
    "--compile-commands",
    default=None,
    dest="compile_commands",
    help="Directory containing compile_commands.json to pass to clang-tidy via -p",
)
parser.add_argument(
    "--no-compile-commands",
    action="store_true",
    dest="no_compile_commands",
    help="Disable automatic compile_commands.json detection",
)
parser.add_argument(
    "-j",
    "--jobs",
    type=_positive_int,
    default=1,
    help="Number of clang-tidy processes to run in parallel (default: 1)",
)
parser.add_argument(
    "-v", "--verbose", action="store_true", help="Enable verbose output"
)
parser.add_argument("--fix", action="store_true", help="Apply fixes in place (-fix)")
parser.add_argument(
    "--no-cache",
    action="store_true",
    dest="no_cache",
    help=(
        "Run clang-tidy on every file, without reusing the results of files "
        "that did not change since an earlier run"
    ),
)
parser.add_argument(
    "--all-lines",
    action="store_true",
    dest="all_lines",
    help=(
        "Report problems on every line of the checked files. By default only "
        "lines added or changed by the commit (or by the pushed commits) are "
        "reported"
    ),
)


def _subdirectories(parent: str) -> list[str]:
    """Return the names of the directories in parent, or [] if it is missing."""
    try:
        with os.scandir(parent) as entries:
            return [entry.name for entry in entries if entry.is_dir()]
    except OSError:
        return []


def _newest_database(parent: str, prefix: str, names: list[str]) -> str | None:
    """Return the prefix-matching directory with the newest compile_commands.json."""
    newest, newest_mtime = None, 0.0
    for name in names:
        if not name.startswith(prefix):
            continue
        directory = f"{parent}/{name}" if parent else name
        try:
            mtime = os.stat(os.path.join(directory, COMPILE_COMMANDS_JSON)).st_mtime
        except OSError:
            continue
        if newest is None or mtime > newest_mtime:
            newest, newest_mtime = directory, mtime
    return newest


def _find_compile_commands() -> str | None:
    """Return the first common directory containing compile_commands.json."""
    # os.path and os.scandir instead of pathlib: this runs on every commit.
    for d in COMPILE_DB_SEARCH_DIRS:
        if os.path.isfile(os.path.join(d, COMPILE_COMMANDS_JSON)):
            return d
    listings: dict[str, list[str]] = {}
    for pattern in COMPILE_DB_SEARCH_GLOBS:
        parent, _, name = pattern.rpartition("/")
        if parent not in listings:
            listings[parent] = _subdirectories(parent or ".")
        found = _newest_database(parent, name.removesuffix("*"), listings[parent])
        if found:
            return found
    return None


def _nearest_database(folder: str) -> Path | None:
    """Return the compilation database in *folder* or its nearest parent."""
    # Every run comes through here, so plain strings rather than the slower pathlib.
    while True:
        for name in COMPILATION_DATABASE_FILES:
            if os.path.isfile(f"{folder}{os.sep}{name}"):
                return Path(folder, name)
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def _own_databases(source_files: list[str]) -> set[Path | None]:
    """Return the compilation databases clang-tidy finds by itself.

    Without -p, clang-tidy looks for compile_commands.json or compile_flags.txt
    in each source file's directory and then in its parents. None stands for a
    file without either.
    """
    cwd = os.getcwd()
    folders = {os.path.dirname(os.path.join(cwd, f)) for f in source_files}
    return {_nearest_database(folder) for folder in folders}


def _has_compilation_database(source_files: list[str]) -> bool:
    """Return whether clang-tidy finds a compilation database by itself."""
    return any(_own_databases(source_files))


def _has_option(args: list[str], *names: str) -> bool:
    """Return whether args set one of the given options, in any spelling."""
    return any(
        arg == name or arg.startswith(f"{name}=") for arg in args for name in names
    )


def _option_value(args: list[str], name: str) -> str | None:
    """Return the value of an option given as "name value" or "name=value"."""
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(f"{name}="):
            return arg.partition("=")[2]
    return None


def _gives_compile_flags(args: list[str]) -> bool:
    """Return whether args tell clang-tidy how to compile without a database."""
    return "--" in args or _has_option(
        args,
        "-p",
        "--extra-arg",
        "-extra-arg",
        "--extra-arg-before",
        "-extra-arg-before",
    )


def _is_ci() -> bool:
    """Return whether the hook runs in CI, as the CI environment variable says."""
    return os.environ.get("CI", "").strip().lower() not in ("", "0", "false", "no")


def _use_readable_database(
    args: list[str], source_files: list[str], executable: str, find: bool
) -> list[str]:
    """Return clang-tidy's args with a database it can read, given with -p.

    *find* says whether to look for the database clang-tidy would find by
    itself, when args have no -p.
    """
    position = next((i for i, arg in enumerate(args) if arg.startswith("-p=")), None)
    if position is not None:
        directory, end = args[position][3:], position + 1
    elif "-p" in args[:-1]:
        position = args.index("-p")
        directory, end = args[position + 1], position + 2
    else:
        databases = _own_databases(source_files) if find else set()
        database = databases.pop() if len(databases) == 1 else None
        if database is None or database.name != COMPILE_COMMANDS_JSON:
            return args
        directory, position, end = str(database.parent), 0, 0
    adapted = adapt_database(directory, executable)
    if adapted == directory:
        return args
    return [*args[:position], "-p", adapted, *args[end:]]


def _missing_compile_db_result() -> tuple[int, str]:
    """Build the result for a run that has no compilation database.

    Locally the hook skips clang-tidy, because without the compiler flags it
    reports missing headers instead of problems in the code. In CI the hook
    fails, so a broken setup does not pass unnoticed.
    """
    searched = ", ".join(
        f"{d}/" for d in COMPILE_DB_SEARCH_DIRS + COMPILE_DB_SEARCH_GLOBS
    )
    details = (
        "No compile_commands.json was found. The hook looked in "
        f"{searched} and clang-tidy looks next to each file and in its parent "
        "directories (compile_commands.json or compile_flags.txt).\n\n"
        f"{COMPILE_COMMANDS_HINT}\n\n"
        "To run clang-tidy without a compilation database, add "
        "--no-compile-commands."
    )
    if _is_ci():
        return 1, f"clang-tidy needs a compilation database.\n{details}"
    return 0, (
        "Skipped clang-tidy: it needs a compilation database to know how each "
        "file is compiled. In CI (CI=true) this fails the hook instead.\n"
        f"{details}"
    )


def _compile_commands_not_found_message(path: str) -> str:
    """Build the message for a --compile-commands directory without a database."""
    return (
        f"--compile-commands: no compile_commands.json in '{path}'.\n\n"
        f"{COMPILE_COMMANDS_HINT}"
    )


def _resolve_compile_db(
    hook_args, other_args
) -> tuple[str | None, tuple[int, str] | None]:
    """Resolve the compile_commands.json directory to pass as -p to clang-tidy.

    Returns (db_path, None) on success or (None, (retval, message)) on error.
    """
    if hook_args.no_compile_commands:
        return None, None

    # Covers both "-p ./build" (two tokens) and "-p=./build" (one token)
    has_p = _has_option(other_args, "-p")

    if hook_args.compile_commands:
        if has_p:
            print(
                "Warning: --compile-commands ignored; -p already in args",
                file=sys.stderr,
            )
            return None, None
        p = Path(hook_args.compile_commands)
        if not p.is_dir() or not (p / COMPILE_COMMANDS_JSON).exists():
            return None, (
                1,
                _compile_commands_not_found_message(hook_args.compile_commands),
            )
        return hook_args.compile_commands, None

    if not has_p:
        return _find_compile_commands(), None

    return None, None


def _looks_like_compile_db_error(output: str) -> bool:
    """Return whether clang-tidy output indicates a compile database problem."""
    lower_output = output.lower()
    compile_db_error = COMPILE_COMMANDS_JSON in lower_output and any(
        pattern in lower_output
        for pattern in (
            "not found",
            "no such file",
            "missing",
            "error",
            "could not",
        )
    )
    return compile_db_error or any(
        pattern in lower_output
        for pattern in (
            "error while trying to load a compilation database",
            "could not auto-detect compilation database",
            "no compilation database found",
        )
    )


def _looks_like_msvc_error(output: str) -> bool:
    """Return whether clang-tidy output indicates an MSVC setup problem."""
    lower_output = output.lower()
    cl_driver_error = "cl.exe" in lower_output and any(
        pattern in lower_output
        for pattern in ("not found", "doesn't exist", "unable to execute")
    )
    msvc_patterns = (
        "unable to find a visual studio installation",
        "visual studio installation",
        "vcruntime.h",
        "windows.h' file not found",
        "sal.h' file not found",
        "msvc",
        "unknown argument: '/",
        "unsupported option '/",
        "argument unused during compilation: '/",
    )
    return cl_driver_error or any(pattern in lower_output for pattern in msvc_patterns)


def _append_guidance(output: str) -> str:
    """Append troubleshooting guidance when clang-tidy output matches known errors."""
    hints: list[str] = []
    if _looks_like_compile_db_error(output) and COMPILE_COMMANDS_HINT not in output:
        hints.append(COMPILE_COMMANDS_HINT)
    if _looks_like_msvc_error(output) and MSVC_HINT not in output:
        hints.append(MSVC_HINT)
    if not hints:
        return output
    separator = "\n\n" if output.rstrip("\n") else ""
    return output.rstrip("\n") + separator + "\n\n".join(hints)


def _set_macos_sdkroot(verbose: bool) -> None:
    """Point clang-tidy at the macOS SDK when nothing else does.

    On macOS the C and C++ standard headers are in the Xcode or Command Line
    Tools SDK, and /usr/include does not exist. Apple's clang finds the SDK by
    itself, but clang-tidy is built from upstream LLVM and stops at
    "'ctype.h' file not found" unless SDKROOT or -isysroot names the SDK.
    An -isysroot in the compile command still wins over SDKROOT.
    """
    if sys.platform != "darwin" or os.environ.get("SDKROOT"):
        return
    try:
        sdk = subprocess.run(
            ["xcrun", "--show-sdk-path"],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return
    if sdk:
        os.environ["SDKROOT"] = sdk
        if verbose:
            print(f"Using the macOS SDK in {sdk} (SDKROOT)", file=sys.stderr)


def _run_process(command: list[str]) -> tuple[int, str]:
    """Run clang-tidy and return its exit code and output."""
    sp = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)
    return sp.returncode, (sp.stdout or "") + (sp.stderr or "")


def _result(returncode: int, output: str) -> tuple[int, str]:
    """Turn clang-tidy's exit code and output into the hook's result."""
    if NO_CHECKS_ERROR in output:
        # Keep the error line, not the whole --help text that follows it.
        return 1, NO_CHECKS_ERROR
    output = _append_guidance(output)
    retval = 1 if returncode != 0 or "warning:" in output or "error:" in output else 0
    return retval, output


def _exec_clang_tidy(command, cache: TidyCache | None = None) -> tuple[int, str]:
    """Run clang-tidy and return (retval, output).

    With a *cache*, the command checks one file, which comes right before
    any ``--`` and compiler arguments.
    """
    try:
        if cache is None:
            return _result(*_run_process(command))
        end = command.index("--") if "--" in command else len(command)
        return _result(*cache.run(command, command[end - 1], _run_process))
    except OSError as e:
        # For example a missing executable, or a command line that is too long.
        return 1, str(e)


def _strip_noise(output: str) -> str:
    """Drop clang-tidy status lines that do not point at a problem."""
    lines = output.splitlines()
    kept = [
        line
        for line in lines
        if not any(pattern.match(line) for pattern in NOISE_LINE_PATTERNS)
    ]
    if len(kept) == len(lines):
        return output
    return "\n".join(kept)


def _has_quiet_option(args: list[str]) -> bool:
    """Return whether the user already set clang-tidy's -quiet option."""
    return any(
        arg in ("-quiet", "--quiet") or arg.startswith(("-quiet=", "--quiet="))
        for arg in args
    )


def _unquote(value: str) -> str:
    """Remove one pair of matching quotes around a value."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in QUOTES:
        return value[1:-1]
    return value


def _looks_like_config_file(value: str) -> bool:
    """Return whether a --checks value names a file instead of check globs."""
    name = Path(value).name
    return name.startswith(".") or name.endswith((".yaml", ".yml")) or "/" in value


def _repair_check_args(args: list[str]) -> tuple[list[str], list[str]]:
    """Fix check lists that YAML mangled in .pre-commit-config.yaml.

    Returns (args, notes). Inside ``args: [...]`` YAML splits an unquoted
    ``--checks=-*,bugprone-*`` at each comma, and clang-tidy would then treat
    ``bugprone-*`` as a source file. Quotes written inside the value reach
    clang-tidy as part of the glob. Both are repaired here; the notes tell the
    user how to fix the configuration.
    """
    repaired: list[str] = []
    notes: list[str] = []
    idx = 0
    while idx < len(args):
        arg = args[idx]
        idx += 1
        option = next((o for o in CHECK_GLOB_OPTIONS if arg.startswith(o)), None)
        if option is None:
            repaired.append(arg)
            continue

        fragments = [arg[len(option) :]]
        while idx < len(args) and CHECK_GLOB_FRAGMENT.match(args[idx]):
            fragments.append(args[idx])
            idx += 1
        value = ",".join(fragments)
        unquoted = _unquote(value)
        fixed = f"{option}{unquoted}"
        repaired.append(fixed)

        if len(fragments) > 1:
            notes.append(
                f"Note: YAML split {option}{value} at the commas; the hook joined "
                "the pieces again. Quote the whole option in "
                f'.pre-commit-config.yaml: args: ["{fixed}"]'
            )
        elif unquoted != value:
            notes.append(
                f"Note: removed the quotes inside {arg}; clang-tidy would read them "
                "as part of the check names. Quote the whole option instead: "
                f'args: ["{fixed}"]'
            )

        if option.endswith("checks=") and _looks_like_config_file(unquoted):
            notes.append(
                f"Note: {fixed} has no effect: --checks takes check names, not a "
                "file. clang-tidy already reads the nearest .clang-tidy file for "
                "each source file, so remove this option, or use "
                "--config-file=<path> to pick a specific file."
            )
    return repaired, notes


def _line_filter_option(lines: dict[str, LineRanges]) -> str:
    """Build clang-tidy's --line-filter option for the given line ranges.

    clang-tidy matches each name against the end of the path it reports, uses
    the first entry that matches, and drops diagnostics in files that are not
    listed. Longer names come first, so "a.cpp" cannot take the lines of
    "data.cpp".
    """
    entries = []
    for path, ranges in lines.items():
        name = normalize(path)
        names = dict.fromkeys((name, name.replace("/", os.sep)))
        entries.extend({"name": n, "lines": ranges} for n in names)
    entries.sort(key=lambda entry: len(entry["name"]), reverse=True)
    return "--line-filter=" + json.dumps(entries, separators=(",", ":"))


def _command_line_length(arg: str) -> int:
    """Return about how much of the command line an argument takes.

    Windows quotes an argument with spaces and escapes each double quote.
    """
    return len(arg) + arg.count('"') + 3


def _line_filter_batches(
    command_prefix: list[str], source_files: list[str], lines: dict[str, LineRanges]
) -> list[list[str]]:
    """Split the files into commands that each carry a --line-filter for them.

    The filter of a large commit can be longer than the operating system
    allows for one command, so the files are split into several commands.
    """
    budget = COMMAND_LINE_BUDGET - sum(map(_command_line_length, command_prefix))
    batches: list[list[str]] = []
    batch: list[str] = []
    used = 0
    for source_file in source_files:
        cost = _command_line_length(
            _line_filter_option({source_file: lines[source_file]})
        ) + _command_line_length(source_file)
        if batch and used + cost > budget:
            batches.append(batch)
            batch, used = [], 0
        batch.append(source_file)
        used += cost
    batches.append(batch)
    return [
        [_line_filter_option({f: lines[f] for f in batch}), *batch] for batch in batches
    ]


def _append_notes(output: str, notes: list[str]) -> str:
    """Append configuration notes after clang-tidy's output."""
    if not notes:
        return output
    separator = "\n\n" if output.rstrip("\n") else ""
    return output.rstrip("\n") + separator + "\n".join(notes)


def _looks_like_source_file(path: str) -> bool:
    """Return whether a path has a recognized C or C++ source suffix."""
    return Path(path).suffix.lower() in SOURCE_FILE_SUFFIXES


def _split_source_files(args: list[str]) -> tuple[list[str], list[str]]:
    """Split clang-tidy options from the source files pre-commit appends.

    Going back from the end, an argument is a source file when it has a C or
    C++ suffix, or when it is an existing file that does not follow an option,
    which could take it as its value (``--export-fixes fixes.yaml``). The
    second case covers suffixes added with ``types_or`` or ``files``.
    """
    split_idx = len(args)
    while split_idx > 0:
        arg = args[split_idx - 1]
        previous = args[split_idx - 2] if split_idx > 1 else ""
        if arg.startswith("-") and not os.path.isfile(arg):
            break  # An option, even with a value such as -header-filter=.*\.h
        if not _looks_like_source_file(arg) and (
            previous.startswith("-") or not os.path.isfile(arg)
        ):
            break
        split_idx -= 1
    return args[:split_idx], args[split_idx:]


def _diagnostic_blocks(output: str) -> list[tuple[bool, str]]:
    """Split output into diagnostics, with their notes and code, and other lines.

    Returns (is_diagnostic, text) pairs in order.
    """
    blocks: list[tuple[bool, list[str]]] = []
    for line in output.rstrip("\n").split("\n"):
        if DIAGNOSTIC_LINE.match(line):
            blocks.append((True, [line]))
        elif blocks and blocks[-1][0] and CONTINUATION_LINE.match(line):
            blocks[-1][1].append(line)
        else:
            blocks.append((False, [line]))
    return [(is_diagnostic, "\n".join(lines)) for is_diagnostic, lines in blocks]


def _same_path(first: str, second: str) -> bool:
    """Return whether two paths in clang-tidy's output can be the same file.

    A header is "./a.h" in a file that includes it, relative to a folder of the
    compilation database, but an absolute path when it is checked itself.
    """
    first, second = first.replace("\\", "/"), second.replace("\\", "/")
    if first == second:
        return True
    for short, long in ((first, second), (second, first)):
        if os.path.isabs(short):
            continue
        if os.path.isfile(short):  # Relative to this folder, so no need to guess.
            return os.path.abspath(short) == os.path.abspath(long)
        tail = re.sub(r"^(?:\.\.?/)+", "", short)
        if f"/{long}".endswith(f"/{tail}"):
            return True
    return False


def _combine_outputs(results: list[tuple[int, str]]) -> str:
    """Join non-empty clang-tidy outputs from multiple executions.

    A header's diagnostic that several files' runs report is kept once, as one
    clang-tidy run over all the files does.
    """
    # The paths of each diagnostic, by its text without them.
    seen: dict[str, list[list[str]]] = {}
    parts: list[str] = []
    for _, output in results:
        if not output:
            continue
        for is_diagnostic, text in _diagnostic_blocks(output):
            if is_diagnostic:
                paths = DIAGNOSTIC_PATH.findall(text)
                same_text = seen.setdefault(DIAGNOSTIC_PATH.sub("", text), [])
                if any(all(map(_same_path, paths, other)) for other in same_text):
                    continue
                same_text.append(paths)
            parts.append(text)
    return "\n".join(parts)


def _combine_results(results: list[tuple[int, str]]) -> tuple[int, str]:
    """Combine the results of several clang-tidy runs into one."""
    retval = 1 if any(retval != 0 for retval, _ in results) else 0
    return retval, _combine_outputs(results)


def _file_command(
    command_prefix: list[str],
    source_file: str,
    lines: dict[str, LineRanges] | None,
    compiler_args: tuple[str, ...],
) -> list[str]:
    """Build the command that checks one file, with its own line filter.

    The filter also lists the changed headers, as many as fit in the command:
    some of their warnings only show up in a file that includes them.
    """
    if lines is None:
        return [*command_prefix, source_file, *compiler_args]
    listed = {source_file: lines[source_file]}
    fixed = [*command_prefix, source_file, *compiler_args]
    budget = COMMAND_LINE_BUDGET - sum(map(_command_line_length, fixed))
    budget -= _command_line_length(_line_filter_option(listed))
    for path, ranges in lines.items():
        if path == source_file or Path(path).suffix.lower() in COMPILED_FILE_SUFFIXES:
            continue
        budget -= _command_line_length(_line_filter_option({path: ranges}))
        if budget < 0:
            break
        listed[path] = ranges
    return [
        *command_prefix,
        _line_filter_option(listed),
        source_file,
        *compiler_args,
    ]


def _exec_serial_clang_tidy(
    command_prefix: list[str],
    source_files: list[str],
    lines: dict[str, LineRanges] | None,
    compiler_args: tuple[str, ...] = (),
    cache: TidyCache | None = None,
) -> tuple[int, str]:
    """Run clang-tidy over all source files, in one command when possible.

    *compiler_args* is ``--`` and the compiler arguments after it, which go
    after the source files. With a *cache*, each file gets its own command, so
    that its result can be reused.
    """
    if cache is not None and source_files:
        return _combine_results(
            [
                _exec_clang_tidy(
                    _file_command(command_prefix, f, lines, compiler_args), cache
                )
                for f in source_files
            ]
        )
    if lines is None:
        return _exec_clang_tidy([*command_prefix, *source_files, *compiler_args])
    # Several commands only for very large commits; they run one after another,
    # so -fix stays safe.
    return _combine_results(
        [
            _exec_clang_tidy([*command_prefix, *batch, *compiler_args])
            for batch in _line_filter_batches(
                [*command_prefix, *compiler_args], source_files, lines
            )
        ]
    )


def _exec_parallel_clang_tidy(
    command_prefix: list[str],
    source_files: list[str],
    jobs: int,
    lines: dict[str, LineRanges] | None = None,
    compiler_args: tuple[str, ...] = (),
    cache: TidyCache | None = None,
) -> tuple[int, str]:
    """Run clang-tidy over source files in parallel and combine the results."""

    def run_file(source_file: str) -> tuple[int, str]:
        """Run clang-tidy for a single source file, with its own line filter."""
        command = _file_command(command_prefix, source_file, lines, compiler_args)
        if cache is None:
            return _exec_clang_tidy(command)
        return _exec_clang_tidy(command, cache)

    with ThreadPoolExecutor(max_workers=min(jobs, len(source_files))) as executor:
        results = list(executor.map(run_file, source_files))

    return _combine_results(results)


def run_clang_tidy(args=None) -> tuple[int, str]:
    """Run clang-tidy with hook-specific argument handling."""
    hook_args, other_args = parser.parse_known_args(args)

    compile_db_path, error = _resolve_compile_db(hook_args, other_args)
    if error is not None:
        return error

    clang_tidy_args, source_files = _split_source_files(other_args)
    source_files = [file_argument(f) for f in source_files]
    clang_tidy_args, notes = _repair_check_args(clang_tidy_args)
    # clang-tidy reads everything after "--" as compiler arguments, so the
    # source files and the hook's own options go before it.
    compiler_args: tuple[str, ...] = ()
    if "--" in clang_tidy_args:
        split_idx = clang_tidy_args.index("--")
        compiler_args = tuple(clang_tidy_args[split_idx:])
        clang_tidy_args = clang_tidy_args[:split_idx]

    lines = None
    if not hook_args.all_lines and not _has_option(
        clang_tidy_args, "--line-filter", "-line-filter"
    ):
        lines = changed_lines(source_files)
        if lines is not None:
            source_files = [f for f in source_files if lines[f]]
            lines = {f: lines[f] for f in source_files}
            if hook_args.verbose:
                print(
                    "Reporting only lines changed in git diff "
                    f"{' '.join(diff_range())}; use --all-lines for every line",
                    file=sys.stderr,
                )
            if not source_files:
                return 0, _append_notes("", notes)

    if compile_db_path:
        if hook_args.verbose:
            print(
                f"Using compile_commands.json from: {compile_db_path}", file=sys.stderr
            )
        clang_tidy_args = ["-p", compile_db_path] + clang_tidy_args
    elif (
        not hook_args.no_compile_commands
        and not _gives_compile_flags([*clang_tidy_args, *compiler_args])
        and not _has_compilation_database(source_files)
    ):
        retval, message = _missing_compile_db_result()
        if retval == 0:
            # A passing hook's output is hidden; pre-commit shows stderr with
            # `verbose: true` or `pre-commit run -v`.
            print(message, file=sys.stderr)
            return 0, _append_notes("", notes)
        return retval, _append_notes(message, notes)

    tool_path, version_error = resolve_install_with_diagnostics(
        "clang-tidy", hook_args.version, hook_args.verbose
    )
    if version_error is not None:
        return 1, version_error
    # Run the executable that was resolved, not whatever comes first on PATH.
    executable = str(tool_path) if tool_path else "clang-tidy"
    _set_macos_sdkroot(hook_args.verbose)
    readable_args = _use_readable_database(
        clang_tidy_args,
        source_files,
        executable,
        find=not hook_args.no_compile_commands,
    )
    if hook_args.verbose and readable_args != clang_tidy_args:
        print(
            "Using a copy of compile_commands.json corrected for clang-tidy, in "
            f"{readable_args[readable_args.index('-p') + 1]}",
            file=sys.stderr,
        )
    clang_tidy_args = readable_args

    # -quiet hides clang-tidy's statistics about suppressed warnings; --verbose
    # keeps clang-tidy's full output.
    if not hook_args.verbose and not _has_quiet_option(clang_tidy_args):
        clang_tidy_args.insert(0, "-quiet")

    # Option names without dashes or value, e.g. "fix-errors" for --fix-errors.
    names = {arg.lstrip("-").partition("=")[0] for arg in clang_tidy_args}
    if hook_args.fix and not names & {"fix", "fix-errors", "fix-notes"}:
        clang_tidy_args.append("-fix")

    # Parallel execution is unsafe when arguments include flags that write to a
    # shared output path (e.g., --export-fixes fixes.yaml) or that apply in-place
    # fixes (-fix, -fix-errors, -fix-notes), since multiple clang-tidy processes
    # may attempt to modify the same header file concurrently. pre-commit also runs
    # several hook processes at once, so those take turns (fix_lock).
    unsafe_parallel = hook_args.fix or bool(names & FIX_NAMES)

    # A run that changes files cannot be replayed from the cache.
    cache = None
    if not hook_args.no_cache and not unsafe_parallel:
        root = cache_dir()
        if root is not None:
            database = _option_value(clang_tidy_args, "-p")
            cache = TidyCache(root, executable, database)

    if hook_args.jobs > 1 and len(source_files) > 1 and not unsafe_parallel:
        retval, output = _exec_parallel_clang_tidy(
            [executable] + clang_tidy_args,
            source_files,
            hook_args.jobs,
            lines,
            compiler_args,
            cache,
        )
    else:
        with fix_lock() if unsafe_parallel else nullcontext():
            retval, output = _exec_serial_clang_tidy(
                [executable] + clang_tidy_args,
                source_files,
                lines,
                compiler_args,
                cache,
            )
    if cache is not None and hook_args.verbose:
        print(
            f"clang-tidy results reused for {cache.hits} of "
            f"{cache.hits + cache.misses} files; --no-cache checks every file",
            file=sys.stderr,
        )

    if NO_CHECKS_ERROR in output:
        # Other runs' warnings stay; the hint explains the error once.
        output = "\n".join(
            line for line in output.splitlines() if line != NO_CHECKS_ERROR
        )
        notes.append(NO_CHECKS_HINT)
    if not hook_args.verbose:
        output = _strip_noise(output)
    return retval, _append_notes(output, notes)


def main() -> int:
    """Run clang-tidy as a command-line entry point."""
    retval, output = run_clang_tidy()
    if retval != 0:
        print(output)
    return retval


if __name__ == "__main__":
    raise SystemExit(main())
