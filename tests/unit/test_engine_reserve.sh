#!/bin/sh
# The display's share of the card: a reserve the person asks for must reach the engine's
# setup, and a reserve the engine's own recorded args already name must not be outranked.
#
# Why this file exists: while the engine serves, the machine's only display user is the
# LOGIN SCREEN - the controller counts no gdm session as a human - so a card with nothing
# left is a login screen that cannot draw, and a machine nobody can log in to is a GPU
# nobody can take back. The engine has the lever (--vram-reserve-mib) and its own Linux
# default is 700 MiB, which stays in force when nobody asks for anything. What cadger owes
# is the rest: carry the value through, refuse a word that is not a number out loud, and
# never silently outrank the option the engine's own file already records.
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
CONF="$D/polystrata-src/terminal/strata-qwen4-ud-iq4_xs.json"

# A recorded config in the shape the engine writes, holding the window and cache format
# this run asks for - so the staleness block does not fire and delete it, and the only
# thing under test is the reserve. $1 is the reserve its own args record (empty: none).
record_args() {
    {
        printf '{\n  "exe": "x",\n  "args": [\n    "--model",\n    "/data/gguf/UD-IQ4_XS.gguf",\n'
        printf '    "--max-context",\n    "262144",\n    "--kv",\n    "q8_0"'
        [ -n "$1" ] && printf ',\n    "--vram-reserve-mib",\n    "%s"' "$1"
        printf '\n  ]\n}\n'
    } > "$CONF"
}

run_env() {  # run_env VRAM_RESERVE
    FAMILY=qwen4 MODEL=UD-IQ4_XS KV=q8_0 VISION=no CONTEXT=262144 VRAM_RESERVE="$1" \
        sh -c "$CMD" > "$T/cmd.out" 2>&1
    return $?
}

t_begin "a reserve the person asked for reaches the engine's setup"
rm -f "$CONF"
run_env 700
assert_status 0 $? "the command runs"
assert_contains "$(cat "$T/setup.args")" '--vram-reserve-mib 700' "setup is told the display's share"

t_begin "and it is the number they asked for, not one cadger picked"
run_env 1500
assert_contains "$(cat "$T/setup.args")" '--vram-reserve-mib 1500' "the asked-for figure is passed"

t_begin "0 is a real answer: leave nothing for other programs"
run_env 0
assert_contains "$(cat "$T/setup.args")" '--vram-reserve-mib 0' "0 is passed, not read as 'nothing asked for'"

t_begin "no reserve asked for means no flag: the engine's own default stands"
run_env ""
assert_not_contains "$(cat "$T/setup.args")" '--vram-reserve-mib' "nothing is passed"

t_begin "a reserve that is not a number is refused out loud, and reaches nobody"
run_env plenty
assert_not_contains "$(cat "$T/setup.args")" '--vram-reserve-mib' "it does not reach setup"
assert_contains "$(cat "$T/cmd.out")" "VRAM_RESERVE='plenty' is not a number of MiB" \
    "and the reason is said where the engine's log will carry it"

t_begin "a reserve the model's own recorded args name is not outranked"
record_args 512
run_env 1500
assert_status 0 $? "the command runs"
assert_no_file "$T/setup.args.bak" "no stray backup is written"
assert_not_contains "$(cat "$T/setup.args")" '--vram-reserve-mib' "the recorded option is left to stand"
assert_contains "$(cat "$T/cmd.out")" 'already name --vram-reserve-mib' "and the reason is said out loud"

t_begin "with nothing recorded, the person's line applies again"
rm -f "$CONF"
run_env 1500
assert_contains "$(cat "$T/setup.args")" '--vram-reserve-mib 1500' "the person's value is passed"

t_summary
