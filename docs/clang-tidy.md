# clang-tidy hook

## Compilation database

For CMake or Meson projects, clang-tidy works best with a `compile_commands.json`
file that records the exact compiler flags used for each file. Without it, clang-tidy
may report false positives from missing include paths or wrong compiler flags.

The hook auto-detects `compile_commands.json` in common build directories and passes `-p <dir>`
to clang-tidy automatically — no configuration needed for most projects. It looks in `build/`,
`out/`, `cmake-build-debug/`, `_build/` and `builddir/` first, then in `cmake-build-*/`,
`build-*/`, `build/*/` and `out/build/*/` (CMake presets, Visual Studio), where the most recently
written one wins. Without `-p`, clang-tidy also finds a `compile_commands.json` or
`compile_flags.txt` next to each file or in its parent directories, so a database in the
repository root works too.

To specify the build directory explicitly:

```yaml
      - id: clang-tidy
        args: [--compile-commands=build]
```

When no compilation database is found, clang-tidy would report missing headers instead of
problems in your code, so the hook:

- **skips clang-tidy on your machine** and passes. `pre-commit run -v` shows how to generate one.
- **fails in CI**, when the `CI` environment variable is set (GitHub Actions, GitLab CI and most CI
  services set it), so a broken setup does not pass unnoticed.

The database can come from any compiler. When it holds something that clang-tidy cannot use, such
as options only GCC knows, a precompiled header, or the headers of a cross compiler like
`arm-none-eabi-g++`, the hook gives clang-tidy a corrected copy; your file stays as it is. The copy
leaves out `-Werror`, so `.clang-tidy` alone decides what is reported. Code that imports C++20
modules still needs a build by the same clang version as clang-tidy.

The hook runs clang-tidy anyway when `args` tell it how to compile: `-p`, `--extra-arg`,
`--extra-arg-before`, or `--` followed by the compiler flags, as in `args: ["--", "-std=c++17"]`.

clang reads `.h` files as C when a project has only a `compile_flags.txt`, and then a flag such as
`-std=c++17` fails on every header. So a C++ project adds these two lines to that file. The second one
turns off a warning about `#pragma once`, which clang gives when it reads a header by itself:

```text
-xc++
-Wno-pragma-once-outside-header
```

To disable auto-detection and always run clang-tidy without a database (e.g. in a monorepo where
auto-detect might pick the wrong database, or for code that needs no compiler flags):

```yaml
      - id: clang-tidy
        args: [--no-compile-commands]
```

> [!NOTE]
> Generate `compile_commands.json` with CMake using `cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -Bbuild .`
> or add `set(CMAKE_EXPORT_COMPILE_COMMANDS ON)` to your `CMakeLists.txt`.
> `--compile-commands` takes the **directory** containing `compile_commands.json`, not the file path itself.

## Checks

clang-tidy 22 and newer enable no checks by themselves. Without a `.clang-tidy` file or
`--checks`, the hook fails and says how to choose checks, for example with a `.clang-tidy` file
that contains `Checks: 'bugprone-*,performance-*,readability-*'`.

To set the checks in `args` instead of your `.clang-tidy` file, quote the whole option: inside
`[...]`, YAML splits an unquoted value at each comma. When that happens, the hook joins the pieces
again and adds a note on how to fix the configuration. `--checks` takes check names, not a file:
clang-tidy reads the nearest `.clang-tidy` file by itself, so `--checks=.clang-tidy` does nothing.

```yaml
      - id: clang-tidy
        args: ["--checks=boost-*,bugprone-*,performance-*,readability-*,portability-*,modernize-*,clang-analyzer-*,cppcoreguidelines-*"]
```

When clang-tidy reports a warning or an error, the hook fails:

```bash
clang-tidy...............................................................Failed
- hook id: clang-tidy
- exit code: 1

/home/runner/work/cpp-linter-hooks/cpp-linter-hooks/tests/samples/main.c:4:13: warning: statement should be inside braces [readability-braces-around-statements]
    for (;;)
            ^
             {

```

The hook passes `-quiet` to clang-tidy and drops status lines such as `522 warnings generated.`,
which count warnings in system headers that clang-tidy does not show. Add `--verbose` to `args` to
keep clang-tidy's full output.

## Only changed lines

By default the hook reports only the problems on lines that the commit adds or changes, so old
warnings elsewhere in a file do not block your commit. It reads the changes with `git diff`:

- On `git commit` and `pre-commit run`: the staged changes.
- With `pre-commit run --from-ref A --to-ref B` and in the `pre-push` stage: the changes between
  the two commits.

Lines that clang-format changed in the same run count as changed too.

The hook passes these lines to clang-tidy's `--line-filter`, so `--fix` applies only the fixes
for problems reported on those lines (a fix can still touch a nearby line, for example to add a
closing brace). Compiler errors are always reported. Files with no added lines, such as a pure rename, are
not checked.

The hook checks every line when the files it gets have no changes, for example with
`pre-commit run --all-files` on a clean working tree, or outside a git repository. To always check
every line, for example in a manual stage, add `--all-lines`:

```yaml
      - id: clang-tidy
        args: [--all-lines]
```

Checking only changed lines does not make clang-tidy faster: it still analyzes the whole file.
See [Performance](#performance).

## Fixes

Add `--fix` to `args` to apply clang-tidy's fixes in place, like clang-tidy's own `-fix`. It is off by
default, because a fix can change code in ways you do not expect. Use it with a valid
`compile_commands.json`. To apply fixes even when the code has compiler errors, pass clang-tidy's
`-fix-errors` instead.

```yaml
      - id: clang-tidy
        args: [--fix]
```

## Performance

The hook gets faster when it checks fewer files. In a large code base, limit it with `files`:

```yaml
      - id: clang-tidy
        files: ^(src|include)/.*\.(cpp|cc|cxx|h|hpp)$
```

To check only the files that you changed but did not stage yet, run
`pre-commit run --files $(git diff --name-only)`.

clang-tidy checks as many files at once as there are processor cores. Add `--jobs=2` to `args` to
check fewer, for example when memory is short. With `--fix` one clang-tidy command checks all
files, so that fixes to a shared header do not collide.

With LLVM 21 and older, clang-tidy enables the `clang-analyzer-*` checks by default unless your
`Checks` start with `-*`, and they take most of its time: in our measurements on
[fmt](https://github.com/fmtlib/fmt), more than 90%. LLVM 22 removed them from the defaults. If
clang-tidy is slow and you do not need them, add `-clang-analyzer-*` to `Checks` in `.clang-tidy`.

## Verbose output

Add `--verbose` to `args` to see which compilation database and which changed lines the hook uses, and,
when it fails, clang-tidy's full output, without `-quiet`.
