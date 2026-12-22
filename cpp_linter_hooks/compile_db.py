"""Give clang-tidy a compilation database it can read.

compile_commands.json records the commands of the project's own compiler, which
is often not clang, or not the same version. clang-tidy then complains about the
command instead of the code, for every file and on every commit:

- options only GCC knows, such as ``-fno-gnu-unique`` or the ``-fmodules-ts``
  that CMake adds to C++20 files, are errors;
- a precompiled header written by another compiler cannot be read;
- ordinary MSVC options such as ``/c`` and ``/MP`` are reported as unused;
- the ``.modmap`` file that CMake adds to C++20 files is missing before a build;
- ``-Werror`` turns clang's own warnings into errors, which clang-tidy shows
  whatever ``Checks`` and ``--line-filter`` say;
- only a cross compiler such as ``arm-none-eabi-g++`` knows where its standard
  headers are.

For such a database the hook writes a corrected copy to the git directory
(``.git/cpp-linter-hooks/compile-commands``) and leaves the original alone. A
database that needs no change is used as it is.
"""

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

COMPILE_COMMANDS_JSON = "compile_commands.json"
# Bump this to ignore the copies written by older versions of the hooks.
FORMAT = 1
# Copies that were not used for a week are removed.
MAX_AGE = 7 * 24 * 3600

# One word of a "command" string, with its quotes.
WORD = re.compile(
    r'(?:\\"|"(?:\\"|[^"])*"|[^\s"])+'
    if os.name == "nt"
    else r"""(?:\\.|"(?:\\.|[^"\\])*"|'[^']*'|[^\s"'\\])+""",
    re.DOTALL,
)
# Programs that run the compiler given as their first argument.
LAUNCHERS = {"ccache", "sccache", "distcc"}
# A compiler named after its target, such as arm-none-eabi-g++.
CROSS_COMPILER = re.compile(r"^.+-(?:gcc|g\+\+|cc|c\+\+|clang|clang\+\+)(?:-[\d.]+)?$")
CL = {"cl", "clang-cl"}
# /WX, the options that write or read a precompiled header, and /analyze, which
# clang takes for a file name.
CL_UNWANTED = re.compile(r"[/-](?:Y[uc]|Fp|WX$|analyze)")
# The compiler's own headers, such as arm_neon.h; clang-tidy brings its own.
BUILTIN_HEADERS = re.compile(
    r"/(?:gcc[^/]*/[^/]+/[^/]+/include(?:-fixed)?|clang/[^/]+/include)$"
)
# Options that change where a cross compiler looks for headers.
HEADER_OPTIONS = ("-m", "--sysroot=", "-nostdinc")
# Options that every compiler knows and that often differ between files.
COMMON_OPTIONS = ("-I", "-D", "-U", "-i", "-o", "-c", "-M", "-x")
# Options whose next argument is for another program or part of the compiler.
PASS_ON = {"-Xclang", "-Xpreprocessor", "-Xassembler", "-Xlinker", "-mllvm"}
# Other options whose value may be the next argument.
SEPARATE = {"--param", "--sysroot", "-framework", "-L", "-T", "-u", "-z"}
# Options that hide what the probe looks for. They may be in only a part of the
# files: -Wfatal-errors stops at the first unknown option, and -w hides warnings.
HIDING = {"-Wfatal-errors", "-w", "-Qunused-arguments"}
# Options whose next argument names the target.
TARGET_OPTIONS = {"-target", "-arch"}
# Warnings about the command, not the code.
SILENCE = [
    "-Qunused-arguments",
    "-Wno-unknown-warning-option",
    "-Wno-ignored-optimization-argument",
]
SILENCE_GCH = "-Wno-ignored-gch"

