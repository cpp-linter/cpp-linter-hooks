"""A cache of clang-tidy results, so that unchanged files are not checked again.

clang-tidy takes seconds to minutes per file, and pre-commit runs the hook
again on the same files after every failed commit. Each result is kept with
two keys, as in the direct mode of ccache:

1. a hash of everything the hook knows before clang-tidy runs: the clang-tidy
   version, the command (with the ``--line-filter``), the working directory,
   a few environment variables, the checked file, the configuration and
   compilation database files that apply to it;
2. a hash of every header the file opened in the last run, as listed by
   clang's ``-H`` option.

A result is reused only if both still match. The cache lives in the git
directory (``.git/cpp-linter-hooks/clang-tidy``), so it is never committed.

Not cached: runs that change files (``-fix``, ``--export-fixes``), files
compiled with a forced include (``-include``, ``-imacros``) or a response file
(``-H`` does not list everything they read), the MSVC driver (no ``-H``), and
results with compiler errors, which can come from a missing generated header.
"""

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

# Bump this to drop every entry written by an older version of the hooks.
FORMAT = 1
LIST_HEADERS = "--extra-arg=-H"
# Files next to the checked file, or in a folder above it, that clang-tidy reads.
CONFIG_FILES = (
    ".clang-tidy",
    ".clang-format",
    "_clang-format",
    "compile_flags.txt",
    "compile_commands.json",
)
ENV_VARIABLES = (
    "SDKROOT",
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "OBJC_INCLUDE_PATH",
)
# Compiler arguments that read files -H does not list.
UNLISTED_INPUTS = ("-include", "-imacros", "--include")
EXTRA_ARG_OPTIONS = tuple(
    f"{dashes}extra-arg{before}="
    for dashes in ("--", "-")
    for before in ("-before", "")
)
# Output that depends on more than the listed inputs, e.g. a header that a
# later build generates.
UNCACHEABLE_OUTPUT = (
    "clang-diagnostic-error",
    "Error while processing",
    "Error reading configuration",
    "Error: no checks enabled.",
    "Error while trying to load a compilation database",
)
MAX_AGE = 30 * 24 * 3600
PRUNE_EVERY = 24 * 3600

Runner = Callable[[list[str]], tuple[int, str]]


def cache_dir() -> Path | None:
    """Return the cache folder in the git directory, or None outside git."""
    try:
        git_dir = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    if not git_dir:
        return None
    return Path(git_dir).resolve() / "cpp-linter-hooks" / "clang-tidy"


