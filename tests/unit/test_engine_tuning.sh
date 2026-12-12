#!/bin/sh
# The polystrata descriptor must not let the engine's own recorded setup outrank
# models.conf for good.
#
# This is the bug this file exists for: the descriptor dropped --context/--kv/--vision
# whenever the engine had already set a model up, and the recorded config kept whatever
# it was first given - so a machine asking for 256k served 32k, silently and for ever.
# The engine's own state is written by the engine, so only the descriptor can notice
# and drop it; that is exactly what is tested here, by running the REAL rendered CMD
# against a stub setup.sh.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh

# The CMD the supervisor and 'cadger try' run, with the placeholders filled exactly as
# they would be. It is written for the container's /data, so the store prefix is
# rewritten to this test's temporary tree - the only change made to it.
D="$T/data"
mkdir -p "$D/polystrata-src/terminal"
export CADGER_DESCRIPTORS_DIR="$PWD/engines"
render_vars_for polystrata "qwen4/UD-IQ4_XS"
CMD="$(render "$(engine_get polystrata CMD)")"
CMD="$(printf '%s' "$CMD" | sed "s#/data#${D}#g")"

# A setup.sh that records the arguments it is given instead of installing anything.
cat > "$D/polystrata-src/setup.sh" <<EOF
#!/bin/sh
printf '%s\n' "\$*" > "$T/setup.args"
exit 0
EOF
chmod +x "$D/polystrata-src/setup.sh"
CONF="$D/polystrata-src/terminal/strata-qwen4-ud-iq4_xs.json"

# A recorded config, in the shape the engine writes: the value on its own line.
record_context() {
    {
        printf '{\n  "exe": "x",\n  "args": [\n    "--model",\n    "/data/gguf/UD-IQ4_XS.gguf",\n'
        printf '    "--max-context",\n    "%s",\n    "--kv",\n    "q8_0"\n  ]\n}\n' "$1"
    } > "$CONF"
}

run_cmd() {  # run_cmd CONTEXT
    FAMILY=qwen4 MODEL=UD-IQ4_XS KV=q8_0 VISION=no CONTEXT="$1" \
        sh -c "$CMD" > "$T/cmd.out" 2>&1
    return $?
}

t_begin "a context that differs from the recorded one is applied (not ignored)"
record_context 32768
run_cmd 262144
assert_status 0 $? "the command runs"
assert_no_file "$CONF" "the recorded setup was dropped, so setup re-runs"
assert_contains "$(cat "$T/setup.args" 2>/dev/null)" '--context 262144' "and setup was told the new context"
assert_contains "$(cat "$T/cmd.out")" 'differs from the one this model was set up with' "the reason is said out loud"

t_begin "the same context leaves the recorded setup alone (no needless re-setup)"
record_context 262144
run_cmd 262144
assert_status 0 $? "the command runs"
assert_file "$CONF" "the recorded setup is kept"
assert_not_contains "$(cat "$T/setup.args")" '--context' "and setup is not told to change anything"

t_begin "the 'k' spelling is understood as well as the number"
record_context 32768
run_cmd 256k
assert_no_file "$CONF" "256k is compared as 262144 tokens"
assert_contains "$(cat "$T/setup.args")" '--context 262144' "and passed to setup"

t_begin "a model that has never been set up is set up with the asked-for context"
rm -f "$CONF"
run_cmd 131072
assert_status 0 $? "the command runs"
assert_contains "$(cat "$T/setup.args")" '--context 131072' "setup is given the context"

t_begin "no context asked for: the recorded setup wins, as before"
record_context 262144
run_cmd ""
assert_status 0 $? "the command runs"
assert_file "$CONF" "nothing is dropped when nothing is asked for"

# --- MTP, DRAFTER and the cache format: choices the engine's own setup writes ---------
# The recorded config outranks everything the API can write into the engine's file, so
# drafting could be turned OFF once and never ON again: the base args carry --no-draft, and
# --mtp on is what the engine's own setup reads to regenerate them without it. The other
# half is the cache format, which used to be dropped in silence whenever the window
# matched - a change the API accepted and the engine never heard about.
run_env() {  # run_env CONTEXT KV MTP DRAFTER
    FAMILY=qwen4 MODEL=UD-IQ4_XS VISION=no CONTEXT="$1" KV="$2" MTP="$3" DRAFTER="$4" \
        sh -c "$CMD" > "$T/cmd.out" 2>&1
    return $?
}

t_begin "MTP=on reaches the engine's own setup (which regenerates the args)"
record_context 262144
run_env 262144 q8_0 on ""
assert_status 0 $? "the command runs"
assert_contains "$(cat "$T/setup.args")" '--mtp on' "setup is told to draft"

t_begin "MTP=off is passed too, so a choice can be taken back"
run_env 262144 q8_0 off ""
assert_contains "$(cat "$T/setup.args")" '--mtp off' "setup is told not to draft"

t_begin "no MTP asked for means no flag: the engine's recorded choice stands"
run_env 262144 q8_0 "" ""
assert_not_contains "$(cat "$T/setup.args")" '--mtp' "nothing is passed"