UNKNOWN_OPTION = re.compile(
    r"error: (?:unknown argument|unsupported option)[: ]*'([^']+)'"
)
PROBLEMS = re.compile(r"^\d+ (?:warning|error)", re.MULTILINE)
UNKNOWN_VALUE = re.compile(r"error: unsupported argument '([^']*)' to option '([^']+)'")
INVALID_VALUE = re.compile(r"error: invalid value '[^']*' in '([^']+)'")


def _unquote(word: str) -> str:
    """Return one word of a command without its quotes and escapes."""
    if os.name == "nt":  # pragma: no cover
        return re.sub(r'(\\)?"', lambda m: '"' if m.group(1) else "", word)
    if not any(char in word for char in "\\\"'"):
        return word
    return "".join(shlex.split(word))


def _quote(arg: str) -> str:
    """Return an argument as one word of a command."""
    if os.name == "nt":  # pragma: no cover
        return f'"{arg}"' if " " in arg else arg
    return shlex.quote(arg)


class _Command:
    """An entry of the database, as (word, argument) pairs.

    A word is the argument as the entry spells it, with quotes, so the words
    that stay are written back unchanged.
    """

    def __init__(self, entry: dict):
        self.entry = entry
        self.directory = str(entry.get("directory", ""))
        self.changed = False
        if isinstance(entry.get("arguments"), list):
            self.pairs = [(str(arg), str(arg)) for arg in entry["arguments"]]
        else:
            words = WORD.findall(str(entry.get("command", "")))
            self.pairs = [(word, _unquote(word)) for word in words]
        self.start = 0
        if len(self.pairs) > 1 and self._program() in LAUNCHERS:
            self.start = 1
        self.compiler = self.pairs[self.start][1] if self.pairs else ""
        self.name = self._program()

    def _program(self) -> str:
        if not self.pairs:
            return ""
        name = re.split(r"[/\\]", self.pairs[self.start][1])[-1].lower()
        return name.removesuffix(".exe")

    @property
    def options(self) -> list[str]:
        """The arguments after the compiler."""
        return [arg for _, arg in self.pairs[self.start + 1 :]]

    def set_options(self, pairs: list[tuple[str, str]]) -> None:
        """Replace everything after the compiler."""
        head = self.pairs[: self.start + 1]
        if self.pairs != head + pairs:
            self.pairs = head + pairs
            self.changed = True

    def prepend(self, args: list[str]) -> None:
        """Add options right after the compiler."""
        quoted = "arguments" not in self.entry
        new = [(_quote(arg) if quoted else arg, arg) for arg in args]
        self.set_options(new + self.pairs[self.start + 1 :])

    def drop(self, unwanted: set[str]) -> None:
        """Remove every option in *unwanted*, but not the value of another one."""
        kept: list[tuple[str, str]] = []
        for pair in self.pairs[self.start + 1 :]:
            # clang names some options without their value, such as '-mabi='.
            name = pair[1].partition("=")[0] + "="
            if unwanted.isdisjoint((pair[1], name)) or (
                kept and kept[-1][1] in PASS_ON
            ):
                kept.append(pair)
        self.set_options(kept)

    def target(self) -> tuple[str, ...]:
        """Return the options that choose the target."""
        options = self.options
        return tuple(
            arg
            for i, arg in enumerate(options)
            if arg in TARGET_OPTIONS
            or arg.startswith("--target=")
            or (i > 0 and options[i - 1] in TARGET_OPTIONS)
        )

    def checkable(self) -> list[str]:
        """Return the options that clang-tidy may not know."""
        options = self.options
        return [
            arg
            for i, arg in enumerate(options)
            if arg.startswith("-")
            and not arg.startswith(COMMON_OPTIONS)
            and arg not in PASS_ON | TARGET_OPTIONS | SEPARATE | HIDING
            and not (i > 0 and options[i - 1] in PASS_ON)
        ]

    def header_options(self) -> tuple[tuple[str, ...], str]:
        """Return the options and the language that decide the header folders."""
        options = tuple(o for o in self.options if o.startswith(HEADER_OPTIONS))
        is_c = str(self.entry.get("file", "")).endswith(".c")
        return options, "c" if is_c else "c++"

    def to_entry(self) -> dict:
        """Return the database entry with the edited command."""
        if not self.changed:
            return self.entry
        words = [word for word, _ in self.pairs]
        if "arguments" in self.entry:
            return {**self.entry, "arguments": words}
        return {**self.entry, "command": " ".join(words)}

    def clean(self) -> dict[str, bool]:
        """Drop what no clang-tidy can use; return which .modmap files exist."""
        modmaps: dict[str, bool] = {}
        kept: list[tuple[str, str]] = []
        skip_value = False
        for word, arg in self.pairs[self.start + 1 :]:
            if skip_value and arg != "-Xclang":
                skip_value = False
            elif arg == "-include-pch":
                skip_value = True
            elif not (
                arg == "-Werror"
                or (self.name in CL and CL_UNWANTED.match(arg))
                or self._is_missing_modmap(arg, modmaps)
            ):
                if arg.startswith("-Werror="):
                    word, arg = (s.replace("-Werror=", "-W", 1) for s in (word, arg))
                kept.append((word, arg))
                continue
            # What was dropped may follow an -Xclang, which goes with it.
            if kept and kept[-1][1] == "-Xclang":
                kept.pop()
        self.set_options(kept)
        return modmaps

    def _is_missing_modmap(self, arg: str, modmaps: dict[str, bool]) -> bool:
        if not (arg.startswith("@") and arg.endswith(".modmap")):
            return False
        path = os.path.join(self.directory, arg[1:])
        modmaps[path] = os.path.exists(path)
        return not modmaps[path]


