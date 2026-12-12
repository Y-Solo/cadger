#!/bin/sh
# The engine's OWN recorded setup: cadger has to FIND it, so that a start is a model load
# rather than a full setup - and so that a tuning change lands exactly once.
#
# Why this file exists: for the model cadger ships, the engine writes its run config under
# a name cadger never derived (strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json, its own family and
# pack, for a models.conf of `qwen4/UD-IQ4_XS`). Without the second lookup the descriptor's
# staleness block never fired, so setup.sh was handed --context/--kv at EVERY start: a full
# setup, re-hashing a 20.5 GB model, which any interruption - a human logging in, a park -
# left unfinished. The machine looked like it refused to start, and neither side said why.
#
# And the direction this file pins as well: an EMPTY KV means "no cache format" (which is
# what lets the engine choose a faster mode of its own), so an empty KV against a recorded
# --kv must count as stale exactly like a different one - while an empty KV against a file
# that records none must change nothing at all. An empty KV must never be handed over as a
# bare --kv, which is how a machine was locked out of starting in the first place.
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

# The real rendered CMD, pointed at this test's tree: the one change made to it.
D="$T/data"
mkdir -p "$D/polystrata-src/terminal"
export CADGER_DESCRIPTORS_DIR="$PWD/engines"
render_vars_for polystrata "qwen4/UD-IQ4_XS"
CMD="$(render "$(engine_get polystrata CMD)")"
CMD="$(printf '%s' "$CMD" | sed "s#/data#${D}#g")"

cat > "$D/polystrata-src/setup.sh" <<EOF
#!/bin/sh
printf '%s\n' "\$*" > "$T/setup.args"
exit 0
EOF
chmod +x "$D/polystrata-src/setup.sh"

# The file the ENGINE writes (its own family and pack) and the one cadger derives.
ENGINE_CONF="$D/polystrata-src/terminal/strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json"
DERIVED_CONF="$D/polystrata-src/terminal/strata-qwen4-ud-iq4_xs.json"

# record PATH KV — a recorded config in the engine's own layout, holding the window this
# test asks for. An empty $2 records one with no --kv at all.
record() {
    if [ -n "$2" ]; then
        printf '{\n  "exe": "x",\n  "args": [\n    "--model",\n    "/data/gguf/X.gguf",\n    "--max-context",\n    "262144",\n    "--kv",\n    "%s"\n  ]\n}\n' "$2" > "$1"
    else
        printf '{\n  "exe": "x",\n  "args": [\n    "--model",\n    "/data/gguf/X.gguf",\n    "--max-context",\n    "262144"\n  ]\n}\n' > "$1"
    fi
}

run_cmd() {  # run_cmd KV [CONTEXT]
    rm -f "$T/setup.args"
    FAMILY=qwen4 MODEL=UD-IQ4_XS VISION=no CONTEXT="${2:-262144}" KV="$1" \
        sh -c "$CMD" > "$T/cmd.out" 2>&1
    return $?
}

rm -f "$ENGINE_CONF" "$DERIVED_CONF"

t_begin "the engine's own file is found even when cadger's derived name is not there"
record "$ENGINE_CONF" q8_0
run_cmd q8_0
assert_status 0 $? "the command runs"
assert_contains "$(cat "$T/setup.args")" '--family qwen4 --model UD-IQ4_XS' \
    "the engine is still started"
assert_not_contains "$(cat "$T/setup.args")" '--context' \
    "no window is handed over: the recorded one is already it"
assert_not_contains "$(cat "$T/setup.args")" '--kv' "and no cache format either"
assert_not_contains "$(cat "$T/cmd.out")" 're-running its setup' \
    "so this start is a model load, not a setup"

t_begin "a window that differs from the recorded one still re-runs the setup, once"
record "$ENGINE_CONF" q8_0
run_cmd q8_0 32768
assert_contains "$(cat "$T/setup.args")" '--context 32768' "the new window is applied"
assert_contains "$(cat "$T/cmd.out")" 'the window (32768 tokens)' \
    "and the reason is said out loud"
assert_no_file "$ENGINE_CONF" "the engine's recorded file is dropped so its setup runs once"

t_begin "an empty KV against a recorded --kv counts as a change"
record "$ENGINE_CONF" q8_0
run_cmd ""
assert_not_contains "$(cat "$T/setup.args")" '--kv' "no cache format is asked for"
assert_contains "$(cat "$T/cmd.out")" 'no cache format' "and the reason is said out loud"
assert_no_file "$ENGINE_CONF" "the recorded format is dropped so the change lands"

t_begin "an empty KV against a file recording none changes nothing"
record "$ENGINE_CONF" ""
run_cmd ""
assert_status 0 $? "the command runs"
assert_not_contains "$(cat "$T/cmd.out")" 're-running its setup' \
    "no setup: this is the state the engine is already in"
assert_not_contains "$(cat "$T/setup.args")" '--kv' "and no bare --kv reaches the engine"

t_begin "a KV asked for is applied, and a recorded one can differ from it"
record "$ENGINE_CONF" f16
run_cmd q8_0
assert_contains "$(cat "$T/setup.args")" '--kv q8_0' "the asked-for format is passed"
assert_contains "$(cat "$T/cmd.out")" 'the cache format (q8_0)' "and the reason is said"

t_summary
