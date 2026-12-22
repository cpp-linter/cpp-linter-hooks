# Contributing

Thanks for your interest in contributing to `cpp-linter-hooks`!

## Setup

You'll need Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/cpp-linter/cpp-linter-hooks.git
cd cpp-linter-hooks
uv sync
source .venv/bin/activate
pre-commit install
```

## Code Layout

Each hook is one file in `cpp_linter_hooks/`; read `run_clang_format` or
`run_clang_tidy` first. The other files are the steps they use:

| File | What it does |
| --- | --- |
| `clang_format.py` | The clang-format hook |
| `clang_tidy.py` | The clang-tidy hook |
| `tidy_args.py` | Reads the arguments of the clang-tidy hook |
| `changed_lines.py` | Finds the lines that a commit changes |
| `compile_db.py` | Finds the compilation database |
| `compile_commands.py` | Corrects a `compile_commands.json` that clang-tidy cannot read |
| `tidy_output.py` | Shortens clang-tidy's output and adds hints |
| `util.py` | Finds or installs the tools |

## Running Tests

```bash
# Run all tests
pytest

# With coverage
coverage run -m pytest && coverage report
```

## Code Style

We use [ruff](https://docs.astral.sh/ruff/) for linting and formatting. The
pre-commit hooks installed above will check your code automatically on commit.
You can also run them manually:

```bash
pre-commit run --all-files
```

## Making Changes

1. Create a branch from `main`
2. Make your changes and add tests
3. Run `pytest` to make sure everything passes
4. Open a pull request against `main`

PRs should have a clear description of what changed and why. Reference any
related issues.

## Release Process

Releases are tagged by maintainers. Versioning follows
[setuptools-scm](https://github.com/pypa/setuptools-scm) — the version is
derived from git tags automatically.

Release Drafter keeps a draft of the next release. Whenever the `rev:` in the
README examples differs from that draft's tag, a bot PR named
`docs: use vX.Y.Z in README` updates it. Merge that PR first, then publish the
draft release, so the tag and the PyPI page show the new version.