def _probe(executable: str, compiler: str, options: list[str]) -> tuple[set[str], bool]:
    """Run clang-tidy on an empty file to see which options it cannot use.

    Returns the unusable options, and whether clang-tidy said anything at all.
    Asking clang-tidy fits every version, which a list of options would not.
    """
    source = "probe.cpp" if "+" in os.path.basename(compiler) else "probe.c"
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, source)
        Path(path).touch()
        entry = {
            "directory": folder,
            "file": path,
            "arguments": [compiler, *options, "-c", path],
        }
        database = Path(folder, COMPILE_COMMANDS_JSON)
        database.write_text(json.dumps([entry]), encoding="utf-8")
        try:
            sp = subprocess.run(
                [
                    executable,
                    "-p",
                    folder,
                    "--config={}",
                    # clang-tidy does not start without a real check.
                    "--checks=-*,clang-diagnostic-*,bugprone-assert-side-effect",
                    path,
                ],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError:
            return set(), False
    output = sp.stdout + sp.stderr
    unusable = set(UNKNOWN_OPTION.findall(output))
    unusable |= {option + value for value, option in UNKNOWN_VALUE.findall(output)}
    # clang writes "-fdiagnostics-format json" for -fdiagnostics-format=json.
    unusable |= {o.replace(" ", "=", 1) for o in INVALID_VALUE.findall(output)}
    return unusable, bool(PROBLEMS.search(output))


def _cross_headers(compiler: str, options: tuple[str, ...], language: str) -> list[str]:
    """Return the directories where a cross compiler finds the standard headers."""
    program = shutil.which(compiler)
    if program is None:
        return []
    try:
        sp = subprocess.run(
            [program, *options, "-E", "-v", "-x", language, os.devnull],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    _, _, listing = sp.stderr.partition("#include <...> search starts here:")
    listing, end, _ = listing.partition("End of search list.")
    if not end:
        return []
    folders = [os.path.normpath(line.strip()) for line in listing.splitlines() if line]
    return [
        folder
        for folder in folders
        if not BUILTIN_HEADERS.search(folder.replace(os.sep, "/"))
    ]


def _adapt_compiler(executable: str, commands: list[_Command]) -> set[str]:
    """Fit the commands of one compiler and target; return the header folders added."""
    compiler = commands[0].compiler
    options = dict.fromkeys(o for command in commands for o in command.checkable())
    unusable, noisy = _probe(executable, compiler, [*commands[0].target(), *options])
    is_cross = CROSS_COMPILER.match(commands[0].name)
    headers: dict[tuple, list[str]] = {}
    for command in commands:
        extra = list(SILENCE) if noisy else []
        if "-include" in command.options:
            extra += [*SILENCE, SILENCE_GCH]
        command.drop(unusable)
        if is_cross:
            key = (compiler, *command.header_options())
            if key not in headers:
                headers[key] = _cross_headers(*key)
            for folder in headers[key]:
                extra += ["-idirafter", folder]
        command.prepend(extra)
    return {folder for folders in headers.values() for folder in folders}


def _adapt(entries: list[dict], executable: str) -> dict:
    """Return the corrected entries (None if all are fine) and what they rely on."""
    commands = [_Command(entry) for entry in entries]
    modmaps: dict[str, bool] = {}
    compilers: dict[tuple, list[_Command]] = {}
    for command in commands:
        modmaps |= command.clean()
        if command.name in CL:
            # clang-tidy warns about ordinary options such as /c and /MP.
            command.prepend(SILENCE[:1])
        elif command.name:
            compilers.setdefault((command.compiler, command.target()), []).append(
                command
            )
    folders: set[str] = set()
    for group in compilers.values():
        folders |= _adapt_compiler(executable, group)
    changed = any(command.changed for command in commands)
    return {
        "entries": [c.to_entry() for c in commands] if changed else None,
        "modmaps": modmaps,
        "folders": sorted(folders),
    }


def _store() -> Path | None:
    """Return the folder for corrected copies, or None outside a git repository."""
    try:
        git_dir = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return Path(git_dir).resolve() / "cpp-linter-hooks" / "compile-commands"


def _write(path: Path, content) -> None:
    """Write JSON so that another hook process never reads half of it."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(content), encoding="utf-8")
    os.replace(tmp, path)


def _still_valid(state: dict) -> bool:
    """Return whether the files a copy was made for are as they were."""
    return all(
        os.path.exists(path) == exists for path, exists in state["modmaps"].items()
    ) and all(map(os.path.isdir, state["folders"]))


def _prune(store: Path) -> None:
    """Remove copies that were not used for a week."""
    # Another hook process may remove the same folder at the same time.
    with contextlib.suppress(OSError):
        for slot in store.iterdir():
            if time.time() - slot.stat().st_mtime > MAX_AGE:
                shutil.rmtree(slot, ignore_errors=True)


def adapt_database(directory: str, executable: str) -> str:
    """Return a directory whose compile_commands.json clang-tidy can read.

    That is *directory* itself when its database needs no change, or when a
    corrected copy cannot be made.
    """
    try:
        content = Path(directory, COMPILE_COMMANDS_JSON).read_bytes()
        tool = os.stat(executable)
    except OSError:
        return directory
    store = _store()
    if store is None:
        return directory
    identity = f"{FORMAT}\0{executable}\0{tool.st_mtime_ns}\0{tool.st_size}\0"
    slot = store / hashlib.sha256(identity.encode() + content).hexdigest()[:40]
    state_file = slot / "state.json"
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if _still_valid(state):
            os.utime(slot)
            return str(slot) if state["changed"] else directory
    try:
        entries = json.loads(content)
        adapted = _adapt(entries, executable)
    except (ValueError, TypeError, AttributeError):
        # Not a valid database; clang-tidy says what is wrong with it.
        return directory
    entries = adapted.pop("entries")
    adapted["changed"] = entries is not None
    try:
        slot.mkdir(parents=True, exist_ok=True)
        if entries is not None:
            _write(slot / COMPILE_COMMANDS_JSON, entries)
        _write(state_file, adapted)
        _prune(store)
    except OSError:
        return directory
    return str(slot) if entries is not None else directory
