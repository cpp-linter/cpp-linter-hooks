"""Pre-commit hook wrapper for clang-tidy."""

import json
import os
import re
import subprocess
import sys
import tempfile
from argparse import ArgumentParser, ArgumentTypeError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cpp_linter_hooks import compile_db, tidy_output
from cpp_linter_hooks.changed_lines import (
    LineRanges,
    changed_lines,
    normalize,
)
from cpp_linter_hooks.compile_commands import write_corrected_database
from cpp_linter_hooks.tidy_args import (
    has_option,
    repair_checks,
    split_source_files,
    take_build_path,
)
from cpp_linter_hooks.util import file_argument, resolve_install_with_diagnostics

# The longest --line-filter in a command. Windows limits a whole command line to
# 32,767 characters, and Linux limits one argument to 128 KiB.
LINE_FILTER_LIMIT = 20_000 if os.name == "nt" else 100_000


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


def _find_database(
    hook_args, build_path: str | None, source_files: list[str], has_flags: bool
) -> tuple[str | None, tuple[int, str] | None]:
    """Return the folder of the compilation database, or the result of the run.

    The folder is None when clang-tidy runs without one. *build_path* is the folder
    given with clang-tidy's own -p option, and *has_flags* says whether the
    arguments have compiler flags, so that clang-tidy needs no database.
    """
    folder = hook_args.compile_commands
    if build_path is not None:
        if folder and not hook_args.no_compile_commands:
            print(
                "Warning: --compile-commands ignored; -p already in args",
                file=sys.stderr,
            )
        return build_path, None
    if hook_args.no_compile_commands:
        return None, None
    if folder:
        if compile_db.is_in(folder):
            return folder, None
        message = f"--compile-commands: no compile_commands.json in '{folder}'."
        return None, (1, f"{message}\n\n{compile_db.HINT}")

    folder = compile_db.find_in_build_folders()
    if folder:
        return folder, None
    folders = compile_db.find_near_files(source_files)
    if not any(folders) and not has_flags:
        return None, compile_db.missing_database_result()
    # With several, clang-tidy finds the right one for each file by itself.
    return folders.pop() if len(folders) == 1 else None, None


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


def _write_option(option: str, folder: str) -> str:
    """Write a long option to a file, and return the argument that reads it."""
    if os.name == "nt":  # pragma: no cover
        option = subprocess.list2cmdline([option])
    else:
        option = re.sub(r"([\s\\\"'])", r"\\\1", option)
    path = Path(folder, "option")
    path.write_text(option)
    return f"@{path}"


def _exec_clang_tidy(command: list[str]) -> tuple[int, str]:
    """Run clang-tidy and return the hook's exit code and clang-tidy's output."""
    try:
        sp = subprocess.run(command, capture_output=True, encoding="utf-8", check=False)
    except OSError as e:
        # For example a missing executable, or a command line that is too long.
        return 1, str(e)
    output = sp.stdout + sp.stderr
    failed = sp.returncode != 0 or "warning:" in output or "error:" in output
    return int(failed), output


def _processor_cores() -> int:
    """Return how many processor cores the hook may use."""
    if {"PRE_COMMIT_NO_CONCURRENCY", "PREK_NO_CONCURRENCY"} & os.environ.keys():
        return 1
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def _run_each_file(
    command: list[str],
    source_files: list[str],
    compiler_args: list[str],
    jobs: int,
    fixing: bool,
) -> list[tuple[int, str]]:
    """Run clang-tidy once for each file, *jobs* files at a time.

    One clang-tidy process for all files would lose warnings: when the files
    have different .clang-tidy files, it drops those of checks that the last
    file's configuration does not enable. Only fixes use one process. It applies
    them at the end, while a fix by an earlier process would move the lines of a
    header, or collide with one by a process that runs at the same time.
    """
    if fixing or len(source_files) < 2:
        return [_exec_clang_tidy([*command, *source_files, *compiler_args])]

    def run(file: str) -> tuple[int, str]:
        return _exec_clang_tidy([*command, file, *compiler_args])

    with ThreadPoolExecutor(jobs) as executor:
        return list(executor.map(run, source_files))


