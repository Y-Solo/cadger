#!/bin/sh
# Integration test for the assembled CLI: every command exercised against a
# sandbox state directory, as a plain user, with no container runtime.
#
# This is what makes "no functionality was lost in the rewrite" checkable: the
# commands are run, their files are inspected, and their exit codes are asserted.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"

# A complete sandbox: state dir, one engine descriptor, the files the runtime
# would have created.
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
mkdir -p "$CADGER_STATE_DIR/engines" "$CADGER_STATE_DIR/data/gguf" "$CADGER_ENV_DIR"
cat > "$CADGER_STATE_DIR/engines/demo.conf" <<'EOF'
NAME=demo
TITLE=Demo engine
GIST=an engine that exists only in this test
IMAGE=
BUILD_URL=https://example.invalid/demo
BUILD_REF=v1.2.3
CMD=sh -c 'echo {ref} {context} {kv}'
MODEL_ENV=FAMILY={family} MODEL={model}
DEFAULT_MODEL=demo/QUANT-X
TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}
DEFAULT_ENV=PORT={port}
PORT=8080
SHARED_GGUF=/data/gguf
EOF
printf 'ref=v1.2.3\ncommit=deadbeefcafe\n' > "$CADGER_STATE_DIR/engines/demo.built"
printf 'ENGINE=demo\nIDLE_TIMEOUT=300\nPROXY_PORT=18081\n' > "$CADGER_STATE_DIR/settings.conf"
# A value that is NOT any fallback, so "kept" is provable: with 262144 here the
# assertion below could not tell "carried over" from "re-invented".
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\nCONTEXT=65536\n' > "$CADGER_STATE_DIR/models.conf"
printf '# extra settings\n' > "$CADGER_STATE_DIR/engine.env"
mkdir -p "$CADGER_STATE_DIR/data/demo/QUANT-X" "$CADGER_STATE_DIR/data/gguf"
printf 'x' > "$CADGER_STATE_DIR/data/demo/QUANT-X/weights.bin"

t_begin "version and help"
# Read ./version rather than a literal: a hardcoded version makes every release fail
# its own test suite, which is exactly what happened when this file went to 0.1.1.
assert_contains "$("$CLI" version)" "cadger $(cat version)" "version is stamped into the artifact"
assert_contains "$("$CLI" help)" 'cadger fetch' "help lists the commands"
assert_contains "$("$CLI" help)" 'cadger doctor' "help lists the diagnostics"
"$CLI" nonsense >/dev/null 2>&1
assert_ne 0 $? "an unknown command fails"

t_begin "engines / current / engine"
assert_contains "$("$CLI" engines)" 'demo' "the descriptor is listed"
assert_contains "$("$CLI" engines)" 'deadbeefcafe' "what it was built from is shown"
assert_contains "$("$CLI" current)" 'engine: demo' "current engine"
assert_contains "$("$CLI" current)" 'active: demo/QUANT-X' "active model"
"$CLI" engine nope >/dev/null 2>&1
assert_ne 0 $? "an unknown engine is refused"
"$CLI" engine demo >/dev/null
assert_status 0 $? "switching to a known engine"
# A name carrying '/' must be refused here too. POST /config refuses one, and a name
# that escaped the engines directory ($ENGINES_DIR/../evil.conf reads as a descriptor)
# would otherwise be written into settings.conf and reach the runtime.
"$CLI" engine '../evil' >/dev/null 2>&1
assert_ne 0 $? "an engine name with '/' is refused"
"$CLI" set engine '../evil' >/dev/null 2>&1
assert_ne 0 $? "and so is 'cadger set engine' with one"
assert_not_contains "$(cat "$CADGER_STATE_DIR/settings.conf")" '../evil' "which never reaches settings.conf"

t_begin "args renders the descriptor for the active model"
out="$("$CLI" args)"
assert_contains "$out" 'FAMILY=demo MODEL=QUANT-X' "model environment"
assert_contains "$out" 'CONTEXT=65536' "the tuning models.conf carries"
assert_contains "$out" 'KV= VISION=' "and the values nobody set render EMPTY, not invented"
assert_contains "$out" 'PORT=8080' "default environment"

