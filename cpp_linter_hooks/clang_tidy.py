"""Pre-commit hook wrapper for clang-tidy."""

import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cpp_linter_hooks import compile_db, tidy_output, util
from cpp_linter_hooks.changed_lines import LineRanges, changed_lines, normalize
from cpp_linter_hooks.compile_commands import write_corrected_database
from cpp_linter_hooks.tidy_args import (
    has_option,
    repair_checks,
    split_source_files,
    take_build_path,
)
from cpp_linter_hooks.util import Stop, file_argument, find_tool, hook_parser, log, run

# The longest --line-filter in a command. Windows limits a whole command line to
# 32,767 characters, and Linux limits one argument to 128 KiB.
LINE_FILTER_LIMIT = 20_000 if os.name == "nt" else 100_000

# No -h: argparse would read clang-tidy's -header-filter=... as -h, print the help
# and exit with 0, so the hook would pass without checking anything.
parser = hook_parser("clang-tidy", add_help=False)
parser.add_argument("--help", action="help", help="Show this help message and exit")
parser.add_argument(
    "--compile-commands",
    help="Directory containing compile_commands.json to pass to clang-tidy via -p",
)
parser.add_argument(
    "--no-compile-commands",
    action="store_true",
    help="Disable automatic compile_commands.json detection",
)
parser.add_argument(
    "-j",
    "--jobs",
    type=int,
    help="Number of files to check at once (default: the number of processor cores)",
)
parser.add_argument("--fix", action="store_true", help="Apply fixes in place (-fix)")
parser.add_argument(
    "--all-lines",
    action="store_true",
    help=(
        "Report problems on every line of the checked files. By default only "
        "lines added or changed by the commit (or by the pushed commits) are "
        "reported"
    ),
)


def _set_macos_sdkroot(verbose: bool) -> None:
    """Tell clang-tidy where the C and C++ standard headers are on macOS.

    Apple's clang finds the SDK by itself, but clang-tidy is built from upstream
    LLVM. An -isysroot in the compile command still wins over SDKROOT.
    """
    if sys.platform != "darwin" or os.environ.get("SDKROOT"):
        return
    try:
        sdk = run(["xcrun", "--show-sdk-path"]).stdout.strip()
    except OSError:
        return
    if sdk:
        os.environ["SDKROOT"] = sdk
        if verbose:
            log(f"Using the macOS SDK in {sdk} (SDKROOT)")


def _find_database(
    hook_args, build_path: str | None, source_files: list[str], has_flags: bool
) -> str | None:
    """Return the folder of the compilation database, or None to run without -p.

    *build_path* is the folder given with clang-tidy's own -p option. *has_flags*
    says whether the arguments have compiler flags, so that clang-tidy needs no
    database.
    """
    folder = hook_args.compile_commands
    if build_path is not None:
        if folder and not hook_args.no_compile_commands:
            log("Warning: --compile-commands ignored; -p already in args")
        return build_path
    if hook_args.no_compile_commands:
        return None
    if folder:
        if not os.path.isfile(os.path.join(folder, compile_db.COMPILE_COMMANDS_JSON)):
            message = f"--compile-commands: no compile_commands.json in '{folder}'."
            raise Stop(1, f"{message}\n\n{compile_db.HINT}")
        return folder
    if folder := compile_db.find_in_build_folders():
        return folder
    folders = compile_db.find_near_files(source_files)
    if not any(folders) and not has_flags:
        raise compile_db.missing_database()
    # With several, clang-tidy finds the right one for each file by itself.
    return folders.pop() if len(folders) == 1 else None


