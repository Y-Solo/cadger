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

t_summary
