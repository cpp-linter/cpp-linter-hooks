"""Make clang-tidy's output short and add hints to known errors."""

import os
import re

from cpp_linter_hooks import compile_db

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
# Where a warning or error starts.
DIAGNOSTIC_START = re.compile(
    r"^(?=(?:.+:\d+:\d+: )?(?:warning|error): )", re.MULTILINE
)
# The path of a diagnostic or note.
DIAGNOSTIC_PATH = re.compile(r"^.+?(?=:\d+:\d+: )", re.MULTILINE)


def _spell_paths_alike(diagnostic: str) -> str:
    """Return a diagnostic with its paths relative to the current folder.

    clang-tidy can call one header "/repo/src/a.h", "/repo/src/x/../a.h" and
    "../src/a.h", which is relative to a folder of the compilation database.
    """
    here = os.getcwd().replace("\\", "/") + "/"

    def spell(match: re.Match) -> str:
        path = os.path.normpath(match[0]).replace("\\", "/")
        return re.sub(r"^(\.\./)+", "", path.removeprefix(here))

    return DIAGNOSTIC_PATH.sub(spell, diagnostic)


def _combine(outputs: list[str]) -> str:
    """Join the outputs of several runs, with each diagnostic once.

    Every file that includes a header reports the header's diagnostics.
    """
    if len(outputs) == 1:
        return outputs[0].rstrip("\n")
    diagnostics: dict[str, str] = {}
    for output in outputs:
        for text in DIAGNOSTIC_START.split(output):
            text = text.rstrip("\n")
            if text:
                diagnostics.setdefault(_spell_paths_alike(text), text)
    return "\n".join(diagnostics.values())


def summarize(outputs: list[str], verbose: bool) -> str:
    """Return what the hook prints for the outputs of its clang-tidy runs."""
    # After this error clang-tidy only prints its --help text.
    checked = [output for output in outputs if NO_CHECKS_ERROR not in output]
    output = _combine(
        checked if verbose else [NOISE.sub("", output) for output in checked]
    )
    parts = [output]
    if DATABASE_ERROR.search(output):
        parts.append(compile_db.HINT)
    if MSVC_ERROR.search(output):
        parts.append(MSVC_HINT)
    if len(checked) < len(outputs):
        parts.append(NO_CHECKS_HINT)
    return "\n\n".join(part for part in parts if part)
