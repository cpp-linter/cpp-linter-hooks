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
compiled with a forced include (``-include``, ``-imacros``, also in a
``.clang-tidy`` ExtraArgs) or a response file
(``-H`` does not list everything they read), the MSVC driver (no ``-H``), and
results with compiler errors, which can come from a missing generated header.

Like ccache's direct mode, a header that would now be found first (a new file
earlier in the include path, or one a ``__has_include`` looks for) is not
noticed until the file or a header it opened changes; ``--no-cache`` helps.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

# Bump this to drop every entry written by an older version of the hooks.
FORMAT = 1
LIST_HEADERS = "--extra-arg=-H"
FLAGS_FILE = "compile_flags.txt"
COMPILE_DB = "compile_commands.json"
# Files next to the checked file, or in a folder above it, that clang-tidy reads.
# A header's own .clang-tidy counts too: some checks, like
# readability-identifier-naming, read the options of the header's folder.
CONFIG_FILES = (
    ".clang-tidy",
    ".clang-format",
    "_clang-format",
    FLAGS_FILE,
    COMPILE_DB,
)
ENV_VARIABLES = (
    "SDKROOT",
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "OBJC_INCLUDE_PATH",
    "SOURCE_DATE_EPOCH",
)
# Compiler arguments that read files -H does not list.
UNLISTED_INPUTS = (
    "-include",
    "-imacros",
    "--include",
    "-wp,",
    "-ivfsoverlay",
    "--vfsoverlay",
    # The headers of a clang module are read when the module is built.
    "-fmodule",
    "-fcxx-modules",
    "-fprebuilt-module",
)
# The same arguments in a .clang-tidy ExtraArgs list or a --config option,
# where they stand after a quote, a bracket, a comma or a space.
UNLISTED_IN_CONFIG = re.compile(
    rf"""(?:^|[\s'"\[,])(?:{"|".join(UNLISTED_INPUTS)})""", re.IGNORECASE
)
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
    try:
        # Fails on Windows while another hook process reads the file.
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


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
        # Per database folder: its entries by file, its hash, and whether any
        # entry reads a file that -H does not list.
        self._databases: dict[str, tuple[dict[str, list], str, bool]] = {}
        # Per key: the folder that relative -H paths start from, if known.
        self._folders: dict[str, str | None] = {}
        # Header hashes are read once, so a header changed after this is not stored.
        self._started = time.time()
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

    def _load_units(self, folder: str) -> tuple[dict[str, list], str, bool]:
        """Map each file of a compilation database to its entries."""
        if folder not in self._databases:
            units: dict[str, list] = {}
            db = os.path.join(folder, COMPILE_DB)
            try:
                with open(db, encoding="utf-8") as f:
                    entries = json.load(f)
            except (OSError, ValueError):
                entries = []
            unlisted = False
            for entry in entries if isinstance(entries, list) else []:
                try:
                    path = os.path.join(entry["directory"], entry["file"])
                except (KeyError, TypeError):
                    continue
                key = os.path.normcase(os.path.abspath(path))
                units.setdefault(key, []).append(entry)
                unlisted = unlisted or _reads_unlisted(_args(entry))
            self._databases[folder] = (units, self._file_hash(db), unlisted)
        return self._databases[folder]

    def _database(self, path: str) -> tuple[str | None, str | None]:
        """Return the folders of the compilation database clang-tidy uses.

        The first one has a compile_commands.json, the second one a
        compile_flags.txt; at most one is set. clang-tidy takes the nearest
        file, from the folder given with -p or else from the checked file up.
        """
        folder = os.path.abspath(self.compile_db or os.path.dirname(path))
        while True:
            if os.path.isfile(os.path.join(folder, COMPILE_DB)):
                return folder, None
            if os.path.isfile(os.path.join(folder, FLAGS_FILE)):
                return None, folder
            parent = os.path.dirname(folder)
            if parent == folder:
                return None, None
            folder = parent

    def key(self, command: list[str], source: str) -> str | None:
        """Hash what clang-tidy reads besides the headers, or None to skip."""
        path = os.path.abspath(source)
        # Compiler arguments after "--" take the place of a database.
        database, flags_folder = (
            (None, None) if "--" in command else self._database(path)
        )
        all_units, db_hash, db_unlisted = (
            self._load_units(database) if database else ({}, "", False)
        )
        units = all_units.get(os.path.normcase(path))
        # A file without its own entry borrows another one's command, so any
        # change to the database can change its result.
        unit_text = json.dumps(units, sort_keys=True) if units is not None else db_hash
        text = " ".join([unit_text, *command]).lower()
        if "driver-mode=cl" in text or "clang-cl" in text or "cl.exe" in text:
            return None
        if units is None and db_unlisted:
            return None
        arguments = [arg for unit in units or [] for arg in _args(unit)]
        arguments += [_compiler_arg(arg) for arg in command]
        flags = _flags_file_args(flags_folder) if flags_folder else []
        arguments += flags
        if _reads_unlisted(arguments) or self._config_reads_unlisted(path, command):
            return None
        version = self._tool_version()
        if not version:
            return None
        if database:
            # unit_text has what clang-tidy reads there. The folder of a
            # corrected copy is named after all entries, so it changes too often.
            places = (self.compile_db, f"-p={self.compile_db}")
            command = [arg for arg in command if arg not in places]
        h = hashlib.sha256()
        for part in (
            str(FORMAT),
            version,
            json.dumps(command),
            os.getcwd(),
            json.dumps([os.environ.get(name) for name in ENV_VARIABLES]),
            unit_text,
            json.dumps(flags),
            self._file_hash(path),
        ):
            h.update(part.encode("utf-8", "surrogateescape") + b"\0")
        for config in _option_values(command, "config-file"):
            h.update(self._file_hash(config).encode())
        folder = os.path.dirname(path)
        while True:
            for name in CONFIG_FILES:
                h.update(self._file_hash(os.path.join(folder, name)).encode())
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
        key = h.hexdigest()[:40]
        # clang-tidy runs in the entry's folder, so -H paths start there.
        folders = {unit.get("directory") for unit in units or []}
        if units:
            self._folders[key] = str(folders.pop()) if len(folders) == 1 else None
        else:
            self._folders[key] = None if database else flags_folder or os.getcwd()
        return key

    def _config_reads_unlisted(self, path: str, command: list[str]) -> bool:
        """Return whether ExtraArgs of the file's configuration read unlisted files."""
        texts = _option_values(command, "config")
        configs = _option_values(command, "config-file")
        folder = os.path.dirname(path)
        while True:
            configs.append(os.path.join(folder, ".clang-tidy"))
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
        for config in configs:
            with contextlib.suppress(OSError, ValueError):
                texts.append(Path(config).read_text(encoding="utf-8"))
        return any(UNLISTED_IN_CONFIG.search(text) for text in texts)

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
        # The slot's time says when it was last used; a failed touch only
        # means it may be pruned a little early.
        with contextlib.suppress(OSError):
            os.utime(slot)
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
        source_hash = self._file_hash(os.path.abspath(source))
        returncode, output = runner([command[0], LIST_HEADERS, *command[1:]])
        listed, output = split_header_list(output)
        headers = self._resolve(key, listed)
        if headers is not None:
            configs = _header_configs(headers)
            read = [source, *headers, *filter(os.path.exists, configs)]
            # Hash the headers before the last check that nothing has changed.
            headers_hash = self._headers_hash(headers + configs)
            if self._storable(returncode, output, source_hash, read):
                self._store(key, headers + configs, headers_hash, returncode, output)
        return returncode, output

    def _resolve(self, key: str, headers: list[str]) -> list[str] | None:
        """Make -H paths absolute, or return None if their folder is unknown."""
        folder = self._folders.get(key)
        resolved = set()
        for header in headers:
            if not os.path.isabs(header):
                if folder is None:
                    return None
                header = os.path.join(folder, header)
            resolved.add(os.path.normpath(header))
        return sorted(resolved)

    def _storable(self, returncode, output, source_hash, read):
        """Return whether a result can be reused; *read* starts with the source."""
        if returncode not in (0, 1) or any(s in output for s in UNCACHEABLE_OUTPUT):
            return False
        # A file that changed while clang-tidy ran would get an old result.
        try:
            unchanged = hashlib.sha256(Path(read[0]).read_bytes()).hexdigest()
            if unchanged != source_hash:
                return False
            return all(os.stat(f).st_mtime < self._started for f in read)
        except OSError:
            return False

    def _store(self, key, headers, headers_hash, returncode, output):
        slot = self.root / key
        # A result that cannot be saved is simply checked again next time.
        with contextlib.suppress(OSError):
            slot.mkdir(parents=True, exist_ok=True)
            result = {"returncode": returncode, "output": output}
            _write(slot / f"{headers_hash}.json", json.dumps(result))
            _write(slot / "headers.json", json.dumps(headers))

    def _prune(self) -> None:
        """Once a day, remove results that were not used for a month."""
        stamp = self.root / "last-prune"
        now = time.time()
        # No stamp yet means the cache was never pruned.
        with contextlib.suppress(OSError):
            if now - stamp.stat().st_mtime < PRUNE_EVERY:
                return
        # Pruning is housekeeping: a folder that cannot be read is left alone.
        with contextlib.suppress(OSError):
            self.root.mkdir(parents=True, exist_ok=True)
            stamp.touch()
            for slot in self.root.iterdir():
                if slot.is_dir() and now - slot.stat().st_mtime > MAX_AGE:
                    shutil.rmtree(slot, ignore_errors=True)


