"""Make clang-tidy's output short and add hints to known errors."""

import os
import re

from cpp_linter_hooks.compile_db import HINT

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

DATABASE_ERROR = re.compile(
    r"error while trying to load a compilation database"
    r"|could not auto-detect compilation database"
    r"|no compilation database found"
    r"|compile_commands\.json.*(not found|no such file|missing|error|could not)"
    r"|(not found|no such file|missing|error|could not).*compile_commands\.json",
    re.IGNORECASE,
)
MSVC_ERROR = re.compile(
    r"visual studio installation|msvc"
    r"|(vcruntime|windows|sal)\.h' file not found"
    r"|cl\.exe.*(not found|doesn't exist|unable to execute)"
    r"|unable to execute.*cl\.exe"
    r"|(unknown argument: |unsupported option |unused during compilation: )'/",
    re.IGNORECASE,
)

# Status lines that say nothing about the checked files. For example,
# "537 warnings generated." counts the warnings in system headers.
NOISE = re.compile(
    r"^(\d+ (warning|error)s?( and \d+ errors?)? generated\."
    r"|Suppressed \d+ warnings? \(.*\)\."
    r"|Use -header-filter=.* to display errors from all non-system headers\..*"
    r"|\[\d+/\d+\] Processing file .*\.)$\n?",
    re.MULTILINE,
)
# clang-tidy prints this for every file when it runs without a database.
NO_DATABASE = "Error while trying to load a compilation database:"
# Where a warning or error starts, and where the message above starts and ends.
DIAGNOSTIC_START = re.compile(
    rf"^(?=(?:.+:\d+:\d+: )?(?:warning|error): |{NO_DATABASE})"
    r"|(?<=^Running without flags\.\n)",
    re.MULTILINE,
)
# The path of a diagnostic or note.
DIAGNOSTIC_PATH = re.compile(r"^.+?(?=:\d+:\d+: )", re.MULTILINE)


def _relative(match: re.Match) -> str:
    """Return a path relative to the current folder.

    clang-tidy can call one header "/repo/src/a.h", "/repo/src/x/../a.h" and
    "../src/a.h", which is relative to a folder of the compilation database.
    """
    here = os.getcwd().replace("\\", "/") + "/"
    path = os.path.normpath(match[0]).replace("\\", "/")
    return re.sub(r"^(\.\./)+", "", path.removeprefix(here))


def _combine(outputs: list[str]) -> str:
    """Join the outputs of several runs.

    Every file that includes a header reports the header's diagnostics, so each
    diagnostic is kept once.
    """
    if len(outputs) == 1:
        return outputs[0].rstrip("\n")
    unique: dict[str, str] = {}
    for output in outputs:
        for text in DIAGNOSTIC_START.split(output):
            text = text.rstrip("\n")
            key = DIAGNOSTIC_PATH.sub(_relative, text)
            if text.startswith(NO_DATABASE):
                # The file and its folder come first, and then the reason.
                key = text.rpartition(" or any parent directory\n")[2]
            unique.setdefault(key, text)
    return "\n".join(text for text in unique.values() if text)


def summarize(outputs: list[str], verbose: bool) -> str:
    """Return what the hook prints for the outputs of its clang-tidy runs."""
    # After this error clang-tidy only prints its --help text.
    checked = [output for output in outputs if NO_CHECKS_ERROR not in output]
    output = _combine([o if verbose else NOISE.sub("", o) for o in checked])
    hints = [
        (DATABASE_ERROR.search(output), HINT),
        (MSVC_ERROR.search(output), MSVC_HINT),
        (len(checked) < len(outputs), NO_CHECKS_HINT),
    ]
    parts = [output, *(hint for applies, hint in hints if applies)]
    return "\n\n".join(part for part in parts if part)