t_begin "no artefact calls a function its own assembly does not define"
# The CLI and the supervisor ship SEPARATE libraries, with deliberately different names:
# log_warn is the CLI's, cadger_warn the supervisor's. Calling across them is a
# command-not-found that only appears when the branch runs - which is how `cadger try`'s
# safety branch came to abort under `set -e` instead of skipping an unsafe key, with every
# test still green. This scans the BUILT artefacts, so it sees what actually ships.
# *.sh only: grepping src/ wholesale also reads the .pyc files and pulls Python names
# (serve_forever) into a list of SHELL functions.
names="$(grep -rhoE --include='*.sh' '^[a-z_][a-z0-9_]*\(\)' src/ | tr -d '()' | sort -u)"
[ -n "$names" ] || t_fail "could not read a function name from src/" "the scan is broken"
bad=0
seen=0
for art in dist/cadger dist/supervise.sh dist/cadger-admin; do
    [ -e "$art" ] || continue
    seen=$((seen + 1))
    for n in $names; do
        grep -qE "^${n}\(\)" "$art" && continue          # its own definition: fine
        # A CALL, not a word in a sentence or a comment: the name must start a command,
        # which is what makes this a scan for real and not for the word "step" in
        # "the next step" - the first version of this test failed on exactly that.
        # A CALL, not a word in prose: the name has to start a command AND be followed by
        # what a command is followed by - an argument (anything that is not a word
        # character), a separator, or the end of the line. "It must be cached (step 3)" and
        # "step the work is invisible to whoever" are the false positives that taught this
        # test the difference, and both are why the pattern asks about what FOLLOWS the name.
        pat="(^[[:space:]]*|[;|&({][[:space:]]*|then |do |else |if |elif |while |until )${n}([[:space:]]*[^A-Za-z0-9_[:space:];]|[[:space:]]*;|[[:space:]]*\$)"
        grep -vE '^[[:space:]]*#' "$art" | grep -qE "$pat" || continue
        t_fail "$art calls $n, which its assembly does not define" "the branch fails at run time"
        bad=1
    done
done
# A pass that examined nothing is not a pass: the first version of this printed t_ok with
# dist/ absent, which is the same silence it exists to prevent.
if [ "$seen" = 0 ]; then
    t_fail "the cross-assembly scan found no artefact to examine" "run 'make build' first"
elif [ "$bad" = 0 ]; then
    t_ok "every call resolves inside its own artefact ($seen examined)"
fi

t_begin "the CLI refuses every key the supervisor would drop"
# The authority is src/supervisor/lib/env.sh: it is what drops a key on the way into the
# engine. A third copy of the list lives in the CLI, and a third copy in a test would drift
# from the other two in silence - so this asserts the CLI's BEHAVIOUR against each key, and
# reads the supervisor's own line to prove the set is still the one being tested.
ENVSH="$(dirname "$0")/../../src/supervisor/lib/env.sh"
assert_contains "$(cat "$ENVSH")" 'PATH|HOME|PWD|IFS|ENV|SHELL|USER|LOGNAME|LD_*' \
    "env.sh still refuses the same set"
for k in PATH HOME PWD IFS ENV SHELL USER LOGNAME LD_PRELOAD; do
    "$CLI" arg "$k=1" >/dev/null 2>&1
    assert_ne 0 $? "cadger arg refuses $k"
done
"$CLI" arg CADGER_POLL=0 >/dev/null 2>&1
assert_ne 0 $? "cadger arg refuses a CADGER_* key, cadger's own"
# The third group, and the one the first version of this mirror missed: a key the descriptor
# uses to NAME the model (MODEL_ENV/MODEL_ENV_LOCAL). engine.env must not shadow it, or the
# two disagree and the model is silently the wrong one.
"$CLI" arg FAMILY=qwen4 >/dev/null 2>&1
assert_ne 0 $? "cadger arg refuses a key that names the model"
"$CLI" arg -PATH >/dev/null 2>&1
assert_ne 0 $? "and refuses to remove one either"

