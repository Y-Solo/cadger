#!/bin/sh
# The DETECTION phase must run on a machine that has neither the service account nor
# the state directory, and must change nothing.
#
# This is the test that was missing when the first real install died with
# "install: invalid user: 'llm'": the CDI step created a directory AS the service
# account from the detection phase, so a machine that had never had that account
# could not install at all. The dry run did not catch it because it returned BEFORE
# that line - and that is the general lesson, not this one bug: a dry run that
# short-circuits the step under test proves nothing about the step.
# DRY_RUN, USE_WOL and the CADGER_* paths are INPUTS to the installer code under
# test: written here, read inside the sourced functions, which the linter cannot
# follow. The directive must stand before the first command to cover the whole file.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
T="$(t_tmpdir)"
# A root and a state directory of our own, and an account that does NOT exist:
# exactly the state of a machine nobody has installed this on yet.
export CADGER_ROOT="$T/root" CADGER_STATE_DIR="$T/state" CADGER_LLM_USER=llm
export CADGER_DESCRIPTORS_DIR="$PWD/engines" CADGER_ENGINES_DIR="$PWD/engines"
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
. src/installer/lib/checks.sh

t_begin "detection runs without the service account, and creates nothing"
DRY_RUN=0
USE_WOL=auto
: > "$T/det.log"
rc=0
installer_detect_distro     >>"$T/det.log" 2>&1 || rc=$?
[ "$rc" = 0 ] && { installer_check_requirements >>"$T/det.log" 2>&1 || rc=$?; }
[ "$rc" = 0 ] && { installer_detect_gpu         >>"$T/det.log" 2>&1 || rc=$?; }
[ "$rc" = 0 ] && { installer_detect_network     >>"$T/det.log" 2>&1 || rc=$?; }
assert_status 0 "$rc" "the read-only detection phase completes on a fresh machine"
assert_not_contains "$(cat "$T/det.log")" "invalid user" \
    "nothing tries to act as the service account"
# The invariant, not the hardware: a runner has no NVIDIA GPU, so anything that
# asserted "a driver was found" would fail there and prove nothing. Detection must
# DEFINE the variable (it is read later with ${GPU_DRIVER:-}) and must report the CDI
# state whenever it has a driver to report about.
assert_eq defined "$([ -n "${GPU_DRIVER+x}" ] && echo defined)" \
    "GPU_DRIVER is always defined after detection (empty with no NVIDIA GPU)"
if [ -n "${GPU_DRIVER:-}" ]; then
    assert_contains "$(cat "$T/det.log")" "once the service account exists" \
        "the CDI state is reported, not acted on"
else
    t_ok "no NVIDIA GPU here: the CDI branch is not exercised (nothing to report)"
fi
assert_eq '' "$(find "$T/root" -mindepth 1 2>/dev/null)" "detection created nothing"
assert_eq '' "$(find "$T/state" -mindepth 1 2>/dev/null)" "detection created no state"

t_begin "the detection phase does not call the CDI writer"
# The static half of the same invariant: even if the runtime test drifted, this says
# the reporting function must not reach for the writing one.
detect_body="$(sed -n '/^installer_detect_gpu()/,/^}/p' src/installer/lib/checks.sh)"
assert_not_contains "$detect_body" "installer_ensure_cdi" "detect_gpu only reports"
ensure_body="$(sed -n '/^installer_ensure_cdi()/,/^}/p' src/installer/lib/checks.sh)"
assert_contains "$ensure_body" 'install -d -o "$CADGER_LLM_USER"' \
    "the writer is the one that acts as the account"
assert_contains "$(cat src/installer/main.sh)" "installer_ensure_cdi" \
    "and the mutation phase is where it is called from"
assert_contains "$(sed -n '/installer_ensure_state/,/installer_write_settings/p' src/installer/main.sh)" \
    "installer_ensure_cdi" "it runs after the account and the state directory exist"

# installer_setup_wol asks NetworkManager which connection is active; on a real machine
# that is the live daemon, and the answer depends on the machine running the test.
nmcli() { return 1; }

t_begin "a dry run announces the host changes instead of making them"
DRY_RUN=1
wol="$(installer_setup_wol 2>&1)"
assert_contains "$wol" "[dry-run]" "Wake-on-LAN announces the nmcli change"
assert_eq '' "$(find "$T/root" -mindepth 1 2>/dev/null)" "the dry run wrote nothing"
cdi="$(CADGER_STATE_DIR=/nonexistent installer_ensure_cdi "615.78.08" 2>&1)"
# Branching on the environment is the point: a runner has no nvidia-ctk, so the step
# stops on its missing-tool warning BEFORE it could announce anything - which is
# correct behaviour, and an assertion that assumed the tool was there proved nothing.
assert_eq '' "$(find "$T/root" -mindepth 1 2>/dev/null)" "the CDI step wrote nothing either"
if command -v nvidia-ctk >/dev/null 2>&1; then
    assert_contains "$cdi" "[dry-run]" "with nvidia-ctk, it announces the file it would write"
else
    assert_contains "$cdi" "nvidia-ctk" "without nvidia-ctk, it says so instead of writing"
fi

t_summary
