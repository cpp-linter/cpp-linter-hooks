"""Find the compilation database, which says how each file is compiled."""

import glob
import os
from pathlib import Path

from cpp_linter_hooks.util import Stop

COMPILE_COMMANDS_JSON = "compile_commands.json"
# The hook looks in these folders first. When a pattern matches several folders,
# the most recently written compile_commands.json wins.
SEARCH = ["build", "out", "cmake-build-debug", "_build", "builddir"]
SEARCH += ["cmake-build-*", "build-*", "build/*", "out/build/*"]

HINT = """\
Generate compile_commands.json with one of:
  CMake: cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  Meson: meson setup builddir
The hook finds it in build/ and builddir/. For another directory, pass
--compile-commands=<dir>."""


def find_in_build_folders() -> str | None:
    """Return the first common build folder with a compile_commands.json."""
    for pattern in SEARCH:
        found = glob.glob(f"{pattern}/{COMPILE_COMMANDS_JSON}")
        found = [path for path in found if os.path.isfile(path)]  # No broken links.
        if found:
            return Path(max(found, key=os.path.getmtime)).parent.as_posix()
    return None


def _nearest(folder: Path) -> str | None:
    """Return the closest folder with a database, from *folder* up to the root."""
    for parent in (folder, *folder.parents):
        for name in (COMPILE_COMMANDS_JSON, "compile_flags.txt"):
            if os.path.isfile(parent / name):
                return str(parent)
    return None


def find_near_files(files: list[str]) -> set[str | None]:
    """Return the folders where clang-tidy itself finds a database for the files."""
    return {
        _nearest(folder) for folder in {Path(file).absolute().parent for file in files}
    }


def missing_database() -> Stop:
    """Return the result of a run without a compilation database.

    Without the compiler flags, clang-tidy reports missing headers instead of
    problems in the code. So the hook skips clang-tidy, but it fails in CI, where
    a broken setup would pass unnoticed.
    """
    searched = ", ".join(f"{folder}/" for folder in SEARCH)
    details = (
        f"No compile_commands.json was found. The hook looked in {searched} and "
        "clang-tidy looks next to each file and in its parent directories "
        "(compile_commands.json or compile_flags.txt).\n\n"
        f"{HINT}\n\n"
        "To run clang-tidy without a compilation database, add "
        "--no-compile-commands."
    )
    if os.environ.get("CI", "").strip().lower() not in ("", "0", "false", "no"):
        return Stop(1, f"clang-tidy needs a compilation database.\n{details}")
    return Stop(
        0,
        "Skipped clang-tidy: it needs a compilation database to know how each "
        f"file is compiled. In CI (CI=true) this fails the hook instead.\n{details}",
    )
