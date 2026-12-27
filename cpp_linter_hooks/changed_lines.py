"""Find the lines that a commit or push changes, using git."""

import ast
import os
import re
import subprocess
from pathlib import PurePath

from cpp_linter_hooks.util import run

# A name that no line of code has, so that "++ i;" is not read as a "+++ " header.
PREFIX = "cpp-linter-hooks:"
# "@@ -12,3 +14,2 @@" means 2 lines from line 14. A missing count means 1.
HUNK_HEADER = re.compile(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@")
# git's name for a tree without files.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

LineRanges = list[list[int]]


def _git(*args: str) -> str | None:
    """Return the output of a git command, or None if it fails."""
    command = ["git", "-c", "core.quotePath=false", *args]
    try:
        sp = run(command, errors="surrogateescape", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return sp.stdout if sp.returncode == 0 else None


def normalize(path: str) -> str:
    """Return a path as git prints it: relative, with "/" and without "./"."""
    return PurePath(path).as_posix()


def _added_lines(diff: str) -> dict[str, LineRanges]:
    """Return the added lines of each file in the output of git diff -U0."""
    added: dict[str, LineRanges] = {}
    ranges: LineRanges = []
    for line in diff.split("\n"):
        if line.startswith((f"+++ {PREFIX}", f'+++ "{PREFIX}')):
            name = line[4:].rstrip("\t")
            if name.startswith('"'):  # git quotes unusual names as Python does.
                name = ast.literal_eval(name)
            ranges = added.setdefault(name.removeprefix(PREFIX), [])
        elif match := HUNK_HEADER.match(line):
            start, count = int(match[1]), int(match[2] or 1)
            if count:
                ranges.append([start, start + count - 1])
    return added


def changed_lines(files: list[str]) -> dict[str, LineRanges] | None:
    """Return the added line ranges of each file.

    Returns None when every line should be checked: outside a git repository, or
    when a file has no changes, as with --all-files. A renamed file without other
    changes has an empty list.
    """
    # pre-commit and prek set these for the pre-push stage and for --from-ref.
    from_ref = os.environ.get("PRE_COMMIT_FROM_REF")
    to_ref = os.environ.get("PRE_COMMIT_TO_REF")
    base, changes = "HEAD", ["--cached"]
    if from_ref and to_ref:
        base = (_git("merge-base", from_ref, to_ref) or "").strip()
        changes = [base, to_ref]
    diff = ["diff", "--relative", "--no-color", "--no-ext-diff", "--ignore-submodules"]
    names = (_git(*diff, "--name-only", "-z", *changes) or "").split("\0")
    if not files or not {normalize(file) for file in files}.issubset(names):
        return None
    # Compare with the files on disk, because an earlier hook such as clang-format
    # may have changed them.
    diff += ["-U0", f"--dst-prefix={PREFIX}"]
    lines = _git(*diff, base)
    if lines is None:  # Before the first commit there is no HEAD.
        lines = _git(*diff, EMPTY_TREE)
    if lines is None:
        return None
    added = _added_lines(lines)
    return {file: added.get(normalize(file), []) for file in files}
