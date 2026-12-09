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
EMPTY=""
RUN=0

run_dir() {  # run_dir PATH
    # A mode that matches NO test file is a FAILURE, not a green run. This used to
    # return 0 with "0 file(s) run, all green" when tests/unit (or tests/integration)
    # was missing or empty - the same silence the CI's controller job guards against
    # in one line ("a gate that can go green while running nothing at all"), which the
    # shell runner it calls through 'make test' had left open.
    command -v bash >/dev/null 2>&1 || { echo "bash is required to run the tests" >&2; exit 2; }
    DIR_RAN=0
    if [ -d "$1" ]; then
        for f in "$1"/*.sh; do
            [ -e "$f" ] || continue
            DIR_RAN=$((DIR_RAN + 1))
            RUN=$((RUN + 1))
            printf '\n== %s\n' "$f"
            # bash, not sh: the test files source the shell libraries under test, and
            # those are bash (arrays). /bin/sh is dash on Debian and Ubuntu, and a test
            # that failed there would be reporting the wrong thing.
            if ! bash "$f"; then FAILED="$FAILED $f"; fi
        done
    fi
    if [ "$DIR_RAN" = 0 ]; then
        printf '\n!! no test file in %s — refusing to report a green run\n' "$1" >&2
        EMPTY="$EMPTY $1"
    fi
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
if [ -n "$FAILED" ] || [ -n "$EMPTY" ]; then
    printf '%d file(s) run, failures in:%s\n' "$RUN" "$FAILED"
    [ -n "$EMPTY" ] && printf 'no test file in:%s\n' "$EMPTY"
    exit 1
fi
printf '%d file(s) run, all green\n' "$RUN"
