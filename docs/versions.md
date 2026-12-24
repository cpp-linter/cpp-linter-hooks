# Clang tool version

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

## Without network access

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
