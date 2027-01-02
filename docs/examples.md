# Examples

- [CMake](#cmake)
- [Meson](#meson)
- [clang-format only](#clang-format-only)
- [Large project](#large-project)
- [Monorepo](#monorepo)
- [GitHub Actions](#github-actions)

## CMake

Add the hooks to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.12.1
    hooks:
      - id: clang-format
        args: [--style=file]
        files: ^(src|include)/.*\.(cpp|cc|cxx|h|hpp)$

      - id: clang-tidy
        files: ^(src|include)/.*\.(cpp|cc|cxx)$
```

Choose the checks in `.clang-tidy`. clang-tidy 22 and newer run none without it:

```yaml
Checks: 'bugprone-*,performance-*,readability-*'
```

Add one line to `CMakeLists.txt`, so that clang-tidy knows your include paths:

```cmake
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
```

Then generate the compilation database and install the hooks:

```bash
cmake -B build
pre-commit install
```

The hook finds `compile_commands.json` in `build/` and
[other common directories](clang-tidy.md#compilation-database). For a different one, add
`args: [--compile-commands=mybuild]`.

## Meson

Use the same `.pre-commit-config.yaml` and `.clang-tidy` as for [CMake](#cmake), then run in the
project root, where `meson.build` is:

```bash
meson setup builddir
pre-commit install
pre-commit run --all-files
```

`meson setup` writes `builddir/compile_commands.json`, so you do not have to compile first. If the
project needs generated headers, build them with `meson compile -C builddir`. After you change build
options, run `meson setup --reconfigure builddir`.

## clang-format only

This needs no build system:

```yaml
      - id: clang-format
        args: [--style=file, --version=21]
        files: \.(cpp|cc|cxx|c|h|hpp)$
```

## Large project

Limit the hooks to the directories that matter with `files`. It is the best way to make them faster.

```yaml
# Library: public headers and private sources
files: ^(include|src)/.*\.(cpp|cc|cxx|h|hpp|hxx)$

# Application: no public headers
files: ^src/.*\.(cpp|cc|cxx|h|hpp)$

# Without generated code
files: ^src/(?!generated/|proto/).*\.(cpp|hpp)$

# Qt: without moc_ and ui_ files
files: ^src/(?!moc_|ui_).*\.(cpp|h)$

# CUDA (clang-format only)
files: ^src/.*\.(cpp|cc|cxx|cu|cuh|h|hpp)$

# Embedded C
files: \.(c|h)$
```

- Leave headers out of `files` for clang-tidy, as in `files: ^src/.*\.cpp$`. It reads them when a
  `.cpp` file includes them.
- clang-tidy checks one file per processor core at once. Add `--jobs=2` to limit its memory use.
- Add `--dry-run` to clang-format in CI to report the lines to format instead of changing the files.

## Monorepo

Use one hook per directory, each with its own style:

```yaml
      - id: clang-format
        name: clang-format (backend)
        args: [--style=file:backend/.clang-format, --version=21]
        files: ^backend/.*\.(cpp|hpp)$

      - id: clang-format
        name: clang-format (frontend)
        args: [--style=file:frontend/.clang-format, --version=21]
        files: ^frontend/.*\.(cpp|hpp)$
```

## GitHub Actions

```yaml
# .github/workflows/lint.yml
name: Lint
on: [push, pull_request]
jobs:
  pre-commit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with: { python-version: '3.11' }
      # clang-tidy needs the compilation database in CI too: without it, the
      # hook fails when CI is set.
      - run: cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
      - uses: pre-commit/action@v3.0.1
```

`pre-commit/action` runs `pre-commit run --all-files`, so clang-tidy checks every line there.
