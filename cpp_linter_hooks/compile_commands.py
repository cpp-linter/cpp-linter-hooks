"""Correct compile_commands.json, so that clang-tidy can read it.

compile_commands.json holds the commands of the project's own compiler. When
that is GCC, MSVC or another version of clang, clang-tidy reports errors about
the command instead of the code. The hook gives clang-tidy a corrected copy:

1. Options that no clang-tidy can use are dropped, such as precompiled headers.
2. clang-tidy itself says which of the other options it rejects; they are
   dropped too.
3. The headers of a cross compiler, such as arm-none-eabi-g++, are added.
"""

import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

COMPILE_COMMANDS_JSON = "compile_commands.json"

# Programs that run the compiler given as their first argument.
LAUNCHERS = {"ccache", "sccache", "distcc"}
MSVC = {"cl", "clang-cl"}
# A compiler named after its target, such as arm-none-eabi-g++.
CROSS_COMPILER = re.compile(r".+-(gcc|g\+\+|cc|c\+\+|clang|clang\+\+)(-[\d.]+)?")

# Options whose value is the next argument.
WITH_VALUE = {"-Xclang", "-Xpreprocessor", "-Xassembler", "-Xlinker", "-mllvm"}
WITH_VALUE |= {"-target", "-arch", "--param", "--sysroot", "-framework"}
WITH_VALUE |= {"-L", "-T", "-u", "-z"}
# The compiler's own headers, such as arm_neon.h. clang-tidy brings its own.
BUILTIN_HEADERS = re.compile(
    r"[/\\](gcc[^/\\]*([/\\][^/\\]+){2}[/\\]include(-fixed)?|clang[/\\][^/\\]+[/\\]include)$"
)
# Options that every compiler knows and that often differ between files.
COMMON_OPTIONS = ("-I", "-D", "-U", "-i", "-o", "-c", "-M", "-x")
# Options that would hide which other options clang-tidy rejects.
HIDING_OPTIONS = {"-Wfatal-errors", "-w", "-Qunused-arguments"}
# MSVC's precompiled headers, warnings as errors, and /analyze.
MSVC_UNWANTED = re.compile(r"[/-](Y[uc]|Fp|WX$|analyze)")
# Turn off clang's warnings about the command.
SILENCE = [
    "-Qunused-arguments",
    "-Wno-unknown-warning-option",
    "-Wno-ignored-optimization-argument",
    "-Wno-ignored-gch",
]

# How clang names an option it rejects:
#   unknown argument: '-fgcc-only'
#   invalid value 'c++99' in '-std=c++99'
#   unsupported argument 'x' to option '-mtune='
REJECTED_VALUE = re.compile(
    r"error: unsupported argument '([^']*)' to option '([^']+)'"
)
REJECTED_OPTION = re.compile(
    r"error: (?:unknown argument:?|unsupported option|invalid value '[^']*' in) '([^']+)'"
)

# An option, with its value when that is a separate argument.
Option = tuple[str, ...]


def _split(command: str) -> list[str]:
    """Split a command into its arguments, as clang does."""
    if os.name == "nt":  # pragma: no cover
        # A backslash is part of a path, unless it is in front of a quote.
        words = re.findall(r'(?:\\"|"(?:\\"|[^"])*"|[^\s"])+', command)
        return [re.sub(r'(\\?)"', lambda m: '"' * len(m[1]), w) for w in words]
    if any(char in command for char in "\\\"'"):
        return shlex.split(command)
    return command.split()


def _name(program: str) -> str:
    """Return the name of a program without its folder and .exe."""
    return re.split(r"[/\\]", program)[-1].lower().removesuffix(".exe")


def _options(args: list[str]) -> list[Option]:
    """Join each option with its value."""
    rest = iter(args)
    return [(a, next(rest, "")) if a in WITH_VALUE else (a,) for a in rest]