t_begin "arg adds, replaces and removes a setting"
"$CLI" arg LLAMA_ARG_CTX_SIZE=8192 >/dev/null
assert_eq '8192' "$(sed -n 's/^LLAMA_ARG_CTX_SIZE=//p' "$CADGER_STATE_DIR/engine.env")" "written"
"$CLI" arg LLAMA_ARG_CTX_SIZE=4096 >/dev/null
assert_eq '1' "$(grep -c '^LLAMA_ARG_CTX_SIZE=' "$CADGER_STATE_DIR/engine.env")" "replaced, not duplicated"
assert_eq '4096' "$(sed -n 's/^LLAMA_ARG_CTX_SIZE=//p' "$CADGER_STATE_DIR/engine.env")" "new value"
"$CLI" arg -LLAMA_ARG_CTX_SIZE >/dev/null
assert_eq '0' "$(grep -c '^LLAMA_ARG_CTX_SIZE=' "$CADGER_STATE_DIR/engine.env")" "removed"
"$CLI" arg 'BAD KEY=1' >/dev/null 2>&1
assert_ne 0 $? "an invalid key is refused"
"$CLI" arg 'K=a
M=b' >/dev/null 2>&1
assert_ne 0 $? "a value with a newline is refused (it would inject a setting)"

t_begin "pull writes models.conf and keeps the tuning"
"$CLI" pull demo/OTHER >/dev/null
assert_eq 'demo/OTHER' "$(sed -n 's/^REF=//p' "$CADGER_STATE_DIR/models.conf")" "REF"
assert_eq 'OTHER' "$(sed -n 's/^MODEL=//p' "$CADGER_STATE_DIR/models.conf")" "MODEL"
assert_eq '65536' "$(sed -n 's/^CONTEXT=//p' "$CADGER_STATE_DIR/models.conf")" "CONTEXT kept"
assert_eq 'demo/OTHER' "$(sed -n '$p' "$CADGER_STATE_DIR/known.list")" "added to known.list"
assert_eq '664' "$(stat -c '%a' "$CADGER_STATE_DIR/models.conf")" "still group-writable"
"$CLI" pull '../../../etc/passwd' >/dev/null 2>&1
assert_ne 0 $? "an escaping reference is refused before it reaches the file"
"$CLI" pull >/dev/null 2>&1
assert_ne 0 $? "a missing argument is a usage error"

t_begin "a model switch drops a stale VISION, a re-pull of the same one keeps it"
# POST /models/select has always reset VISION (models.py select): the engine loads a
# picture reader only while it sets a model up, so a stale 'yes' would meet a text-only
# model and cost a refused start. `pull` carried it over instead - the one place the two
# paths to models.conf disagreed.
printf 'REF=demo/VISION-MODEL\nFAMILY=demo\nMODEL=VISION-MODEL\nVISION=yes\n' > "$CADGER_STATE_DIR/models.conf"
"$CLI" pull demo/OTHER-MODEL >/dev/null
assert_eq '' "$(sed -n 's/^VISION=//p' "$CADGER_STATE_DIR/models.conf")" "a switch to another model clears VISION=yes"
printf 'REF=demo/OTHER-MODEL\nFAMILY=demo\nMODEL=OTHER-MODEL\nVISION=yes\n' > "$CADGER_STATE_DIR/models.conf"
"$CLI" pull demo/OTHER-MODEL >/dev/null
assert_eq 'yes' "$(sed -n 's/^VISION=//p' "$CADGER_STATE_DIR/models.conf")" "a re-pull of the SAME reference is not a switch"

t_begin "ls lists the store; rm refuses without confirmation"
assert_contains "$("$CLI" ls)" 'demo/QUANT-X' "the store entry is listed"
# ui_confirm returns its default ('no') when there is no terminal: deleting a
# model must never happen by accident in a script.
out="$("$CLI" rm QUANT </dev/null 2>&1)"
assert_contains "$out" 'About to delete' "it shows what would go"
assert_contains "$out" 'cancelled' "and refuses without an answer"
assert_file "$CADGER_STATE_DIR/data/demo/QUANT-X/weights.bin" "the model is still there"
"$CLI" rm >/dev/null 2>&1
assert_ne 0 $? "a missing name is a usage error"

