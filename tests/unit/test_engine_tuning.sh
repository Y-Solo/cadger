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
        printf '{\n  "exe": "x",\n  "args": [\n    "--model",\n    "m.gguf",\n'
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

t_summary
