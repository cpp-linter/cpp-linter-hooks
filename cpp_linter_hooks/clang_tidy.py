"""Pre-commit hook wrapper for clang-tidy."""

import json
import os
import re
import subprocess
import sys
from argparse import ArgumentParser, ArgumentTypeError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cpp_linter_hooks.changed_lines import (
    LineRanges,
    changed_lines,
    diff_range,
    normalize,
)
from cpp_linter_hooks.compile_db import COMPILE_COMMANDS_JSON, adapt_database
from cpp_linter_hooks.util import (
    file_argument,
    resolve_install_with_diagnostics,
)

COMPILE_DB_SEARCH_DIRS = ["build", "out", "cmake-build-debug", "_build", "builddir"]
# Searched after COMPILE_DB_SEARCH_DIRS. When a pattern matches several
# directories, the most recently written compile_commands.json wins.
COMPILE_DB_SEARCH_GLOBS = ["cmake-build-*", "build-*", "build/*", "out/build/*"]
# Files clang-tidy finds by itself in a source file's directory or its parents.
COMPILATION_DATABASE_FILES = (COMPILE_COMMANDS_JSON, "compile_flags.txt")
# The longest --line-filter. Windows limits a whole command line to 32,767
# characters, and Linux limits one argument to 128 KiB.
LINE_FILTER_LIMIT = 20_000 if os.name == "nt" else 100_000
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

# Where a warning or error starts in clang-tidy's output.
DIAGNOSTIC_START = re.compile(
    r"^(?=(?:.+:\d+:\d+: )?(?:warning|error): )", re.MULTILINE
)

# The path of a diagnostic or note.
DIAGNOSTIC_PATH = re.compile(r"^.+?(?=:\d+:\d+: )", re.MULTILINE)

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
    default=None,
    help="Number of files to check at once (default: the number of processor cores)",
)
parser.add_argument(
    "-v", "--verbose", action="store_true", help="Enable verbose output"
)
parser.add_argument("--fix", action="store_true", help="Apply fixes in place (-fix)")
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


def _exec_clang_tidy(command) -> tuple[int, str]:
    """Run clang-tidy and return (retval, output)."""
    try:
        sp = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)
        output = (sp.stdout or "") + (sp.stderr or "")
        if NO_CHECKS_ERROR in output:
            # Keep the error line, not the whole --help text that follows it.
            return 1, NO_CHECKS_ERROR
        retval = (
            1 if sp.returncode != 0 or "warning:" in output or "error:" in output else 0
        )
        return retval, output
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


def _processor_cores() -> int:
    """Return how many processor cores the hook may use."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def _run_each_file(
    command: list[str],
    source_files: list[str],
    compiler_args: list[str],
    lines: dict[str, LineRanges] | None,
    jobs: int,
) -> list[tuple[int, str]]:
    """Run clang-tidy once for each file, *jobs* files at a time.

    One clang-tidy process for all files would lose warnings: when the files
    have different .clang-tidy files, it drops those of checks that the last
    file's configuration does not enable.
    """
    # Every command lists all changed lines, because a warning in a changed
    # header may only show up in a file that includes it.
    line_filter = [] if lines is None else [_line_filter_option(lines)]

    def run(files: list[str]) -> tuple[int, str]:
        own_filter = line_filter
        if lines is not None and len(line_filter[0]) > LINE_FILTER_LIMIT:
            own_filter = [_line_filter_option({f: lines[f] for f in files})]
        return _exec_clang_tidy([*command, *own_filter, *files, *compiler_args])

    if not source_files or _has_option(command, "--export-fixes", "-export-fixes"):
        # Without files, clang-tidy still runs, for example with --list-checks.
        # With --export-fixes, a second run would overwrite the first one's file.
        return [run(source_files)]
    if jobs == 1 or len(source_files) == 1:
        return [run([f]) for f in source_files]
    with ThreadPoolExecutor(jobs) as executor:
        return list(executor.map(run, [[f] for f in source_files]))


def _spell_paths_alike(diagnostic: str) -> str:
    """Return a diagnostic with its paths relative to the current folder.

    clang-tidy can call one header "/repo/src/a.h", "/repo/src/x/../a.h" and
    "../src/a.h", which is relative to a folder of the compilation database.
    """
    here = os.getcwd().replace("\\", "/") + "/"

    def spell(match: re.Match) -> str:
        path = os.path.normpath(match[0]).replace("\\", "/")
        return path.removeprefix(here).lstrip("./")

    return DIAGNOSTIC_PATH.sub(spell, diagnostic)


def _combine_outputs(outputs: list[str]) -> str:
    """Join the outputs of several runs, with each diagnostic once.

    Every file that includes a header reports the header's diagnostics.
    """
    diagnostics: dict[str, str] = {}
    for output in outputs:
        for text in DIAGNOSTIC_START.split(output):
            text = text.rstrip("\n")
            if text:
                diagnostics.setdefault(_spell_paths_alike(text), text)
    return "\n".join(diagnostics.values())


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
    compiler_args: list[str] = []
    if "--" in clang_tidy_args:
        split_idx = clang_tidy_args.index("--")
        compiler_args = clang_tidy_args[split_idx:]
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

    # Fixes are applied one file after another, because two clang-tidy processes
    # that fix the same header at once would break it.
    fixing = hook_args.fix or bool(names & FIX_NAMES)
    jobs = 1 if fixing else hook_args.jobs or _processor_cores()
    results = _run_each_file(
        [executable, *clang_tidy_args], source_files, compiler_args, lines, jobs
    )
    retval = max(result for result, _ in results)
    outputs = [output for _, output in results]
    if not hook_args.verbose:
        outputs = [_strip_noise(output) for output in outputs]
    output = _append_guidance(_combine_outputs(outputs))
    if NO_CHECKS_ERROR in output:
        # Other files' warnings stay; the hint explains the error once.
        output = "\n".join(
            line for line in output.splitlines() if line != NO_CHECKS_ERROR
        )
        notes.append(NO_CHECKS_HINT)
    return retval, _append_notes(output, notes)


def main() -> int:
    """Run clang-tidy as a command-line entry point."""
    retval, output = run_clang_tidy()
    if retval != 0:
        print(output)
    return retval


if __name__ == "__main__":
    raise SystemExit(main())