t_begin "config and set"
assert_contains "$("$CLI" config)" 'ENGINE=demo' "engine shown"
assert_contains "$("$CLI" config)" 'IDLE_TIMEOUT=300' "idle timeout shown"
assert_contains "$("$CLI" config)" 'PROXY_PORT=18081' "the effective port is shown"
"$CLI" set idle 0 >/dev/null
assert_eq '0' "$(sed -n 's/^IDLE_TIMEOUT=//p' "$CADGER_STATE_DIR/settings.conf")" "idle timeout written"
"$CLI" set idle abc >/dev/null 2>&1
assert_ne 0 $? "a non-numeric timeout is refused"
# The client allowlist was removed with the command that fed it (a trusted LAN does not
# need a list of addresses to maintain). Both halves are asserted: the command no longer
# exists, and nothing writes such a setting any more.
if "$CLI" set clients '192.168.10.76' >/dev/null 2>&1; then
    t_fail "cadger set clients still succeeds" "the setting was removed"
else
    t_ok "cadger set clients is refused"
fi
assert_not_contains "$(cat "$CADGER_STATE_DIR/settings.conf" 2>/dev/null)" 'ALLOWED_CLIENTS' \
    "no allowlist was written"
"$CLI" set nonsense x >/dev/null 2>&1
assert_ne 0 $? "an unknown setting is refused"

t_begin "status does not hang when nothing is listening"
out="$("$CLI" status 2>&1)"
assert_contains "$out" 'DOWN' "reports the controller as down"
assert_contains "$out" 'http://127.0.0.1:18081' "uses the configured port"

t_begin "a catalogue reference with no file on disk can be forgotten"
# A client may POST /models/select with any well-formed pair, and the controller remembers
# the reference and advertises it to every other client. A real user saw "nope/x" in their
# model picker for exactly that reason - and `cadger rm` used to die on it with "nothing in
# the store matches", leaving no way to clean the catalogue without editing state by hand.
printf 'demo/QUANT-X\nnope/x\n' > "$CADGER_STATE_DIR/known.list"
if "$CLI" rm 'nope/x' >/dev/null 2>&1; then
    t_ok "a reference without a file is accepted"
else
    t_fail "cadger rm refused a catalogue reference" "the entry can no longer be removed"
fi
assert_not_contains "$(cat "$CADGER_STATE_DIR/known.list")" 'nope/x' "the reference is gone"
assert_contains "$(cat "$CADGER_STATE_DIR/known.list")" 'demo/QUANT-X' "the real one is untouched"

t_begin "pull invents no tuning for a model nobody has tuned"
# The promise the README, AGENT.md, Q8_KV.md and config/models.conf all make, and that
# this command used to break by itself: nothing is preset. A model nobody has tuned must
# come out with no window, no KV format and no vision line - absent, not empty, so that
# "nobody chose" cannot be read as "chose nothing".
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\n' > "$CADGER_STATE_DIR/models.conf"
"$CLI" pull demo/FRESH >/dev/null
assert_eq '' "$(sed -n 's/^CONTEXT=//p' "$CADGER_STATE_DIR/models.conf")" "no window is invented"
assert_eq '' "$(sed -n 's/^KV=//p' "$CADGER_STATE_DIR/models.conf")" "no KV format is invented"
assert_eq '' "$(sed -n 's/^VISION=//p' "$CADGER_STATE_DIR/models.conf")" "no vision setting is invented"
assert_contains "$(cat "$CADGER_STATE_DIR/models.conf")" 'REF=demo/FRESH' "and the reference did change"

t_begin "and nonsense is still refused"
if "$CLI" rm 'a/../../etc/passwd' >/dev/null 2>&1; then
    t_fail "cadger rm accepted a path escape" ""
else
    t_ok "a path escape is refused"
fi

t_summary
