#!/bin/sh
# The build contexts must belong to the service account, because it is the account
# that clones the engine sources into them and builds from them.
#
# This is the test that was missing when the first full install died at
# "cannot create work tree .../build/engine-src: Permission denied": the directory was
# created as a PARENT of the paths given to 'install -d', and 'install -d' applies
# -o/-g only to the directory it is actually given. So 'build/' ended up root-owned
# inside the account's own environment, while every neighbouring step worked.
#
# 'run' is replaced by a recorder: the point is the command the installer WOULD run,
# which makes this testable without root, without podman and without a container.
# ENGINE, ENGINE_REF_ARG, DRY_RUN and the CADGER_* paths are INPUTS to the installer
# code under test: written here, read inside the sourced functions, which the linter
# cannot follow. The directive must precede the first command to cover the file.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck disable=SC2034
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root" CADGER_STATE_DIR="$T/state" CADGER_LLM_USER=llm
SELF="$PWD"; export SELF
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/shell/ui.sh
# shellcheck source=/dev/null
. src/shell/priv.sh
# shellcheck source=/dev/null
. src/shell/checks.sh
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh
# shellcheck source=/dev/null
. src/installer/lib/images.sh

t_begin "the build directory is created for the account, as a target"
: > "$T/run.log"
run() { printf '%s\n' "$*" >> "$T/run.log"; }     # record, never execute
installer_deploy_build_context >/dev/null 2>&1
first="$(grep -m1 -F "$CADGER_BUILD_DIR" "$T/run.log")"
assert_contains "$first" "install -d" "the first command touching it creates it"
assert_contains "$first" "-o llm" "and does so as the service account"
assert_contains "$first" "-g llm" "with the account's group"
# The subtle half: the build directory must be the ARGUMENT, not a leading component
# of ".../build/controller". A recorded line is unquoted, so this is an end-anchor.
assert_match "^install -d .* $CADGER_BUILD_DIR$" "$first" \
    "the build directory is the target path, not a parent created on the way"
assert_contains "$(cat "$T/run.log")" "chown -R llm:llm $CADGER_BUILD_DIR" \
    "and the whole context is owned by the account (repairs an earlier run)"

t_begin "the same order is in the source, not just in this run"
src_body="$(cat src/installer/lib/deploy.sh)"
assert_contains "$src_body" 'install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$CADGER_BUILD_DIR"' \
    "the build directory is a direct install target"
# Anything the account must WRITE to has to be a target; a leading component ends up
# root-owned. Guard the paths the installer relies on the account owning, by string
# comparison rather than a regex: these names contain '$', which is an anchor in ERE.
for d in CADGER_BUILD_DIR CADGER_STATE_DIR CADGER_ENGINES_DIR CADGER_DATA_DIR CADGER_GGUF_DIR; do
    line="$(grep -h -e 'install -d' src/installer/lib/*.sh | grep -F "\"\$$d\"" | head -1)"
    assert_contains "$line" 'install -d' "$d has an install -d line"
    case "$line" in
        *"\"\$$d\"") t_ok "$d is the LAST argument: a target, not a parent" ;;
        *) t_fail "$d is not the target of its own install -d" "line: $line" ;;
    esac
done

t_begin "every build context belongs to the account (it cannot read the checkout)"
# The account cannot traverse the installing user's home (0700 on Fedora/Bluefin), so
# any context given to 'podman build' has to live under its own build directory. This
# is the invariant that would have caught the extra-packages build, which pointed at
# the checkout's engines/ and died as "context must be a directory".
: > "$T/builds.log"
# Record instead of running; a push of build output is the command's last argument.
run_as_llm() {
    printf '%s\n' "$*" >> "$T/builds.log"
    case "$*" in *rev-parse*) printf '%s\n' "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef" ;; esac
    return 0
}
run() { printf '%s\n' "$*" >> "$T/ctx.log"; return 0; }
ui_spin() { shift; "$@" >/dev/null 2>&1 || true; }
# Read the descriptors from the checkout, as the installer does.
CADGER_DESCRIPTORS_DIR="$PWD/engines"; export CADGER_DESCRIPTORS_DIR
CADGER_ENGINES_DIR="$PWD/engines";     export CADGER_ENGINES_DIR
ENGINE=polystrata
ENGINE_REF_ARG=v9.9.9-test          # pin it: never ask GitHub for 'latest' in a test
DRY_RUN=0
installer_build_engine_from_source >/dev/null 2>&1 || t_fail "the engine build path runs" "it returned non-zero"
ctxs="$(awk '{for (i = 1; i <= NF; i++) if ($i == "build") print $(NF)}' "$T/builds.log")"
assert_ne '' "$ctxs" "the build commands were recorded"
n=0
for c in $ctxs; do
    n=$((n + 1))
    case "$c" in
        "$CADGER_BUILD_DIR"/*) t_ok "build context $n is inside the account's build directory" ;;
        *) t_fail "build context $n is NOT the account's: $c" "the account cannot read it" ;;
    esac
done
staged="$(grep -m1 -F "install -m 0644" "$T/ctx.log")"
assert_contains "$staged" "extra/Containerfile" \
    "the staged file is named 'Containerfile': podman looks for nothing else"
assert_contains "$(cat src/installer/lib/images.sh)" '"$extra/Containerfile"' \
    "and the source stages it under that name"
assert_eq 1 "$(printf '%s' "$staged" | grep -c "extra-packages")" \
    "the file it stages is the repository's own extra Containerfile"

t_summary
