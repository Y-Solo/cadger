#!/bin/sh
# The installer must announce only the group memberships it actually ADDED.
#
# The closing sentence named both 'cadger' and 'systemd-journal' unconditionally, so a
# human who was already in one of them - or whose journal add failed and was only warned
# about - was told about a change that never happened. This is the same shape finish.sh
# already solves for its closing paragraph; the rule is that the sentence is built from
# the markers uninstall reads, so the claim and the record cannot drift.
#
# ADDED_MEMBERSHIP and ADDED_JOURNAL are INPUTS the sourced installer function reads and
# writes; the linter cannot follow into it, so the file carries the directive.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/installer/lib/account.sh

T="$(t_tmpdir)"
CALLER="tester"
CADGER_GROUP="cadger"
export CALLER CADGER_GROUP

# The group already exists (getent answers); the human's own groups are set per test.
getent() { return 0; }
ID_GROUPS=""
id() { if [ "${1:-}" = -nG ]; then printf '%s\n' "$ID_GROUPS"; return 0; fi; return 1; }
# usermod is recorded, never run; USERMOD_RC lets one test make the journal add fail -
# the branch that used to be warned about and then announced as a success anyway.
USERMOD_LOG="$T/usermod.log"
USERMOD_RC=0
usermod() { printf '%s\n' "$*" >> "$USERMOD_LOG"; return "$USERMOD_RC"; }

t_begin "a caller already in both groups is told nothing was added"
: > "$USERMOD_LOG"; USERMOD_RC=0
ADDED_MEMBERSHIP=0; ADDED_JOURNAL=0
ID_GROUPS="cadger systemd-journal"
out="$(installer_ensure_group 2>&1)"
assert_not_contains "$out" "added to" "no membership is claimed"
assert_contains "$out" "already in the groups cadger needs" "and it says so"
assert_eq '' "$(cat "$USERMOD_LOG")" "usermod was never called"

t_begin "only the memberships actually added are named"
: > "$USERMOD_LOG"; USERMOD_RC=0
ADDED_MEMBERSHIP=0; ADDED_JOURNAL=0
ID_GROUPS="systemd-journal"          # already in journal, NOT in cadger
out="$(installer_ensure_group 2>&1)"
assert_contains "$out" "added to: cadger (a re-login is needed)" "the added group is named"
assert_not_contains "$out" "added to: cadger, systemd-journal" "and the untouched one is not"

t_begin "a journal add that failed is not announced as added"
: > "$USERMOD_LOG"; USERMOD_RC=1     # usermod refuses the journal add
ADDED_MEMBERSHIP=0; ADDED_JOURNAL=0
ID_GROUPS="cadger"                   # already in cadger, NOT in journal
out="$(installer_ensure_group 2>&1)"
assert_contains "$out" "could not add tester to 'systemd-journal'" "the failure is warned"
assert_not_contains "$out" "added to" "and nothing is claimed as added"

t_begin "the record names the caller, so uninstall knows whose memberships to revoke"
CADGER_STATE_DIR="$T/state"; CADGER_LLM_USER="llm"
export CADGER_STATE_DIR CADGER_LLM_USER
mkdir -p "$CADGER_STATE_DIR"
CREATED_GROUP=1; ADDED_JOURNAL=1; ADDED_MEMBERSHIP=1; CALLER="tester"
installer_record_created
body="$(cat "$CADGER_STATE_DIR/created")"
assert_contains "$body" 'group' "the group marker is written"
assert_contains "$body" 'journal' "the journal marker is written"
assert_contains "$body" 'membership' "the membership marker is written"
assert_contains "$body" 'caller=tester' "and WHO it was granted to"

t_begin "a re-install with no caller does not erase the earlier record"
CREATED_GROUP=0; ADDED_JOURNAL=0; ADDED_MEMBERSHIP=0; CALLER=""
installer_record_created
assert_contains "$(cat "$CADGER_STATE_DIR/created")" 'caller=tester' "the earlier caller survives"

t_begin "the record survives a FIRST run under the installer's strict mode"
# The installer runs with `set -euo pipefail`. The sed that read back a previous caller
# failed on a MISSING 'created' file, pipefail made the assignment non-zero, and set -e
# aborted the INSTALL right there: a fresh install died after creating the account and
# before installing anything. This runs the function exactly as the installer does.
# shellcheck disable=SC2030,SC2031
(
    # The installer's own strict mode is bash; this file's shebang is POSIX sh, so the
    # linter flags `pipefail` here even though the test runner executes it with bash.
    # shellcheck disable=SC3040
    set -euo pipefail
    CADGER_STATE_DIR="$T/fresh"; CADGER_LLM_USER="llm"; CADGER_GROUP="llm"
    export CADGER_STATE_DIR CADGER_LLM_USER CADGER_GROUP
    mkdir -p "$CADGER_STATE_DIR"
    CALLER="tester"
    CREATED_GROUP=1; ADDED_JOURNAL=1; ADDED_MEMBERSHIP=1
    installer_record_created
) 2>/dev/null
assert_status 0 $? "a first run with no pre-existing record does not abort"
assert_contains "$(cat "$T/fresh/created" 2>/dev/null)" 'caller=tester' "and it writes the record"

t_summary
