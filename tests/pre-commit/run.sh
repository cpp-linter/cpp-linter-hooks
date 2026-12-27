#!/bin/bash
# Pre-commit integration tests for cpp-linter-hooks.
#
# Each test runs a specific pre-commit configuration against tests/samples/main.c
# and checks whether the expected outcome (pass or fail) is observed.
# tests/samples/main.c is restored after every test so they are independent.
#
# These tests exercise the full pre-commit pipeline (hook definitions,
# entry points, argument passing) which the pytest unit tests do not cover.
# The hook logic itself is tested in tests/test_integration.py.

set -euo pipefail

# The tool that runs the hooks: pre-commit, or prek with RUNNER=prek.
RUNNER="${RUNNER:-pre-commit}"

PASS=0
FAIL=0

# run_test <description> <config-file> <files> <expect-nonzero>
#
#   description    – human-readable name shown in output
#   config-file    – path to the pre-commit config (relative to repo root)
#   files          – space-separated list of files passed to --files
#   expect-nonzero – "true" if the hook is expected to report failures,
#                    "false" if it should exit cleanly
run_test() {
    local description="$1"
    local config="$2"
    local files="$3"
    local expect_nonzero="$4"

    echo "---- $description ($RUNNER) ----"
    uvx "$RUNNER" clean

    # prek reads "repo: ." relative to the config file and pre-commit relative
    # to the current directory, so the config runs from the repository root.
    local root_config
    root_config="$(mktemp ./.run-config.XXXXXX)"
    cp "$config" "$root_config"

    local output
    # shellcheck disable=SC2086  # word-splitting of $files is intentional
    if output=$(uvx "$RUNNER" run -c "$root_config" --files $files 2>&1); then
        local got_nonzero=false
    else
        local got_nonzero=true
    fi
    rm -f "$root_config"

    # A config or install error exits non-zero too, so a run counts only when
    # a hook reports Passed or Failed.
    if ! grep -qE '\.(Passed|Failed)$' <<<"$output"; then
        got_nonzero="no hook ran"
    fi

    git restore tests/samples/main.c 2>/dev/null || true

    if [[ "$expect_nonzero" == "$got_nonzero" ]]; then
        echo "PASS: $description"
        PASS=$((PASS + 1))
    else
        echo "FAIL: $description (expect_nonzero=$expect_nonzero, got_nonzero=$got_nonzero)"
        echo "$output"
        FAIL=$((FAIL + 1))
    fi
    echo ""
}

# ── Basic config: clang-format + clang-tidy on the unformatted file ──────────
# Expected: clang-format rewrites main.c → pre-commit reports failure.
run_test \
    "basic: clang-format + clang-tidy on unformatted file" \
    "tests/pre-commit/basic.yaml" \
    "tests/samples/main.c" \
    "true"

# ── Version config: explicit versions 16–22 ──────────────────────────────────
# Expected: at least clang-format v16 rewrites the file → failure reported.
run_test \
    "versions 16-22: clang-format + clang-tidy" \
    "tests/pre-commit/versions.yaml" \
    "tests/samples/main.c" \
    "true"

# ── Verbose config: --verbose and -v flags ────────────────────────────────────
# Expected: clang-format rewrites main.c (verbose output goes to stderr).
run_test \
    "verbose: --verbose and -v flags" \
    "tests/pre-commit/verbose.yaml" \
    "tests/samples/main.c" \
    "true"

# ── Style config: LLVM / Google / Microsoft / WebKit / Mozilla / Chromium ────
# Expected: each style reformats main.c differently → failure reported.
run_test \
    "styles: LLVM, Google, Microsoft, WebKit, Mozilla, Chromium" \
    "tests/pre-commit/style.yaml" \
    "tests/samples/main.c" \
    "true"

# ── Parallel config: clang-tidy --jobs=2 on two source files ─────────────────
# Expected: clang-tidy finds issues in at least one file → failure reported.
run_test \
    "parallel: clang-tidy --jobs=2 on main.c + good.c" \
    "tests/pre-commit/parallel.yaml" \
    "tests/samples/main.c tests/samples/good.c" \
    "true"

# ── Summary ───────────────────────────────────────────────────────────────────
echo "Results: $PASS passed, $FAIL failed"

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    {
        echo "### cpp-linter-hooks pre-commit integration test results"
        echo ""
        echo "| Result | Count |"
        echo "|--------|-------|"
        echo "| Passed | $PASS |"
        echo "| Failed | $FAIL |"
    } >> "$GITHUB_STEP_SUMMARY"
fi

[[ $FAIL -eq 0 ]]
