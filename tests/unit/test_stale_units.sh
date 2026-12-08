#!/bin/sh
# Tests for installer_remove_stale_units: re-running the installer must MOVE the
# machine forward, which includes removing what an earlier version left in the
# service account - and never touching a file that is not ours.
#
# The host directories are redirected into a temp tree: a test that could delete
# a real /etc/systemd unit would be worse than the bug it checks for.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
export SELF  # read at runtime by the installer function under test
SELF="$(pwd)"
run() { "$@"; }   # the installer's runner; here it really does the work
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh

T="$(t_tmpdir)"
CADGER_UNIT_DIR="$T/quadlets"
CADGER_SYSTEMD_SYSTEM_DIR="$T/systemd"
CADGER_POLKIT_DIR="$T/rules"
mkdir -p "$CADGER_UNIT_DIR" "$CADGER_SYSTEMD_SYSTEM_DIR" "$CADGER_POLKIT_DIR"

# What the package ships today, what an earlier version left behind, and a file
# that belongs to somebody else.
: > "$CADGER_UNIT_DIR/cadger-llm.container"
: > "$CADGER_UNIT_DIR/cadger-controller.container"
: > "$CADGER_UNIT_DIR/cadger-old-thing.container"
: > "$CADGER_UNIT_DIR/llm-headless.container"
: > "$CADGER_UNIT_DIR/someone-elses.service"
: > "$CADGER_SYSTEMD_SYSTEM_DIR/llm-headless.service"
: > "$CADGER_SYSTEMD_SYSTEM_DIR/unrelated.service"
: > "$CADGER_POLKIT_DIR/50-llm-headless.rules"
: > "$CADGER_POLKIT_DIR/50-cadger.rules"

# The cleanup really does run systemctl, so it must not be the HOST's. Redirected
# directories are not enough here: the FILE is fake but the NAME is real, so the live
# systemd was asked to stop a unit it does not have - and that is an action it wants
# authorization for. Every test run opened two password windows (the stop, then the
# daemon-reload) on a machine where nothing was wrong. Recorded instead, and asserted
# below: the test then proves what the cleanup ASKS systemd to do, which is more than
# the real call ever proved.
sysctl_calls="$T/systemctl.calls"
systemctl() { printf 'systemctl %s\n' "$*" >> "$sysctl_calls"; return 0; }

out="$(installer_remove_stale_units 2>&1)"

t_begin "the host's systemd is asked - through the stub, never the live bus"
assert_contains "$(cat "$sysctl_calls")" 'systemctl stop llm-headless.service' \
    "the legacy unit is stopped before its file goes"
assert_contains "$(cat "$sysctl_calls")" 'systemctl daemon-reload' \
    "and systemd is told to reload once it has"

t_begin "the leftovers of an earlier version go"
assert_no_file "$CADGER_UNIT_DIR/cadger-old-thing.container" "a unit this version no longer ships"
assert_no_file "$CADGER_UNIT_DIR/llm-headless.container" "a unit from the name before the rename"
assert_no_file "$CADGER_SYSTEMD_SYSTEM_DIR/llm-headless.service" "the system unit of an earlier name"
assert_no_file "$CADGER_POLKIT_DIR/50-llm-headless.rules" "a privilege rule of an earlier name"

t_begin "what this version ships now stays"
assert_file "$CADGER_UNIT_DIR/cadger-llm.container" "the engine unit"
assert_file "$CADGER_UNIT_DIR/cadger-controller.container" "the controller unit"
assert_file "$CADGER_POLKIT_DIR/50-cadger.rules" "the current privilege rule"
assert_file "$CADGER_SYSTEMD_SYSTEM_DIR/unrelated.service" "an unrelated system unit"

t_begin "a file that is not ours is reported, never deleted"
assert_file "$CADGER_UNIT_DIR/someone-elses.service" "it survives"
assert_contains "$out" 'not mine, left alone' "and the installer says so out loud"

# The installer runs under 'set -e'. A legacy name that exists only as a .container
# has no loaded unit, so 'systemctl stop' fails with "Unit ... not loaded" - and an
# unguarded failure aborts the whole reinstall on the very machines this cleanup is
# for. The stub below is what systemd does in that case.
t_begin "a systemctl that fails does not abort the installer (which runs with -e)"
systemctl() { return 4; }   # "Unit ... not loaded."
: > "$CADGER_SYSTEMD_SYSTEM_DIR/llm-controller.service"
( set -e; installer_remove_stale_units >/dev/null 2>&1 ); rc=$?
assert_status 0 "$rc" "the cleanup survived it"
assert_no_file "$CADGER_SYSTEMD_SYSTEM_DIR/llm-controller.service" "and still removed the file"

t_begin "which names are ours"
if installer_unit_is_ours cadger-llm.container; then t_ok "cadger-* is ours"; else t_fail "cadger-* is ours"; fi
if installer_unit_is_ours llm-headless.container; then t_ok "the previous name is ours"; else t_fail "the previous name is ours"; fi
if installer_unit_is_ours someone-elses.service; then t_fail "a stranger's name is not ours"; else t_ok "a stranger's name is not ours"; fi

t_summary