def _line_filter_option(lines: dict[str, LineRanges], folder: str) -> str:
    """Return clang-tidy's --line-filter option for the changed lines.

    clang-tidy matches each name against the end of the path it reports, and uses
    the first entry that matches. So longer names come first, or "a.cpp" would take
    the lines of "data.cpp". A long option goes to a file in *folder*.
    """
    entries = [
        {"name": normalize(file).replace("/", sep), "lines": ranges}
        for file, ranges in lines.items()
        for sep in dict.fromkeys(("/", os.sep))
    ]
    entries.sort(key=lambda entry: len(entry["name"]), reverse=True)
    option = "--line-filter=" + json.dumps(entries, separators=(",", ":"))
    if len(option) <= LINE_FILTER_LIMIT:
        return option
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
        sp = run(command)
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


def _check(hook_args, args: list[str], source_files: list[str]) -> tuple[int, str]:
    """Check the files and return the hook's exit code and output."""
    # Everything after "--" is for the compiler, so other options go before it.
    end = args.index("--") if "--" in args else len(args)
    build_path, tidy_args = take_build_path(args[:end])
    compiler_args = args[end:]
    verbose = hook_args.verbose

    lines = None
    if not hook_args.all_lines and not has_option(tidy_args, "line-filter"):
        lines = changed_lines(source_files)
    if lines is not None:
        if verbose:
            log("Reporting only changed lines; use --all-lines for every line")
        lines = {file: ranges for file, ranges in lines.items() if ranges}
        source_files = list(lines)
        if not source_files:
            return 0, ""

    has_flags = has_option(tidy_args, "extra-arg", "extra-arg-before")
    has_flags = has_flags or bool(compiler_args)
    database = _find_database(hook_args, build_path, source_files, has_flags)
    if database and verbose:
        log(f"Using the compilation database in {database}")
    executable = find_tool("clang-tidy", hook_args.version, verbose)
    _set_macos_sdkroot(verbose)

    command = [executable]
    if not verbose and not has_option(tidy_args, "quiet"):
        command.append("-quiet")
    if hook_args.fix and not has_option(tidy_args, "fix", "fix-errors", "fix-notes"):
        tidy_args.append("-fix")
    # One clang-tidy process for all files would lose warnings: when the files have
    # different .clang-tidy files, it drops those of checks that the last file's
    # configuration does not enable. Only fixes use one process. It applies them at
    # the end, while a fix by an earlier process would move the lines of a header, or
    # collide with one by a process that runs at the same time.
    fixing = has_option(tidy_args, "fix", "fix-errors", "fix-notes", "export-fixes")
    groups = [source_files] if fixing else [[file] for file in source_files]
    with tempfile.TemporaryDirectory() as folder:
        if database:
            corrected = write_corrected_database(database, folder, executable)
            command += ["-p", folder if corrected else database]
        command += tidy_args
        if lines is not None:
            # Every command lists all changed lines, because a warning in a changed
            # header may only show up in a file that includes it.
            command.append(_line_filter_option(lines, folder))
        commands = [[*command, *group, *compiler_args] for group in groups or [[]]]
        with ThreadPoolExecutor(hook_args.jobs or _processor_cores()) as executor:
            results = list(executor.map(_exec_clang_tidy, commands))
    retval = max(result for result, _ in results)
    return retval, tidy_output.summarize([output for _, output in results], verbose)


def run_clang_tidy(args=None) -> tuple[int, str]:
    """Run clang-tidy and return the hook's exit code and output."""
    hook_args, other_args = parser.parse_known_args(args)
    if hook_args.jobs is not None and hook_args.jobs < 1:
        parser.error("--jobs must be greater than 0")
    tidy_args, source_files = split_source_files(other_args)
    tidy_args, notes = repair_checks(tidy_args)
    try:
        retval, output = _check(
            hook_args, tidy_args, list(map(file_argument, source_files))
        )
    except Stop as stop:
        retval, output = stop.args
        if retval == 0:
            log(output)  # pre-commit hides the output of a passing hook.
            output = ""
    return retval, "\n\n".join(part for part in (output, "\n".join(notes)) if part)


def main() -> int:
    """Run clang-tidy as a command-line entry point."""
    retval, output = run_clang_tidy()
    if retval != 0:
        util.show(output)
    return retval


if __name__ == "__main__":
    raise SystemExit(main())
