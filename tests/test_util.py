"""Tests for cpp_linter_hooks.util -- finding and installing clang tool wheels."""

import errno
import os
import subprocess
import sys
import sysconfig
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from cpp_linter_hooks import util
from cpp_linter_hooks.util import Stop, _find_installed, _install, find_tool

PIP = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
EXE = ".exe" if os.name == "nt" else ""


@pytest.fixture(autouse=True)
def base(tmp_path, monkeypatch):
    """Use an empty hook environment, and return the folder for --version installs."""
    paths = {name: str(tmp_path / name) for name in ("purelib", "platlib", "scripts")}
    monkeypatch.setattr(sysconfig, "get_paths", lambda: paths)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(util, "VERSIONS_DIR", str(tmp_path / "versions"))
    return tmp_path / "versions"


def _executable(path: Path) -> Path:
    path = path.with_name(path.name + EXE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    path.chmod(0o755)
    return path


def _dist_info(folder: Path, name: str, record=True) -> None:
    """Create a dist-info directory the way pip leaves it after an install."""
    dist_info = folder / f"{name}.dist-info"
    dist_info.mkdir(parents=True)
    if record:
        (dist_info / "RECORD").touch()


def _environment_wheel(tmp_path: Path, tool: str, version: str, lib="purelib") -> str:
    """Install a wheel into the hook environment, and return its executable."""
    _dist_info(tmp_path / lib, f"{tool.replace('-', '_')}-{version}")
    return str(_executable(tmp_path / "scripts" / tool))


def _versioned_wheel(
    base: Path,
    tool: str,
    version: str,
    bin_dir="data/bin",
    record=True,
    dirname=None,
) -> str:
    """Lay out what ``pip install --target`` leaves for a clang tool wheel.

    The directory is named after the requested version (*dirname*), which
    defaults to the installed one.
    """
    target = base / f"{tool}-{dirname or version}"
    package = tool.replace("-", "_")
    _dist_info(target, f"{package}-{version}", record)
    return str(_executable(target / package / bin_dir / tool))


def test_versions_dir_is_in_hook_environment():
    # A new process, because the fixture changes the constant.
    code = "import sys; from cpp_linter_hooks import util; print(util.VERSIONS_DIR)"
    printed = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    code = "import sys; print(sys.prefix)"
    prefix = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    assert printed == os.path.join(prefix, "cpp-linter-hooks")


# ═══════════════════════════════════════════════════════════════════════
# _install: pip picks the version, from the user's package index
# ═══════════════════════════════════════════════════════════════════════


def test_install_without_version_installs_into_environment():
    completed = subprocess.CompletedProcess(args=[], returncode=0)
    with patch("subprocess.run", return_value=completed) as run:
        _install("clang-tidy", None)

    assert run.call_args.args[0] == [*PIP, "clang-tidy"]


@pytest.mark.parametrize(
    ("version", "requirement"),
    [
        ("21", "clang-tidy==21.*"),
        ("21.1", "clang-tidy==21.1.*"),
        ("19.1.0", "clang-tidy==19.1.0"),
    ],
)
def test_install_lets_pip_pick_the_version(base, version, requirement):
    """pip resolves the version, so PIP_INDEX_URL and pip.conf mirrors work."""
    target = base / f"clang-tidy-{version}"
    leftover = target / "leftover"
    leftover.mkdir(parents=True)

    def pip(command, **kwargs):
        assert not leftover.exists()
        return subprocess.CompletedProcess(command, returncode=0)

    with patch("subprocess.run", side_effect=pip) as run:
        _install("clang-tidy", version)

    assert run.call_args.args[0] == [*PIP, "--target", str(target), requirement]


def test_pip_output_is_read_in_the_system_encoding():
    completed = subprocess.CompletedProcess(args=[], returncode=0)
    with patch("subprocess.run", return_value=completed) as run:
        _install("clang-tidy", None)

    assert run.call_args.kwargs["encoding"] is None


def test_pip_error_is_reported():
    completed = subprocess.CompletedProcess(
        args=[],
        returncode=1,
        stdout="",
        stderr="ERROR: No matching distribution found for clang-tidy==99.*\n",
    )
    with patch("subprocess.run", return_value=completed), pytest.raises(Stop) as stop:
        find_tool("clang-tidy", "99", False)

    assert stop.value.args == (
        1,
        (
            "pip could not install clang-tidy==99.*:\n"
            "ERROR: No matching distribution found for clang-tidy==99.*\n"
            "Run `pip index versions clang-tidy` to see the available versions."
        ),
    )


# ═══════════════════════════════════════════════════════════════════════
# find_tool
# ═══════════════════════════════════════════════════════════════════════


def test_wheel_is_installed_once_even_with_tool_on_path(base, tmp_path, monkeypatch):
    """A clang-tidy elsewhere on PATH is not used; the wheel is installed once."""
    _executable(tmp_path / "path" / "clang-tidy")
    monkeypatch.setenv("PATH", str(tmp_path / "path"))

    def install(tool, version):
        _versioned_wheel(base, "clang-tidy", "18.1.8", dirname="18")

    with patch.object(util, "_install", side_effect=install) as mock:
        first = find_tool("clang-tidy", "18", False)
        second = find_tool("clang-tidy", "18", False)

    assert first == second
    assert Path(first).is_relative_to(base / "clang-tidy-18")
    mock.assert_called_once_with("clang-tidy", "18")


@pytest.mark.parametrize("verbose", [True, False])
def test_verbose_reports_new_wheel(tmp_path, capsys, verbose):
    def install(tool, version):
        assert version is None
        _environment_wheel(tmp_path, tool, "23.1.4")

    with patch.object(util, "_install", side_effect=install):
        path = find_tool("clang-tidy", None, verbose)

    assert Path(path) == tmp_path / "scripts" / f"clang-tidy{EXE}"
    expected = "Installed clang-tidy Python wheel version 23.1.4\n"
    assert capsys.readouterr().err == (expected if verbose else "")


@pytest.mark.parametrize("version", ["v21", "21/../../victim", "21.*", "latest", ""])
def test_invalid_version_is_rejected(version):
    with patch.object(util, "_install") as mock, pytest.raises(Stop) as stop:
        find_tool("clang-tidy", version, False)

    assert stop.value.args == (
        1,
        (
            f"Invalid clang-tidy --version '{version}': use a version number such as "
            "21 or 21.1.8."
        ),
    )
    mock.assert_not_called()


def test_missing_executable_is_reported():
    with patch.object(util, "_install"), pytest.raises(Stop) as stop:
        find_tool("clang-tidy", "21", False)

    assert stop.value.args == (
        1,
        "pip installed clang-tidy, but its executable is missing.",
    )


@pytest.mark.parametrize("requested", [None, "21", "21.1.6"])
def test_matching_wheel_needs_no_network(tmp_path, capsys, requested):
    """A matching wheel (e.g. from additional_dependencies) is used as it is.

    Without --version it is not upgraded behind the user's back.
    """
    executable = _environment_wheel(tmp_path, "clang-tidy", "21.1.6")
    with patch("subprocess.run") as run, patch("filelock.FileLock") as lock:
        assert find_tool("clang-tidy", requested, True) == executable
    run.assert_not_called()
    lock.assert_not_called()
    expected = "Using installed clang-tidy Python wheel version 21.1.6\n"
    assert capsys.readouterr().err == expected


# ═══════════════════════════════════════════════════════════════════════
# Installed wheel in the hook environment (additional_dependencies, offline)
# ═══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("installed", "requested", "expected"),
    [
        ("21.1.6", None, True),
        ("21.1.6", "21", True),
        ("21.1.6", "21.1", True),
        ("21.1.6", "21.1.6", True),
        ("19.1.0.1", "19.1.0", True),
        ("21.1.6", "2", False),
        ("21.1.6", "21.1.1", False),
        ("21.10.0", "21.1", False),
        ("23.1.3", "21", False),
    ],
)
def test_wheel_must_match_the_version(tmp_path, installed, requested, expected):
    executable = _environment_wheel(tmp_path, "clang-tidy", installed)
    found = _find_installed("clang-tidy", requested)
    assert found == ((executable, installed) if expected else None)