def _write(path: Path, text: str) -> None:
    """Write a file so that a reader never sees it half written."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{id(text)}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def header_path(line: str) -> str | None:
    """Return the header of a line of -H output, such as ``.. /usr/include/x.h``."""
    rest = line.lstrip(".")
    if len(rest) == len(line) or not rest.startswith(" "):
        return None
    return rest.strip() or None


def split_header_list(output: str) -> tuple[list[str], str]:
    """Split clang's -H output from clang-tidy's own output."""
    headers: list[str] = []
    kept: list[str] = []
    in_guard_list = False
    for line in output.splitlines(keepends=True):
        header = header_path(line)
        if header is not None:
            headers.append(header)
            continue
        if line.startswith("Multiple include guards may be useful for:"):
            in_guard_list = True
            continue
        if in_guard_list and os.path.isfile(line.strip()):
            continue
        in_guard_list = False
        kept.append(line)
    return headers, "".join(kept)


class TidyCache:
    """Look up and store clang-tidy results for single files."""

    def __init__(self, root: Path, executable: str, compile_db: str | None):
        self.root = root
        self.executable = executable
        self.compile_db = compile_db
        self.hits = 0
        self.misses = 0
        self._hashes: dict[str, str] = {}
        self._version: str | None = None
        self._units: dict[str, list] | None = None
        self._db_hash = ""
        self._prune()

    # --- hashing -----------------------------------------------------------

    def _file_hash(self, path: str) -> str:
        """Hash a file's content; the hook changes no file while it runs."""
        found = self._hashes.get(path)
        if found is None:
            try:
                found = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            except OSError:
                found = "missing"
            self._hashes[path] = found
        return found

    def _tool_version(self) -> str:
        if self._version is None:
            try:
                self._version = subprocess.run(
                    [self.executable, "--version"],
                    capture_output=True,
                    encoding="utf-8",
                    check=False,
                ).stdout.strip()
            except OSError:
                self._version = ""
        return self._version

    def _load_units(self) -> dict[str, list]:
        """Map each file of the compilation database to its entries."""
        if self._units is None:
            self._units = {}
            if self.compile_db:
                db = os.path.join(self.compile_db, "compile_commands.json")
                self._db_hash = self._file_hash(db)
                try:
                    with open(db, encoding="utf-8") as f:
                        entries = json.load(f)
                except (OSError, ValueError):
                    entries = []
                for entry in entries if isinstance(entries, list) else []:
                    try:
                        path = os.path.join(entry["directory"], entry["file"])
                    except (KeyError, TypeError):
                        continue
                    key = os.path.normcase(os.path.abspath(path))
                    self._units.setdefault(key, []).append(entry)
        return self._units

    def key(self, command: list[str], source: str) -> str | None:
        """Hash what clang-tidy reads besides the headers, or None to skip."""
        path = os.path.abspath(source)
        units = self._load_units().get(os.path.normcase(path))
        # A file without its own entry borrows another one's command, so any
        # change to the database can change its result.
        unit_text = (
            json.dumps(units, sort_keys=True) if units is not None else self._db_hash
        )
        flags = " ".join([unit_text, *command]).lower()
        if "driver-mode=cl" in flags or "clang-cl" in flags or "cl.exe" in flags:
            return None
        arguments = [str(arg).lower() for unit in units or [] for arg in _args(unit)]
        arguments += [_compiler_arg(arg).lower() for arg in command]
        if any(
            arg.startswith("@") or arg.startswith(UNLISTED_INPUTS) for arg in arguments
        ):
            return None
        version = self._tool_version()
        if not version:
            return None
        h = hashlib.sha256()
        for part in (
            str(FORMAT),
            version,
            json.dumps(command),
            os.getcwd(),
            json.dumps([os.environ.get(name) for name in ENV_VARIABLES]),
            unit_text,
            self._file_hash(path),
        ):
            h.update(part.encode("utf-8", "surrogateescape") + b"\0")
        for arg in command:
            if arg.startswith(("--config-file=", "-config-file=")):
                h.update(self._file_hash(arg.partition("=")[2]).encode())
        folder = os.path.dirname(path)
        while True:
            for name in CONFIG_FILES:
                h.update(self._file_hash(os.path.join(folder, name)).encode())
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
        return h.hexdigest()[:40]

    def _headers_hash(self, headers: list[str]) -> str:
        h = hashlib.sha256()
        for header in headers:
            h.update(f"{header}\0{self._file_hash(header)}\0".encode())
        return h.hexdigest()[:40]

    # --- lookup and store ---------------------------------------------------

    def lookup(self, key: str) -> tuple[int, str] | None:
        """Return the stored (returncode, output) if every input still matches."""
        slot = self.root / key
        try:
            headers = json.loads((slot / "headers.json").read_text(encoding="utf-8"))
            entry = slot / f"{self._headers_hash(headers)}.json"
            result = json.loads(entry.read_text(encoding="utf-8"))
            returncode, output = int(result["returncode"]), str(result["output"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        try:
            os.utime(slot)
        except OSError:
            pass
        return returncode, output

    def run(self, command: list[str], source: str, runner: Runner) -> tuple[int, str]:
        """Run clang-tidy on one file, reusing or storing its result."""
        key = self.key(command, source)
        if key is not None:
            found = self.lookup(key)
            if found is not None:
                self.hits += 1
                return found
        self.misses += 1
        if key is None:
            return runner(command)
        started = time.time()
        source_hash = self._file_hash(os.path.abspath(source))
        returncode, output = runner([command[0], LIST_HEADERS, *command[1:]])
        headers, output = split_header_list(output)
        headers = sorted({os.path.normpath(header) for header in headers})
        if self._storable(returncode, output, source, source_hash, headers, started):
            self._store(key, headers, returncode, output)
        return returncode, output

    def _storable(self, returncode, output, source, source_hash, headers, started):
        if returncode not in (0, 1) or any(s in output for s in UNCACHEABLE_OUTPUT):
            return False
        # A file that changed while clang-tidy ran would get an old result.
        source = os.path.abspath(source)
        try:
            unchanged = hashlib.sha256(Path(source).read_bytes()).hexdigest()
            if unchanged != source_hash:
                return False
            return all(os.stat(h).st_mtime < started for h in headers)
        except OSError:
            return False

    def _store(self, key: str, headers: list[str], returncode: int, output: str):
        slot = self.root / key
        try:
            slot.mkdir(parents=True, exist_ok=True)
            result = {"returncode": returncode, "output": output}
            _write(slot / f"{self._headers_hash(headers)}.json", json.dumps(result))
            _write(slot / "headers.json", json.dumps(headers))
        except OSError:
            pass

    def _prune(self) -> None:
        """Once a day, remove results that were not used for a month."""
        stamp = self.root / "last-prune"
        now = time.time()
        try:
            if now - stamp.stat().st_mtime < PRUNE_EVERY:
                return
        except OSError:
            pass
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            stamp.touch()
            for slot in self.root.iterdir():
                if slot.is_dir() and now - slot.stat().st_mtime > MAX_AGE:
                    shutil.rmtree(slot, ignore_errors=True)
        except OSError:
            pass


def _args(unit: dict) -> list[str]:
    """Return the arguments of a compilation database entry."""
    if isinstance(unit.get("arguments"), list):
        return [str(arg) for arg in unit["arguments"]]
    return str(unit.get("command", "")).split()


def _compiler_arg(arg: str) -> str:
    """Return the compiler argument that a clang-tidy --extra-arg passes on."""
    for prefix in EXTRA_ARG_OPTIONS:
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return arg
