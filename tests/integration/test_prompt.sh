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
# A second run with a store of its own: the inventory assertions need files to exist, and
# pointing CADGER_GGUF_DIR at a directory of the test's own is what keeps them off the
# machine the tests happen to run on.
run_store() { CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" CADGER_GGUF_DIR="$T/gguf" "$CLI" prompt 2>&1; }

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

t_begin "nothing selected: it names no model this PC does not hold"
# The engine's DEFAULT_MODEL is what the ENGINE would run when nobody has chosen - not what
# this machine is set to serve, and the model it names need not be on disk at all. Printed
# as "active" it sent the agent to a model that could not load: on the machine this was
# found on, qwen36/UD-Q3_K_M while the only model held was a Qwen4 the human had just
# downloaded. Both halves are pinned here, on a descriptor of the test's own.
mkdir -p "$T/state/engines" "$T/gguf"
# Held is a SPLIT model on purpose, like the Qwen4 this was found on: its parts are not
# models of their own, so only the descriptor's own offer can put it in front of the agent.
printf 'DEFAULT_MODEL=default/family\nMODEL_COUNT=2\nMODEL_1_NAME=Held\nMODEL_1_REF=file:held-00001-of-00002.gguf\nMODEL_1_PART_1=held-00001-of-00002.gguf|10|aa\nMODEL_1_PART_2=held-00002-of-00002.gguf|10|bb\nMODEL_2_NAME=Absent\nMODEL_2_REF=file:absent-model.gguf\nMODEL_2_PART_1=absent-model.gguf|10|cc\n' > "$T/state/engines/fake.conf"
: > "$T/gguf/held-00001-of-00002.gguf"
: > "$T/gguf/held-00002-of-00002.gguf"
printf 'ENGINE=fake\nPROXY_PORT=9\nIDLE_TIMEOUT=42\n' > "$T/state/settings.conf"
printf '' > "$T/state/models.conf"
printf '' > "$T/state/known.list"
out="$(run_store)"
assert_match 'active[[:space:]]*: [(]nothing selected yet[)]' "$out" \
    "it says nothing is selected"
assert_not_contains "$out" "default/family" \
    "and it never announces the engine's own default as this machine's model"

t_begin "and it offers the model this PC holds, with nothing selected"
# A split model's parts are not models of their own, so the .gguf scan skips them - which is
# how a 32 GB model the human had just downloaded stayed invisible to the agent, and the
# machine looked empty. The reference offered is the descriptor's own.
assert_contains "$out" "file:held-00001-of-00002.gguf" \
    "the declared split model whose files are all present is offered, by its own reference"
assert_not_contains "$out" "file:absent-model.gguf" \
    "one whose files are missing is not offered"

t_begin "a split model's own reference is not called 'never a model'"
# The prompt told the agent that a name ending in -NNNNN-of-NNNNN.gguf is never a model,
# and that a split set is "never through a file name" - three lines after telling it to
# OFFER "active", which on a machine holding a two-part set IS exactly such a name: the
# descriptor's own MODEL_n_REF. Followed literally, the task offered nothing at all, on the
# very machine it was printed for.
assert_not_contains "$out" "never through a file name" "the absolute claim is gone"
assert_contains "$out" "a LATER shard" "only a LATER shard is ruled out"
assert_contains "$out" 'the reference "active" and "available" carry' \
    "and the set's own reference is named as the one to offer"

t_begin "the context window's paragraph sits with the context window"
# It was attached to the line BELOW it, where an agent read that the ENGINE's name takes
# tokens ("tokens; 4096 to 1048576", "Alone, it keeps the model you already have") -
# neither sentence is about choosing an engine.
next_after() { printf '%s\n' "$out" | sed -n "/$1/{n;p;}"; }
assert_contains "$(next_after 'Context window')" "tokens; 4096 to 1048576" \
    "the paragraph follows the line it describes"
assert_not_contains "$(next_after 'Engine to run')" "tokens;" \
    "and the engine's line no longer carries it"

t_begin "and it says who can turn images on"
# "If this PC holds a model that reads pictures" was not actionable and not true: the
# reader is a SECOND file the engine loads beside the model, no cadger route can fetch it,
# and the only fix is somebody at the PC. A prompt that leaves that out sends an agent to
# a POST that cannot work.
assert_contains "$out" "cadger vision on" "the reader has a command, and the prompt names it"
assert_contains "$out" "only somebody AT the PC can fix it" "and says a caller cannot arrange it"
assert_not_contains "$out" "it lists families with a vision flag" "the unactionable claim is gone"

t_summary
