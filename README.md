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

Add this configuration to your `.pre-commit-config.yaml` file, and run `pre-commit install` once in
each clone:

```yaml
repos:
  - repo: https://github.com/cpp-linter/cpp-linter-hooks
    rev: v1.12.1
    hooks:
      - id: clang-format
        args: [--style=file]
      - id: clang-tidy
```

`--style=file` loads the style from your `.clang-format` file. The hook formats whole files; add
[`--lines-changed-only`](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/clang-format.md#format-only-changed-lines)
to format only the lines that your commit changes. clang-tidy needs a little
[setup](https://github.com/cpp-linter/cpp-linter-hooks#set-up-clang-tidy).

## Clang tool version

Choose the version of clang-format and clang-tidy with `--version`:

```yaml
      - id: clang-format
        args: [--style=file, --version=21]
      - id: clang-tidy
        args: [--version=21]
```

`--version=21` installs the newest 21.x release from PyPI, and `--version=21.1.8` an exact one.
Without `--version`, the hooks use the newest release when they are installed, so two machines can end
up with different versions. The `rev` tag is the version of these hooks, not of the clang tools.

See [Clang tool version](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/versions.md) for the versions that exist, and for
[pre-commit.ci, Renovate and work without network access](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/versions.md#without-network-access).

## Set up clang-tidy

1. Choose the checks in a `.clang-tidy` file. clang-tidy 22 and newer run none without it:

   ```yaml
   Checks: 'bugprone-*,performance-*,readability-*'
   ```

2. <a id="compilation-database"></a>Generate `compile_commands.json`, which tells clang-tidy how each
   file is compiled:

   ```bash
   cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON   # CMake
   meson setup builddir                                     # Meson
   ```

   The hook finds it in `build/` and other common directories, or where `--compile-commands=<dir>`
   says. Without it, clang-tidy is skipped on your machine, which shows as Passed, and fails in CI. See
   [Compilation database](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/clang-tidy.md#compilation-database).

<a id="only-changed-lines"></a>The hook reports only problems on the lines that your commit adds or
changes. Add `--all-lines` to see all of them, or `--fix` to apply clang-tidy's fixes.

## Documentation

- <a id="clang-tidy"></a><a id="performance-optimization"></a><a id="verbose-output"></a>[clang-tidy hook](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/clang-tidy.md):
  compilation database, checks, changed lines, fixes, performance
- <a id="clang-format"></a><a id="format-only-changed-lines"></a><a id="compared-with-mirrors-clang-format"></a>[clang-format hook](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/clang-format.md):
  styles, dry run, formatting only changed lines, comparison with mirrors-clang-format
- <a id="without-network-access"></a>[Clang tool version](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/versions.md): available versions,
  pre-commit.ci, Renovate, offline use
- <a id="examples"></a>[Examples](https://github.com/cpp-linter/cpp-linter-hooks/blob/main/docs/examples.md):
  CMake, Meson, large projects, monorepos, GitHub Actions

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
