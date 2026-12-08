#!/bin/sh
# =============================================================================
# test_engine_build_skip.sh — an install must not recompile an engine that has not
# moved.
#
# It did, every time: the build ran unconditionally, and the install ended with a
# 'podman image prune' that deletes untagged layers - which ARE the build cache. So
# a re-install compiled Polystrata's CUDA kernels again, for minutes, to produce the
# image that was already on disk.
#
# Both halves are asserted here, and asserted by OBSERVING what the installer does
# (a stub podman records every call it receives) rather than by reading the source:
#   * a record that matches, and an image that exists  -> no build is launched;
#   * a record that does not match                     -> a build IS launched;
#   * and no call reaches 'image prune', in either case.
# =============================================================================
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh
# The function under test lives in images.sh, not deploy.sh: sourcing only the
# substitution library is how this test first failed with 'command not found'.
# shellcheck source=/dev/null
. src/installer/lib/images.sh

# --- the parts of the world this test does not want to touch --------------------
# Nothing here runs as the service account, nothing is fetched from the network, and
# the spinner writes nothing: only the DECISIONS are under test.
# shellcheck disable=SC2034
DRY_RUN=1
run()      { "$@"; }
run_as_llm() { "$@"; }
ui_spin()  { shift; "$@"; }
log_step() { :; }
log_warn() { :; }
log_ok()   { :; }
engine_get() {  # engine_get NAME KEY - TWO arguments, as src/shell/engine.sh defines it
    case "$2" in
        BUILD_URL)        printf '%s\n' "https://example.invalid/engine" ;;
        BUILD_REF)        printf '%s\n' "vTEST" ;;
        BUILD_DOCKERFILE) printf '%s\n' "Dockerfile" ;;
        BUILD_ARGS)       printf '%s\n' "STRATA_COMMIT={commit}" ;;
        BUILD_PACKAGES)   printf '' ;;
        *)                printf '' ;;
    esac
}
installer_resolve_build_ref() { export RESOLVED_REF="$1"; }   # exported: shellcheck cannot see the reader across the sourced library

# A stub podman: it answers 'image exists' the way the test asks, and appends every
# invocation to the record so the assertions can see what was (not) run.
BIN="$T/bin"; mkdir -p "$BIN"
# shellcheck disable=SC2016
printf '%s\n' '#!/bin/sh' 'printf "%s\n" "$*" >> "$PODMAN_CALLS"' \
    'if [ "$1" = image ] && [ "$2" = exists ]; then exit "${STUB_IMAGE_EXISTS:-0}"; fi' \
    'exit 0' > "$BIN/podman"
chmod +x "$BIN/podman"
saved="$PATH"; PATH="$BIN:$PATH"; export PATH
export PODMAN_CALLS="$T/calls"
# Exported so the stub PROCESS sees it: a bare assignment before a function call is
# not placed in the environment of the commands that function runs.
export STUB_IMAGE_EXISTS
# shellcheck disable=SC2034
CADGER_BUILD_DIR="$T/build"
mkdir -p "$CADGER_BUILD_DIR/engine-src" "$CADGER_ENGINES_DIR" "$CADGER_BUILD_DIR/extra"
printf 'FROM scratch\n' > "$CADGER_BUILD_DIR/engine-src/Dockerfile"
# A REAL repository: the installer reads the commit out of it (as the service account)
# and refuses to go on without one - "upstream refuses 'unknown'". A fake .git
# directory makes it die before it ever reaches the decision under test.
GIT="git -C $CADGER_BUILD_DIR/engine-src -c user.email=t@t -c user.name=t -c commit.gpgsign=false"
$GIT init -q
$GIT add -A
$GIT commit -qm initial
COMMIT="$($GIT rev-parse HEAD)"

t_begin "an engine already built from this ref and commit is not rebuilt"
: > "$PODMAN_CALLS"
printf 'ref=vTEST\ncommit=%s\nbuilt=2026-01-01T00:00:00Z\n' "$COMMIT" > "$CADGER_ENGINES_DIR/engine.built"
export ENGINE=engine; ENGINE_REF=""; STUB_IMAGE_EXISTS=0
installer_build_engine_from_source
assert_eq "localhost/engine-engine:latest" "$ENGINE_REF" "it still reports the image the rest of the install uses"
assert_not_contains "$(cat "$PODMAN_CALLS")" 'build' "and it launched no build"
assert_not_contains "$(cat "$PODMAN_CALLS")" 'prune' "and no purge came near the build cache"

t_begin "an engine built from a DIFFERENT commit is rebuilt"
: > "$PODMAN_CALLS"
printf 'ref=vTEST\ncommit=0123456789abcdef\nbuilt=2026-01-01T00:00:00Z\n' > "$CADGER_ENGINES_DIR/engine.built"
export ENGINE=engine; ENGINE_REF=""; STUB_IMAGE_EXISTS=0
installer_build_engine_from_source
assert_contains "$(cat "$PODMAN_CALLS")" 'build' "a build was launched"
assert_not_contains "$(cat "$PODMAN_CALLS")" 'prune' "and still no purge: the cache has to survive the build it just did"

t_begin "an engine whose image is GONE is rebuilt, whatever the record says"
: > "$PODMAN_CALLS"
printf 'ref=vTEST\ncommit=%s\nbuilt=2026-01-01T00:00:00Z\n' "$COMMIT" > "$CADGER_ENGINES_DIR/engine.built"
export ENGINE=engine; ENGINE_REF=""; STUB_IMAGE_EXISTS=1
installer_build_engine_from_source
assert_contains "$(cat "$PODMAN_CALLS")" 'build' "the record alone is never trusted when the image is missing"

PATH="$saved"
t_summary
