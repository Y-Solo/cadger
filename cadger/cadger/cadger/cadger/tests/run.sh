#!/bin/sh
# =============================================================================
# tests/run.sh — the test runner: no dependency, no root, no container runtime.
#
#   sh tests/run.sh unit           # pure logic: file handling, descriptors, CLI parsing
#   sh tests/run.sh integration    # the CLI, the fetcher, the supervisor, a dry-run install
#   sh tests/run.sh all
#
# Every test file is a standalone script using tests/lib/assert.sh: it prints one
# line per assertion and exits non-zero on failure. Running each file in its own
# process is deliberate — a test that corrupts its own environment cannot take the
# rest of the suite with it.
#
# This runner is POSIX sh so that 'sh tests/run.sh' works anywhere, but the test
# FILES are run with bash: they source the shell libraries under test, which are
# bash (arrays). /bin/sh is dash on Debian and Ubuntu, and a test that failed there
# would be reporting the wrong thing.
# =============================================================================
set -u

cd "$(dirname "$0")/.." || exit 2
MODE="${1:-unit}"
FAILED=""
RUN=0

run_dir() {  # run_dir PATH
    [ -d "$1" ] || return 0
    command -v bash >/dev/null 2>&1 || { echo "bash is required to run the tests" >&2; exit 2; }
    for f in "$1"/*.sh; do
        [ -e "$f" ] || continue
        RUN=$((RUN + 1))
        printf '\n== %s\n' "$f"
        # bash, not sh: the test files source the shell libraries under test, and
        # those are bash (arrays). /bin/sh is dash on Debian and Ubuntu, and a test
        # that failed there would be reporting the wrong thing.
        if ! bash "$f"; then FAILED="$FAILED $f"; fi
    done
}

# The tests run against the ASSEMBLED artifacts: that is what gets installed, so a
# part that parses but assembles into something broken must fail here.
sh tools/assemble.sh --manifest src/cli/MANIFEST --base . --out dist/cadger \
    --syntax bash --shebang '#!/usr/bin/env bash' --define "@VERSION@=$(cat version)" >/dev/null || exit 2
sh tools/assemble.sh --manifest src/admin/MANIFEST --base . --out dist/cadger-admin \
    --syntax bash --shebang '#!/usr/bin/env bash' --define "@VERSION@=$(cat version)" >/dev/null || exit 2
sh tools/assemble.sh --manifest src/supervisor/MANIFEST --base . --out dist/supervise.sh \
    --syntax sh --shebang '#!/bin/sh' >/dev/null || exit 2

case "$MODE" in
    unit)        run_dir tests/unit ;;
    integration) run_dir tests/integration ;;
    all|"")      run_dir tests/unit; run_dir tests/integration ;;
    *) echo "usage: sh tests/run.sh [unit|integration|all]" >&2; exit 2 ;;
esac

printf '\n== summary ==\n'
if [ -n "$FAILED" ]; then
    printf '%d file(s) run, failures in:%s\n' "$RUN" "$FAILED"
    exit 1
fi
printf '%d file(s) run, all green\n' "$RUN"