def _join(output: str, notes: list[str]) -> str:
    """Add the hook's notes below clang-tidy's output."""
    return "\n\n".join(part for part in (output, "\n".join(notes)) if part)


def run_clang_tidy(args=None) -> tuple[int, str]:
    """Run clang-tidy and return the hook's exit code and output."""
    hook_args, other_args = parser.parse_known_args(args)
    verbose = hook_args.verbose

    # 1. Read the arguments.
    tidy_args, source_files = split_source_files(other_args)
    source_files = [file_argument(f) for f in source_files]
    tidy_args, notes = repair_checks(tidy_args)
    # Everything after "--" is for the compiler, so other options go before it.
    end = tidy_args.index("--") if "--" in tidy_args else len(tidy_args)
    tidy_args, compiler_args = tidy_args[:end], tidy_args[end:]
    build_path, tidy_args = take_build_path(tidy_args)

    # 2. Find the changed lines.
    lines = None
    if not hook_args.all_lines and not has_option(tidy_args, "line-filter"):
        lines = changed_lines(source_files)
    if lines is not None:
        if verbose:
            print(
                "Reporting only changed lines; use --all-lines for every line",
                file=sys.stderr,
            )
        lines = {file: ranges for file, ranges in lines.items() if ranges}
        source_files = list(lines)
        if not source_files:
            return 0, _join("", notes)

    # 3. Find the compilation database.
    has_flags = bool(compiler_args) or has_option(
        tidy_args, "extra-arg", "extra-arg-before"
    )
    database, result = _find_database(hook_args, build_path, source_files, has_flags)
    if result is not None:
        retval, message = result
        if retval == 0:
            # pre-commit hides the output of a passing hook, but shows stderr
            # with "verbose: true".
            print(message, file=sys.stderr)
            message = ""
        return retval, _join(message, notes)
    if database and verbose:
        print(f"Using the compilation database in {database}", file=sys.stderr)

    # 4. Find or install clang-tidy.
    tool_path, error = resolve_install_with_diagnostics(
        "clang-tidy", hook_args.version, verbose
    )
    if error is not None:
        return 1, error
    # Run the executable that was found, not whatever comes first on PATH.
    executable = str(tool_path) if tool_path else "clang-tidy"
    _set_macos_sdkroot(verbose)

    # 5. Run it.
    command = [executable]
    if not verbose and not has_option(tidy_args, "quiet"):
        command.append("-quiet")
    if hook_args.fix and not has_option(tidy_args, "fix", "fix-errors", "fix-notes"):
        tidy_args.append("-fix")
    fixing = has_option(tidy_args, "fix", "fix-errors", "fix-notes", "export-fixes")
    with tempfile.TemporaryDirectory() as folder:
        if database:
            corrected = write_corrected_database(database, folder, executable)
            command += ["-p", folder if corrected else database]
        command += tidy_args
        if lines is not None:
            # Every command lists all changed lines, because a warning in a changed
            # header may only show up in a file that includes it.
            line_filter = _line_filter_option(lines)
            if len(line_filter) > LINE_FILTER_LIMIT:
                line_filter = _write_option(line_filter, folder)
            command.append(line_filter)
        results = _run_each_file(
            command,
            source_files,
            compiler_args,
            hook_args.jobs or _processor_cores(),
            fixing,
        )

    # 6. Report the result.
    retval = max(result for result, _ in results)
    output = tidy_output.summarize([output for _, output in results], verbose)
    return retval, _join(output, notes)


def main() -> int:
    """Run clang-tidy as a command-line entry point."""
    retval, output = run_clang_tidy()
    if retval != 0:
        print(output)
    return retval


if __name__ == "__main__":
    raise SystemExit(main())
