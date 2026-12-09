#!/bin/sh
# `cadger prompt` - the setup task the user pastes into the agent on their always-on
# machine, printable long after the installer that first showed it.
#
# Two of these assertions are not cosmetic. The prompt must never print a secret: it is
# meant to be copied into a chat window, and a secret in a chat window is a leaked secret.
# The value below is the one cadger keeps in cadger.env (API_KEY, the engine's own key on
# loopback); the prompt does not read that file at all, but if it ever started to, this is
# the value that would escape - so the guard is on the VALUE. And the idle timeout it
# announces must be the machine's, not the shipped default - an agent told to wait 300 s on
# a PC that sleeps after 42 s will report failures that never happened, which is the worst
# kind of wrong answer.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"
mkdir -p "$T/state" "$T/env"
printf 'ENGINE=polystrata\nPROXY_PORT=9\nIDLE_TIMEOUT=42\n' > "$T/state/settings.conf"
printf 'REF=file:some-model.gguf\n' > "$T/state/models.conf"
printf 'file:some-model.gguf\n' > "$T/state/known.list"
printf 'API_KEY=super-secret-value-xyz\n' > "$T/env/cadger.env"

run() { CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" "$CLI" prompt 2>&1; }

t_begin "it prints the setup task, with what this PC holds"
out="$(run)"
assert_contains "$out" "SETUP TASK" "the task for the agent is there"
assert_contains "$out" "LAN IP" "the block naming the machine is there"
# The reference, on the "active" line - matched as a PATTERN, not as a literal. The
# column alignment of that block is presentation; pinning it meant this assertion
# failed the day the block gained a third line, reporting a change in spacing as a
# change in meaning.
assert_match 'active[[:space:]]*: file:some-model\.gguf' "$out" \
    "and it names the model that is actually selected"

t_begin "the idle timeout it announces is the machine's, not the shipped default"
# The port in the settings above points nowhere, so the controller probe fails on purpose:
# what is left is the deployed value, which is the one being tested.
assert_contains "$out" "rearms a 42 s idle timer" "the deployed value, not the shipped 300"

t_begin "the prompt survives its own expansion"
# The prompt is one big unquoted heredoc, so a backtick in it is EXECUTED, not printed - the
# text between them silently disappears, and the same mistake was made twice before this
# test existed. Both halves are checked: no backticks in the heredoc, and the phrases they
# ate are present in what a client actually receives.
heredoc="$(sed -n '/cat <<EOF/,/^EOF$/p' src/cli/agent_prompt.sh)"
assert_not_contains "$heredoc" '`' "no backtick is waiting to be executed"
assert_contains "$out" "hermes model" "the picker command survived the expansion"

t_begin "the prompt says how to register this PC as a provider"
# The whole point of the task for a Hermes client: the models must end up selectable in its
# own picker, and the documented way is a named custom provider in its config.
assert_contains "$out" "REGISTER ME IN YOUR CONFIG" "the config block is there"
assert_contains "$out" "providers:" "with the documented shape"
assert_contains "$out" "transport: chat_completions" "and the right transport"
assert_contains "$out" "no api_key and no key_env on purpose" "and no key, since there is none"
assert_contains "$out" "$(sed -n 's/^REF=file://p' "$T/state/models.conf")" "naming the model it holds"
assert_contains "$out" "context_length" "and the context window that must not be guessed"

t_begin "the prompt promises no secret to manage"
# The API has no authentication. A prompt that mentions a token, a key or a header would
# send a client looking for a credential that does not exist - which a real one did, for
# five minutes, before concluding it was blocked. The value in cadger.env is the one that
# must never reach a chat window, so it is asserted as a VALUE (absent), not by the name of
# a key that used to exist.
assert_contains "$out" "This API has NO authentication" "the design is stated"
assert_contains "$out" "MUST NEVER be exposed to the internet" "with the boundary"
assert_not_contains "$out" "Authorization" "no header to send"
assert_not_contains "$out" "super-secret-value-xyz" "and the secret in cadger.env never leaks"

t_begin "and it does not suggest a command that no longer exists"
# The prompt is read by an agent that will act on it. Naming a removed command as the fix
# is how a stale instruction turns into a wrong diagnosis.
assert_contains "$out" "do not suggest 'cadger set clients'" "the removed command is flagged"
assert_not_contains "$out" "cadger set clients <ip" "and not offered as an option"

t_begin "the busy bullet names a session, not a lock"
# It is what a remote agent reads to decide what a 503 means, so its wording is
# load-bearing. A locked or sleeping session is still the human's - the busy state is
# their SESSION, not an unlocked screen - and nothing may say otherwise.
assert_contains "$out" 'a human session is open right now' "the busy state names the session"
assert_contains "$out" 'A locked or sleeping session is still their session, and' "the sentence survives on one line"
assert_not_contains "$out" 'their screen is UNLOCKED' "and the lock-based wording is gone"
assert_not_contains "$out" 'a human is logged in right now' "and the old, misleading wording is gone"

t_summary
