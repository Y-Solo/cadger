#!/bin/sh
# `cadger prompt` - the setup task the user pastes into the agent on their always-on
# machine, printable long after the installer that first showed it.
#
# Two of these assertions are not cosmetic. The prompt must never print the client token:
# it is meant to be copied into a chat window, and a secret in a chat window is a leaked
# secret. And the idle timeout it announces must be the machine's, not the shipped default
# - an agent told to wait 300 s on a PC that sleeps after 42 s will report failures that
# never happened, which is the worst kind of wrong answer.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"
mkdir -p "$T/state" "$T/env"
printf 'ENGINE=polystrata\nPROXY_PORT=9\nIDLE_TIMEOUT=42\n' > "$T/state/settings.conf"
printf 'REF=file:some-model.gguf\n' > "$T/state/models.conf"
printf 'file:some-model.gguf\n' > "$T/state/known.list"
printf 'CLIENT_API_KEY=super-secret-value-xyz\n' > "$T/env/cadger.env"

run() { CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" "$CLI" prompt 2>&1; }

t_begin "it prints the setup task, with what this PC holds"
out="$(run)"
assert_contains "$out" "SETUP TASK" "the task for the agent is there"
assert_contains "$out" "LAN IP" "the block naming the machine is there"
assert_contains "$out" "active : file:some-model.gguf" "and it names the model that is actually selected"

t_begin "the idle timeout it announces is the machine's, not the shipped default"
# The port in the settings above points nowhere, so the controller probe fails on purpose:
# what is left is the deployed value, which is the one being tested.
assert_contains "$out" "rearms a 42 s idle timer" "the deployed value, not the shipped 300"

t_begin "the prompt tells the agent what a refusal means"
# A real client spent five minutes polling a controller that was answering 403 to every
# request, then reported "a token is required" and stopped. A refused identity never
# resolves by waiting, so the prompt has to say so, and say which code is which.
assert_contains "$out" "401 and 403 are CONFIGURATION problems" "the distinction is stated"
assert_contains "$out" "403: your IP is not in the PC's allowlist" "403 is the allowlist"
assert_contains "$out" "401: a client token is set" "401 is the token"
assert_contains "$out" "do NOT poll" "and the agent is told not to wait"

t_begin "and it never prints the client token"
assert_contains "$out" "CLIENT_API_KEY value in" "it says where the secret lives"
assert_not_contains "$out" "super-secret-value-xyz" "but not the secret itself"

t_begin "a token it cannot read is not reported as absent"
# The deployed file is 0600 root-owned: a user cannot look. Assuming "no token" from a
# failed read would be a claim, not an observation, so the prompt says what it cannot know.
rm -f "$T/env/cadger.env"
mkdir -p "$T/locked"
printf 'CLIENT_API_KEY=x\n' > "$T/locked/cadger.env"
chmod 0000 "$T/locked"
could_hide=0
if [ ! -e "$T/locked/cadger.env" ] && [ ! -r "$T/locked" ]; then could_hide=1; fi
out="$(CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/locked" "$CLI" prompt 2>&1)"
chmod 0755 "$T/locked"
if [ "$could_hide" = 1 ]; then
    assert_contains "$out" "a token MAY be set" "it says the token may be set rather than pretending to know"
else
    t_ok "this environment cannot hide a file from us (uid $(id -u)): nothing to assert"
fi

t_summary