def test_other_wheels_are_not_mixed_up(tmp_path):
    _dist_info(tmp_path / "purelib", "clang_tidy_extra-1.0")
    (tmp_path / "purelib" / "clang_tidy").mkdir()
    clang_tidy = _environment_wheel(tmp_path, "clang-tidy", "21.1.6")
    clang_format = _environment_wheel(tmp_path, "clang-format", "22.1.8")
    assert _find_installed("clang-tidy", None) == (clang_tidy, "21.1.6")
    assert _find_installed("clang-format", None) == (clang_format, "22.1.8")


def test_wheel_in_platlib(tmp_path):
    executable = _environment_wheel(tmp_path, "clang-tidy", "21.1.6", lib="platlib")
    assert _find_installed("clang-tidy", None) == (executable, "21.1.6")


def test_unfinished_wheel_is_ignored(tmp_path):
    """pip writes RECORD last; without it another process is still installing."""
    _executable(tmp_path / "scripts" / "clang-format")
    _dist_info(tmp_path / "purelib", "clang_format-22.1.8", record=False)
    assert _find_installed("clang-format", None) is None


def test_wheel_without_executable_ignores_other_tools_on_path(tmp_path, monkeypatch):
    """A clang-tidy elsewhere on PATH may be another version than the wheel."""
    _dist_info(tmp_path / "purelib", "clang_tidy-21.1.6")
    _executable(tmp_path / "path" / "clang-tidy")
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    assert _find_installed("clang-tidy", "21") is None


# ═══════════════════════════════════════════════════════════════════════
# The lock while installing
# ═══════════════════════════════════════════════════════════════════════

LOCK_WORKER = textwrap.dedent(
    """
    import sys, time
    from cpp_linter_hooks import util

    sys.prefix, log = sys.argv[1:]

    def install(tool, version):
        with open(log, "a") as f:
            f.write("start\\n")
        time.sleep(0.2)
        with open(log, "a") as f:
            f.write("end\\n")

    util._find_installed = lambda tool, version: None
    util._install = install
    try:
        util.find_tool("clang-tidy", "21", False)
    except util.Stop:
        pass
    """
)


