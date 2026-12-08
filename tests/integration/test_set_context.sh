#!/bin/sh
# 'cadger set context <tokens>' — the no-root way to ask the engine for a bigger
# window. It writes models.conf (where the tuning lives), and the descriptor re-runs
# the model's setup when that differs from what the engine recorded.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
mkdir -p "$CADGER_STATE_DIR" "$CADGER_ENV_DIR"
CONF="$CADGER_STATE_DIR/models.conf"
printf '# a comment the human wrote\nREF=qwen4/UD-IQ4_XS\nFAMILY=qwen4\nMODEL=UD-IQ4_XS\nCONTEXT=32768\nKV=q8_0\nVISION=no\n' > "$CONF"

t_begin "it writes the window as a token count"
"$CLI" set context 128k > "$T/out" 2>&1
assert_status 0 $? "exit 0"
assert_contains "$(cat "$CONF")" 'CONTEXT=131072' "128k is stored as 131072 tokens"
assert_contains "$(cat "$T/out")" '131072 tokens' "and reported back"

t_begin "it keeps everything else in the file"
assert_contains "$(cat "$CONF")" '# a comment the human wrote' "the comment survives"
assert_contains "$(cat "$CONF")" 'REF=qwen4/UD-IQ4_XS' "so does the reference"
assert_contains "$(cat "$CONF")" 'KV=q8_0' "and the KV format"
assert_eq '1' "$(grep -c '^CONTEXT=' "$CONF")" "and there is exactly one CONTEXT line"

t_begin "it refuses what the engine cannot honour"
for bad in 100 abc 1k 2000000; do
    "$CLI" set context "$bad" > "$T/err" 2>&1
    assert_ne 0 $? "refuses '$bad'"
done
# The last of those is out of range, so this reads the bound the engine enforces.
assert_contains "$(cat "$T/err")" '4096 to 1048576' "and names the bound"
assert_contains "$(cat "$CONF")" 'CONTEXT=131072' "nothing was written by a refused value"

t_begin "no argument at all says what to pass"
"$CLI" set context > "$T/err3" 2>&1
assert_ne 0 $? "refuses"
assert_contains "$(cat "$T/err3")" 'usage: cadger set context' "with the usage line"

t_begin "no model chosen yet: it says so instead of writing a half file"
rm -f "$CONF"
"$CLI" set context 128k > "$T/err2" 2>&1
assert_ne 0 $? "refuses"
assert_contains "$(cat "$T/err2")" 'choose a model first' "and tells the human what to do"
assert_no_file "$CONF" "no models.conf was invented"

t_summary
