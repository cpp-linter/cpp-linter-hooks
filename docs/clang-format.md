# clang-format hook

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
--- a/tests/samples/main.c
+++ b/tests/samples/main.c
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
...
```

## Format only changed lines

By default the hook formats whole files. In a code base that was never formatted, that turns a
one-line change into a large diff. Add `--lines-changed-only` to format only the lines that the
commit adds or changes:

```yaml
      - id: clang-format
        args: [--style=file, --lines-changed-only]
```

The hook reads the changes with `git diff`, in the same way as the clang-tidy hook (see
[Only changed lines](clang-tidy.md#only-changed-lines)), and
passes them to clang-format's `--lines`. clang-format can still touch a nearby line, because it
formats whole statements. The hook formats every line when it cannot tell which lines changed,
for example with `pre-commit run --all-files` on a clean working tree, and when `args` already
has `--lines`.

## Verbose output

Add `--verbose` to `args` to list the files that clang-format processed. pre-commit shows this output
only when the hook fails; add `verbose: true` to the hook to see it on every run.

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
