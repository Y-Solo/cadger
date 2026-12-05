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

t_begin "the prompt promises no secret to manage"
# The API has no authentication. A prompt that mentions a token, a key or a header would
# send a client looking for a credential that does not exist - which a real one did, for
# five minutes, before concluding it was blocked.
assert_contains "$out" "This API has NO authentication" "the design is stated"
assert_contains "$out" "MUST NEVER be exposed to the internet" "with the boundary"
assert_not_contains "$out" "CLIENT_API_KEY" "no key name"
assert_not_contains "$out" "Authorization" "no header to send"
assert_not_contains "$out" "super-secret-value-xyz" "and of course no value"

t_begin "and it does not suggest a command that no longer exists"
# The prompt is read by an agent that will act on it. Naming a removed command as the fix
# is how a stale instruction turns into a wrong diagnosis.
assert_contains "$out" "do not suggest 'cadger set clients'" "the removed command is flagged"
assert_not_contains "$out" "cadger set clients <ip" "and not offered as an option"

t_summary
