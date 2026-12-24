"""Find the compilation database, which says how each file is compiled."""

import glob
import os
from pathlib import Path

from cpp_linter_hooks.compile_commands import COMPILE_COMMANDS_JSON

# The hook looks in these folders first. When a pattern matches several folders,
# the most recently written compile_commands.json wins.
SEARCH_DIRS = ["build", "out", "cmake-build-debug", "_build", "builddir"]
SEARCH_GLOBS = ["cmake-build-*", "build-*", "build/*", "out/build/*"]

HINT = """\
Generate compile_commands.json with one of:
  CMake: cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  Meson: meson setup builddir
The hook finds it in build/ and builddir/. For another directory, pass
--compile-commands=<dir>."""


def is_in(folder: str, *names: str) -> bool:
    """Return whether the folder has a file with one of the names."""
    names = names or (COMPILE_COMMANDS_JSON,)
    return any(os.path.isfile(f"{folder}{os.sep}{name}") for name in names)


def find_in_build_folders() -> str | None:
    """Return the first common build folder with a compile_commands.json."""
    for folder in SEARCH_DIRS:
        if is_in(folder):
            return folder
    for pattern in SEARCH_GLOBS:
        found = glob.glob(f"{pattern}/{COMPILE_COMMANDS_JSON}")
        found = [path for path in found if os.path.isfile(path)]  # No broken links.
        if found:
            return Path(max(found, key=os.path.getmtime)).parent.as_posix()
    return None


def _nearest(folder: str) -> str | None:
    """Return the closest folder with a database, from *folder* up to the root."""
    # os.path is much faster than pathlib here, and every run needs it.
    while not is_in(folder, COMPILE_COMMANDS_JSON, "compile_flags.txt"):
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent
    return folder


def find_near_files(files: list[str]) -> set[str | None]:
    """Return the folders where clang-tidy itself finds a database for the files.

    None stands for the files without one.
    """
    here = os.getcwd()
    folders = {os.path.dirname(os.path.join(here, file)) for file in files}
    return {_nearest(folder) for folder in folders}


def missing_database_result() -> tuple[int, str]:
    """Return the result of a run without a compilation database.

    Without the compiler flags, clang-tidy reports missing headers instead of
    problems in the code. So the hook skips clang-tidy, but it fails in CI, where
    a broken setup would pass unnoticed.
    """
    searched = ", ".join(f"{folder}/" for folder in SEARCH_DIRS + SEARCH_GLOBS)
    details = (
        f"No compile_commands.json was found. The hook looked in {searched} and "
        "clang-tidy looks next to each file and in its parent directories "
        "(compile_commands.json or compile_flags.txt).\n\n"
        f"{HINT}\n\n"
        "To run clang-tidy without a compilation database, add "
        "--no-compile-commands."
    )
    if os.environ.get("CI", "").strip().lower() not in ("", "0", "false", "no"):
        return 1, f"clang-tidy needs a compilation database.\n{details}"
    return 0, (
        "Skipped clang-tidy: it needs a compilation database to know how each "
        f"file is compiled. In CI (CI=true) this fails the hook instead.\n{details}"
    )