def test_processes_take_turns_to_install(tmp_path):
    """Hook processes started at once take turns instead of installing together."""
    log = tmp_path / "log.txt"
    command = [sys.executable, "-c", LOCK_WORKER, str(tmp_path), str(log)]
    workers = [subprocess.Popen(command) for _ in range(3)]
    for worker in workers:
        assert worker.wait(timeout=60) == 0

    assert log.read_text().split() == ["start", "end"] * 3
    assert (tmp_path / ".cpp-linter-hooks-install.lock").is_file()


def test_lock_is_released_on_error():
    with patch.object(util, "_install", side_effect=Stop(1, "pip failed")):
        for _ in range(2):  # The second one would wait for the lock of the first.
            with pytest.raises(Stop, match="pip failed"):
                find_tool("clang-tidy", "21", False)


@pytest.mark.parametrize(
    "error",
    [
        OSError(errno.ENOLCK, "No locks available"),
        NotImplementedError("FileSystem does not appear to support flock"),
        TimeoutError("The file lock could not be acquired"),
    ],
)
def test_install_runs_unlocked_without_lock_support(base, capsys, error):
    """File systems without lock support (e.g. some NFS mounts) run unlocked."""

    def install(tool, version):
        _versioned_wheel(base, tool, "20.1.8")

    with (
        patch("filelock.FileLock.acquire", side_effect=error) as acquire,
        patch.object(util, "_install", side_effect=install),
    ):
        assert find_tool("clang-format", "20", False)
    acquire.assert_called_once_with(timeout=300)
    assert f"Installing without a lock: {error}" in capsys.readouterr().err


def test_wheel_installed_while_waiting_is_used(base):
    """Another hook process installed the wheel while this one waited for the lock."""

    def acquire(timeout):
        _versioned_wheel(base, "clang-format", "20.1.8")

    with (
        patch("filelock.FileLock.acquire", side_effect=acquire),
        patch.object(util, "_install") as install,
    ):
        path = find_tool("clang-format", "20", False)

    assert Path(path).is_relative_to(base / "clang-format-20.1.8")
    install.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════
# Per-version installs (--version gets its own directory)
# ═══════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("bin_dir", ["data/bin", "bin"])
def test_versioned_install_uses_the_binary_of_the_wheel(base, bin_dir):
    executable = _versioned_wheel(base, "clang-format", "21.1.8", bin_dir)
    path, version = _find_installed("clang-format", "21")
    assert (Path(path), version) == (Path(executable), "21.1.8")


def test_newest_matching_versioned_install(base):
    _versioned_wheel(base, "clang-tidy", "21.1.1")
    _versioned_wheel(base, "clang-tidy", "21.1.6")
    newest = _versioned_wheel(base, "clang-tidy", "21.1.10")
    _versioned_wheel(base, "clang-tidy", "20.1.0")
    _versioned_wheel(base, "clang-format", "21.1.12")

    path, version = _find_installed("clang-tidy", "21")
    assert (Path(path), version) == (Path(newest), "21.1.10")
    assert _find_installed("clang-tidy", "21.1.1")[1] == "21.1.1"
    assert _find_installed("clang-tidy", "22") is None


def test_unfinished_and_broken_versioned_installs(base):
    _versioned_wheel(base, "clang-format", "21.1.8", record=False)
    (base / "clang-format-20.1.8").mkdir()
    assert _find_installed("clang-format", "21") is None
    assert _find_installed("clang-format", "20") is None


def test_no_version_ignores_versioned_install(base):
    """A run without --version never picks a version another project asked for."""
    _versioned_wheel(base, "clang-format", "18.1.8")
    assert _find_installed("clang-format", "18")[1] == "18.1.8"
    assert _find_installed("clang-format", None) is None


def test_environment_wheel_comes_first(base, tmp_path):
    _versioned_wheel(base, "clang-format", "21.1.8")
    executable = _environment_wheel(tmp_path, "clang-format", "21.1.1")
    assert _find_installed("clang-format", "21") == (executable, "21.1.1")


def test_versions_coexist_without_network(base):
    """Switching --version between projects reuses each install, offline.

    --version=21 installs into clang-tidy-21; a later --version=21.1.6 reuses it.
    """
    v18 = Path(_versioned_wheel(base, "clang-tidy", "18.1.8"))
    v21 = Path(_versioned_wheel(base, "clang-tidy", "21.1.6", dirname="21"))
    with patch("subprocess.run") as run:
        for version, path in {"18": v18, "21": v21, "21.1.6": v21}.items():
            assert Path(find_tool("clang-tidy", version, False)) == path
    run.assert_not_called()
    assert _find_installed("clang-tidy", "21.1.1") is None


def test_show_prints_every_character_on_windows():
    code = "from cpp_linter_hooks.util import show; show('\\u4e2d')"
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    printed = subprocess.check_output([sys.executable, "-c", code], env=env)
    assert printed.strip().decode() == "\u4e2d"