def _option_values(command: list[str], name: str) -> list[str]:
    """Return an option's values, from ``--name=value`` and ``--name value``."""
    options = (f"--{name}", f"-{name}")
    values = [
        arg.partition("=")[2] for arg in command if arg.partition("=")[0] in options
    ]
    values += [value for option, value in pairwise(command) if option in options]
    return [value for value in values if value]


def _args(unit: dict) -> list[str]:
    """Return the arguments of a compilation database entry."""
    if isinstance(unit.get("arguments"), list):
        return [str(arg) for arg in unit["arguments"]]
    return [arg.strip("\"'") for arg in str(unit.get("command", "")).split()]


def _reads_unlisted(arguments: list[str]) -> bool:
    """Return whether compiler arguments read files that -H does not list."""
    return any(
        arg.startswith("@") or arg.lower().startswith(UNLISTED_INPUTS)
        for arg in map(str, arguments)
    )


def _flags_file_args(path: str) -> list[str]:
    """Return the arguments of a compile_flags.txt folder, one per line."""
    try:
        with open(os.path.join(path, FLAGS_FILE), encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    except (OSError, ValueError):
        return []


def _header_configs(headers: list[str]) -> list[str]:
    """Return the .clang-tidy paths, existing or not, above every header."""
    folders = set()
    for header in headers:
        folder = os.path.dirname(header)
        while folder not in folders:
            folders.add(folder)
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
    return sorted(os.path.join(folder, ".clang-tidy") for folder in folders)


def _compiler_arg(arg: str) -> str:
    """Return the compiler argument that a clang-tidy --extra-arg passes on."""
    for prefix in EXTRA_ARG_OPTIONS:
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return arg