t_begin "a value that is neither on nor off is refused out loud, and reaches nobody"
run_env 262144 q8_0 maybe ""
assert_not_contains "$(cat "$T/setup.args")" '--mtp' "it does not reach setup"
assert_contains "$(cat "$T/cmd.out")" "MTP='maybe' is neither on nor off" \
    "and the reason is said where the engine's log will carry it"

t_begin "DRAFTER is passed when it is one the engine names, and only then"
run_env 262144 q8_0 "" dflash2
assert_contains "$(cat "$T/setup.args")" '--drafter dflash2' "the drafter is passed"
run_env 262144 q8_0 "" nonsense
assert_not_contains "$(cat "$T/setup.args")" '--drafter' "an unknown one is not"
assert_contains "$(cat "$T/cmd.out")" "DRAFTER='nonsense'" \
    "and it is said out loud rather than dropped"

t_begin "a cache format that differs from the recorded one is applied, not dropped in silence"
record_context 262144                      # the engine's file records --kv q8_0
run_env 262144 q4_0 "" ""
assert_status 0 $? "the command runs"
assert_no_file "$CONF" "the recorded setup is dropped, so the change takes effect"
assert_contains "$(cat "$T/setup.args")" '--kv q4_0' "and setup is told the new format"
assert_contains "$(cat "$T/cmd.out")" 'the cache format (q4_0)' "with the reason said out loud"

t_begin "the same cache format leaves the recorded setup alone"
record_context 262144
run_env 262144 q8_0 "" ""
assert_file "$CONF" "the recorded setup is kept"
assert_not_contains "$(cat "$T/setup.args")" '--kv' "and setup is told nothing"

t_begin "a model the engine named differently is still found, and a tuning that differs runs its setup once"
# The engine names its file after ITS family and pack - 'strata-qwen4-qwen4-35b-a3b-...' -
# while cadger derives 'strata-qwen4-ud-iq4_xs.json' from {family}/{model}. The derived name
# is tried first and, when it is not there, the folder is read for the file that ends with
# the pack. Without that second try the block above never fired: setup.sh was handed
# --context/--kv at EVERY start - a full setup, re-hashing a 20.5 GB model, that any
# interruption (a human logging in, a park) left unfinished - and the engine's own recorded
# file outranked nothing, because nothing ever read it. Found, the two ARE compared: a
# tuning that differs drops the file so its setup runs once with the new value, and every
# start after that is a model load. (This assertion used to demand the opposite - that the
# file be left alone - which is exactly the state the machine was stuck in.)
rm -f "$CONF"
ENGINE_FILE="$D/polystrata-src/terminal/strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json"
printf '{\n  "args": [\n    "--max-context",\n    "32768",\n    "--kv",\n    "q8_0"\n  ]\n}\n' > "$ENGINE_FILE"
run_env 262144 q4_0 "" ""
assert_status 0 $? "the command runs"
assert_no_file "$ENGINE_FILE" "the engine's own file is dropped so the tuning lands"
assert_contains "$(cat "$T/setup.args")" '--context 262144' "the window reaches setup"
assert_contains "$(cat "$T/setup.args")" '--kv q4_0' "and so does the cache format"
assert_contains "$(cat "$T/cmd.out")" 'the window (262144 tokens)' "with the reason said out loud"

# --- MTP: a choice the engine RECORDS, and keeps even when told otherwise ------------
# Measured on the machine this was written on: its own setup keeps the recorded draft
# choice ("kept from your earlier ...json: mtp off") and writes --no-draft back into the
# args, so passing --mtp on on every run was not enough - the file it reads first said no.
# The engine's start script is what actually launches it, and it is readable, so the two
# are compared and the file is dropped when they disagree; the setup then writes one that
# says what was asked.
t_begin "MTP=on drops a recorded setup that says otherwise"
record_context 262144
cat > "$D/polystrata-src/terminal/run-qwen4-ud-iq4_xs.sh" <<'EOF'
#!/bin/sh
exec strata-poly --serve --model /data/gguf/UD-IQ4_XS.gguf --no-draft --kv q8_0
EOF
run_env 262144 q8_0 on ""
assert_no_file "$CONF" "the recorded setup is dropped, so the draft layer is written in"
assert_contains "$(cat "$T/setup.args")" '--mtp on' "and setup is told to draft"
assert_contains "$(cat "$T/cmd.out")" 'records drafting off' "with the reason said out loud"

t_begin "MTP=off on a setup that already says off drops nothing"
record_context 262144
run_env 262144 q8_0 off ""
assert_file "$CONF" "the recorded setup is kept (the two choices agree)"
assert_not_contains "$(cat "$T/cmd.out")" 'records drafting' "and nothing is said about it"

t_begin "no MTP asked for leaves a recorded choice alone, whatever it says"
record_context 262144
run_env 262144 q8_0 "" ""
assert_file "$CONF" "the recorded setup is kept"
assert_not_contains "$(cat "$T/cmd.out")" 'records drafting' "nothing is compared"

t_summary
