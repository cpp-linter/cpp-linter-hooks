"""Read the arguments that pre-commit gives to the clang-tidy hook."""

import os
import re

SOURCE_FILE = re.compile(
    r"\.(c|cc|cp|cpp|cxx|c\+\+|ccm|cppm|cxxm|c\+\+m|cu|cuh|h|hh|hpp|hxx|h\+\+"
    r"|ino|ipp|inl|ixx|m|mm|tpp|txx)$",
    re.IGNORECASE,
)
# Options whose value is a comma-separated list of checks.
CHECK_OPTION = re.compile(r"--?(checks|warnings-as-errors)=")
# One item of such a list, such as "bugprone-*", "-modernize-use-auto" or "*",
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
    """Split clang-tidy options from the source files pre-commit appends.

    Going back from the end, an argument is a source file when it has a C or
    C++ suffix, or when it is an existing file that does not follow an option,
    which could take it as its value (``--export-fixes fixes.yaml``). The
    second case covers suffixes added with ``types_or`` or ``files``.
    """
    split_idx = len(args)
    while split_idx > 0:
        arg = args[split_idx - 1]
        previous = args[split_idx - 2] if split_idx > 1 else ""
        if arg.startswith("-") and not os.path.isfile(arg):
            break  # An option, even with a value such as -header-filter=.*\.h
        if not SOURCE_FILE.search(arg) and (
            previous.startswith("-") or not os.path.isfile(arg)
        ):
            break
        split_idx -= 1
    return args[:split_idx], args[split_idx:]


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

    In ``args: [--checks=-*,bugprone-*]`` YAML splits the option at the comma, and
    clang-tidy would take ``bugprone-*`` for a source file. Quotes inside the value
    would become part of the check names. Returns the repaired arguments, and notes
    that tell the user how to fix the configuration.
    """
    repaired: list[str] = []
    notes: list[str] = []
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        match = CHECK_OPTION.match(arg)
        if match is None:
            repaired.append(arg)
            continue
        joined = arg
        while rest and CHECK.fullmatch(rest[0]):
            joined += "," + rest.pop(0)
        option, value = match[0], joined[match.end() :]
        if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        fixed = option + value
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