class _Command:
    """The command of one file."""

    def __init__(self, entry: dict):
        self.entry = entry
        args = entry.get("arguments") or _split(entry["command"])
        if _name(args[0]) in LAUNCHERS:
            args = args[1:]
        self.compiler = args[0]
        self.is_msvc = _name(args[0]) in MSVC
        self.options = self._usable(_options(args[1:]))
        # The options that choose the target.
        self.target = [
            arg
            for option in self.options
            if option[0] in ("-target", "-arch") or option[0].startswith("--target=")
            for arg in option
        ]

    def _usable(self, options: list[Option]) -> list[Option]:
        """Drop the options that no clang-tidy can use."""
        kept = []
        rest = iter(options)
        for option in rest:
            arg = option[-1]
            if arg == "-include-pch":
                next(rest, None)  # The precompiled header of one clang version.
            elif not (
                arg == "-Werror"  # .clang-tidy decides what is an error.
                or (self.is_msvc and MSVC_UNWANTED.match(arg))
                or self._is_missing_modmap(arg)
            ):
                kept.append((*option[:-1], re.sub("^-Werror=", "-W", arg)))
        return kept

    def _is_missing_modmap(self, arg: str) -> bool:
        """Return whether arg is an @file.modmap that the build did not write yet."""
        if not (arg.startswith("@") and arg.endswith(".modmap")):
            return False
        return not os.path.exists(os.path.join(self.entry["directory"], arg[1:]))

    def uncertain_options(self) -> list[str]:
        """Return the options that clang-tidy may reject."""
        return [
            option[0]
            for option in self.options
            if len(option) == 1
            and option[0].startswith("-")
            and not option[0].startswith(COMMON_OPTIONS)
            and option[0] not in HIDING_OPTIONS
        ]

    def corrected(self, rejected: set[str]) -> dict:
        """Return the entry with a command that clang-tidy accepts."""
        args = [self.compiler, *SILENCE]
        if CROSS_COMPILER.fullmatch(_name(self.compiler)):
            header_options = [
                option[0]
                for option in self.options
                if option[0].startswith(("-m", "--sysroot=", "-nostdinc"))
            ]
            language = "c" if self.entry["file"].endswith(".c") else "c++"
            for folder in _cross_headers(
                self.compiler, *header_options, "-x", language
            ):
                args += ["-idirafter", folder]
        for option in self.options:
            # clang names some options without their value, such as '-mabi='.
            if rejected.isdisjoint((option[0], option[0].partition("=")[0] + "=")):
                args += option
        return {
            "directory": self.entry["directory"],
            "file": self.entry["file"],
            "arguments": args,
        }


def _rejected(executable: str, compiler: str, options: list[str]) -> set[str]:
    """Run clang-tidy on an empty file to see which options it rejects."""
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder, "empty.cpp" if "+" in _name(compiler) else "empty.c")
        source.touch()
        args = [compiler, *options, "-c", str(source)]
        entry = {"directory": folder, "file": str(source), "arguments": args}
        Path(folder, COMPILE_COMMANDS_JSON).write_text(json.dumps([entry]))
        # clang-tidy does not start without a real check, so one is on.
        checks = "--checks=-*,clang-diagnostic-*,bugprone-assert-side-effect"
        sp = subprocess.run(
            [executable, "-p", folder, "--config={}", checks, str(source)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    output = sp.stdout + sp.stderr
    rejected = {option + value for value, option in REJECTED_VALUE.findall(output)}
    # clang writes "-fdiagnostics-format json" for -fdiagnostics-format=json.
    return rejected | {o.replace(" ", "=") for o in REJECTED_OPTION.findall(output)}


@functools.lru_cache
def _cross_headers(compiler: str, *options: str) -> list[str]:
    """Ask a cross compiler for the folders of its standard headers."""
    program = shutil.which(compiler)
    if program is None:
        return []
    sp = subprocess.run(
        [program, *options, "-E", "-v", os.devnull],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env={**os.environ, "LC_ALL": "C"},
        timeout=30,
    )
    listing = sp.stderr.partition("#include <...> search starts here:")[2]
    listing = listing.partition("End of search list.")[0]
    folders = [os.path.normpath(line.strip()) for line in listing.splitlines() if line]
    return [folder for folder in folders if not BUILTIN_HEADERS.search(folder)]


def _correct(entries: list[dict], executable: str) -> list[dict]:
    """Return the entries with commands that clang-tidy accepts."""
    commands = [_Command(entry) for entry in entries]
    # Run clang-tidy once for all files with the same compiler and target.
    uncertain: dict[tuple[str, ...], dict[str, None]] = {}
    for command in commands:
        if not command.is_msvc:
            group = uncertain.setdefault((command.compiler, *command.target), {})
            group.update(dict.fromkeys(command.uncertain_options()))
    rejected = {
        (compiler, *target): _rejected(executable, compiler, [*target, *options])
        for (compiler, *target), options in uncertain.items()
        if target or options
    }
    return [
        command.corrected(rejected.get((command.compiler, *command.target), set()))
        for command in commands
    ]


def write_corrected_database(folder: str, copy: str, executable: str) -> bool:
    """Write a corrected copy of the database in *folder* to the folder *copy*.

    Returns False when that fails, so that clang-tidy uses the original. If the
    database is invalid, clang-tidy says what is wrong with it.
    """
    try:
        entries = json.loads(Path(folder, COMPILE_COMMANDS_JSON).read_bytes())
        entries = _correct(entries, executable)
        Path(copy, COMPILE_COMMANDS_JSON).write_text(json.dumps(entries))
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return False
    except subprocess.TimeoutExpired:  # The cross compiler does not answer.
        return False
    return True
