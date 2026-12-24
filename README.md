# cpp-linter-hooks

[![PyPI](https://img.shields.io/pypi/v/cpp-linter-hooks?labelColor=454a63&color=007ec6)](https://pypi.org/project/cpp-linter-hooks/)
[![ci](https://img.shields.io/github/actions/workflow/status/cpp-linter/cpp-linter-hooks/test.yml?branch=main&label=ci&labelColor=454a63)](https://github.com/cpp-linter/cpp-linter-hooks/actions/workflows/test.yml)
[![coverage](https://img.shields.io/codecov/c/github/cpp-linter/cpp-linter-hooks?labelColor=454a63)](https://codecov.io/gh/cpp-linter/cpp-linter-hooks)
[![part of cpp-linter](https://img.shields.io/badge/part%20of-cpp--linter-ffc20a?labelColor=454a63)](https://cpp-linter.github.io/)

[pre-commit](https://pre-commit.com/) hooks that pip-install the clang-format and clang-tidy
version you pin, on every developer's machine. They also run with
[prek](https://prek.j178.dev/), which the tests cover too.

[Website](https://cpp-linter.github.io/) ·
[Get started](https://cpp-linter.github.io/getting-started/#before-every-commit) ·
[AI coding agents](https://cpp-linter.github.io/ai-coding-agents/#on-every-commit) ·
[Discussions](https://github.com/orgs/cpp-linter/discussions)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/cpp-linter/cpp-linter-hooks/main/docs/images/demo-dark.gif">
  <img src="https://raw.githubusercontent.com/cpp-linter/cpp-linter-hooks/main/docs/images/demo-light.gif" alt="git commit is stopped because the clang-tidy hook finds a use after move; after the fix, the commit passes">
</picture>

## Quick start

Add this configuration to your `.pre-commit-config.yaml` file:

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.11.1
    hooks:
      - id: clang-format
        args: [--style=file]
      - id: clang-tidy
```

Run `pre-commit install` once in each clone. `--style=file` loads the style from your
`.clang-format` file, and clang-tidy reads your `.clang-tidy` file by itself. clang-tidy 22 and
newer run no checks without one, so add a `.clang-tidy` file that contains, for example,
`Checks: 'bugprone-*,performance-*,readability-*'`. The clang-tidy hook
reports only problems on the lines that your commit adds or changes (see
[Only changed lines](https://github.com/cpp-linter/cpp-linter-hooks#only-changed-lines)). It needs
a `compile_commands.json`, which it looks for in `build/` and a few other directories; without one
it skips clang-tidy on your machine and fails in CI (see
[Compilation database](https://github.com/cpp-linter/cpp-linter-hooks#compilation-database)).

This uses the newest clang-format and clang-tidy. To choose a version, add `--version` (see
[Clang tool version](https://github.com/cpp-linter/cpp-linter-hooks#clang-tool-version)). On
pre-commit.ci, or to let Renovate update the version, pin it with `additional_dependencies`
instead (see [Without network access](https://github.com/cpp-linter/cpp-linter-hooks#without-network-access)).

## Usage

### Clang tool version

The `rev` tag is the version of these hooks, not of clang-format or clang-tidy.
Choose the clang tool version with `--version`:

```yaml
      - id: clang-format
        args: [--style=file, --version=21]
      - id: clang-tidy
        args: [--version=21]
```

- Without `--version`, the hooks use the newest wheel on PyPI: pre-commit installs the newest
  clang-format together with the hook, and the clang-tidy hook installs the newest clang-tidy the
  first time it runs. Both are kept until pre-commit rebuilds the hook (a new `rev` or
  `pre-commit clean`), so two machines can end up with different versions. Teams and CI should
  set `--version`.
- `--version=21` installs the newest 21.x wheel, and `--version=21.1.8` an exact release.
  clang-tidy wheels are released separately from clang-format wheels and skip some releases, so
  give clang-tidy the major version.
- clang-format wheels cover LLVM 6 to 23 and clang-tidy wheels LLVM 13 to 23. For a version without
  a wheel, the hook fails and shows pip's list of the versions that exist.
- Each version is installed once, the first time the hook runs with it, and later runs use it
  without network access. pre-commit shares the hook between all your projects that use the
  same `rev`, and projects that ask for different versions each keep their own copy.
- pip installs the wheels, so a package index set in your pip configuration (`PIP_INDEX_URL`,
  `pip.conf`) is used, for example a company mirror.

#### Without network access

clang-format without `--version` is installed together with the hook and runs offline. clang-tidy
without `--version`, and any `--version` that is not installed yet, is installed the first time
the hook runs, which needs network access. On [pre-commit.ci](https://pre-commit.ci/), which runs
hooks without network access, pin the version with pre-commit's own `additional_dependencies`
instead of `--version` (one or the other, not both). pre-commit installs it together with the
hook, through the package index it uses for the hook itself:

```yaml
      - id: clang-format
        args: [--style=file]
        additional_dependencies: [clang-format==21.1.8]
      - id: clang-tidy
        additional_dependencies: [clang-tidy==21.1.6]
```

The version stays in your own configuration, so a new `rev` never changes it. Dependabot updates
only `rev`. [Renovate](https://docs.renovatebot.com/modules/manager/pre-commit/) also updates
`additional_dependencies` once you enable its `pre-commit` manager and add `language: python` to
each hook.

### clang-format

To use a predefined coding style instead of your `.clang-format` file:

```yaml
      - id: clang-format
        args: [--style=Google] # Other coding style: LLVM, GNU, Chromium, Microsoft, Mozilla, WebKit.
```

When clang-format changes a file, the hook fails and pre-commit stops the commit:

```bash
clang-format.............................................................Failed
- hook id: clang-format
- files were modified by this hook
```

Here’s a sample diff showing the formatting applied with `--style=Google`:

```diff
--- a/testing/main.c
+++ b/testing/main.c
@@ -1,3 +1,6 @@
 #include <stdio.h>
-int main() {for (;;) break; printf("Hello world!\n");return 0;}
-
+int main() {
+  for (;;) break;
+  printf("Hello world!\n");
+  return 0;
+}
```

> [!NOTE]
> Use `--dry-run` in `args` of `clang-format` to print instead of changing the format.
> The hook fails if a file needs formatting and prints the lines to fix:

```bash
clang-format.............................................................Failed
- hook id: clang-format
- exit code: 1

main.c:2:13: error: code should be clang-formatted [-Wclang-format-violations]
int main() {for (;;) break; printf("Hello world!\n");return 0;}
            ^
main.c:2:21: error: code should be clang-formatted [-Wclang-format-violations]
int main() {for (;;) break; printf("Hello world!\n");return 0;}
                    ^
main.c:2:28: error: code should be clang-formatted [-Wclang-format-violations]
int main() {for (;;) break; printf("Hello world!\n");return 0;}
                           ^
main.c:2:54: error: code should be clang-formatted [-Wclang-format-violations]
int main() {for (;;) break; printf("Hello world!\n");return 0;}
                                                     ^
main.c:2:63: error: code should be clang-formatted [-Wclang-format-violations]
int main() {for (;;) break; printf("Hello world!\n");return 0;}
                                                              ^
```

#### Format only changed lines

By default the hook formats whole files. In a code base that was never formatted, that turns a
one-line change into a large diff. Add `--lines-changed-only` to format only the lines that the
commit adds or changes:

```yaml
      - id: clang-format
        args: [--style=file, --lines-changed-only]
```

The hook reads the changes with `git diff`, in the same way as the clang-tidy hook (see
[Only changed lines](https://github.com/cpp-linter/cpp-linter-hooks#only-changed-lines)), and
passes them to clang-format's `--lines`. clang-format can still touch a nearby line, because it
formats whole statements. The hook formats every line when it cannot tell which lines changed,
for example with `pre-commit run --all-files` on a clean working tree, and when `args` already
has `--lines`.

### clang-tidy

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

/home/runner/work/cpp-linter-hooks/cpp-linter-hooks/testing/main.c:4:13: warning: statement should be inside braces [readability-braces-around-statements]
    for (;;)
            ^
             {

```

The hook passes `-quiet` to clang-tidy and drops status lines such as `522 warnings generated.`,
which count warnings in system headers that clang-tidy does not show. Add `--verbose` to `args` to
keep clang-tidy's full output.

#### Only changed lines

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
`pre-commit run --all-files` on a clean working tree, or outside a git repository. To
always check every line, for example in a manual stage, add `--all-lines`:

```yaml
      - id: clang-tidy
        args: [--all-lines]
```

Checking only changed lines does not make clang-tidy faster: it still analyzes the whole file.
See [Performance optimization](https://github.com/cpp-linter/cpp-linter-hooks#performance-optimization).

> [!NOTE]
> Add `--fix` to `args` to automatically apply clang-tidy fixes in place (equivalent to
> passing `-fix` to clang-tidy directly). This is **opt-in** and **not the default** because
> auto-fixing can modify source files in unexpected ways. A valid `compile_commands.json` is
> strongly recommended when using `--fix`.
>
> For cases where compiler errors exist alongside style issues, pass `-fix-errors` directly
> in `args` instead (clang-tidy native flag).

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.11.1  # includes --fix support
    hooks:
      - id: clang-tidy
        args: [--fix]
```

### Compilation database

For CMake or Meson projects, clang-tidy works best with a `compile_commands.json`
file that records the exact compiler flags used for each file. Without it, clang-tidy
may report false positives from missing include paths or wrong compiler flags.

The hook auto-detects `compile_commands.json` in common build directories and passes `-p <dir>`
to clang-tidy automatically — no configuration needed for most projects. It looks in `build/`,
`out/`, `cmake-build-debug/`, `_build/` and `builddir/` first, then in `cmake-build-*/`,
`build-*/`, `build/*/` and `out/build/*/` (CMake presets, Visual Studio), where the most recently
written one wins. Without `-p`, clang-tidy also finds a `compile_commands.json` or
`compile_flags.txt` next to each file or in its parent directories, so a database in the
repository root works too. With only a `compile_flags.txt`, clang reads `.h` files as C, so a C++
project adds `-xc++` to it; otherwise a flag such as `-std=c++17` fails on every header.

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.11.1
    hooks:
      - id: clang-tidy
        # Auto-detects ./build/compile_commands.json if present
```

To specify the build directory explicitly:

```yaml
      - id: clang-tidy
        args: [--compile-commands=build]
```

When no compilation database is found, clang-tidy would report missing headers instead of
problems in your code, so the hook:

- **skips clang-tidy on your machine** and passes. The message says how to generate the database;
  pre-commit shows it with `pre-commit run -v` or `verbose: true` on the hook.
- **fails in CI**, when the `CI` environment variable is set (GitHub Actions, GitLab CI and most CI
  services set it), so a broken setup does not pass unnoticed.

The database can come from any compiler. When it holds something that clang-tidy cannot use, such
as options only GCC knows, a precompiled header, or the headers of a cross compiler like
`arm-none-eabi-g++`, the hook gives clang-tidy a corrected copy; your file stays as it is. The copy
leaves out `-Werror`, so `.clang-tidy` alone decides what is reported. Code that imports C++20
modules still needs a build by the same clang version as clang-tidy.

The hook runs clang-tidy anyway when `args` tell it how to compile: `-p`, `--extra-arg`,
`--extra-arg-before`, or `--` followed by the compiler flags, as in `args: ["--", "-std=c++17"]`.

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

### Examples

Three self-contained templates plus quick snippets for other common setups.

- [CMake minimal config](https://github.com/cpp-linter/cpp-linter-hooks/tree/main/examples/cmake)
- [Meson minimal config](https://github.com/cpp-linter/cpp-linter-hooks/tree/main/examples/meson)
- [Large project `files:` regex](https://github.com/cpp-linter/cpp-linter-hooks/tree/main/examples/large-project) — scoping hooks for speed
- [Quick snippets](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/examples/README.md) — Meson, clang-format-only, monorepo, CI, `compile_commands.json`

## Troubleshooting

### Performance optimization

> [!TIP]
> For large codebases, if your `pre-commit` runs longer than expected, it is highly recommended to add `files` in `.pre-commit-config.yaml` to limit the scope of the hook. This helps improve performance by reducing the number of files being checked and avoids unnecessary processing. Here's an example configuration:

```yaml
- repo: https://github.com/cpp-linter/cpp-linter-hooks
  rev: v1.11.1
  hooks:
    - id: clang-format
      args: [--style=file]
      files: ^(src|include)/.*\.(cpp|cc|cxx|h|hpp)$ # Limits to specific dirs and file types
    - id: clang-tidy
      files: ^(src|include)/.*\.(cpp|cc|cxx|h|hpp)$
```

clang-tidy checks as many files at once as there are processor cores. Add `--jobs=2` to `args` to
check fewer, for example when memory is short. With `--fix` one clang-tidy command checks all
files, so that fixes to a shared header do not collide.

With LLVM 21 and older, clang-tidy enables the `clang-analyzer-*` checks by default unless your
`Checks` start with `-*`, and they take most of its time: in our measurements on
[fmt](https://github.com/fmtlib/fmt), more than 90%. LLVM 22 removed them from the defaults. If
clang-tidy is slow and you do not need them, add `-clang-analyzer-*` to `Checks` in `.clang-tidy`.

Alternatively, if you want to run the hooks manually on only the changed files, you can use the following command:

```bash
pre-commit run --files $(git diff --name-only)
```

This approach ensures that only modified files are checked, further speeding up the linting process during development.

### Verbose output

> [!NOTE]
> Use `-v` or `--verbose` in `args` to enable verbose output.
> For `clang-format`, it shows the list of processed files.
> For `clang-tidy`, it prints which `compile_commands.json` is being used (when auto-detected or explicitly set)
> and which lines are reported, and keeps clang-tidy's full output, without `-quiet`.
> pre-commit shows this output only when the hook fails; add `verbose: true` to the hook to see it on every run.

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.11.1
    hooks:
      - id: clang-format
        args: [--style=file, --verbose]   # Shows processed files
      - id: clang-tidy
        args: [--verbose]   # Shows which compile_commands.json is used
```

## Compared with mirrors-clang-format

[mirrors-clang-format](https://github.com/pre-commit/mirrors-clang-format) is pre-commit's
mirror of the clang-format wheel.

| Feature                          | `cpp-linter-hooks`                        | `mirrors-clang-format`                 |
|----------------------------------|-------------------------------------------|----------------------------------------|
| Supports `clang-format` and `clang-tidy` | Both                              | `clang-format` only                    |
| Custom configuration files       | `.clang-format`, `.clang-tidy`            | `.clang-format`                        |
| Specify tool version             | `--version`                               | via `rev` tag (e.g. `rev: v21.1.8`)    |
| `rev` tag meaning                | Project version, not the tool version     | Equals the clang-format version directly |
| Default file types               | C, C++, CUDA (clang-tidy: C, C++)       | C, C++, C#, CUDA, Java, JavaScript, JSON, Objective-C, proto, textproto, Metal |
| Supports passing format style string | via `--style`                         | via `--style`                          |
| Verbose output                   | via `--verbose`                           | via `--verbose`                        |
| Dry-run mode                     | via `--dry-run`                           | via `--dry-run --Werror`               |
| Format only changed lines        | via `--lines-changed-only`                | No                                     |
| Auto-fix mode                    | via `--fix` (clang-tidy only)             | No                                     |
| Compilation database support     | auto-detect or `--compile-commands`       | No                                     |

## Used by

These organizations run cpp-linter-hooks on their default branch:

[<img src="https://avatars.githubusercontent.com/u/48329234?s=40&v=4" width="20" height="20" alt=""> MIT ACL](https://github.com/mit-acl) ·
[<img src="https://avatars.githubusercontent.com/u/91752542?s=40&v=4" width="20" height="20" alt=""> Bazel Contrib](https://github.com/bazel-contrib) ·
[<img src="https://avatars.githubusercontent.com/u/116658140?s=40&v=4" width="20" height="20" alt=""> CodSpeed](https://github.com/CodSpeedHQ) ·
[<img src="https://avatars.githubusercontent.com/u/67697691?s=40&v=4" width="20" height="20" alt=""> doldecomp](https://github.com/doldecomp) ·
[<img src="https://avatars.githubusercontent.com/u/28489597?s=40&v=4" width="20" height="20" alt=""> HKUST Aerial Robotics](https://github.com/HKUST-Aerial-Robotics) ·
[<img src="https://avatars.githubusercontent.com/u/80915497?s=40&v=4" width="20" height="20" alt=""> Kubewarden](https://github.com/kubewarden) ·
[<img src="https://avatars.githubusercontent.com/u/68274590?s=40&v=4" width="20" height="20" alt=""> Computational Geography](https://github.com/computationalgeography) ·
[<img src="https://avatars.githubusercontent.com/u/64467378?s=40&v=4" width="20" height="20" alt=""> IMSY](https://github.com/IMSY-DKFZ) ·
[<img src="https://avatars.githubusercontent.com/u/123627659?s=40&v=4" width="20" height="20" alt=""> CONVINCE-Project](https://github.com/convince-project) ·
[<img src="https://avatars.githubusercontent.com/u/65317172?s=40&v=4" width="20" height="20" alt=""> Simple-XX](https://github.com/Simple-XX) ·
[<img src="https://avatars.githubusercontent.com/u/51473329?s=40&v=4" width="20" height="20" alt=""> ParkPow](https://github.com/parkpow) ·
[<img src="https://avatars.githubusercontent.com/u/19286215?s=40&v=4" width="20" height="20" alt=""> Potassco](https://github.com/potassco) ·
[<img src="https://avatars.githubusercontent.com/u/247245048?s=40&v=4" width="20" height="20" alt=""> Project LLZK](https://github.com/project-llzk)

The [showcase](https://cpp-linter.github.io/showcase/) lists more projects that use cpp-linter tools.

## Sponsors

cpp-linter is maintained by two volunteers. [Sponsor the project](https://cpp-linter.github.io/sponsor/)
through [GitHub Sponsors](https://github.com/sponsors/cpp-linter) or [Open Collective](https://opencollective.com/cpp-linter). Silver and Gold sponsors get their logo
here.

## Contributing

See the [contributing guide](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/CONTRIBUTING.md) and [open an issue](https://github.com/cpp-linter/cpp-linter-hooks/issues) for bugs and feature requests.

## License

This project is licensed under the [MIT License](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/LICENSE).
