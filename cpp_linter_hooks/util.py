"""Helpers that both hooks share: run commands, find and install the clang tools."""

import glob
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from argparse import ArgumentParser

# Holds one install for each --version, because pre-commit shares one environment
# between all projects that use the same version of the hooks.
VERSIONS_DIR = os.path.join(sys.prefix, "cpp-linter-hooks")


class Stop(Exception):
    """Ends the hook. The arguments are its exit code and its output."""


def hook_parser(tool: str, **settings) -> ArgumentParser:
    """Return a parser with the options that both hooks have."""
    parser = ArgumentParser(**settings)
    parser.add_argument(
        "--version",
        help=f"Version of {tool} to install and run; defaults to the latest on PyPI",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose output"
    )
    return parser


def log(message: str) -> None:
    """Print a message that pre-commit shows with "verbose: true"."""
    print(message, file=sys.stderr)


def show(output: str) -> None:
    """Print the result of the hook.

    pre-commit and prek expect UTF-8, but Python on Windows writes in an encoding
    that cannot print every character of the source code.
    """
    sys.stdout.reconfigure(encoding="utf-8")
    print(output)


def run(command: list[str], **settings) -> subprocess.CompletedProcess:
    """Run a command and capture its output."""
    settings = {"encoding": "utf-8", "errors": "replace", **settings}
    return subprocess.run(command, capture_output=True, check=False, **settings)


def file_argument(arg: str) -> str:
    """Put "./" before a file name such as "--load=x.cpp", which looks like an option."""
    return f"./{arg}" if arg.startswith("-") and os.path.isfile(arg) else arg


def _find_in(folder: str, bins: str, tool: str, version: str | None) -> list[tuple]:
    """Return the complete wheels of a tool in a folder that match *version*."""
    found = []
    package = tool.replace("-", "_")
    # pip writes RECORD last, so a wheel without it is not complete.
    for record in glob.glob(f"{package}-*.dist-info/RECORD", root_dir=folder):
        installed = record.split("-", 1)[1].partition(".dist-info")[0]
        path = shutil.which(tool, path=bins)
        if path and (version is None or f"{installed}.".startswith(f"{version}.")):
            numbers = [int(n) for n in re.findall(r"\d+", installed)]
            found.append((numbers, path, installed))
    return found


def _find_installed(tool: str, version: str | None) -> tuple[str, str] | None:
    """Return the path and version of an installed tool that matches *version*.

    The wheel in the hook's environment comes first, for example one from
    additional_dependencies. Without a version it is the only one that counts,
    because another project may have asked for the others.
    """
    paths = sysconfig.get_paths()
    found = _find_in(paths["purelib"], paths["scripts"], tool, version)
    found += _find_in(paths["platlib"], paths["scripts"], tool, version)
    if version and not found:
        for name in glob.glob(f"{tool}-*", root_dir=VERSIONS_DIR):
            folder = os.path.join(VERSIONS_DIR, name)
            package = os.path.join(folder, tool.replace("-", "_"))
            # Old clang-format wheels have no "data" folder.
            bins = os.pathsep.join([f"{package}/data/bin", f"{package}/bin"])
            found += _find_in(folder, bins, tool, version)
    return max(found)[1:] if found else None


def _install(tool: str, version: str | None) -> None:
    """Install the wheel of a tool with pip."""
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    requirement = tool
    if version:
        # 21.1.8 is one release, but 21 means the newest 21.x.
        requirement += f"=={version}" + ("" if version.count(".") >= 2 else ".*")
        target = os.path.join(VERSIONS_DIR, f"{tool}-{version}")
        # pip does not replace what an interrupted install left behind.
        shutil.rmtree(target, ignore_errors=True)
        command += ["--target", target]
    # Unlike the clang tools, pip prints in the system's encoding, such as GBK.
    result = run([*command, requirement], encoding=None)
    if result.returncode != 0:
        raise Stop(
            1,
            f"pip could not install {requirement}:\n{result.stderr.strip()}\n"
            f"Run `pip index versions {tool}` to see the available versions.",
        )


def find_tool(tool: str, version: str | None, verbose: bool) -> str:
    """Return the path of a clang tool, and install it first if necessary."""
    # The version also names a folder that is deleted before installing.
    if version is not None and not re.fullmatch(r"\d+(\.\d+)*", version):
        raise Stop(
            1,
            f"Invalid {tool} --version '{version}': use a version number such as "
            "21 or 21.1.8.",
        )
    action = "Using installed"
    installed = _find_installed(tool, version)
    if installed is None:
        from filelock import FileLock  # Slow to import, and only needed here.

        # Several hook processes can start at once, but only one may install.
        lock = FileLock(os.path.join(sys.prefix, ".cpp-linter-hooks-install.lock"))
        try:
            lock.acquire(timeout=300)
        except (OSError, NotImplementedError) as e:  # A timeout, or no lock support.
            log(f"Installing without a lock: {e}")
        try:
            installed = _find_installed(tool, version)
            if installed is None:
                action = "Installed"
                _install(tool, version)
                installed = _find_installed(tool, version)
        finally:
            lock.release()
        if installed is None:
            raise Stop(1, f"pip installed {tool}, but its executable is missing.")
    path, found_version = installed
    if verbose:
        log(f"{action} {tool} Python wheel version {found_version}")
    return path
