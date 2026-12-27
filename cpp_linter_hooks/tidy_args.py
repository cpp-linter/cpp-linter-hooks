"""Read the arguments that pre-commit gives to the clang-tidy hook."""

import os
import re

SOURCE_FILE = re.compile(
    r"\.(c|cc|cp|cpp|cxx|c\+\+|ccm|cppm|cxxm|c\+\+m|cu|cuh|h|hh|hpp|hxx|h\+\+"
    r"|ino|ipp|inl|ixx|m|mm|tpp|txx)$",
    re.IGNORECASE,
)
# One item of a list of checks, such as "bugprone-*", "-modernize-use-auto" or "*",
# maybe with a quote from the YAML file.
CHECK = re.compile(
    r"""['"]?-?(\*[\w.*-]*|(abseil|altera|android|boost|bugprone|cert|clang-analyzer"""
    r"""|clang-diagnostic|concurrency|cppcoreguidelines|darwin|fuchsia|google|hicpp"""
    r"""|linuxkernel|llvm|llvmlibc|misc|modernize|mpi|objc|openmp|performance"""
    r"""|portability|readability|zircon)-[\w.*-]*)['"]?"""
)


def has_option(args: list[str], *names: str) -> bool:
    """Return whether args set one of the clang-tidy options, given without dashes."""
    options = {arg.partition("=")[0] for arg in args}
    return any(options & {f"-{name}", f"--{name}"} for name in names)


def split_source_files(args: list[str]) -> tuple[list[str], list[str]]:
    """Split clang-tidy options from the source files, which pre-commit adds last.

    A file whose suffix is not one of C or C++ (see types_or in the pre-commit
    configuration) counts only when it exists and does not follow an option, which
    could take it as its value: --export-fixes fixes.yaml
    """
    split = len(args)
    for arg, previous in zip(reversed(args), [*reversed(args[:-1]), ""]):
        is_file = os.path.isfile(arg)
        # An option can end like a file: -header-filter=.*\.h
        if not is_file and (arg.startswith("-") or not SOURCE_FILE.search(arg)):
            break
        if previous.startswith("-") and not SOURCE_FILE.search(arg):
            break
        split -= 1
    return args[:split], args[split:]


def take_build_path(args: list[str]) -> tuple[str | None, list[str]]:
    """Take ``-p <folder>`` or ``-p=<folder>`` out of the arguments."""
    for i, arg in enumerate(args):
        if arg.startswith("-p="):
            return arg[3:], args[:i] + args[i + 1 :]
        if arg == "-p" and i + 1 < len(args):
            return args[i + 1], args[:i] + args[i + 2 :]
    return None, args


def repair_checks(args: list[str]) -> tuple[list[str], list[str]]:
    """Fix check lists that YAML mangled in .pre-commit-config.yaml.

    YAML splits args: [--checks=-*,bugprone-*] at the comma, and quotes inside the
    value would become part of the check names. Returns the repaired arguments, and
    notes that tell the user how to fix the configuration.
    """
    repaired: list[str] = []
    notes: list[str] = []
    rest = list(args)
    while rest:
        arg = joined = rest.pop(0)
        match = re.match(r"--?(checks|warnings-as-errors)=", arg)
        if match is None:
            repaired.append(arg)
            continue
        while rest and CHECK.fullmatch(rest[0]):
            joined += "," + rest.pop(0)
        value = re.sub(r"""(?s)^(['"])(.*)\1$""", r"\2", joined[match.end() :])
        fixed = match[0] + value
        repaired.append(fixed)
        if joined != arg:
            notes.append(
                f"Note: YAML split {joined} at the commas; the hook joined "
                "the pieces again. Quote the whole option in "
                f'.pre-commit-config.yaml: args: ["{fixed}"]'
            )
        elif fixed != arg:
            notes.append(
                f"Note: removed the quotes inside {arg}; clang-tidy would read them "
                "as part of the check names. Quote the whole option instead: "
                f'args: ["{fixed}"]'
            )
        # A value such as .clang-tidy, tidy.yaml or config/tidy is a file.
        if match[1] == "checks" and re.search(r"(^\.)|/|(\.ya?ml$)", value):
            notes.append(
                f"Note: {fixed} has no effect: --checks takes check names, not a "
                "file. clang-tidy already reads the nearest .clang-tidy file for "
                "each source file, so remove this option, or use "
                "--config-file=<path> to pick a specific file."
            )
    return repaired, notes
