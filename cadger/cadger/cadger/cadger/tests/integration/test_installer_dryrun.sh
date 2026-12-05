#!/bin/sh
# Integration test for the installer's dry run: it must exercise the whole
# detection path as a plain user and change nothing.
#
# --dry-run is not decoration: it is how the installer is checked in CI, and how a
# user can see what would happen before giving it root. It runs the real
# distribution detection, the real GPU detection, the real network detection and
# the real prompt builder — everything except the writes.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# A clean environment: the installer must be tested with the paths it computes
# itself, not with whatever the caller happened to export.
unset CADGER_STATE_DIR CADGER_ENV_DIR CADGER_ROOT CADGER_DESCRIPTORS_DIR CADGER_ENGINES_DIR 2>/dev/null || true

t_begin "the dry run completes as a plain user"
# Through its shebang (bash), exactly as a user runs it: 'sh ./install.sh' would be
# dash on some systems, and the installer says so in one clear line instead.
out="$(./install.sh --dry-run 2>&1)"
rc=$?
assert_status 0 "$rc" "exit 0"
assert_contains "$out" 'Dry run' "it says it changed nothing"
assert_contains "$out" 'Distribution:' "it identified the distribution"
assert_contains "$out" 'Detecting the GPU' "it looked at the GPU"
assert_contains "$out" 'SETUP TASK' "it printed the agent setup prompt"
assert_contains "$out" 'Wake-on-LAN' "it checked wake-on-lan"
# The address is whatever this machine has (a runner has no 192.168.x.y), so the
# assertion is about the prompt carrying the SAME address in both places.
detected_ip="$(printf '%s' "$out" | sed -n 's/.*LAN IP *: *\([0-9.]*\).*/\1/p' | head -1)"
assert_match '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' "$detected_ip" "the prompt names a LAN IP"
assert_contains "$out" "http://${detected_ip}:" "and the API entry uses that same address"
assert_contains "$out" '/models/select' "the prompt documents model selection"
assert_contains "$out" 'X-LLM-State' "the prompt explains the state header"

t_begin "the dry run does not write anything"
assert_no_file /var/lib/cadger/installer.test "sanity: no test file"
# The state directory must be untouched by a dry run: engine/settings files are
# only created by a real install.
if [ -e /var/lib/cadger/models.conf ]; then
    before="$(stat -c '%Y' /var/lib/cadger/models.conf)"
    ./install.sh --dry-run >/dev/null 2>&1
    after="$(stat -c '%Y' /var/lib/cadger/models.conf)"
    assert_eq "$before" "$after" "models.conf was not rewritten"
else
    t_ok "no state directory on this machine, so nothing could be written"
fi

t_begin "an unknown option is refused"
./install.sh --dry-run --nonsense >/dev/null 2>&1
assert_ne 0 $? "exit non-zero"

t_begin "the help is honest about the two questions"
assert_contains "$(./install.sh --help 2>&1)" 'cadger set engine' "how to change the engine later"
assert_contains "$(./install.sh --help 2>&1)" '--idle-timeout' "the unattended idle option"

t_summary
