"""Pre-commit hook wrapper for clang-format."""

import os
from itertools import takewhile

from cpp_linter_hooks import util
from cpp_linter_hooks.changed_lines import changed_lines
from cpp_linter_hooks.util import Stop, file_argument, find_tool, hook_parser, log, run

# No abbreviations: clang-format's own --lines must not be read as a short
# form of --lines-changed-only.
parser = hook_parser("clang-format", allow_abbrev=False)
parser.add_argument(
    "--lines-changed-only",
    action="store_true",
    help=(
        "Format only the lines that the commit or push changes; every line "
        "is formatted when the changed lines are unknown, for example with "
        "--all-files"
    ),
)


def _changed_lines_commands(command: list[str], args: list[str]) -> list[list[str]]:
    """Return one command for each file, because --lines is only for one file."""
    # pre-commit adds the files at the end.
    files = list(takewhile(os.path.isfile, reversed(args)))[::-1]
    options = args[: len(args) - len(files)]
    has_lines = any(arg.lstrip("-").split("=")[0] == "lines" for arg in options)
    lines = None if has_lines else changed_lines(files)
    if lines is None:
        return [[*command, *args]]
    return [
        [*command, *options, *(f"--lines={a}:{b}" for a, b in ranges), file]
        for file, ranges in lines.items()
        if ranges
    ]


def run_clang_format(args=None) -> tuple[int, str]:
    """Run clang-format and return the hook's exit code and output."""
    hook_args, other_args = parser.parse_known_args(args)
    other_args = [file_argument(arg) for arg in other_args]
    try:
        tool = find_tool("clang-format", hook_args.version, hook_args.verbose)
    except Stop as stop:
        return stop.args
    command = [tool, "-i"]
    if hook_args.verbose:
        command.append("--verbose")
    # A dry run must fail when a file is not formatted, as in mirrors-clang-format.
    if {"-n", "--dry-run"} & set(other_args) and not any(
        arg.startswith("--Werror") for arg in other_args
    ):
        command.append("--Werror")
    commands = [[*command, *other_args]]
    if hook_args.lines_changed_only:
        commands = _changed_lines_commands(command, other_args)

    retval, output = 0, ""
    for command in commands:
        try:
            sp = run(command)
        except OSError as e:
            return 1, str(e)
        retval = retval or sp.returncode
        text = sp.stdout + sp.stderr
        output += text
        if hook_args.verbose:
            log(f"Command executed: {' '.join(command)}")
            log(f"Exit code: {sp.returncode}")
            if text.strip():
                log(f"Output: {text}")
    return retval, output


def main() -> int:
    """Run clang-format as a command-line entry point."""
    retval, output = run_clang_format()
    if retval != 0 and output.strip():
        util.show(output)
    return retval


if __name__ == "__main__":
    raise SystemExit(main())
